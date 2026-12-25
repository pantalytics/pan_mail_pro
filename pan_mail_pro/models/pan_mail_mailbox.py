# -*- coding: utf-8 -*-
import datetime
import json
import logging
import re

import pytz
from odoo import fields, models, api, tools, _
from odoo.exceptions import AccessError, ValidationError, UserError
from .mail_provider_client import (
    ADDRESS_KIND_TYPES,
    ADDRESS_KINDS,
    FOLDER_INBOX,
    PROVIDER_SELECTION,
    UNREAD_CAP,
    get_provider_client,
    ThrottledError,
)
from .mail_message import READ_MIRROR_CTX
from .neutralization import database_is_copy
from .pan_mail_setup import REPLY_WAIT, TEST_INBOX_URL_PARAM
from .pan_mail_mailbox_cursor import SYNC_STATE_FIELDS
from .pan_mail_domain import (
    HOST_RE, MAX_DOMAIN_LENGTH, address_key, ascii_host, normalize_address,
)
from .pan_mail_sync_run import (
    CONCURRENCY_ERRORS, short_stamp, error_text, failure_kind, failure_text, unreachable)


_logger = logging.getLogger(__name__)

# How many consecutive failed sync runs before the mailbox is called broken:
# its state goes to Error and its owner and the mailbox managers hear about it
# once. Below it a 503, a timeout or a rate limit costs one run and nobody's
# attention. The sync is never switched off for it (see SYNC_RETRY_MAX_MINUTES).
SYNC_FAILURE_LIMIT = 5

# The longest a failing mailbox waits between two tries. After a failed run
# the next one waits 1, 2, 4, 8 ... minutes, doubling up to this. It replaced
# the stop after SYNC_FAILURE_LIMIT runs (19.0.41.0.0 to 19.0.57): Microsoft
# answered 503 for an hour on 14 Dec 2026 and four mailboxes at two customers
# sat switched off until somebody pressed a button. Backing off keeps a long
# outage to a try an hour, and the mailbox catches up by itself once the
# provider answers, from the cursor where it stopped.
SYNC_RETRY_MAX_MINUTES = 60


def sync_retry_delay(failures):
    """Minutes to wait after `failures` failed runs in a row: 1, 2, 4, ...
    capped at SYNC_RETRY_MAX_MINUTES."""
    return min(2 ** max(failures - 1, 0), SYNC_RETRY_MAX_MINUTES)

# How long a read-state refresh stays good. The Inbox asks for one every time a
# mailbox is opened, and a reader clicking between folders is not four
# questions for the provider. A minute is short enough that mail read in
# Outlook goes quiet here almost at once, and long enough that the screen costs
# one call per visit rather than one per click.
READ_STATE_TTL = 60

# How long a mailbox may go without a check before the screen says so. The cron
# runs every minute, so this is fifteen missed runs: long enough that a busy
# worker, a restart or a slow provider costs nobody a red mark, short enough
# that a cron Odoo deactivated is visible the same morning. It is deliberately
# not derived from the cron's own interval -- reading that record on every
# compute buys accuracy nobody asked for, and a customer who slows the cron to
# five minutes is still inside this window.
STALE_AFTER_MINUTES = 15

# How often a run that read nothing may write the mailbox row (#471). The
# fetch cron runs every minute, and its write on every mailbox every minute
# collided with Cloudpepper's `-u`, which runs next to the live Odoo: the
# upgrade's own UPDATE on the table failed to serialize and rolled back. An
# idle mailbox now moves its heartbeat and its empty folders' cursors once in
# this many minutes, well inside STALE_AFTER_MINUTES, the way Odoo's own
# fetchmail writes its date every five. A run that changes anything else
# (mail read, an error cleared, a stopped sync resumed) still writes at once.
IDLE_WRITE_EVERY_MINUTES = 5

def idle_write_due(stamp):
    """Has `stamp` (a heartbeat or a cursor) gone IDLE_WRITE_EVERY_MINUTES
    without a write? An empty one always has."""
    if not stamp:
        return True
    age = fields.Datetime.now() - stamp
    return age.total_seconds() >= IDLE_WRITE_EVERY_MINUTES * 60


# How often the sync cron asks the provider what a mailbox is and whether the
# sign-in may read it. The inbox probe is a call the sync makes anyway; the
# two behind it are two GETs an hour, which is nothing against a one-minute
# cron and enough that a right revoked in the Exchange admin center shows on
# the form the same morning.
ACCESS_CHECK_INTERVAL_MINUTES = 60

# The placeholder outgoing mail server the SMTP takeover puts in front of
# Odoo's own. Its record ships in `data/mail_server_data.xml`
# (`pan_mail_pro.mail_server_disabled`), and that file is the source of these
# values: this is the copy `_activate_smtp_takeover` creates the record from
# when an administrator has deleted it, and `tests/test_onboarding.py` reads
# the data file to assert the two agree. A takeover that deactivates every
# server and then finds no placeholder to activate leaves zero active servers,
# which is not "no SMTP": anything still on Odoo's own path then falls through
# to the `smtp_server` in odoo.conf, silently.
SMTP_PLACEHOLDER_XMLID = 'pan_mail_pro.mail_server_disabled'
SMTP_PLACEHOLDER_VALUES = {
    'name': '[Mail Pro] SMTP Disabled',
    'smtp_host': 'invalid.mail-pro.disabled',
    'smtp_port': 25,
    'smtp_encryption': 'none',
    'smtp_authentication': 'login',
    'smtp_user': 'disabled-by-mail-pro',
    'smtp_pass': 'disabled',
    'sequence': 0,
    'active': False,
}



class PanMailMailbox(models.Model):
    """An address Mail Pro sends from and, when its sync mode says so, reads.

    Provider-neutral: `provider` names the client that services it, and every
    question a caller has about credentials or capabilities goes through
    `_get_client()` rather than being answered here.
    """
    _name = 'pan.mail.mailbox'
    # The chatter beside the form is the mailbox's history: who changed its
    # sync level, routing or owner, when a sign-in was made, when it stopped.
    _inherit = ['mail.thread']
    _description = 'Mailbox'
    _order = 'sequence, email'
    _rec_name = 'email'

    # Every mailbox is serviced by exactly one provider client, resolved
    # through the registry in mail_provider_client.py. It is inherited from
    # `pan.mail.provider`, not asked: the database runs on one provider, so a
    # picker on the mailbox form was a question whose answer was already known
    # and whose only other answers were wrong.
    provider = fields.Selection(
        PROVIDER_SELECTION,
        string='Provider',
        default=lambda self: self.env['pan.mail.provider'].current_code(),
        required=True,
        help='Email provider that services this mailbox.',
    )

    def _get_client(self):
        """Return the provider client for this mailbox."""
        self.ensure_one()
        return get_provider_client(self.env, self.provider)

    def _is_sendable_by(self, user, archived_ok=False):
        """Whether `user` may choose this mailbox as the sender of a mail.

        A personal mailbox sends with its *owner's* delegated token (see
        `_resolve_sending_user` in the Microsoft client), so letting anyone pick
        one lets any internal user send mail as a colleague, signed by that
        colleague's own token. Microsoft does not stop it: it is not a SendAs,
        it is the owner's credentials being used directly.

        The composer's view domain expresses the same rule, but a view domain is
        a convenience for the UI, never a boundary — the field is writable over
        RPC. This method is the boundary.

        Only personal mailboxes are restricted, and the notification mailbox is
        exempt even though it is one — see the comment on that branch.

        Shared mailboxes are shared on purpose.

        `archived_ok` is for a neutralized copy only, where every mailbox is
        archived by `data/neutralize.sql` and the question is which one would
        have sent (`mail.mail._resolve_route(on_copy=True)`).
        """
        self.ensure_one()
        # Read as the system: the question is whether `user` may send from
        # this mailbox, and a user who may not even read it (18 enforces the
        # owner-only rule on this very read; 19 happens to answer from the
        # cache) must get "no" rather than an AccessError. Nothing but a
        # boolean leaves this method.
        self = self.sudo()
        if not self.active and not archived_ok:
            return False
        # The notification mailbox is personal in every other respect — it has
        # an owner and sends with that owner's token — but every internal
        # notification goes out through it from any author, which is the job it
        # exists to do. The hole this method closes is sending as a named
        # colleague, not the company's system address behaving normally.
        if self.mailbox_type == 'personal' and not self.is_notification_mailbox:
            return bool(self.owner_user_id) and self.owner_user_id == user
        return True

    def _syncs_more_than_replies(self):
        """Whether this mailbox was asked for anything beyond reply threading.

        Every mailbox that can be read has its replies synced, because a reply
        belongs on the record it continues and that is not a preference. This
        asks the other question: did somebody switch on new conversations, or
        the Sent folder? That is what decides whether the mailbox *owes* working
        credentials and whether a draft state is worth a warning — a Microsoft
        shared mailbox that only sends has no credentials of its own and must
        not go red for it.

        A NULL level — a row predating the field, a default that never ran —
        counts as the baseline, so the unanswered question falls the safe way.
        """
        self.ensure_one()
        return bool(self.sync_level) and self.sync_level != 'replies'

    # The rungs, as questions the fetcher asks. Each is a superset of the one
    # before it, which is the property the ladder promises and the reason
    # these are three names for one field rather than three fields.
    def _reads_sent_folder(self):
        """From `both` on: the owner's own replies are read back from Sent."""
        self.ensure_one()
        return self.sync_level in ('both', 'contacts', 'everyone')

    def _syncs_new_conversations(self):
        """From `contacts` on: mail that starts a conversation may enter."""
        self.ensure_one()
        return self.sync_level in ('contacts', 'everyone')

    def _syncs_strangers(self):
        """Only `everyone`: a sender Odoo has never seen becomes a contact."""
        self.ensure_one()
        return self.sync_level == 'everyone'

    def _needs_credentials(self):
        """Whether this mailbox needs credentials of its own to do its job.

        A Microsoft shared mailbox that only sends borrows the author's token,
        so it needs none — until it starts reading, which nobody can do on
        somebody else's behalf without being told whose token to use. A
        Gmail or IMAP shared mailbox borrows nobody's: it sends with its own
        account or not at all, so it needs one from the start.
        """
        self.ensure_one()
        if self.mailbox_type == 'shared' and self.provider \
                and not self._get_client().supports_shared_mailbox:
            return True
        return self.mailbox_type == 'personal' or self.is_notification_mailbox or self._syncs_more_than_replies()

    def _has_working_credentials(self):
        """Whether this mailbox can actually reach its provider right now.

        Deliberately not "is the owner connected to Microsoft". Which credentials
        a mailbox runs on is the provider's decision: Microsoft reads a mailbox
        with its owner's delegated token, while a Gmail shared mailbox is its own
        Workspace account and has no owner to ask. Asking the client keeps that
        difference in the one place that is allowed to know about it.
        """
        self.ensure_one()
        return bool(self._get_client().resolve_receiving_account(self).connected)

    email = fields.Char(
        string='Email Address',
        required=True,
        help='Full email address of the mailbox (e.g., support@company.com)'
    )
    sequence = fields.Integer(
        string='Sequence',
        default=10,
        help='Display order in dropdowns'
    )
    active = fields.Boolean(
        string='Active',
        default=True,
        help='Uncheck to hide this mailbox from users'
    )
    # -------------------------------------------------------------------------
    # Sending policy, and the Type on screen
    # -------------------------------------------------------------------------
    # `mailbox_type` is Mail Pro's own policy: who may send from here, and
    # with whose credentials. It follows from the owner, and the notification
    # mailbox counts as personal (it sends with its owner's token). Stored
    # because every read path, the record rule and the composer's domain
    # filter on it. It is not what the mailbox *is*, so it is not on screen
    # (#371). The column keeps its technical name: renaming a stored field
    # breaks every database that restarts on the new code before `-u`.
    mailbox_type = fields.Selection([
        ('personal', 'Personal'),
        ('shared', 'Shared'),
    ], string='Sending policy', compute='_compute_mailbox_type', store=True, readonly=True,
        help='Personal: only the owner sends from it, with their own sign-in. '
             'Shared: anyone may send from it.')

    # What the mailbox is at Microsoft 365 or Google, and nothing of Mail
    # Pro's own: `address_kind` through `ADDRESS_KIND_TYPES`. Before the
    # first check the owner rule stands in; never the notification flag.
    provider_type = fields.Selection([
        ('personal', 'Personal'),
        ('shared', 'Shared'),
    ], string='Type', compute='_compute_provider_type')

    # Which mailbox sends the system email is a property of a mailbox, not a
    # third kind of mailbox. It used to be a Type value, which forced the
    # question "personal or shared?" to be answered "neither" and made every
    # rule about types carry an exception. A tick box on the one mailbox that
    # does the job says the same thing without the exception.
    # Named for the model it is not: `mail.mail.is_notification` is Odoo's own
    # flag for "this mail is a notification", and the two meet in mail_mail.py.
    is_notification_mailbox = fields.Boolean(
        string='Notification Mailbox',
        default=False,
        tracking=True,
        help='System emails — user invitations, password resets, activity '
             'reminders — are sent from this mailbox. Exactly one mailbox has '
             'this ticked.',
    )

    owner_user_id = fields.Many2one(
        'res.users',
        string='Owner',
        tracking=True,
        domain="[('x_pan_mail_connected', '=', True)]",
        help='Owner of their own address: this is their personal mailbox. '
             'Owner of any other address: their sign-in reads and sends it '
             '(Microsoft 365). On Google, sign in as the address itself instead.',
        index=True
    )
    owner_is_address = fields.Boolean(
        compute='_compute_owner_is_address',
        help='The address is the owner\'s own, so whoever connected it owns it '
             'and the form does not show the owner.')

    @api.depends('owner_user_id', 'owner_user_id.email', 'owner_user_id.login',
                 'owner_user_id.x_pan_mail_account_ids.email',
                 'owner_user_id.x_pan_mail_account_ids.own_addresses', 'email')
    def _compute_owner_is_address(self):
        """The owner rule alone (#420). Not `mailbox_type`, which turns
        personal when the notification flag is ticked, and not
        `provider_type`, which calls the Emovr shape personal while its owner
        is somebody on another address: both would hide an owner the reader
        has to be able to change."""
        for record in self:
            record.owner_is_address = record._owner_rule_type() == 'personal'

    # -------------------------------------------------------------------------
    # Verified access
    #
    # `mailbox_type` above is Odoo's policy question: who may send from here,
    # with whose credentials. `address_kind` is the provider's factual one:
    # what is at this address. Exchange answers it (`userPurpose`), Gmail
    # answers it off the send-as list, an IMAP login is a mailbox by
    # definition. Written by `_verify_access`, never typed; `unknown` until
    # the first check. Read together with the type: a `user` kind whose
    # owner is connected as some other address is the Emovr shape, a
    # personal mailbox that sends with a sign-in Exchange will not let near
    # it, and the status line says so (`_access_problem`).
    # -------------------------------------------------------------------------
    address_kind = fields.Selection(
        ADDRESS_KINDS, string='Kind', default='unknown', required=True, readonly=True,
        copy=False,
        help='What the provider says is at this address. Checked, never typed.')
    access_ids = fields.One2many(
        'pan.mail.mailbox.access', 'mailbox_id', string='Access',
        help='What each sign-in may do with this mailbox, as the provider last said.')
    access_checked_date = fields.Datetime(
        string='Access checked', readonly=True, copy=False,
        help='When the access check last asked the provider about this mailbox.')

    def _access_check_due(self):
        """Once an hour, and at once on a mailbox never checked."""
        self.ensure_one()
        if not self.access_checked_date:
            return True
        age = fields.Datetime.now() - self.access_checked_date
        return age.total_seconds() > ACCESS_CHECK_INTERVAL_MINUTES * 60

    def _verify_access(self, account=None):
        """Ask the provider what this address is and what `account` may do
        with it, and write the answer where every screen reads it.

        `account` defaults to the sign-in that reads the mailbox. Never
        raises: a check that could not reach the provider is a ledger row
        (`access.check_failed`) and the previous answer stands. Returns the
        normalized answer, or None when there was nothing to ask with.
        """
        self.ensure_one()
        client = self._get_client()
        account = account or client.resolve_receiving_account(self)
        if not account or not account.connected:
            return None
        # The owner's own sign-in on an address that does not read as theirs:
        # an alias or a second domain of their mailbox reads that way until
        # the provider has listed the addresses (#506). A grant from before
        # consent asked is asked here once; the owner rule recomputes on the
        # answer.
        if (account.user_id and account.user_id == self.owner_user_id
                and not account.sudo().own_addresses
                and self._owner_rule_type() == 'shared'):
            account._refresh_own_addresses()
        Access = self.env['pan.mail.mailbox.access']
        Error = self.env['pan.mail.error']
        run = self.env['pan.mail.sync.run']._start(self, kind='access_check')
        try:
            answer = client.inspect_mailbox(account, self.email)
        except Exception as exception:  # noqa: BLE001 - recorded, the previous answer stands
            _logger.warning('[Access] Could not check %s with %s: %s',
                            self.email, account.email, exception)
            Error._record('access.check_failed', exception, level='warning',
                          mailbox=self, account=account, run=run)
            run._finish(error=exception)
            return None
        outage = answer.get('outage')
        run._finish(error=answer.get('error') if answer['can_read'] == 'no' or outage
                    or answer['kind'] in ('none', 'resource') else None)

        now = fields.Datetime.now()
        vals = {'access_checked_date': now}
        # The kind is the address's, whichever sign-in asked; a sign-in that
        # was refused at the door learned nothing about it, so `unknown`
        # from a refusal does not overwrite what an earlier check found. Nor
        # does `mailbox`, which only says one exists: a `shared` that a
        # grant with the inspection scope found stays when a sending grant
        # checks next. It does replace a `none`: the address was created.
        if (answer['kind'] not in ('unknown', 'mailbox') or self.address_kind == 'unknown'
                or (answer['kind'] == 'mailbox' and self.address_kind == 'none')):
            vals['address_kind'] = answer['kind']
        self.sudo().write(vals)
        if not outage:
            account.sudo().write({'verified_date': now})
        row = Access.note_check(self, account, answer)

        if answer['kind'] in ('none', 'resource'):
            Error._record('access.no_mailbox', mailbox=self, account=account,
                          detail=answer.get('error'), run=run)
        elif answer['can_read'] == 'no':
            Error._record('access.read_denied', mailbox=self, account=account,
                          detail=answer.get('error'), run=run)
        elif outage:
            Error._record('access.check_failed', level='warning', mailbox=self,
                          account=account, detail=answer.get('error'), run=run)
        _logger.info('[Access] %s with %s: kind=%s read=%s send=%s',
                     self.email, account.email, answer['kind'],
                     answer['can_read'], answer['can_send'])
        return row

    @api.model
    def _verify_for_account(self, account):
        """Every mailbox this sign-in serves, checked. Called by the consent
        callback the moment a grant lands, so the person who just signed in
        sees the answer on the same screen rather than an hour later."""
        if not account or not account.connected:
            return
        mailboxes = self.sudo().with_context(active_test=False).search([
            ('provider', '=', account.provider), ('active', '=', True)])
        for mailbox in mailboxes:
            client = mailbox._get_client()
            serves = (client.resolve_receiving_account(mailbox) == account
                      or account in mailbox.access_ids.mapped('account_id'))
            if serves:
                mailbox.message_post(body=_('Signed in as %s', account.email))
                mailbox._verify_access(account)

    def _owner_rule_type(self):
        """Personal when the address is the owner's own, shared otherwise.

        "Own" is any address the owner has credentials for, any address the
        provider listed as the same mailbox as one of those (an alias or a
        second domain, `pan.mail.account.own_addresses`, #506), or the one
        on their user record: the connect flow creates the account with the
        address the provider reported, so a mailbox created there always
        matches. An address with no owner cannot be anybody's, so it is
        shared; an owner on a *different* address is the person whose token
        reads it, which is the Microsoft shared-mailbox shape.
        """
        self.ensure_one()
        return self._owner_rule_type_of(self.owner_user_id, self.email)

    @api.model
    def _owner_rule_type_of(self, owner, email):
        """`_owner_rule_type` for an owner and an address not yet written."""
        if not owner:
            return 'shared'
        # The provider's list first, the string match as the fallback: a
        # grant that never named its aliases still matches its own address.
        own = owner.sudo().x_pan_mail_account_ids._own_address_set()
        own.update(filter(None, (owner.email, owner.login)))
        address = address_key(email)
        return 'personal' if address and address in {
            address_key(a) for a in own} else 'shared'

    @api.depends('owner_user_id', 'owner_user_id.email', 'owner_user_id.login',
                 'owner_user_id.x_pan_mail_account_ids.email',
                 'owner_user_id.x_pan_mail_account_ids.own_addresses', 'email',
                 'is_notification_mailbox')
    def _compute_mailbox_type(self):
        """The sending policy: the owner rule, and the notification mailbox
        personal whatever its address. It sends with its owner's credentials
        and is personal in every respect but who may author through it (see
        `_is_sendable_by`).
        """
        for record in self:
            if record.owner_user_id and record.is_notification_mailbox:
                record.mailbox_type = 'personal'
            else:
                record.mailbox_type = record._owner_rule_type()

    @api.depends('address_kind', 'owner_user_id', 'provider',
                 'owner_user_id.email', 'owner_user_id.login',
                 'owner_user_id.x_pan_mail_account_ids.email',
                 'owner_user_id.x_pan_mail_account_ids.own_addresses', 'email')
    def _compute_provider_type(self):
        """The Type on screen: what the provider said, Personal or Shared.

        While the kind is `unknown` (not checked yet) or `mailbox` (a grant
        without the scope that asks which kind) the owner rule stands in.
        Empty only where the provider answered with no type: an IMAP login (`account`) or no
        mailbox at all (`none`). The notification flag never counts.
        """
        for record in self:
            kind = ADDRESS_KIND_TYPES.get(record.address_kind)
            if not kind and record.address_kind in ('unknown', 'mailbox'):
                kind = record._owner_rule_type()
            if kind == 'personal' and record.signs_in_as_itself:
                # Google calls every address that signs in as itself a user.
                # One with no person's sign-in behind it is the company's
                # (`GoogleGmailClient._service_account`): shared.
                kind = 'shared'
            record.provider_type = kind or False

    # -------------------------------------------------------------------------
    # Sync Configuration
    # -------------------------------------------------------------------------
    # One question, four answers, and each answer keeps strictly more of the
    # mailbox than the one above it. It used to be two switches and a scope
    # (19.0.7.6.0), which made eight combinations of which two were nonsense:
    # reading Sent Items without reading the inbox, and syncing new mail while
    # your own answers stayed out. Both leave half a conversation on the record,
    # which is the failure the reply rule exists to prevent. A ladder has no
    # such rungs.
    #
    # Replies to mail Odoo already holds are not on the ladder at all: a chatter
    # thread showing the question and not the answer is the one thing this
    # module must never do, so they enter at every level and need no setting.
    #
    #   replies    inbox only; nothing of the owner's own mail app is read
    #   both       + the Sent folder, for the owner's replies to threads Odoo has
    #   contacts   + new conversations started by existing contacts
    #   everyone   + new conversations from strangers, who become contacts
    #
    # The Sent folder contributes replies and nothing else, whatever the rung.
    # Mail that starts something new from a mail client has no obvious home
    # (the contact? a lead? an opportunity?) and the module is not in a position
    # to guess. `_gate_wanted` is where each rung is enforced.
    #
    # The labels are what a screen reader hears on the slider and what the
    # mailbox list's Sync column shows (#419). There is no `help`: the
    # widget's intro above the slider says what the level is about, on screen.
    sync_level = fields.Selection([
        ('replies', 'Replies'),
        ('both', 'Received and sent replies'),
        ('contacts', 'Replies and existing contacts'),
        ('everyone', 'Replies, existing and new contacts'),
    ], string='Sync Level', default='replies', required=True, tracking=True)

    # Whether the person looking may move the slider (#258): on a mailbox
    # that is somebody's own address, only that somebody (§9.19). The form
    # reads it; `_check_sync_level_is_mine` is what holds over RPC.
    sync_level_editable = fields.Boolean(compute='_compute_sync_level_editable')

    route_to_team = fields.Boolean(
        string='To Team',
        default=False,
        tracking=True,
        help='Route to a team instead of contact chatter'
    )

    # Keep for backwards compatibility / internal use
    sync_start_date = fields.Datetime(
        string='Import From',
        tracking=True,
        default=fields.Datetime.now,
        help='Import emails starting from this date. Default is today.'
    )
    # The three fields below live on `pan.mail.mailbox.cursor` (#473): the
    # cron moves them every minute, and a write on this row races any upgrade
    # that touches it. Read and edited here as before; the cron writes them
    # with `_write_sync_state`, which never touches this row.
    cursor_ids = fields.One2many('pan.mail.mailbox.cursor', 'mailbox_id')
    # The inbox fetch cursor: it moves only when mail is read, so on a quiet
    # mailbox it stands still for days while every run succeeds. "When did a
    # run last succeed" is `last_check_date`; the Runs level reads
    # `pan.mail.sync.run`. Labelled for what it is, because its old label
    # ("Last synced") was read as the second question in the database.
    last_sync_date = fields.Datetime(
        string='Newest mail read',
        readonly=True,
        compute='_compute_sync_state', inverse='_inverse_sync_state',
        help='Date of the newest message read from the inbox: the point the '
             'next run reads from. It does not move on a run that finds no '
             "new mail; see 'Last checked' for that."
    )
    # One cursor per folder. A single cursor across both had to be the minimum
    # of the two so the quieter folder was never skipped, which meant a mailbox
    # that receives but never sends stood still at its last sent item and
    # re-read months of inbox every minute. Empty means "no cursor of its own
    # yet": the Sent scan then resumes from `last_sync_date`, which is where
    # the shared cursor left it.
    last_sent_sync_date = fields.Datetime(
        string='Sent folder synced',
        readonly=True,
        compute='_compute_sync_state', inverse='_inverse_sync_state',
        help="Timestamp of the last message read from the Sent folder. Kept "
             "apart from 'Newest mail read' so a quiet folder cannot hold the "
             "other one back."
    )
    # The heartbeat, and the only field on this model that means "we looked".
    # The two cursors above are the date of the newest message read, so on a
    # quiet mailbox they stand still while everything works -- which is exactly
    # how the form came to read 36 minutes behind on a mailbox syncing every
    # minute. A cursor answers "when did mail last arrive"; nothing answered
    # "when did we last check", so the screen could not say a mailbox was fine
    # and put two buttons there instead.
    last_check_date = fields.Datetime(
        string='Last checked',
        readonly=True,
        copy=False,
        compute='_compute_sync_state', inverse='_inverse_sync_state',
        help="When this mailbox last completed a sync run, whether or not "
             "there was anything to read. Kept apart from 'Newest mail read', "
             "which is the date of the newest message read."
    )
    alias_id = fields.Many2one(
        'mail.alias',
        string='Routing',
        tracking=True,
        domain="[('alias_name', '!=', False)]",
        help="Where a new conversation in this mailbox lands: the alias of a "
             "team, a Documents folder or a journal, as Odoo's own mail "
             "gateway would route it. Empty: the sender's contact. Replies "
             "always follow their conversation."
    )
    # The Routing row's red word: an alias only routes a *new*
    # conversation, and below `contacts` none comes in. Said on the row
    # rather than refused, so picking the alias first and the level second
    # stays possible.
    routing_problem = fields.Char(compute='_compute_routing_problem')
    state = fields.Selection([
        ('draft', 'Not Configured'),
        ('active', 'Active'),
        ('error', 'Error'),
    ], string='Sync Status', default='draft', readonly=True)
    # The switch on the Sync page. Off is a person's, and only a person's: a
    # failing sync backs off (`sync_retry_at`) and stays on. Stopped is what
    # a database from 19.0.41 to 19.0.57 may still hold, a switch the module
    # itself turned off; the 19.0.58.0.0 migration turns those back on.
    sync_enabled = fields.Boolean(string='Sync', default=True, tracking=True)
    # Made with its sync off by the first run, and not touched since: the first
    # mail a person sends from it starts the sync (`_start_sync_after_send`).
    # Set where the first run makes a mailbox and cleared by any write to
    # `sync_enabled`, so a sync somebody switched off never reads as one that
    # was never on. No default: a mailbox from before 19.0.58.2.0 has none,
    # which is how an upgrade starts nothing.
    sync_starts_on_send = fields.Boolean(readonly=True, copy=False)
    # Made with New: it syncs from Save, and its page also offers the test
    # mail until mail is seen to come in (`_shows_mail_steps`). No default,
    # for the same reason as above.
    first_steps = fields.Boolean(readonly=True, copy=False)
    # The first run's test mail (the Mail Pro canvas, V12 to V17): the outside
    # address it goes to, and the message it is on the contact of that
    # address. The reply is a later message on the same contact
    # (`_test_mail_reply`); nothing else is kept.
    test_mail_to = fields.Char(
        string='Send To',
        help='An address outside the company, one you can reply from: the test '
             'mail goes there, and the reply proves mail comes back in.')
    test_mail_message_id = fields.Many2one(
        'mail.message', string='Test Mail', ondelete='set null', readonly=True,
        copy=False)
    error_message = fields.Text(
        string='Last Error',
        readonly=True,
        help='Error message from last failed sync attempt'
    )
    sync_failure_count = fields.Integer(
        string='Consecutive Sync Failures',
        readonly=True,
        copy=False,
        default=0,
        help='Reset by the first run that succeeds. Once it reaches the '
             'escalation limit the mailbox goes to Error and a person has to '
             'look at it.',
    )
    sync_retry_at = fields.Datetime(
        string='Next Try',
        readonly=True,
        copy=False,
        help='After a failed run the cron waits until this time before it '
             'reads the mailbox again, longer after every failure, at most an '
             'hour. Cleared by the first run that succeeds. Run Now does not '
             'wait.',
    )

    read_state_synced = fields.Datetime(
        string='Read State Refreshed',
        readonly=True,
        copy=False,
        help='When this mailbox last asked its provider which messages are '
             'unread. Throttles the refresh the Inbox asks for on every visit.',
    )

    # A shared address that is its own account at a provider with a sign-in
    # screen (Gmail): its credentials come from signing in as the address
    # itself, on this form (`action_sign_in_as_address`). Microsoft sends from
    # a shared mailbox with a colleague's sign-in, IMAP with a typed password.
    signs_in_as_itself = fields.Boolean(compute='_compute_signs_in_as_itself')

    @api.depends('provider', 'email', 'owner_user_id', 'owner_user_id.email',
                 'owner_user_id.login', 'owner_user_id.x_pan_mail_account_ids.email')
    def _compute_signs_in_as_itself(self):
        """A shared address, and any address the owner is signed in to this
        provider as somebody else, the notification mailbox included: on
        Gmail a token reaches its own mailbox only. The owner's own address
        with no sign-in yet is still theirs to connect."""
        for record in self:
            client = record._get_client() if record.provider else None
            if client is None or not client.uses_oauth or client.supports_shared_mailbox:
                record.signs_in_as_itself = False
                continue
            signed_in = record._owner_provider_addresses()
            address = address_key(record.email)
            record.signs_in_as_itself = address not in signed_in and bool(
                signed_in or record._owner_rule_type() == 'shared')

    def _owner_provider_addresses(self):
        """The addresses the owner is signed in to this mailbox's provider as."""
        self.ensure_one()
        return {address_key(account.email)
                for account in self.owner_user_id.x_pan_mail_account_ids
                if account.provider == self.provider and account.email}

    def action_sign_in_as_address(self):
        """Sign in at the provider as this shared address, for its own account.

        A mailbox manager's act: the tokens stored are the company's
        mailbox, not the person's who pressed it. The round starts at
        `/mail_pro/connect` so its proof lives in this browser's session,
        and comes back to this form.
        """
        self.ensure_one()
        self._check_manager()
        if not self.signs_in_as_itself:
            raise UserError(_('%s is not an address that signs in as itself.') % self.email)
        return {
            'type': 'ir.actions.act_url',
            'url': '/mail_pro/connect?as_address=1&mailbox_id=%d' % self.id,
            'target': 'self',
        }

    # -------------------------------------------------------------------------
    # Health Status (computed for list view)
    # -------------------------------------------------------------------------
    health_status = fields.Selection([
        ('healthy', 'Working'),
        ('warning', 'Warning'),
        ('error', 'Error'),
    ], string='Status', compute='_compute_health_status', store=False)

    @api.depends('state', 'sync_level', 'mailbox_type', 'provider', 'owner_user_id',
                 'sync_failure_count', 'last_check_date', 'address_kind',
                 'owner_user_id.x_pan_mail_account_ids.connected',
                 'access_ids.can_read', 'access_ids.can_send', 'access_ids.error')
    def _compute_health_status(self):
        for record in self:
            access = record._access_problem()
            if record.state == 'error':
                record.health_status = 'error'
            elif record._needs_credentials() and not record._has_working_credentials():
                record.health_status = 'error'
            elif access and access[0] == 'error':
                # The provider said no: no mailbox at the address, or the
                # sign-in that has to reach it may not. The credentials rung
                # above is "is there a token"; this one is "does it open the
                # door", which is the question the Emovr mailbox answered no
                # to for six months while reading healthy.
                record.health_status = 'error'
            elif record.sync_failure_count:
                # Failing, not yet given up on. The run that succeeds clears
                # it; until then the list says so rather than reading healthy.
                record.health_status = 'warning'
            elif record._syncs_more_than_replies() and record.state == 'draft':
                record.health_status = 'warning'
            elif record._sync_is_stale():
                record.health_status = 'warning'
            elif access:
                # A sender refused on a shared mailbox, a kind that does not
                # fit the owner, a grant to reconnect: mail still flows for
                # the rest, and the sentence says what to fix.
                record.health_status = 'warning'
            else:
                record.health_status = 'healthy'

    def _access_problem(self):
        """What the access table says is wrong, as ('error' | 'warning',
        sentence), or None when it says nothing is.

        Read from `pan.mail.mailbox.access` and `address_kind` only; never
        asks the provider. The rungs, in the order they are decisive:

        1. no mailbox at the address, or not one mail leaves from: error
        2. the sign-in that reads it may not: error
        3. the sign-in that sends system or personal mail may not: error
        4. a user mailbox whose owner is connected as another address, on a
           provider that lends tokens: warning, with both ways out
        5. a sender refused on a shared mailbox: warning, naming them
        6. anything the provider said without a no (reconnect to finish the
           check): warning
        """
        self.ensure_one()
        Access = self.env['pan.mail.mailbox.access']
        rows = self._live_access_rows()
        # `is not None`, never truthiness: the client is an AbstractModel
        # recordset, and an empty recordset is falsy -- the same trap the
        # connect route fell into, which sent every provider to the settings
        # page. Here it made every rung that needs the receiving sign-in
        # silently skip, on every mailbox.
        client = self._get_client() if self.provider else None
        receiving = client.resolve_receiving_account(self) if client is not None else None
        own = Access.for_pair(self, receiving)

        if self.address_kind in ('none', 'resource', 'alias'):
            fallback = {
                'none': _('There is no mailbox at %s. It is a group or a list, or '
                          'it does not exist.'),
                'resource': _('%s is a room or equipment mailbox, not an address '
                              'mail is sent from.'),
                'alias': _('%s is an alias on another mailbox, not a mailbox of its own.'),
            }[self.address_kind] % self.email
            return 'error', own.error or next(
                (row.error for row in rows if row.error), fallback)

        if own and own.can_read == 'no' and self._needs_credentials():
            return 'error', own.error or _(
                '%(who)s cannot read %(mailbox)s.', who=receiving.email, mailbox=self.email)

        if own and own.can_send == 'no' and (
                self.is_notification_mailbox or self.mailbox_type == 'personal'):
            return 'error', own.error or _(
                '%(who)s may not send as %(mailbox)s.', who=receiving.email, mailbox=self.email)

        if (self.address_kind == 'user' and self.mailbox_type == 'shared'
                and self.owner_user_id and client is not None
                and client.supports_shared_mailbox):
            # The Emovr shape. A person's mailbox, owned in Odoo by somebody
            # connected as another address, so every send borrows the
            # sender's token and Exchange refuses it unless an admin granted
            # Full Access and Send As on a *user* mailbox, which admins
            # rarely do. The simple way out is the first one named.
            return 'warning', _(
                '%(mailbox)s is a user account. Connect it as its own sign-in, or '
                'grant %(who)s Full Access and Send As on it in the Exchange admin '
                'center.', mailbox=self.email,
                who=receiving.email if receiving else self.owner_user_id.name)

        refused = rows.filtered(lambda row: row.can_send == 'no')
        if refused:
            row = refused.sorted(lambda r: r.sent_date or r.checked_date or fields.Datetime.now(),
                                 reverse=True)[0]
            return 'warning', row.error or _(
                '%(who)s may not send as %(mailbox)s.',
                who=row.account_id.email, mailbox=self.email)

        if own and own.error:
            return 'warning', own.error
        return None

    def _live_access_rows(self):
        """The access rows that still describe this mailbox.

        On a provider that lends tokens (Microsoft 365 shared mailboxes)
        every sender's row counts: each one sends with its own sign-in. On
        the others (Gmail, IMAP) one sign-in reads and sends, so a row left
        by a sign-in that once read the mailbox and no longer does is
        history: its old no must not turn the mailbox red after its own
        sign-in has been seen to read and send.
        """
        self.ensure_one()
        rows = self.access_ids.sudo()
        client = self._get_client() if self.provider else None
        if client is None or client.supports_shared_mailbox:
            return rows
        receiving = client.resolve_receiving_account(self)
        return rows.filtered(lambda row: row.account_id == receiving)

    def _access_fix_hint(self):
        """What to do about a refusal, when the provider's own sentence only
        says what went wrong. Phrased for whoever runs the mail system, since
        the right is granted there and never in Odoo."""
        rows = self._live_access_rows()
        if self.address_kind == 'none':
            # The usual case while adding a team mailbox: the address is
            # planned in Odoo before it exists at the provider.
            return _('Create it in your mail admin, then Check Now.')
        if self.address_kind in ('resource', 'alias'):
            return _('Use the address of a real mailbox.')
        if any(row.can_read == 'no' for row in rows):
            return _('Give that sign-in access to the mailbox in your mail admin.')
        if any(row.can_send == 'no' for row in rows):
            return _('Allow that sign-in to send as this address in your mail admin.')
        return False

    def _access_sentence(self):
        """The access rung's sentence and what to do about it, told where
        the error shows (#420): the form asks nobody to check anything."""
        problem = self._access_problem()
        if not problem:
            return False
        return ' '.join(filter(None, [problem[1], self._access_fix_hint()]))

    def _sync_is_stale(self):
        """Has this mailbox gone quiet in the way that means nobody is reading it?

        Only ever asked of a mailbox that has passed every rung above: the
        credentials work and the state is not `error`. So a True here means the
        one failure the module could not see before -- the cron itself not
        running. Odoo deactivates a cron that keeps hitting its time limit, and
        until now that showed up as mail simply not arriving, on a form whose
        every indicator still read OK.

        An empty `last_check_date` is *not* stale. A mailbox that has never
        completed a run is either still in setup, which the `draft` rung above
        already says, or freshly upgraded, and neither is worth a warning the
        first cron minute will clear.
        """
        self.ensure_one()
        if not self.last_check_date:
            return False
        age = fields.Datetime.now() - self.last_check_date
        return age.total_seconds() > STALE_AFTER_MINUTES * 60

    status_message = fields.Char(compute='_compute_status_message')
    # A copy (docs/plans/staging.md): the page shows what production
    # configured, one line at the top says where the mail goes, nothing is
    # red because of the copy and no row offers what a copy refuses.
    is_copy = fields.Boolean(compute='_compute_is_copy')

    @api.depends('email')
    def _compute_is_copy(self):
        is_copy = database_is_copy(self.env)
        for record in self:
            record.is_copy = is_copy

    @api.depends('health_status', 'error_message', 'last_check_date',
                 'sync_failure_count', 'state', 'address_kind',
                 'access_ids.can_read', 'access_ids.can_send', 'access_ids.error')
    def _compute_status_message(self):
        """The one sentence a mailbox owes the reader, or nothing at all.

        Empty while it works, which is what lets both surfaces show status by
        absence: the form's alert and the Inbox's mailbox list are hidden on a
        falsy value rather than each deciding for themselves what healthy looks
        like. Two screens, one sentence, written once.
        """
        on_copy = database_is_copy(self.env)
        for record in self:
            if on_copy or record.health_status == 'healthy':
                # On a copy nothing is read and no sign-in works, on
                # purpose: there is nothing to warn about.
                record.status_message = False
            elif record._needs_credentials() and not record._has_working_credentials():
                # Phrased by the provider's own client, which needs the client
                # to exist. A mailbox whose provider row was removed cannot
                # answer, and a compute that raises takes the whole form with
                # it -- including the sentence explaining why.
                try:
                    record.status_message = record._no_credentials_error()
                except Exception:  # noqa: BLE001 - any client failure, same answer
                    record.status_message = _('This mailbox has no usable credentials.')
            elif record.state != 'error' and record._access_problem() \
                    and record._access_problem()[0] == 'error':
                record.status_message = record._access_sentence()
            elif record.error_message:
                # The plain sentence of the kind of failure; what the
                # provider said stays raw in `error_message` and the ledger.
                record.status_message = failure_text(failure_kind(record.error_message))[1]
            elif record._sync_is_stale():
                record.status_message = _(
                    'No completed check since %s. The sync runs every minute, '
                    'so this mailbox is not being read.',
                    fields.Datetime.to_string(record.last_check_date),
                )
            elif record.state == 'draft' and not record._access_problem():
                record.status_message = _('This mailbox has not synced yet.')
            elif record._access_problem():
                record.status_message = record._access_sentence()
            else:
                record.status_message = _('The last sync run did not finish.')

    # -------------------------------------------------------------------------
    # What a failed sync run means
    # -------------------------------------------------------------------------
    @api.depends('cursor_ids.last_sync_date', 'cursor_ids.last_sent_sync_date',
                 'cursor_ids.last_check_date')
    def _compute_sync_state(self):
        # Code pulled, `-u` not run yet: no cursor table. The crons wait for
        # the upgrade (#280); the screens show no dates rather than an error.
        self.env.cr.execute("SELECT to_regclass('pan_mail_mailbox_cursor')")
        ready = bool(self.env.cr.fetchone()[0])
        for record in self:
            cursor = record.sudo().cursor_ids[:1] if ready else None
            for name in SYNC_STATE_FIELDS:
                record[name] = cursor[name] if cursor else False

    def _inverse_sync_state(self):
        """A person's edit, or a test's: onto the cursor row."""
        for record in self:
            record._write_sync_state(
                {name: record[name] for name in SYNC_STATE_FIELDS}, only_changed=False)

    def _write_sync_state(self, vals, only_changed=True):
        """The cron's write: the cursor row, never this one (#473).

        Writing `last_sync_date` through `write` would stamp this row's
        `write_date` even though the field is not stored here, which is the
        very write the separate table exists to avoid. Values that did not
        change are dropped, so an idle run writes nothing at all.
        """
        self.ensure_one()
        Cursor = self.env['pan.mail.mailbox.cursor'].sudo()
        cursor = Cursor.search([('mailbox_id', '=', self.id)], limit=1)
        if only_changed and cursor:
            vals = {name: value for name, value in vals.items() if cursor[name] != value}
        if not vals:
            return
        if cursor:
            cursor.write(vals)
        else:
            Cursor.create(dict(vals, mailbox_id=self.id))

    def _record_sync_failure(self, reason):
        """One failed run is not a broken mailbox.

        A 503 from Graph is the provider asking to be called back later, and
        the first one used to write `state = 'error'`, which is also the state
        the cron filters *out*. So a single transient failure removed the
        mailbox from the set the cron would ever read again: two of our own
        shared mailboxes sat out of sync for four months on one 503, with
        nothing but a red badge on a form nobody opens.

        The reason is recorded on every failure, so the form always says what
        happened. The state only follows once the failures stop looking
        temporary -- and `error` now means "we tried SYNC_FAILURE_LIMIT times,
        somebody has to look", which is the thing worth a person's attention.

        The sync stays on. The next try waits `sync_retry_delay` minutes,
        doubling up to SYNC_RETRY_MAX_MINUTES, so an outage of a day is a
        try an hour and the first one that works resumes on its own.
        """
        self.ensure_one()
        count = (self.sync_failure_count or 0) + 1
        vals = {
            'sync_failure_count': count,
            'error_message': reason,
            'sync_retry_at': fields.Datetime.now()
            + datetime.timedelta(minutes=sync_retry_delay(count)),
        }
        if count >= SYNC_FAILURE_LIMIT:
            vals['state'] = 'error'
        self.write(vals)
        if count == SYNC_FAILURE_LIMIT:
            self._tell_owner_and_managers(_(
                'Mail Pro could not read this mailbox %(count)s times in a row. '
                'It keeps trying, at most once an hour, and picks up the mail it '
                'missed as soon as it gets through. The provider said: %(reason)s',
                count=count, reason=reason))

    def _tell_owner_and_managers(self, body):
        """One chatter post to the mailbox's owner and its managers."""
        self.sudo().message_post(
            body=body,
            partner_ids=(self.owner_user_id.partner_id
                         | self._mailbox_managers().partner_id).ids,
            subtype_xmlid='mail.mt_comment',
        )

    def _mailbox_managers(self):
        """The people who can fix a stopped mailbox: every internal user in
        the Mailbox Manager group. Searched rather than read off the group,
        whose user field is named differently across 18, 19 and 20."""
        users = self.env['res.users'].sudo().search([('share', '=', False)])
        return users.filtered(lambda u: u.has_group('pan_mail_pro.group_mail_mailbox_manager'))

    def _record_sync_success(self):
        """Back to active, counter cleared, and the heartbeat moved.

        `last_check_date` is written on every run that finishes, including the
        overwhelming majority that read nothing at all. That is the whole point
        of it: a mailbox with no new mail is not a mailbox that stopped, and
        before this field there was no way for the screen to tell the two
        apart.
        """
        self.ensure_one()
        vals = {}
        recovered = self.sync_failure_count >= SYNC_FAILURE_LIMIT
        if self.sync_status == 'stopped':
            # A run that went through (Run Now) resumes a stopped sync.
            vals['sync_enabled'] = True
        if self.state != 'active':
            vals['state'] = 'active'
        if self.error_message:
            vals['error_message'] = False
        if self.sync_failure_count:
            vals['sync_failure_count'] = 0
        if self.sync_retry_at:
            vals['sync_retry_at'] = False
        # The heartbeat moves with any other change, and on its own only once
        # it is IDLE_WRITE_EVERY_MINUTES old (#471): an idle mailbox is
        # written once in five minutes rather than every minute.
        if vals or idle_write_due(self.last_check_date):
            self._write_sync_state({'last_check_date': fields.Datetime.now()})
        if vals:
            self.write(vals)
        if recovered:
            # The people told it was failing hear that it is not.
            self._tell_owner_and_managers(_('Mail Pro can read this mailbox again and is picking up the mail it missed.'))

    # -------------------------------------------------------------------------
    # The mailbox page and its levels (the Mail Pro canvas, 04 to 09)
    # -------------------------------------------------------------------------
    sync_status = fields.Selection([
        ('not_checked', 'Not Checked'),
        ('catching_up', 'Catching Up'),
        ('syncing', 'Syncing'),
        ('failing', 'Failing'),
        ('stopped', 'Stopped'),
        ('off', 'Off'),
    ], string='Mailbox Status', compute='_compute_sync_status')
    sign_in_name = fields.Char(string='Sign-In', compute='_compute_sign_in')
    sign_in_problem = fields.Char(compute='_compute_sign_in')
    # Whether the Owner level offers Sign In: this mailbox lacks a working
    # sign-in, and Mail Pro knows whose to start for the person looking.
    can_sign_in = fields.Boolean(compute='_compute_sign_in')
    issue_count = fields.Integer(string='Issues', compute='_compute_issue_count')
    run_ids = fields.One2many('pan.mail.sync.run', 'mailbox_id', string='Runs')
    last_run_text = fields.Char(string='Last Run', compute='_compute_last_run_text')
    # Stopped or off with a cursor: the way back offers Catch Up and Skip Missed Mail.
    can_resume = fields.Boolean(compute='_compute_can_resume')
    # The answer to "does this mailbox exist, and may its owner use it", said
    # on the Access level the moment it is saved.
    access_verified = fields.Boolean(compute='_compute_access_feedback')
    access_state = fields.Selection([('verified', 'Verified')], string='Access',
                                    compute='_compute_access_feedback')
    access_message = fields.Char(compute='_compute_access_feedback')
    access_message_level = fields.Char(compute='_compute_access_feedback')
    admin_console_url = fields.Char(compute='_compute_access_feedback')

    def _last_incoming_runs(self):
        """The newest finished run that read each mailbox, by mailbox id:
        one query for a whole list, not one per line."""
        ids = [record._origin.id for record in self if record._origin.id]
        if not ids:
            return {}
        Run = self.env['pan.mail.sync.run'].sudo()
        newest = Run._read_group(
            [('mailbox_id', 'in', ids), ('kind', '=', 'incoming'), ('state', '!=', 'running')],
            ['mailbox_id'], ['id:max'])
        runs = Run.browse([run_id for _mailbox, run_id in newest])
        return {run.mailbox_id.id: run for run in runs}

    @api.depends('sync_enabled', 'sync_failure_count', 'health_status',
                 'last_check_date', 'access_checked_date')
    def _compute_sync_status(self):
        """One word for the badge, said once. Never Syncing before anything
        was checked: a mailbox nobody has read yet is Not Checked."""
        from .pan_mail_fetcher import FETCH_BATCH_SIZE
        runs = self._last_incoming_runs()
        for record in self:
            run = runs.get(record._origin.id)
            if not record.sync_enabled:
                record.sync_status = 'stopped' \
                    if record.sync_failure_count >= SYNC_FAILURE_LIMIT else 'off'
            elif record.health_status == 'error':
                # Failing says a run went wrong. A mailbox that never ran has
                # nothing that failed: its Owner or Access row says what is
                # missing, and the Sync row waits for the first run.
                ran = bool(record.last_check_date or record.sync_failure_count
                           or record.error_message or run)
                record.sync_status = 'failing' if ran else 'not_checked'
            elif record.sync_failure_count:
                # It ran, and it failed: failing, whether or not a run ever
                # went through before.
                record.sync_status = 'failing'
            elif not record.last_check_date and not record.access_checked_date:
                record.sync_status = 'not_checked'
            elif record._sync_is_stale():
                record.sync_status = 'failing'
            elif run and run.state != 'failed' and run.read_count >= FETCH_BATCH_SIZE:
                # More mail is waiting than one run reads: the first sync
                # from Import From, or the way back after a stop. A run reads
                # at most one batch per folder, oldest first, so a full batch
                # means the next run has more of the same.
                record.sync_status = 'catching_up'
            else:
                record.sync_status = 'syncing'

    @api.depends('owner_user_id', 'provider', 'email', 'address_kind',
                 'access_ids.can_read', 'access_ids.account_id')
    def _compute_sign_in(self):
        """Who reads this mailbox, and, when it cannot, a problem of one to
        three words for the Owner level (No Access, Not Signed In)."""
        for record in self:
            record.sign_in_name = False
            record.sign_in_problem = False
            record.can_sign_in = False
            if not record.provider or not record.email:
                continue
            try:
                client = record._get_client()
                account = client.resolve_receiving_account(record)
            except Exception:  # noqa: BLE001 - a broken provider row says so elsewhere
                account = self.env['pan.mail.account']
            who = account and (account.user_id.name or account.email)
            record.sign_in_name = who or False
            if record._needs_credentials() and not (account and account.connected):
                # A sign-in that was there and no longer works expired; one
                # that never was is still to be made.
                record.sign_in_problem = _('Sign-In Expired') if account else _('Not Signed In')
                record.can_sign_in = record.signs_in_as_itself or (
                    record.owner_user_id == self.env.user
                    and record.provider != 'imap')
                continue
            if record.address_kind in ('none', 'resource'):
                record.sign_in_problem = _('No Mailbox')
                continue
            row = record.access_ids.filtered(lambda r: r.account_id == account)[:1]
            if row and row.can_read == 'no':
                record.sign_in_problem = _('No Access')

    def _compute_issue_count(self):
        counts = {}
        ids = [record._origin.id for record in self if record._origin.id]
        if ids:
            for mailbox, count in self.env['pan.mail.error'].sudo()._read_group(
                    [('mailbox_id', 'in', ids)], ['mailbox_id'], ['__count']):
                counts[mailbox.id] = count
        for record in self:
            record.issue_count = counts.get(record._origin.id, 0)

    def _compute_last_run_text(self):
        runs = self._last_incoming_runs()
        for record in self:
            last = runs.get(record._origin.id)
            if not last:
                record.last_run_text = _('No Run Yet')
                continue
            stamp = short_stamp(record, last.started)
            record.last_run_text = _('%s, Failed', stamp) if last.state == 'failed' else stamp

    @api.depends('sync_status', 'last_sync_date')
    def _compute_can_resume(self):
        for record in self:
            record.can_resume = record.sync_status in ('stopped', 'off') \
                and bool(record.last_sync_date)

    @api.depends('state', 'provider', 'owner_user_id', 'address_kind', 'access_checked_date',
                 'access_ids.can_read', 'access_ids.can_send', 'access_ids.error')
    def _compute_access_feedback(self):
        for record in self:
            record.access_verified = False
            record.access_state = False
            record.access_message = False
            record.access_message_level = False
            record.admin_console_url = False
            if not record.id or not record.provider or not record.email:
                continue
            client = record._get_client()
            record.admin_console_url = client.admin_console_url or False
            problem = record._access_problem()
            if problem:
                record.access_message_level = problem[0]
                record.access_message = record._access_sentence()
                continue
            receiving = client.resolve_receiving_account(record)
            own = self.env['pan.mail.mailbox.access'].for_pair(record, receiving)
            record.access_verified = bool(own and own.can_read == 'yes')
            record.access_state = 'verified' if record.access_verified else False

    def action_check_access(self):
        """Check Now: ask the provider now, after a fix in its admin center."""
        self.ensure_one()
        self._check_manager()
        self._verify_access()
        return True

    def action_open_admin_center(self):
        """The provider's admin center, where a right is granted: Odoo never
        grants one itself."""
        self.ensure_one()
        url = self._get_client().admin_console_url if self.provider else False
        if not url:
            return False
        return {'type': 'ir.actions.act_url', 'url': url, 'target': 'new'}

    def action_resume_catch_up(self):
        """Turn the sync back on where it stopped: everything since then comes in."""
        self.ensure_one()
        self.write({'sync_enabled': True})
        self.message_post(body=_('Sync resumed by %s: catching up from where it stopped.',
                                 self.env.user.name))
        return True

    def action_resume_from_now(self):
        """Turn the sync back on from now: mail that arrived meanwhile stays in
        the mailbox and out of Odoo."""
        self.ensure_one()
        now = fields.Datetime.now()
        vals = {'last_sync_date': now}
        if self.last_sent_sync_date:
            vals['last_sent_sync_date'] = now
        self._write_sync_state(vals)
        self.write({'sync_enabled': True})
        self.message_post(body=_('Sync resumed by %s: only mail from now on; mail that '
                                 'arrived while it was off stays out of Odoo.',
                                 self.env.user.name))
        return True

    @api.onchange('email', 'owner_user_id')
    def _onchange_default_sync_level(self):
        """A new team mailbox starts at Everyone, a personal one at Replies.

        A team address exists for new conversations, and below Everyone its
        routing would receive none (`routing_problem`). A person's own mailbox
        starts where their privacy is safest. Proposed on the form only, and
        only while nothing was saved: a level somebody chose is never moved.
        Not before a notification mailbox exists, which every level above
        Replies needs (`_check_notification_mailbox_for_sync`)."""
        if self._origin.id:
            return
        team = self.mailbox_type == 'shared' and not self.is_notification_mailbox
        if team and self.env['mail.mail']._notification_mailbox():
            self.sync_level = 'everyone'
        elif not team:
            self.sync_level = 'replies'

    @api.depends('alias_id', 'sync_level')
    def _compute_routing_problem(self):
        for record in self:
            record.routing_problem = _('Only replies come in at this sync level') \
                if record.alias_id and not record._syncs_new_conversations() else False

    @api.depends('email')
    @api.depends_context('pan_mail_sync_page')
    def _compute_display_name(self):
        """The Sync page and its Sync Level page are levels of their own in
        the breadcrumb."""
        page = self.env.context.get('pan_mail_sync_page')
        name = {'level': _('Sync Level'), 'owner': _('Owner'),
                'access': _('Access')}.get(page) or (_('Sync') if page else False)
        for record in self:
            record.display_name = name or record.email or ''

    def action_sign_in(self):
        """The one Sign In of a mailbox. Mail Pro decides whose sign-in it
        starts: the address's own where the provider only reaches the
        signed-in mailbox (Gmail, `signs_in_as_itself`), the owner's
        otherwise -- which is the person pressing it, or nobody."""
        self.ensure_one()
        if self.signs_in_as_itself:
            return self.action_sign_in_as_address()
        if self.owner_user_id != self.env.user:
            raise UserError(_('%s signs in for this mailbox. Ask them to sign in.')
                            % (self.owner_user_id.name or _('The owner')))
        return {
            'type': 'ir.actions.act_url',
            'url': '/mail_pro/connect?provider=%s' % self.provider,
            'target': 'self',
        }

    def _open_level(self, view, name, page):
        """A level of the mailbox page: the same record in another form,
        named in the breadcrumb after the part it is (15-drill-down.md)."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': name,
            'res_model': 'pan.mail.mailbox',
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(self.env.ref(view).id, 'form')],
            'target': 'current',
            'context': {'pan_mail_sync_page': page},
        }

    def action_open_sync(self):
        """The mailbox's Sync page: the same record, its second form."""
        return self._open_level('pan_mail_pro.view_pan_mail_mailbox_sync_form',
                                _('Sync'), True)

    def action_open_sync_level(self):
        """The Sync Level page: the slider and its grid, one level below
        the Sync page."""
        return self._open_level('pan_mail_pro.view_pan_mail_mailbox_sync_level_form',
                                _('Sync Level'), 'level')

    def action_open_owner(self):
        """The Owner row's level: who reads and sends with this mailbox, and
        Sign In when that sign-in is missing."""
        return self._open_level('pan_mail_pro.view_pan_mail_mailbox_owner_form',
                                _('Owner'), 'owner')

    def action_open_access(self):
        """The Access row's level: what the provider said the sign-ins may
        do here, and Check Now after a fix in its admin center."""
        return self._open_level('pan_mail_pro.view_pan_mail_mailbox_access_form',
                                _('Access'), 'access')

    def action_open_runs(self):
        """This mailbox's runs, newest first."""
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'pan_mail_pro.action_pan_mail_sync_run')
        action['domain'] = [('mailbox_id', '=', self.id)]
        action['context'] = {'pan_mail_sync_page': False}
        return action

    def action_open_issues(self):
        """This mailbox's rows in the error ledger."""
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'pan_mail_pro.action_pan_mail_error')
        action['domain'] = [('mailbox_id', '=', self.id)]
        action['context'] = {}
        return action

    # -------------------------------------------------------------------------
    # The rows (pantalytics-odoo-ui 15-drill-down.md): a grey value per row,
    # and a red count only where something broke. A level's counts add up on
    # the row that opens it, and on the mailbox's line in the list. Why it
    # broke is said on the level, as a short red row with the fix under it.
    # -------------------------------------------------------------------------
    # The list's line: cheap, and all a line needs.
    sync_onoff = fields.Char(string='Sync On or Off', compute='_compute_counts')
    owner_count = fields.Integer(compute='_compute_counts')
    sync_count = fields.Integer(compute='_compute_counts')
    level_count = fields.Integer(compute='_compute_counts')
    access_count = fields.Integer(compute='_compute_counts')
    attention_count = fields.Integer(string='Problems', compute='_compute_counts')

    def _compute_counts(self):
        on_copy = database_is_copy(self.env)
        for record in self:
            if on_copy:
                # A mailbox's health on a copy is production's, and nothing
                # here can fix it: no count, and Sync says only its switch.
                record.level_count = record.sync_count = record.owner_count = 0
                record.access_count = record.attention_count = 0
                record.sync_onoff = _('On') if record.sync_enabled else _('Off')
                continue
            broken = record.sync_status in ('failing', 'stopped')
            record.level_count = 1 if record.routing_problem else 0
            record.sync_count = (1 if broken else 0) + record.level_count
            record.owner_count = 1 if record.sign_in_problem else 0
            record.access_count = 1 if (record.access_message_level == 'error'
                                        and not record.sign_in_problem) else 0
            record.attention_count = record.owner_count + record.sync_count \
                + record.access_count
            # The list's Sync column: one word, the state, beside the red
            # count when something broke (Sign-In Needed, Stopped), so a
            # broken line says what it is before it is opened.
            if record.owner_count:
                record.sync_onoff = _('Sign-In Needed')
            elif record.access_count:
                record.sync_onoff = _('No Access')
            elif record.sync_status == 'stopped':
                record.sync_onoff = _('Stopped')
            elif record.sync_status == 'failing':
                record.sync_onoff = record._stop_words() or _('Failing')
            elif not record.sync_enabled:
                record.sync_onoff = _('Off')
            elif record.sync_status == 'catching_up':
                record.sync_onoff = _('Catching Up')
            else:
                record.sync_onoff = _('On')

    def _local_midnight(self):
        """Today's midnight where the reader is, in UTC as the database
        stores it: "today" is the reader's day, not Greenwich's."""
        tz = pytz.timezone(self.env.context.get('tz') or self.env.user.tz or 'UTC')
        local = tz.localize(datetime.datetime.combine(
            fields.Date.context_today(self), datetime.time.min))
        return local.astimezone(pytz.utc).replace(tzinfo=None)

    def _today_counts(self, model, date_field):
        ids = [record._origin.id for record in self if record._origin.id]
        if not ids:
            return {}
        return {mailbox.id: count for mailbox, count in self.env[model].sudo()._read_group(
            [('mailbox_id', 'in', ids), (date_field, '>=', self._local_midnight())],
            ['mailbox_id'], ['__count'])}

    def _stop_words(self):
        """Why the sync stopped, in one to three words, or False while it
        does not need anybody."""
        reason = self._stop_reason()
        return reason[0] if reason else False

    def _stop_reason(self):
        """Why the sync stopped, as (words, fix), or None while it does not
        need anybody. The words are one to three plain ones for the red row;
        `fix` is the key of the one row under it (`_fix_row`). What the
        provider said is in the error ledger and the chatter."""
        self.ensure_one()
        if self.sync_status not in ('failing', 'stopped') or self.is_copy:
            return None
        if self.sign_in_problem:
            return self.sign_in_problem, 'sign_in'
        if self.access_count:
            return self._access_words(), 'check_access'
        if self.error_message:
            words, _sentence, fix = failure_text(failure_kind(self.error_message))
            return words, fix
        if self._sync_is_stale():
            return _('Not Running'), 'run_now'
        if self.sync_status == 'stopped':
            return _('Stopped'), None
        return _('Last Run Failed'), 'run_now'

    def _fix_row(self, fix):
        """The one row that fixes a reason, in the link colour, or None.
        `sign_in` is Sign In when Mail Pro knows whose sign-in to start for
        the reader, and Pick Another Owner when it is somebody else's."""
        self.ensure_one()
        if fix == 'sign_in':
            if self.provider == 'imap':
                return self._action_row('server_login', _('Edit Server Login'))
            if self.can_sign_in:
                return self._action_row('sign_in', _('Sign In'))
            return self._action_row('pick_owner', _('Pick Another Owner'))
        if fix == 'sent_folder' and self.provider != 'imap':
            # Only an IMAP server lets its Sent folder be named.
            fix = 'check_access'
        labels = {'check_access': _('Check Access'), 'run_now': _('Run Now'),
                  'sent_folder': _('Set Sent Folder'),
                  'server_login': _('Edit Server Login'),
                  'provider': _('Open Email Provider')}
        if fix not in labels:
            return None
        if fix == 'provider' and not self.env.user.has_group('base.group_system'):
            # The Email Provider level is an administrator's: anybody else
            # would open it into an AccessError. The red words stay.
            return None
        return self._action_row(fix, labels[fix])

    def _access_words(self):
        """What the access check found wrong, in one to three words."""
        self.ensure_one()
        if not self.access_message_level:
            return False
        words = {'none': _('No Mailbox'), 'resource': _('Not a Mailbox'),
                 'alias': _('Alias Only')}
        if self.address_kind in words:
            return words[self.address_kind]
        rows = self._live_access_rows()
        if any(row.can_read == 'no' for row in rows):
            return _('No Access')
        if any(row.can_send == 'no' for row in rows):
            return _('Send As Refused')
        if self.address_kind == 'user' and self.mailbox_type == 'shared':
            return _('User Mailbox')
        return _('Check Incomplete')

    def _row(self, key, label, value='', count=0, **extra):
        row = {'key': key, 'label': label, 'value': value or ''}
        if count:
            row['count'] = count
        row.update(extra)
        return row

    def _action_row(self, key, label):
        return {'key': key, 'label': label, 'action': True, 'chevron': False}

    rows_main = fields.Text(compute='_compute_rows_main')
    rows_owner = fields.Text(compute='_compute_rows_owner')
    rows_access = fields.Text(compute='_compute_rows_access')
    rows_sync = fields.Text(compute='_compute_rows_sync')
    rows_sync_level = fields.Text(compute='_compute_rows_sync_level')

    @api.depends('owner_user_id', 'is_notification_mailbox', 'alias_id', 'sync_enabled',
                 'active', 'email', 'sync_level', 'test_mail_message_id',
                 'sync_starts_on_send', 'first_steps')
    @api.depends_context('uid')
    def _compute_rows_main(self):
        """The mailbox page: Owner, Sync and Routing; the Mail Log; Advanced
        (Notification Mailbox, Access, Errors); Archive alone at the end. A
        new mailbox picks its owner and nothing else until it is saved.
        The admin's own mailbox during the first run, and any other whose sync
        was never on, is the steps to a syncing mailbox instead
        (`_first_run_groups`). One made with New has both: its ordinary rows,
        and Send Test Mail and Reply in a card above Advanced until mail came
        in."""
        logs = self._today_counts('pan.mail.routing.log', 'create_date')
        first = self.env['pan.mail.setup'].first_run_mailbox()
        for record in self:
            if (first and record._origin.id == first.id) or record._shows_first_steps():
                record.rows_main = json.dumps({'groups': record._first_run_groups()})
                continue
            owner_select = {
                'key': 'owner_pick', 'label': _('Owner'), 'control': 'many2one',
                'field': 'owner_user_id', 'required': record.is_notification_mailbox,
                'options': {'no_create': True, 'no_open': True}}
            if not record._origin.id:
                record.rows_main = json.dumps({'groups': [{'rows': [owner_select]}]})
                continue
            main = [
                record._row('owner', _('Owner'), record.owner_user_id.name,
                            record.owner_count),
                record._row('sync', _('Sync'), record.sync_onoff, record.sync_count),
                {'key': 'routing', 'label': _('Routing'), 'control': 'many2one',
                 'field': 'alias_id', 'placeholder': _("Sender's Contact"),
                 'context': "{'pan_mail_alias_target': True}",
                 'options': {'no_create': True, 'no_create_edit': True, 'no_open': True}},
            ]
            advanced = [
                {'key': 'notification', 'label': _('Notification Mailbox'),
                 'control': 'toggle', 'field': 'is_notification_mailbox'},
                record._row('access', _('Access'), record._access_summary(),
                            record.access_count),
            ]
            if record.issue_count:
                advanced.append(record._row('errors', _('Errors'), str(record.issue_count)))
            if record.active:
                archive = {'key': 'archive', 'label': _('Archive'), 'destructive': True,
                           'chevron': False,
                           'confirm': _('Mail Pro stops reading and sending with %s.',
                                        record.email or _('this mailbox'))}
            else:
                archive = record._action_row('unarchive', _('Unarchive'))
            steps = record._mail_step_rows() if record._shows_mail_steps() else []
            record.rows_main = json.dumps({'groups': [
                {'rows': main},
                {'rows': [record._row('mail_log', _('Mail Log'),
                                      _('%s Today', logs.get(record._origin.id, 0)))]},
                *([{'rows': steps}] if steps else []),
                {'section': 'advanced', 'rows': advanced},
                {'rows': [archive]},
            ]})

    @api.depends('owner_user_id', 'owner_is_address', 'is_notification_mailbox', 'provider')
    def _compute_rows_owner(self):
        """The Owner level: who it is and whose sign-in reads it; when that
        sign-in does not work, the reason in red and Sign In under it."""
        for record in self:
            rows = [
                {'key': 'owner_pick', 'label': _('Owner'), 'control': 'many2one',
                 'field': 'owner_user_id',
                 'readonly': bool(record.owner_is_address and record._origin.id),
                 'required': record.is_notification_mailbox,
                 'options': {'no_create': True, 'no_open': True}},
                record._row('signed_in', _('Signed In As'), record.sign_in_name,
                            chevron=False),
            ]
            fix = []
            if record.is_copy:
                # A copy holds no credential and starts no sign-in.
                record.rows_owner = json.dumps({'groups': [{'rows': rows}]})
                continue
            if record.sign_in_problem:
                fix.append({'key': 'reason', 'label': record.sign_in_problem,
                            'tone': 'danger', 'chevron': False})
                if record.can_sign_in:
                    fix.append(record._action_row('sign_in', _('Sign In')))
            if record.provider == 'imap':
                # The only way from an IMAP mailbox to its password.
                fix.append(record._action_row('server_login', _('Edit Server Login')))
            groups = [{'rows': rows}] + ([{'rows': fix}] if fix else [])
            record.rows_owner = json.dumps({'groups': groups})

    @api.depends('address_kind', 'access_checked_date', 'access_ids.can_read',
                 'access_ids.can_send', 'access_ids.error')
    def _compute_rows_access(self):
        """The Access level: what the provider said; when it said no, the
        kind of no in red and the two places to fix it; Check Now."""
        kinds = dict(self._fields['address_kind']._description_selection(self.env))
        for record in self:
            checked = ''
            if record.access_checked_date:
                checked = short_stamp(record, record.access_checked_date)
            facts = [
                record._row('access_value', _('Access'), record._access_summary(),
                            chevron=False),
                record._row('kind', _('Kind'), kinds.get(record.address_kind, ''),
                            chevron=False),
                record._row('checked', _('Checked'), checked or _('Never'), chevron=False),
            ]
            if record.is_copy:
                # What production found, and no check: a copy asks no provider.
                record.rows_access = json.dumps({'groups': [{'rows': facts}]})
                continue
            fix = []
            words = record._access_words()
            if words:
                # Red only for what is broken, which is what the count says;
                # a warning (a user mailbox on a shared one) is said muted.
                tone = 'danger' if record.access_message_level == 'error' else 'muted'
                fix.append({'key': 'reason', 'label': words, 'tone': tone,
                            'chevron': False})
                if record.admin_console_url:
                    fix.append(record._action_row('admin_center', _('Open Admin Center')))
            fix.append(record._action_row('check_access', _('Check Now')))
            record.rows_access = json.dumps({'groups': [{'rows': facts}, {'rows': fix}]})

    @api.depends_context('uid')
    @api.depends('sync_enabled', 'sync_level', 'sync_start_date', 'sync_failure_count',
                 'error_message')
    def _compute_rows_sync(self):
        """The Sync page. When the sync stopped: the reason in one to three
        red words and the fix under it. Then the switch, the level and
        Import From; then the runs with Run Now."""
        runs = self._today_counts('pan.mail.sync.run', 'started')
        levels = dict(self._fields['sync_level']._description_selection(self.env))
        for record in self:
            groups = []
            stop = []
            reason = record._stop_reason() if record._origin.id else None
            fix = None
            if reason:
                stop.append({'key': 'reason', 'label': reason[0], 'tone': 'danger',
                             'chevron': False})
                fix = record._fix_row(reason[1]) if reason[1] else None
                if fix:
                    stop.append(fix)
            if record.can_resume and not record.is_copy:
                stop += [record._action_row('catch_up', _('Catch Up')),
                         record._action_row('skip_missed', _('Skip Missed Mail'))]
            if stop:
                groups.append({'rows': stop})
            groups.append({'rows': [
                {'key': 'sync_switch', 'label': _('Sync'), 'control': 'toggle',
                 'field': 'sync_enabled'},
                record._row('sync_level', _('Sync Level'), levels.get(record.sync_level, ''),
                            record.level_count),
                {'key': 'import_from', 'label': _('Import From'), 'control': 'date',
                 'field': 'sync_start_date'},
            ]})
            groups.append({'rows': [
                record._row('last_run', _('Last Run'), record.last_run_text, chevron=False),
                record._row('runs', _('Runs'), _('%s Today', runs.get(record._origin.id, 0))),
            ] + ([] if (fix and fix['key'] == 'run_now') or record.is_copy
                 else [record._action_row('run_now', _('Run Now'))])})
            record.rows_sync = json.dumps({'groups': groups})

    @api.depends_context('uid')
    @api.depends('owner_user_id', 'sync_level_editable')
    def _compute_rows_sync_level(self):
        """The Sync Level level, above the slider: who sets it, while the
        reader may not (the owner does, on My Preferences, §9.19). A fact,
        not a sentence: the slider below it is read-only for that reason."""
        for record in self:
            groups = []
            if not record.sync_level_editable and record.owner_user_id:
                groups.append({'rows': [record._row(
                    'set_by', _('Set By'), record.owner_user_id.name, chevron=False)]})
            record.rows_sync_level = json.dumps({'groups': groups})

    # -------------------------------------------------------------------------
    # The first run's test mail (the Mail Pro canvas, V12 to V17)
    # -------------------------------------------------------------------------

    def _shows_first_steps(self):
        """A mailbox whose sync was never on (`sync_starts_on_send`), that
        this reader can take through the steps. Without a working sign-in, or
        when only its owner may send from it, every step would be grey: the
        ordinary page then, which says what is wrong and has the switch."""
        self.ensure_one()
        return self.sync_starts_on_send and not self.sync_enabled \
            and self._can_take_steps()

    def _shows_mail_steps(self):
        """A mailbox made with New that has not shown yet that mail comes in.

        Over when Open Record was pressed on the reply (`_open_test_record`),
        or when any other mail came in: either way there is nothing left to
        prove. The reply itself does not count, or Open Record would never be
        there to press."""
        self.ensure_one()
        if not self.first_steps or not self.sync_enabled or not self._can_take_steps():
            return False
        return not self.env['mail.message'].sudo().search_count([
            ('x_mailbox_id', '=', self._origin.id), ('x_direction', '=', 'incoming'),
            ('id', '!=', self._test_mail_reply().id)], limit=1)

    def _can_take_steps(self):
        self.ensure_one()
        return bool(
            self._origin.id and self.active and not self.is_copy
            and self.env.user.has_group('pan_mail_pro.group_mail_mailbox_manager')
            and self._is_sendable_by(self.env.user)
            and self._has_working_credentials())

    def _first_run_groups(self):
        """The steps from a new mailbox to a syncing one: its address and sync
        level; then Send Test Mail, Reply and Start Sync, all three from the
        start, grey while it is not their turn. Once the mail is out its row
        says where it went, and the reply is waited for (Check Now), found
        (Open Record), or not come (No Reply Yet, after `REPLY_WAIT`); from
        there Start Sync. On a copy the mail went to the test inbox, which is
        where to look, and only what can be done is shown."""
        self.ensure_one()
        levels = dict(self._fields['sync_level']._description_selection(self.env))
        groups = [{'rows': [
            self._row('address', _('Address'), self.email, chevron=False),
            self._row('sync_level', _('Sync'), levels.get(self.sync_level)),
        ]}]
        sent = self.test_mail_message_id
        start = self._action_row('start_sync', _('Start Sync'))
        if self.is_copy and not sent:
            groups.append({'rows': [self._action_row('send_test', _('Send Test Mail'))]})
            return groups
        if self.is_copy:
            rows = [self._row('test_inbox', _('Test Mail'), _('Test Inbox'), chevron=False)]
            if self._test_inbox_url():
                rows.append(self._action_row('open_test_inbox', _('Open Test Inbox')))
            groups.append({'rows': rows})
            groups.append({'rows': [start]})
            return groups
        rows = self._mail_step_rows()
        keys = [row['key'] for row in rows]
        if 'no_reply' in keys:
            rows.append(self._row('mail_log', _('Mail Log'),
                                  _('%s sent', self._test_mails_sent())))
        if not {'no_reply', 'open_record'} & set(keys):
            start = self._row('start_sync', start['label'], chevron=False, disabled=True)
        groups.append({'rows': rows + [start]})
        return groups

    def _mail_step_rows(self):
        """Send Test Mail and Reply, as far as they are."""
        sent = self.test_mail_message_id
        if not sent:
            return [self._action_row('send_test', _('Send Test Mail')),
                    self._row('reply', _('Reply'), chevron=False, disabled=True)]
        rows = [self._row('test_mail', _('Test Mail'), self.test_mail_to, chevron=False)]
        reply = self._test_mail_reply()
        if reply:
            return rows + [
                self._row('reply', _('Reply from %s', self.test_mail_to),
                          _('On %s', reply.author_id.name or reply.email_from),
                          chevron=False),
                self._action_row('open_record', _('Open Record'))]
        if fields.Datetime.now() - sent.date < REPLY_WAIT:
            rows.append(self._row('reply_waiting', _('Reply from %s', self.test_mail_to),
                                  _('Waiting'), chevron=False))
            webmail = self._webmail_row()
            if webmail:
                rows.append(webmail)
            return rows + [self._action_row('check_now', _('Check Now'))]
        return rows + [
            self._row('no_reply', _('No Reply Yet'), count=1, chevron=False),
            self._action_row('send_test', _('Send Again'))]

    # Webmail the test address is read in, by its domain: Open Gmail / Open
    # Outlook beside Check Now (V13). Anything else has no row.
    WEBMAIL = {
        'gmail.com': ('Gmail', 'https://mail.google.com/'),
        'googlemail.com': ('Gmail', 'https://mail.google.com/'),
        'outlook.com': ('Outlook', 'https://outlook.live.com/mail/'),
        'hotmail.com': ('Outlook', 'https://outlook.live.com/mail/'),
        'live.com': ('Outlook', 'https://outlook.live.com/mail/'),
    }

    def _webmail_row(self):
        domain = (self.test_mail_to or '').rpartition('@')[2].strip().lower()
        if domain not in self.WEBMAIL:
            return None
        return self._action_row('open_webmail', _('Open %s', self.WEBMAIL[domain][0]))

    def _test_inbox_url(self):
        """The host's catcher, where a copy's mail goes (MailHog, Mailpit):
        named by `pan_mail_pro.test_inbox_url`, since no host says where it is."""
        return self.env['ir.config_parameter'].sudo().get_param(TEST_INBOX_URL_PARAM)

    def _test_mails_sent(self):
        sent = self.test_mail_message_id
        if not sent:
            return 0
        return self.env['mail.message'].sudo().search_count([
            ('model', '=', sent.model), ('res_id', '=', sent.res_id),
            ('author_id', '=', sent.author_id.id), ('subject', '=', sent.subject)])

    def _test_mail_reply(self):
        """The reply to the test mail: a mail that came in on the contact it
        went to, after it, from somebody else than its author."""
        sent = self.test_mail_message_id.sudo()
        if not sent or not sent.res_id:
            return self.env['mail.message']
        return self.env['mail.message'].sudo().search([
            ('model', '=', sent.model), ('res_id', '=', sent.res_id),
            ('id', '>', sent.id), ('message_type', '=', 'email'),
            ('author_id', '!=', sent.author_id.id),
        ], order='id', limit=1)

    def action_open_test_mail(self):
        """Send Test Mail: the address to send it to, in a small form of its
        own. A row holds no text field (15-drill-down.md)."""
        self.ensure_one()
        self._check_manager()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Send Test Mail'),
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(self.env.ref('pan_mail_pro.view_pan_mail_mailbox_test_mail_form').id,
                       'form')],
            'target': 'new',
        }

    def action_send_test_mail(self):
        """From Odoo, through this mailbox, to the outside address: a message
        on the contact of that address, as any mail to a customer is. Its
        reply lands on the same contact."""
        self.ensure_one()
        self._check_manager()
        # The notification mail is created as the system, past
        # `mail.mail._check_mailbox_permission`: without this a manager could
        # send from a colleague's personal mailbox, with that colleague's token.
        if not self._is_sendable_by(self.env.user, archived_ok=database_is_copy(self.env)):
            raise AccessError(_('Only the owner of %s can send a test mail from it.', self.email))
        address = tools.email_normalize(self.test_mail_to or '')
        if not address:
            raise UserError(_('Enter the address to send the test mail to.'))
        if self.env['pan.mail.domain'].is_internal(address):
            raise UserError(_(
                '%s is one of your own domains, and Mail Pro keeps internal mail '
                'out of Odoo. Use an address outside the company, such as a '
                'personal one.', address))
        partner = self.env['res.partner'].sudo().with_context(
            active_test=False).search([('email_normalized', '=', address)], limit=1) \
            or self.env['res.partner'].sudo().create({'name': address, 'email': address})
        message = partner.with_user(self.env.user).with_context(
            send_from_mailbox_id=self.id, mail_post_autofollow=False,
            # It has its own Start Sync: it does not start one.
            pan_mail_test_mail=True,
        ).message_post(
            subject=_('Mail Pro Test Mail'),
            body=_('This mail was sent from Odoo through %s. Reply to it: the '
                   'reply comes back in on this contact.', self.email),
            partner_ids=[partner.id],
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
        )
        self.sudo().write({'test_mail_to': address, 'test_mail_message_id': message.id})
        _logger.info('[Outgoing Mail] Test mail from %s to %s', self.email, address)
        return {'type': 'ir.actions.act_window_close'}

    def action_start_sync(self):
        """Start Sync: the mailbox syncs from now on and the first run is
        over; back to Settings, where the card has every row."""
        self.ensure_one()
        self._check_manager()
        self.write({'sync_enabled': True})
        self.env['pan.mail.setup']._finish_first_run()
        from .res_users import SETTINGS_URL  # here: res_users loads after this model
        return {'type': 'ir.actions.act_url', 'target': 'self', 'url': SETTINGS_URL}

    def _start_sync_after_send(self):
        """A person's mail left from this mailbox and its sync was never on:
        start it, or the answers never come in and nothing says so (15 Dec).

        What Start Sync does, without its manager check: the sender may be
        anybody who owns the mailbox. Called by `mail.mail` after the mail is
        out, so it waits for nobody: SKIP LOCKED answers no row while another
        transaction holds one, and the next mail tries again. Every mailbox
        that is off is locked with it, because ending the first run starts
        the ones it held.
        """
        self.ensure_one()
        if not self.sync_starts_on_send or self.sync_enabled or not self.active:
            return False
        if database_is_copy(self.env) \
                or self.env['pan.mail.domain'].configuration_error() \
                or not self.env['pan.mail.license'].sync_allowed() \
                or not self._has_working_credentials():
            return False
        self.flush_model(['sync_enabled'])
        self.env.cr.execute("""
            SELECT id FROM pan_mail_mailbox
             WHERE sync_enabled IS NOT TRUE
               FOR NO KEY UPDATE SKIP LOCKED
        """)
        if self.id not in [row[0] for row in self.env.cr.fetchall()]:
            return False
        self.write({'sync_enabled': True})
        self.env['pan.mail.setup']._finish_first_run()
        self._message_log(body=_('Sync started, because a mail was sent from this mailbox.'))
        _logger.info('[Incoming Mail] Sync started for %s after its first sent mail', self.email)
        return True

    def _check_reply_now(self):
        """Check Now: one run of this mailbox, which reads the reply in."""
        result = self.action_sync_now()
        if isinstance(result, dict) and result.get('tag') == 'display_notification':
            return result
        return False

    def _open_test_record(self):
        reply = self._test_mail_reply()
        if reply and self.first_steps:
            self.sudo().first_steps = False
        reply = reply or self.test_mail_message_id
        return {'type': 'ir.actions.act_window', 'res_model': reply.model,
                'res_id': reply.res_id, 'view_mode': 'form', 'views': [(False, 'form')],
                'target': 'current'}

    def action_open_row(self, key):
        """What a row of the mailbox page or one of its levels opens
        (`mailpro_rows`): the existing action behind it, nothing new."""
        self.ensure_one()
        if key == 'open_webmail':
            domain = (self.test_mail_to or '').rpartition('@')[2].strip().lower()
            return {'type': 'ir.actions.act_url', 'target': 'new',
                    'url': self.WEBMAIL[domain][1]} if domain in self.WEBMAIL else False
        if key == 'open_test_inbox':
            url = self._test_inbox_url()
            return {'type': 'ir.actions.act_url', 'target': 'new', 'url': url} if url else False
        actions = {
            'owner': self.action_open_owner,
            'sync': self.action_open_sync,
            'mail_log': self.action_open_routing_log,
            'access': self.action_open_access,
            'errors': self.action_open_issues,
            'archive': self.action_archive,
            'unarchive': self.action_unarchive,
            'catch_up': self.action_resume_catch_up,
            'skip_missed': self.action_resume_from_now,
            'sync_level': self.action_open_sync_level,
            'runs': self.action_open_runs,
            'run_now': self.action_sync_now,
            'sign_in': self.action_sign_in,
            'server_login': self.action_open_account,
            'sent_folder': self.action_open_account,
            'check_access': self.action_check_access,
            'admin_center': self.action_open_admin_center,
            'pick_owner': self.action_open_owner,
            'provider': self._open_email_provider,
            'send_test': self.action_open_test_mail,
            'check_now': self._check_reply_now,
            'open_record': self._open_test_record,
            'start_sync': self.action_start_sync,
        }
        if key not in actions:
            return False
        result = actions[key]()
        return result if isinstance(result, dict) else False

    def _open_email_provider(self):
        """The Email Provider level, for a reason that is the app's."""
        return self.env['pan.mail.provider'].action_open_current()

    def _access_summary(self):
        """What the reading sign-in may do here, in the provider's words:
        Read, Send As, both, or Not Checked until the check has spoken."""
        self.ensure_one()
        if not self.id or not self.provider or not self.email:
            return _('Not Checked')
        try:
            receiving = self._get_client().resolve_receiving_account(self)
        except Exception:  # noqa: BLE001 - a broken provider row says so elsewhere
            receiving = None
        row = self.env['pan.mail.mailbox.access'].for_pair(self, receiving) \
            if receiving else None
        if not row:
            return _('Not Checked')
        rights = [label for ok, label in ((row.can_read == 'yes', _('Read')),
                                          (row.can_send == 'yes', _('Send As'))) if ok]
        if rights:
            return ', '.join(rights)
        if 'no' in (row.can_read, row.can_send):
            return _('No Access')
        return _('Not Checked')

    def action_open_routing_log(self):
        """The Mail Log: the routing log, filtered on this mailbox, under
        the name of the row that opens it."""
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'pan_mail_pro.action_pan_mail_routing_log')
        action['name'] = _('Mail Log')
        action['domain'] = [('mailbox_id', '=', self.id)]
        action['context'] = {}
        return action

    def _no_credentials_error(self, sender=None):
        """Why this mailbox has no usable credentials, in the provider's terms.

        The single explanation for every "cannot send / cannot read" in the
        module. `sender` is the user whose token was expected, where the caller
        knows — on a Microsoft shared mailbox that is the author rather than the
        owner, and naming the wrong person sends an admin looking in the wrong
        place.
        """
        self.ensure_one()
        client = self._get_client()
        provider = client.provider_label()

        if self.signs_in_as_itself:
            # Gmail: an address nobody is signed in as is its own account,
            # the notification mailbox's included, so it is connected by
            # signing in as the address, on this form.
            return _(
                'Sign in to %(provider)s as %(email)s.',
                email=self.email, provider=provider,
            )
        if self.mailbox_type == 'shared':
            if not client.supports_shared_mailbox:
                # IMAP: a shared address is its own account, so there is
                # nothing an owner could connect on its behalf.
                return _(
                    'Shared mailbox "%(email)s" has no credentials of its own. On '
                    '%(provider)s a shared address is its own account, not a '
                    'delegation of someone else\'s.',
                    email=self.email, provider=provider,
                )
            who = sender or self.owner_user_id
            if not who:
                return _(
                    'Nobody is connected who could send from shared mailbox "%s".'
                ) % self.email
            return _(
                '"%(who)s" has no connected %(provider)s account, so nothing can '
                'send from shared mailbox "%(email)s". Connect it under My Preferences '
                '→ Mail Pro, with SendAs rights on that address.',
                who=who.name, provider=provider, email=self.email,
            )

        if not self.owner_user_id:
            return _(
                'Mailbox "%s" has no Owner. Select the user whose account it '
                'sends and receives with.'
            ) % self.email
        return _(
            'Owner "%(owner)s" has no connected %(provider)s account. '
            'They must connect it first.',
            owner=self.owner_user_id.name, provider=provider,
        )

    def action_open_account(self):
        """Open the email account serving this mailbox, or a prefilled new one.

        Only meaningful for providers whose credentials are typed in rather than
        granted through a consent screen: an IMAP mailbox is useless until
        somebody enters its server and password, and this is the shortest path
        from the mailbox to that form.
        """
        self.ensure_one()
        account = self._get_client().resolve_receiving_account(self)
        action = {
            'type': 'ir.actions.act_window',
            'res_model': 'pan.mail.account',
            'view_mode': 'form',
            'views': [(False, 'form')],
            'target': 'current',
        }
        if account:
            action['res_id'] = account.id
        else:
            action['context'] = {
                'default_email': self.email,
                'default_provider': self.provider,
                # A shared address is an account of its own: the owner may
                # already have one, and a user holds one per provider.
                'default_user_id': self.owner_user_id.id
                if self._owner_rule_type() == 'personal' else False,
            }
        return action

    def _check_manager(self):
        """Reading a live mailbox is a manager's act, whoever pressed the button.

        The model is readable by every internal user because shared and
        notification mailboxes are meant to be seen; that must not make
        `action_sync_now` a way for anyone to poll the company's mail.
        """
        if not self.env.su and not self.env.user.has_group(
                'pan_mail_pro.group_mail_mailbox_manager'):
            # Who to ask, and what for (#507): a person who meets this on
            # their own mailbox has nothing to press, so the sentence is
            # the way on.
            raise AccessError(_(
                'Only a mailbox manager may sync or check %(mailbox)s. Ask your '
                'administrator to do it, or to give you the Mailbox Manager '
                'role under Settings, Users.',
                mailbox=', '.join(self.mapped('email')) or _('this mailbox')))

    # -------------------------------------------------------------------------
    # Read state: the provider says, Odoo mirrors
    # -------------------------------------------------------------------------
    def refresh_read_state(self, folder=FOLDER_INBOX, force=False):
        """Bring `mail.message.x_is_read` in line with the provider.

        One call per mailbox, never one per message: "which messages are
        unread" is a single cheap query everywhere (`unread_message_ids`), and
        the answer is a small set because unread mail is.

        Two bounded writes rather than a sweep over the mailbox's history:
        the messages the provider calls unread that Odoo calls read, and the
        messages Odoo calls unread that the provider no longer does. Both are
        the size of somebody's unread pile, not the size of the table.

        Never raises. A provider that is unreachable leaves the mirror as it
        was, which is the last thing it knew rather than a wrong answer; the
        Inbox opening must not depend on a network call succeeding.

        Returns:
            int: how many messages changed state.
        """
        self.ensure_one()
        # Every internal user may *read* this model, so a public method that
        # calls the provider needs the same gate `action_sync_now` has: this
        # asks a live mailbox a question about somebody's mail.
        self._check_manager()
        if not force and self.read_state_synced:
            age = fields.Datetime.now() - self.read_state_synced
            if age.total_seconds() < READ_STATE_TTL:
                return 0
        if not self._has_working_credentials():
            return 0

        client = self._get_client()
        try:
            account = client.resolve_receiving_account(self)
            unread = set(client.unread_message_ids(account, self, folder))
        except Exception:
            _logger.warning(
                '[Read State] Could not read unread mail for %s', self.email,
                exc_info=True)
            return 0

        # Written with sudo: this mirrors a fact about the mailbox, and the
        # reader who triggered the refresh may hold no write access to the
        # documents these messages hang on. What they may *see* is decided by
        # the Inbox's own read methods, not here.
        # READ_MIRROR_CTX: this copies the provider in, and must not push the
        # copy straight back out to it.
        Message = self.env['mail.message'].sudo().with_context(**READ_MIRROR_CTX)
        mine = [('x_mailbox_id', '=', self.id)]
        changed = 0

        if unread:
            to_unread = Message.search(
                mine + [('x_provider_message_id', 'in', list(unread)),
                        ('x_is_read', '=', True)])
            if to_unread:
                to_unread.write({'x_is_read': False})
                changed += len(to_unread)

        # Everything this mailbox still calls unread that the provider did not
        # name. A message read in another folder counts as read here, which is
        # what a reader who moved it out of the Inbox meant.
        #
        # Not when the answer was capped: a full page is the newest unread,
        # not all of them, and "not named" then means "older", not "read".
        stale = Message
        if len(unread) < UNREAD_CAP:
            stale = Message.search(mine + [('x_is_read', '=', False)])
            stale = stale.filtered(
                lambda m: m.x_provider_message_id not in unread)
        if stale:
            stale.write({'x_is_read': True})
            changed += len(stale)

        self.sudo().write({'read_state_synced': fields.Datetime.now()})
        if changed:
            _logger.info('[Read State] %s: %s message(s) re-mirrored from the '
                         'provider', self.email, changed)
        return changed

    def push_read_state(self, messages, read=True):
        """Tell the provider what Odoo just marked, and do not insist.

        Best effort by design: the contract calls marking the one mail write
        that undoes itself, so a provider that is down costs a disagreement
        the next refresh settles, not a button that does not work. The Odoo
        write has already happened and is never rolled back from here.

        Returns:
            int: how many messages the provider reported marking.
        """
        self.ensure_one()
        self._check_manager()
        handles = [m.x_provider_message_id for m in messages
                   if m.x_provider_message_id]
        if not handles or not self._has_working_credentials():
            return 0
        client = self._get_client()
        try:
            account = client.resolve_receiving_account(self)
            return client.set_seen(account, self, handles, seen=read) or 0
        except Exception:
            _logger.warning(
                '[Read State] Could not mark %s message(s) %s at %s',
                len(handles), 'read' if read else 'unread', self.email,
                exc_info=True)
            return 0

    def action_sync_now(self):
        """Manually trigger email sync for this mailbox."""
        self.ensure_one()
        self._check_manager()

        if database_is_copy(self.env):
            raise UserError(_(
                'This Odoo instance is neutralized (a staging or test copy). Syncing '
                'would read live mail and post notifications back out, so it is '
                'refused here.'
            ))

        setup = self.env['pan.mail.setup']
        if not setup.is_ready():
            raise UserError(setup.not_ready_error())

        License = self.env['pan.mail.license']
        if not License.sync_allowed():
            raise UserError(License.not_allowed_error())
        if License.incoming_paused():
            raise UserError(License.incoming_paused_error())

        if not self._has_working_credentials():
            raise UserError(self._no_credentials_error())

        # The access check first: a right granted in Exchange a minute ago is
        # the usual reason somebody presses Try again, and a run that reads
        # fine while the row still says refused would leave the red alert up.
        self._verify_access()

        # Trigger the processor for this mailbox, as a run of its own.
        processor = self.env['pan.mail.fetcher']
        run = self.env['pan.mail.sync.run']._start(self)
        try:
            with self.env.cr.savepoint():
                stall = processor.with_context(pan_mail_sync_run_id=run.id)._process_mailbox(self)
        except CONCURRENCY_ERRORS:
            # Another transaction wrote a row this run wrote too: not a
            # failure of the mailbox. Raised, so Odoo retries the whole click
            # on a fresh snapshot the way it retries any request that meets one.
            raise
        except Exception as error:  # noqa: BLE001 - every failure is said the same way
            # Recorded the way the cron records it: the run failed, the
            # mailbox counts a failure, the ledger keeps what the provider
            # said. The person who pressed it reads one plain sentence; a
            # raise would roll all three back and show a traceback's first
            # line instead.
            _logger.warning('[Incoming Mail] Run Now on %s failed: %s', self.email, error)
            sentence = self._run_failed_sentence(error)
            run._finish(error=error)
            # What the provider said, not the sentence: the sentence is in
            # the reader's language, and the row's words are read off this.
            self._record_sync_failure(error_text(error))
            self.env['pan.mail.error']._record('incoming.mailbox_failed', error, mailbox=self,
                                               run=run)
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {'message': sentence, 'type': 'danger', 'sticky': False},
            }
        run._finish(error=stall if stall and not isinstance(stall, ThrottledError) else None)

        if isinstance(stall, ThrottledError):
            # The provider asked for a pause mid-batch. What landed is kept,
            # and the wait is written on the mailbox the way the cron does
            # it: a throttle is a healthy mailbox being polite, not an error.
            processor._note_throttle(self, stall, run)
        elif stall:
            # Not raised: a UserError rolls the whole click back, including the
            # mail that did land before the failure. The form reloads onto the
            # mailbox, which is where the reason now is.
            self.write({'state': 'error', 'error_message': stall})
        else:
            # Mark as active on success (clear any previous error and the
            # consecutive-failure count the cron escalates on)
            self._record_sync_success()

        # Reload the form to show updated status
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'pan.mail.mailbox',
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(False, 'form')],
            'target': 'current',
        }

    def _run_failed_sentence(self, error):
        """One plain sentence for a run that failed: could the provider not
        be reached, or did it say no. Never the exception's own words."""
        if self.provider == 'imap':
            provider = _('the mail server')
        elif self.provider:
            provider = self._get_client().provider_label()
        else:
            provider = _('the provider')
        if unreachable(error):
            return _('Could not reach %s.', provider)
        return _('%s refused the request.', provider)

    @api.model_create_multi
    def create(self, vals_list):
        """Creating the first mailbox is what switches Mail Pro on.

        SMTP is taken over here rather than at install time. The module's
        graceful-degradation rule says a database with no mailboxes keeps using
        Odoo's own mail handling — but the install hook used to disable every
        outgoing mail server immediately, so a fresh install could not send the
        user invitations an admin needs *before* Mail Pro is configured. Now the
        takeover happens at the same moment routing does.
        """
        Users = self.env['res.users']
        for vals in vals_list:
            if vals.get('email'):
                # One spelling per address: no trailing newline from a paste,
                # the domain as the mail system knows it.
                vals['email'] = normalize_address(vals['email'])
            # A colleague's own mailbox is made by their own consent
            # (`_claim_personal_mailbox`, as sudo), or by an administrator.
            if self._ownership_refused(
                    Users.browse(vals.get('owner_user_id') or ()), vals.get('email')):
                raise AccessError(_(
                    'Only the owner or an administrator can create the mailbox '
                    'of %(email)s.', email=vals.get('email')))
        if self.env.context.get('pan_mail_verify_on_save'):
            # New on the Mailboxes list, the one place that sets the key.
            vals_list = [dict(vals, first_steps=True) for vals in vals_list]
        is_first = not self.sudo().with_context(active_test=False).search_count([])
        if any(vals.get('is_notification_mailbox') for vals in vals_list):
            self._hand_over_notifications()
        records = super().create(vals_list)
        # Its cursor row from the start, so the sync only ever writes a row
        # that exists: two first runs at once (the cron and Sync Now) would
        # otherwise both create one, and the second fail on the unique
        # constraint. A date given in `vals` already made its row.
        Cursor = self.env['pan.mail.mailbox.cursor'].sudo()
        has_row = set(Cursor.search([('mailbox_id', 'in', records.ids)]).mailbox_id.ids)
        Cursor.create([{'mailbox_id': record.id} for record in records
                       if record.id not in has_row])
        if is_first:
            self._activate_smtp_takeover()
        records._first_run_ends_with_a_sync()
        records._verify_on_save()
        return records

    def _first_run_ends_with_a_sync(self):
        """A mailbox that syncs ends the first run for good. Without the
        parameter, `first_run_done` would turn false again the day every
        mailbox is off (stopped by failures, or switched off), and the admin's
        stopped mailbox would show the test mail in place of what broke."""
        if any(record.sync_enabled for record in self):
            self.env['pan.mail.setup']._finish_first_run()

    def _verify_on_save(self):
        """Ask the provider about a mailbox the moment the form saves it, so
        the page shows a check or the fix at once rather than an hour later.
        Only from the mailbox form (its action sets the key): the cron, the
        consent callback and the tests each decide when to ask for
        themselves. `_verify_access` never raises."""
        if not self.env.context.get('pan_mail_verify_on_save'):
            return
        self._check_team_address_is_internal()
        for record in self:
            if record.active and record.provider and record.email:
                record._verify_access()

    def _check_team_address_is_internal(self):
        """A team mailbox typed on the form is on one of the company's own
        domains. One outside them (info@gmail.com on Microsoft 365) is a
        typo or somebody else's address: the internal-domain filter would
        not know its colleagues, and the sync would start reading it the
        moment it saved. A personal mailbox is whatever its owner signed in
        with, and is left alone. Asked from the form only, behind the same
        key as the access check."""
        Domain = self.env['pan.mail.domain']
        domains = Domain._get_domains()
        for record in self:
            if record.mailbox_type == 'shared' and record.email \
                    and not Domain.is_internal(record.email, domains=domains):
                raise ValidationError(_(
                    '%(email)s is not on your internal domains (%(domains)s). Use an '
                    'address on one of them, or add its domain under Internal Domains.',
                    email=record.email, domains=', '.join(domains)))

    @api.model
    def _activate_smtp_takeover(self):
        """Disable SMTP so mail cannot leave through two doors at once.

        Idempotent, and safe to call from both the install hook and create().
        """
        IrConfigParameter = self.env['ir.config_parameter'].sudo()
        if IrConfigParameter.get_param('pan_mail_pro.smtp_takeover_done') == 'True':
            return

        MailServer = self.env['ir.mail_server'].sudo().with_context(active_test=False)
        placeholder = self.env.ref(SMTP_PLACEHOLDER_XMLID, raise_if_not_found=False)
        if not placeholder:
            # Before the others go: the takeover is "every door but this one
            # shut", and with no placeholder it would be every door shut.
            placeholder = self._recreate_smtp_placeholder()

        # The server Email Marketing names as its Dedicated Server stays on:
        # campaigns leave through SMTP on purpose (#445), nothing else does.
        others = MailServer.search([('active', '=', True)]) - placeholder \
            - MailServer._marketing_server()
        # Remembered, empty or not, so an uninstall can give exactly these
        # back and not every server somebody switched off on purpose.
        IrConfigParameter.set_param(
            'pan_mail_pro.smtp_takeover_disabled_ids', ','.join(map(str, others.ids)) or ' ')
        if others:
            others.write({'active': False})
            for server in others:
                auth_type = getattr(server, 'smtp_authentication', 'login')
                extra_info = ' (Outlook OAuth)' if auth_type == 'outlook' else ''
                _logger.info(
                    f'[Mail Pro] Disabled SMTP server{extra_info}: {server.name} ({server.smtp_host})'
                )

        if not placeholder.active:
            placeholder.write({'active': True})

        IrConfigParameter.set_param('base_setup.default_external_email_server', 'False')
        IrConfigParameter.set_param('pan_mail_pro.smtp_takeover_done', 'True')
        _logger.info('[Mail Pro] SMTP takeover active — all email routes through the provider API')

    @api.model
    def _recreate_smtp_placeholder(self):
        """Put the placeholder server back, under its own xml id.

        An administrator can delete the data record, and the takeover used to
        shrug: it deactivated every other server, recorded itself as done, and
        left the database with no active `ir.mail_server` at all, which Odoo
        reads as "use the smtp_server in odoo.conf". Recreated from the same
        values the data file ships (`SMTP_PLACEHOLDER_VALUES`), and under the
        same xml id, so the uninstall hook retires it like the original. Not
        a ledger row: nothing failed, and the log line says what was done.
        """
        placeholder = self.env['ir.mail_server'].sudo().create(dict(SMTP_PLACEHOLDER_VALUES))
        self.env['ir.model.data'].sudo()._update_xmlids([{
            'xml_id': SMTP_PLACEHOLDER_XMLID, 'record': placeholder, 'noupdate': True,
        }])
        _logger.warning(
            '[Mail Pro] The placeholder outgoing mail server (%s) was missing and has '
            'been recreated, so the SMTP takeover leaves one active server and not none',
            SMTP_PLACEHOLDER_XMLID,
        )
        return placeholder

    def _hand_over_notifications(self):
        """Untick every other mailbox before `self` takes the system email.

        Exactly one mailbox sends Odoo's notifications, so ticking one moves
        the job rather than adding a second. Written past our own `write`,
        so the hand-over is not mistaken for unticking the last one.
        """
        others = self.with_context(active_test=False).search([
            ('is_notification_mailbox', '=', True), ('id', 'not in', self.ids)])
        if others:
            super(PanMailMailbox, others).write({'is_notification_mailbox': False})

    def _refuse_losing_notifications(self, leaving=False):
        """Never zero: the only notification mailbox is not unticked,
        archived or deleted. The way to move it is to tick another one.

        `leaving` (archive, delete) lets the last mailboxes go together: with
        none left there is nothing to pick, and that is a database back
        before setup, not one missing its notification mailbox.
        """
        if not any(self.mapped('is_notification_mailbox')):
            return
        others = [('id', 'not in', self.ids)]
        if self.search_count([('is_notification_mailbox', '=', True)] + others, limit=1):
            return
        if leaving and not self.search_count(others, limit=1):
            return
        raise UserError(_(
            '%s sends Odoo\'s notifications. Open the mailbox that takes over, and '
            'switch on Notification Mailbox under Advanced first.',
            ', '.join(self.filtered('is_notification_mailbox').mapped('email'))))

    def _check_notification_kept(self, vals):
        if 'is_notification_mailbox' in vals and not vals['is_notification_mailbox']:
            self._refuse_losing_notifications()
        if 'active' in vals and not vals['active']:
            self._refuse_losing_notifications(leaving=True)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_notification_mailbox(self):
        self._refuse_losing_notifications(leaving=True)

    @api.depends_context('uid')
    @api.depends('owner_user_id', 'owner_user_id.email', 'owner_user_id.login',
                 'owner_user_id.x_pan_mail_account_ids.email',
                 'owner_user_id.x_pan_mail_account_ids.own_addresses', 'email')
    def _compute_sync_level_editable(self):
        for record in self:
            record.sync_level_editable = not record._sync_level_refused()

    def _sync_level_refused(self):
        """True when the person writing may not set this mailbox's level.

        The sync level of somebody's own address is theirs (§9.19): a mailbox
        manager who raised a colleague's would have the colleague's inbox
        imported with the colleague's own token, and read it in the Inbox.
        The owner rule decides, not `mailbox_type`: a `notifications@` its
        owner merely owns is the workspace's setting. `sudo()` passes, which
        is how My Preferences writes it (guarded there by
        `_check_mailbox_is_mine`), and so do the cron and the migrations.
        Administrators keep the exemption that check gives them. A manager
        who wants it lower disconnects the mailbox.
        """
        self.ensure_one()
        if self.env.su or self.owner_user_id == self.env.user:
            return False
        if self._owner_rule_type() != 'personal':
            return False
        return not self.env.user.has_group('base.group_system')

    def _check_sync_level_is_mine(self, vals):
        if 'sync_level' not in vals:
            return
        for record in self:
            if record.sync_level != vals['sync_level'] and record._sync_level_refused():
                _logger.warning(
                    '[Mail Pro] User %s (id=%s) tried to change the sync level of %s',
                    self.env.user.login, self.env.user.id, record.email)
                raise AccessError(_(
                    'Only %(user)s can change the sync level of %(email)s.',
                    user=record.owner_user_id.name, email=record.email))

    def _ownership_refused(self, owner, email):
        """True when the writer may not make (owner, email) somebody else's
        own address. Same exemptions as `_sync_level_refused`."""
        if self.env.su or self.env.user.has_group('base.group_system'):
            return False
        return (owner != self.env.user
                and self._owner_rule_type_of(owner, email) == 'personal')

    def _check_ownership_is_mine(self, vals):
        """The owner and the address decide whose level it is, so they are
        guarded with it: a manager who could hand a colleague's mailbox to
        himself, or move its address, would make it shared for one write and
        set the level in between. Refused on both sides of the write: taking
        a colleague's own mailbox away, and making a mailbox a colleague's.
        """
        if 'owner_user_id' not in vals and 'email' not in vals:
            return
        new_owner = self.env['res.users'].browse(vals['owner_user_id'] or ()) \
            if 'owner_user_id' in vals else None
        for record in self:
            owner = record.owner_user_id if new_owner is None else new_owner
            email = vals.get('email', record.email)
            if (owner == record.owner_user_id
                    and address_key(email) == address_key(record.email)):
                continue
            if (record._sync_level_refused()
                    or record._ownership_refused(owner, email)):
                _logger.warning(
                    '[Mail Pro] User %s (id=%s) tried to change the owner or '
                    'address of %s', self.env.user.login, self.env.user.id,
                    record.email)
                raise AccessError(_(
                    'Only %(user)s or an administrator can change the owner or '
                    'address of %(email)s.',
                    user=(record.owner_user_id or owner).name,
                    email=record.email))

    def write(self, vals):
        """Reset both folder cursors when sync_start_date moves earlier, and
        keep exactly one notification mailbox."""
        if vals.get('email'):
            vals = dict(vals, email=normalize_address(vals['email']))
        self._check_ownership_is_mine(vals)
        self._check_sync_level_is_mine(vals)
        if vals.get('sync_enabled') and 'sync_failure_count' not in vals:
            # Turning a sync on again starts its count and its wait afresh.
            vals = dict(vals, sync_failure_count=0, sync_retry_at=False)
        if 'sync_enabled' in vals:
            # Somebody decided, on or off.
            vals = dict(vals, sync_starts_on_send=False)
        if 'alias_id' in vals and 'route_to_team' not in vals:
            # Routing is one field on screen: a team, or nothing (the
            # sender's contact). `route_to_team` follows it.
            vals = dict(vals, route_to_team=bool(vals['alias_id']))
        self._check_notification_kept(vals)
        if vals.get('is_notification_mailbox'):
            self._hand_over_notifications()
        rewind = self.browse()
        if 'sync_start_date' in vals and vals['sync_start_date']:
            new_start = fields.Datetime.to_datetime(vals['sync_start_date'])
            # Only the records that qualify, not the shared `vals`: one mailbox
            # that does must not move every other mailbox's cursor to `new_start`.
            rewind = self.filtered(
                lambda r: (r.last_sync_date and new_start < r.last_sync_date)
                or (r.last_sent_sync_date and new_start < r.last_sent_sync_date))
        if vals.get('sync_level') in ('both', 'contacts', 'everyone'):
            # Climbing onto a rung that reads Sent resumes from the inbox
            # cursor, not from wherever the Sent scan stood when the mailbox
            # last dropped to replies only -- otherwise the climb imports
            # months of old sent mail. A mailbox already reading Sent keeps
            # its cursor: moving between the upper rungs is not a restart.
            starting = self.filtered(lambda r: not r._reads_sent_folder())
            if starting:
                super(PanMailMailbox, starting).write({'last_sent_sync_date': False})
        result = super().write(vals)
        for mailbox in rewind:
            # Per cursor: a Sent cursor already behind `new_start` must not be
            # dragged forward by a rewind of the inbox.
            moved = {
                name: new_start
                for name in ('last_sync_date', 'last_sent_sync_date')
                if mailbox[name] and new_start < mailbox[name]
            }
            mailbox.write(moved)
        if vals.get('sync_enabled'):
            self._first_run_ends_with_a_sync()
        if 'email' in vals or 'owner_user_id' in vals:
            self._verify_on_save()
        return result

    @api.onchange('sync_level')
    def _onchange_sync_level(self):
        """Reset state when the mailbox drops back to replies only."""
        if not self._syncs_more_than_replies():
            self.state = 'draft'
            self.error_message = False

    @api.constrains('email')
    def _check_email_format(self):
        """An address a mail server would take: a local part of at most 64
        characters (RFC 5321) and a domain that is a host name, an
        internationalised one (`bücher.de`) judged in its ASCII form."""
        local_pattern = r'^[a-zA-Z0-9._%+-]{1,64}$'
        for record in self:
            if not record.email:
                continue
            if record.email != record.email.strip():
                raise ValidationError(_('Invalid email address format: %s') % record.email)
            local, _at, domain = record.email.rpartition('@')
            domain = ascii_host(domain)
            if len(record.email) > 254 or not _at or not re.match(local_pattern, local) \
                    or len(domain) > MAX_DOMAIN_LENGTH or not HOST_RE.match(domain):
                raise ValidationError(_('Invalid email address format: %s') % record.email)

    @api.constrains('email')
    def _check_email_unique(self):
        """One row per address, archived rows and letter case included.

        Two rows for one inbox is the failure: the clients resolve credentials
        by address with `limit=1`, so sends and the sync cursor would straddle
        whichever row the search happened to return.
        """
        def same(email):
            # One address in either spelling of its domain: info@bücher.de
            # and info@xn--bcher-kva.de are one inbox.
            local, at, domain = normalize_address(email or '').rpartition('@')
            return f'{local.lower()}{at}{ascii_host(domain) or domain.lower()}'

        for record in self:
            if record.email:
                # `=ilike` reads `_` and `%` as wildcards: a_b@ would find
                # axb@. Narrow on the local part in SQL, whose domain may be
                # spelled either way, then compare the whole address.
                wanted = same(record.email)
                local = record.email.strip().rpartition('@')[0]
                existing = self.with_context(active_test=False).search([
                    ('email', '=ilike', '%s@%%' % local),
                    ('id', '!=', record.id)
                ]).filtered(lambda other: same(other.email) == wanted)
                if existing:
                    raise ValidationError(_('This email address is already registered!'))

    @api.constrains('mailbox_type', 'is_notification_mailbox', 'owner_user_id', 'sync_level', 'provider')
    def _check_owner_required(self):
        """Ensure an owner is set where the provider actually needs one.

        A personal mailbox has one by construction (`_compute_mailbox_type`),
        so only the notification mailbox and the reading shared mailbox can
        lack one.
        """
        for record in self:
            provider = record._get_client().provider_label()
            if record.is_notification_mailbox and not record.owner_user_id:
                raise ValidationError(_(
                    'Notification mailbox requires an Owner. '
                    'Please select a user with %s connected.',
                    provider,
                ))
            # A shared mailbox needs an owner only where reading it means
            # borrowing a person's delegated token. On Gmail the shared address
            # is its own Workspace account, so there is nobody to borrow from and
            # demanding an owner would make the mailbox unconfigurable.
            if (record.mailbox_type == 'shared' and
                    record._syncs_more_than_replies() and
                    not record.owner_user_id and
                    record._get_client().supports_shared_mailbox):
                raise ValidationError(_(
                    'Shared mailbox with sync enabled requires an Owner. '
                    'The Owner\'s %s account will be used to read emails.'
                ) % provider)

    @api.constrains('provider', 'mailbox_type')
    def _check_provider_supports_mailbox_type(self):
        """Providers differ in what they can service.

        Microsoft 365 has shared mailboxes (send-as with your own token);
        a provider without them must reject that configuration up front rather
        than failing at send time.
        """
        for record in self:
            record._get_client().check_mailbox_supported(record.mailbox_type)

    @api.constrains('is_notification_mailbox', 'owner_user_id', 'provider')
    def _check_notification_owner_is_connected(self):
        """On a consent-screen provider, the notification mailbox's owner has to
        have signed in — it sends with their grant and nothing else.

        This is where "has anybody connected yet?" belongs. It used to be a
        numbered setup step of its own, which asked the question in the
        abstract, in another screen, before there was anything to send. Here it
        is asked of the one mailbox that cannot do its job without an answer, at
        the moment somebody ticks the box.

        Only where the provider uses OAuth. On IMAP the credentials belong to
        the address rather than to a person, so the owner's own connection says
        nothing — asking it there would be the "is this user connected" mistake
        wearing a new hat, and would make the mailbox impossible to create
        before its account exists.

        Only on write of these fields, too: an owner who disconnects later must
        not block every unrelated edit. That case surfaces where it belongs —
        the phase reports `setup` again, because the mailbox can no longer send.
        """
        for record in self:
            if not record.is_notification_mailbox:
                continue
            if not record._get_client().uses_oauth:
                continue
            if not record.owner_user_id.x_pan_mail_connected:
                raise ValidationError(_(
                    'The notification mailbox sends with its owner\'s sign-in, and '
                    '%(owner)s has not signed in yet. Sign in under Settings → Mail Pro '
                    '→ Email Provider (or My Preferences → Mail Pro), then save again.',
                    owner=record.owner_user_id.name or _('nobody'),
                ))

    @api.constrains('is_notification_mailbox')
    def _check_single_notification_mailbox(self):
        """Ensure only one notification mailbox exists."""
        for record in self:
            if record.is_notification_mailbox:
                existing = self.search([
                    ('is_notification_mailbox', '=', True),
                    ('id', '!=', record.id),
                    ('active', '=', True),
                ], limit=1)
                if existing:
                    raise ValidationError(_(
                        'Only one active Notification mailbox is allowed. '
                        'Existing notification mailbox: %s'
                    ) % existing.email)

    @api.constrains('email', 'sync_level')
    def _check_internal_domains_configured(self):
        """No mailbox at all before the internal domains exist.

        This is the gate, not the filter. The filter (`should_skip`) used to be
        the only line of defence and it failed open on an empty domain list, so
        a database that was never configured synced every internal email into
        Odoo. Blocking the *configuration* is what makes that unrepeatable; the
        runtime check in `_process_mailbox` only catches a list emptied later.

        It guards every mailbox rather than only the syncing ones, because a
        mailbox is the moment Mail Pro takes over the company's mail: the SMTP
        takeover fires here, sending starts here, and a database that gets this
        far without knowing its own domains is one switch away from copying
        internal mail into Odoo. Gating only the switch left the setting reading
        as an option belonging to sync, which is what it looked like at one
        customer right up until it mattered.
        """
        gate = self.env['pan.mail.domain'].configuration_error()
        if gate:
            raise ValidationError(gate)

    @api.constrains('sync_level')
    def _check_notification_mailbox_for_sync(self):
        """Ensure system email has a mailbox to leave from before any sync is
        switched on: the ticked one, or an administrator's own while none is
        (`mail.mail._notification_mailbox`, #509)."""
        for record in self:
            if record._syncs_more_than_replies() and not record.is_notification_mailbox:
                if not self.env['mail.mail']._notification_mailbox():
                    raise ValidationError(_(
                        'A mailbox for system email is required before a mailbox can '
                        'sync. Connect your own mailbox, or tick "Notification '
                        'Mailbox" on the mailbox that should send system email.'
                    ))

    @api.constrains('route_to_team', 'alias_id')
    def _check_alias_required_for_team_routing(self):
        """Ensure alias is set when route_to_team is enabled."""
        for record in self:
            if record.route_to_team and not record.alias_id:
                raise ValidationError(_(
                    'A Team must be selected when "Route to Team" is enabled.'
                ))
