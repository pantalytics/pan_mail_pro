# -*- coding: utf-8 -*-
"""The two phases of the module's life.

Mail Pro is either being **set up** or **syncing**. There is nothing in
between, and no half-configured state that carries mail "as far as it can":
that was the shape that let a database sync incoming mail before anyone had
answered which domains are internal.

Three things have to be true:

2. provider   — a provider is chosen and its application credentials are
                complete, which is one answer: half a provider is no provider
3. domains    — which domains are ours, so colleagues can be told from
                customers (there is no opt-out; see ARCHITECTURE.md §9.12)
4. mailboxes  — a mailbox system mail goes out from, able to send: the one
                ticked, or an administrator's own while none is (#509; on
                the settings page that is step 5, the notification mailbox;
                see "The dots" below)

They are numbered from 2 because step 1 on the settings page is the
Pantalytics account, and that one is not in this tuple on purpose: it is a
gate of its own (`pan.mail.license.sync_allowed()`), asked by the same
callers with a refusal that names the exact state the link is in, which a
generic "step 1 is open" would hide. This model only numbers its own steps
after it, so the banner and the page agree on which step is which.

Two questions used to be steps and are not. "Are the credentials filled in" is
not separate from "which provider": a provider without its registration cannot
do anything, so they are one answer. And "is anybody connected" is a property
of the notification mailbox — it needs an owner who has signed in, or it cannot
send — so step 3 already answers it, and the mailbox says so at the moment
somebody ticks the box.

All three are mandatory. Until the last one is answered the phase is `setup`,
incoming sync does not run, and internal notifications queue with a readable
reason instead of being cancelled. The moment it is answered the phase is
`syncing` and nothing here has an opinion any more.

**The answers are about the database, not about you.** "Connected" means some
account on the selected provider is connected — not necessarily the admin
reading the settings page. A second admin opening that page must not be told
the product is unconfigured because *they* have not signed in yet; the settings
page keeps its own user-scoped question for the Connect button, and asks this
model for the phase.

Order is the contract, and it is why the domains come before the mailboxes even
though a reader would name them the other way round: a mailbox refuses to be
created while the domains are unanswered, and meeting that as a validation
error after the fact is worse than being asked in order.
"""
import json
import logging
from datetime import timedelta

from odoo import _, api, models
from odoo.exceptions import AccessError, UserError

from .pan_mail_domain import PUBLIC_MAIL_DOMAINS, address_domain

_logger = logging.getLogger(__name__)

# Start Sync was pressed: the first run is over (`first_run_done`).
FIRST_RUN_DONE_PARAM = 'pan_mail_pro.first_run_done'
# The internal domains proposed from the sign-in, not saved yet: JSON,
# `[[domain, on], ...]` (`proposed_domains`).
PROPOSED_DOMAINS_PARAM = 'pan_mail_pro.proposed_domains'
# The card's rows, and so the first run's steps: Pantalytics Account, Email
# Provider, Mailboxes.
FIRST_RUN_STEPS = 3
# Where a copy's test mail can be read: the host's catcher (MailHog,
# Mailpit). No host says, so a parameter names it; without it there is no
# Open Test Inbox row.
TEST_INBOX_URL_PARAM = 'pan_mail_pro.test_inbox_url'
# How long the test mail's reply is waited for before No Reply Yet.
REPLY_WAIT = timedelta(minutes=10)

PHASE_SETUP = 'setup'
PHASE_SYNCING = 'syncing'

# Step 1 on the settings page: the Pantalytics account. Not in STEPS (see the
# module docstring); the three below are numbered after it.
ACCOUNT_STEP = 1

# The three, in the order they have to be answered. This tuple is the order:
# the settings page numbers its sections from it, and a step that moves changes
# what the steps after it may assume.
STEPS = (
    ('provider', 'Email provider'),
    ('domains', 'Internal domains'),
    ('mailboxes', 'A mailbox for system email'),
)

# Where each of the three sits on the settings page, which has five steps
# (#415): step 4 there is "a mailbox that works", a dot and not a gate, so
# the notification mailbox is step 5. The banner names the page's number.
PAGE_NUMBER = {'provider': 2, 'domains': 3, 'mailboxes': 5}
PAGE_STEPS = 5


class PanMailSetup(models.AbstractModel):
    _name = 'pan.mail.setup'
    _description = 'Mail Pro Setup Phase'

    # -------------------------------------------------------------------------
    # The answers
    # -------------------------------------------------------------------------

    @api.model
    def answers(self, provider=None):
        """The three answers as the database has them.

        `provider` overrides which provider is judged, for a caller that wants
        to ask about one before it is the row (a test, mainly — the settings
        page no longer edits credentials in place, so it never needs this any
        more than the other two steps do).
        """
        if provider is None:
            provider = self.env['pan.mail.provider'].current().provider or False
        return {
            'provider': bool(provider) and self.credentials_set(provider),
            'domains': self.env['pan.mail.domain'].is_configured(),
            'mailboxes': self.notification_mailbox_usable(),
        }

    @api.model
    def credentials_set(self, provider):
        """Is there an application registration for this provider?

        Delegates to the provider's own row — `pan.mail.provider` is where
        "outlook needs a tenant, gmail does not, imap needs neither" is decided
        now, and this asks it rather than repeating the rule. Calls the row's
        method directly rather than reading its `credentials_set` field: the
        field is cached like any compute, and IMAP's answer depends on
        `pan.mail.account` rows the field has no way to know changed. This is
        asked at the moment it matters, same as before this model existed, so
        it has to be right even inside a transaction that just created one.
        """
        if not provider:
            return False
        row = self.env['pan.mail.provider'].sudo().search(
            [('provider', '=', provider)], limit=1)
        return bool(row) and row._credentials_present()

    @api.model
    def provider_is_connected(self, provider):
        """Can this database reach the provider at all?"""
        if not provider:
            return False
        return any(self._provider_accounts(provider).mapped('connected'))

    @api.model
    def notification_mailbox_usable(self):
        """Not "does the record exist" — does it hold credentials to send with?

        This is the phase's question, and it stays the credentials one on
        purpose: the verified answer below can only be known after a probe
        and a send, and a phase that waited for those would stop every
        existing database's sync at the upgrade until both had happened.
        An administrator's own mailbox standing in (#509) is usable here:
        it sends the system email. What it may not send waits, and that is
        `fallback_holds_mail`'s red count, not a phase that stops the sync.
        """
        mailbox = self.env['mail.mail']._notification_mailbox()
        return bool(mailbox) and mailbox._has_working_credentials()

    @api.model
    def fallback_holds_mail(self):
        """No mailbox ticked, an administrator's sends meanwhile (#509), and
        mail waits that only a ticked one may send: the count on the Email
        Provider level's Notification Mailbox row. Read on every Settings
        render, so it counts the held reason in one query and routes nothing
        (`_waiting_for_notification_mailbox_count`)."""
        Mail = self.env['mail.mail']
        if Mail._flagged_notification_mailbox() or not Mail._admin_notification_mailbox():
            return 0
        return Mail._waiting_for_notification_mailbox_count()

    @api.model
    def notification_mailbox_verified(self):
        """Has the owner's sign-in been seen to read *and* send from it?

        What the checklist's dot on step 5 reads (`pan.mail.mailbox.access`).
        Returns ('ok' | 'open' | 'broken', sentence): `ok` when both answers
        are yes, `broken` with the provider's sentence when either is no,
        `open` with what is still to happen otherwise -- "not yet sent from"
        on Microsoft and SMTP, where only a send proves Send As, so the dot
        turns green on the first system email.
        """
        mailbox = self.env['mail.mail']._notification_mailbox()
        if not mailbox or not mailbox._has_working_credentials():
            return 'open', ''
        problem = mailbox._access_problem()
        if problem and problem[0] == 'error':
            return 'broken', problem[1]
        account = mailbox._get_client().resolve_receiving_account(mailbox)
        row = self.env['pan.mail.mailbox.access'].for_pair(mailbox, account)
        if row and row.can_read == 'yes' and row.can_send == 'yes':
            return 'ok', ''
        if row and row.can_read == 'no':
            # Checked, and refused: never "not checked yet".
            return 'broken', row.error or _('The sign-in cannot read this mailbox.')
        if row and row.can_read == 'yes':
            return 'open', _('Not sent from yet')
        return 'open', _('Not checked yet')

    @api.model
    def _provider_accounts(self, provider):
        return self.env['pan.mail.account'].sudo().with_context(
            active_test=False).search([('provider', '=', provider)])

    # -------------------------------------------------------------------------
    # The phase
    # -------------------------------------------------------------------------

    @api.model
    def blocking_step(self, answers=None):
        """The first unanswered step as (index, code, label), or None.

        The index is the number on the settings page, where the Pantalytics
        account is step 1, so the first step here is 2 (`PAGE_NUMBER`).
        """
        if answers is None:
            answers = self.answers()
        for code, label in STEPS:
            if not answers.get(code):
                if code == 'mailboxes' and self._sender_signed_out_since():
                    continue
                return PAGE_NUMBER[code], code, label
        return None

    @api.model
    def _sender_signed_out_since(self):
        """Is the last step open only because a sign-in expired after set-up?

        The step holds the sync back until the internal domains are answered
        and system email has a way out. A sign-in that expires later undoes
        neither: that mailbox is red with its fix and the mail it should send
        fails with its own reason, while stopping everybody else's sync said
        nothing more and lost them a day. Only where there *is* a mailbox for
        system email: with none at all the step was never answered, or was
        taken back. The provider and the domains have no such exception.
        """
        return self.first_run_done() and bool(self.env['mail.mail']._notification_mailbox())

    @api.model
    def phase(self, answers=None):
        return PHASE_SETUP if self.blocking_step(answers) else PHASE_SYNCING

    @api.model
    def is_ready(self, answers=None):
        """True once all three are answered, and it stays true when the sign-in
        of the notification mailbox expires after the first run
        (`_sender_signed_out_since`). Everything that carries mail asks this
        rather than checking a field of its own."""
        return self.phase(answers) == PHASE_SYNCING

    @api.model
    def blocking_step_label(self, answers=None):
        """One line for a banner: which step is holding setup up."""
        blocking = self.blocking_step(answers)
        if not blocking:
            return ''
        index, _code, label = blocking
        return _('Step %(index)s of %(total)s — %(label)s',
                 index=index, total=PAGE_STEPS, label=label)

    # -------------------------------------------------------------------------
    # Answers proposed instead of asked
    # -------------------------------------------------------------------------
    #
    # Steps 3 and 5 are questions the first sign-in already answers: the domain
    # the provider just verified is the company's, and the mailbox the admin
    # just connected can send. Proposed, never imposed: both only fill an empty
    # answer, and both are one Change away on the settings page
    # (docs/plans/onboarding-flow.md, "Fewer decisions").

    @api.model
    def propose_internal_domain(self, user, email):
        """The signed-in address's domain as the first internal domain.

        Only while the list is empty, only for a mailbox manager (the list is
        theirs to keep, `pan.mail.domain.set_domains`), and never a public mail
        domain: marking gmail.com internal would silently stop syncing every
        customer on Gmail. Nothing else is derived here, on purpose: the
        provider vouched for this one address, while alias domains and other
        users' addresses mean something else (ARCHITECTURE.md §9.12). A
        company's second domain is added by hand, on the same line.
        """
        Domain = self.env['pan.mail.domain'].sudo()
        if Domain.is_configured():
            return Domain.browse()
        if not user.has_group('pan_mail_pro.group_mail_mailbox_manager'):
            return Domain.browse()
        names = [n for n in Domain._parse(email) if n not in PUBLIC_MAIL_DOMAINS]
        if not names:
            return Domain.browse()
        _logger.info('[OAuth] Proposed %s as the internal domain', names[0])
        return Domain.create({'name': names[0]})

    @api.model
    def add_new_provider_domain(self, user, email):
        """The signed-in address's domain, added to a list made for another
        provider. Returns the domain it added, or ''.

        The list survives a change of provider: after a move from Microsoft to
        Google it still held the Microsoft tenant's domains only, the new one
        was missing and nothing said so, and mail between colleagues on it
        would have come in (15 Dec). Only adds, and only where the list
        cannot have been about this provider: no sign-in on the current one
        is on a listed domain. So a domain the admin left off stays off, and
        an outsider's own address next to the company's adds nothing. A
        manager's sign-in only, never a public mail domain or the Odoo host,
        for the reasons `propose_internal_domain` gives.
        """
        Domain = self.env['pan.mail.domain'].sudo()
        listed = set(Domain.get_domains())
        if not listed or not user.has_group('pan_mail_pro.group_mail_mailbox_manager'):
            return ''
        provider = self.env['pan.mail.provider'].current().provider
        signed_in = self._provider_accounts(provider).filtered('connected').mapped('email')
        if any(Domain.is_internal(address, domains=listed) for address in signed_in):
            return ''
        names = [name for name in Domain._parse(email)
                 if name not in listed and name not in PUBLIC_MAIL_DOMAINS
                 and not Domain._is_hosting_domain(name)]
        if not names:
            return ''
        Domain.create({'name': names[0]})
        _logger.info('[OAuth] Added %s to the internal domains', names[0])
        return names[0]

    @api.model
    def propose_notification_mailbox(self, user, email):
        """The admin's own mailbox as the one system mail goes out from.

        Only while no mailbox has the job and only for a mailbox manager: a
        plain user's sign-in must not decide where everybody's password resets
        come from. The mailbox's own constraints still apply (an owner who
        signed in, one notification mailbox), so a proposal that would break
        one is not made rather than forced.
        """
        Mailbox = self.env['pan.mail.mailbox'].sudo()
        if not user.has_group('pan_mail_pro.group_mail_mailbox_manager'):
            return Mailbox.browse()
        if Mailbox.search_count([('is_notification_mailbox', '=', True)], limit=1):
            return Mailbox.browse()
        mailbox = Mailbox.search(
            [('owner_user_id', '=', user.id)] + address_domain('email', email), limit=1)
        if not mailbox:
            return Mailbox.browse()
        mailbox.is_notification_mailbox = True
        _logger.info('[OAuth] Proposed %s as the notification mailbox', mailbox.email)
        return mailbox

    # -------------------------------------------------------------------------
    # The first run (Setup v3, the Mail Pro canvas V1 to V18)
    #
    # From install to the first reply on a record: the card counts "1 of 3"
    # to "3 of 3" until the admin's own mailbox proved a mail out and a
    # reply back, and Start Sync ends it. No model: one parameter says it is
    # over, one holds the internal domains proposed from the sign-in, and the
    # test mail is a message on the contact it went to
    # (`pan.mail.mailbox.test_mail_message_id`).
    # -------------------------------------------------------------------------

    @api.model
    def first_run_done(self):
        """Is the first run over? Start Sync said so, or a mailbox syncs
        already: a database set up before Setup v3 never ran it, and one
        whose sync is on has nothing left to prove."""
        if self.env['ir.config_parameter'].sudo().get_param(FIRST_RUN_DONE_PARAM):
            return True
        return bool(self.env['pan.mail.mailbox'].sudo().search_count(
            [('sync_enabled', '=', True)], limit=1))

    @api.private
    @api.model
    def finish_first_run(self):
        """The first run is over, once. The personal mailboxes it held with
        their sync off (a colleague who signed in between Save Domains and
        Start Sync, or the admin's own when another mailbox ended the run)
        sync from now on: nothing else would ever switch them on."""
        ICP = self.env['ir.config_parameter'].sudo()
        if ICP.get_param(FIRST_RUN_DONE_PARAM):
            return
        ICP.set_param(FIRST_RUN_DONE_PARAM, 'True')
        held = self.env['pan.mail.mailbox'].sudo().search([
            ('sync_enabled', '=', False), ('owner_user_id', '!=', False),
            ('sync_failure_count', '=', 0)])
        if held:
            held.write({'sync_enabled': True})

    @api.model
    def first_run_mailbox(self):
        """The mailbox the first run proves mail with: the reader's own,
        while its sync is not on yet. Empty once the first run is over."""
        Mailbox = self.env['pan.mail.mailbox'].sudo()
        # A colleague's mailbox held for the run is not theirs to prove: the
        # test mail and Start Sync are a mailbox manager's.
        if self.first_run_done() or not self.env.user.has_group(
                'pan_mail_pro.group_mail_mailbox_manager'):
            return Mailbox.browse()
        own = self.env.user.x_default_mailbox_id.sudo()
        if own and not own.sync_enabled and own.owner_user_id == self.env.user:
            return own
        return Mailbox.search([('owner_user_id', '=', self.env.uid),
                               ('sync_enabled', '=', False)], limit=1)

    @api.model
    def proposed_domains(self):
        """The internal domains proposed from the sign-in, as
        `[(domain, on)]`, while none is saved yet."""
        if self.env['pan.mail.domain'].is_configured():
            return []
        raw = self.env['ir.config_parameter'].sudo().get_param(PROPOSED_DOMAINS_PARAM)
        try:
            stored = json.loads(raw or '[]')
        except ValueError:
            return []
        return [(name, bool(on)) for name, on in stored if name]

    @api.model
    def propose_internal_domains(self, user, email, tenant_domains=()):
        """The domains the provider vouched for, proposed and not saved:
        the signed-in address's own, then the tenant's verified domains
        (Microsoft names them at sign-in). Never a public mail domain nor
        the Odoo host. Only while no domain is saved, and only for a mailbox
        manager, for the reason `propose_internal_domain` gives. Saving is
        the admin's, on the Internal Domains level: the gate stays closed
        until then."""
        Domain = self.env['pan.mail.domain'].sudo()
        if Domain.is_configured():
            return []
        if not user.has_group('pan_mail_pro.group_mail_mailbox_manager'):
            return []
        host = Domain._odoo_host()
        names = []
        for raw in [email or ''] + list(tenant_domains or ()):
            for name in Domain._parse(raw):
                if name in PUBLIC_MAIL_DOMAINS or Domain._is_hosting_domain(name, host):
                    continue
                if name not in names:
                    names.append(name)
        if names:
            known = dict(self.proposed_domains())
            self._store_proposed([(name, known.get(name, True)) for name in names])
            _logger.info('[OAuth] Proposed %s as the internal domains', ', '.join(names))
        return names

    def _store_proposed(self, pairs):
        self.env['ir.config_parameter'].sudo().set_param(
            PROPOSED_DOMAINS_PARAM, json.dumps([[name, bool(on)] for name, on in pairs]))

    @api.model
    def toggle_proposed_domain(self, name):
        self._check_domains_manager()
        self._store_proposed([(domain, (not on) if domain == name else on)
                              for domain, on in self.proposed_domains()])

    def _check_domains_manager(self):
        if not self.env.su and not self.env.user.has_group(
                'pan_mail_pro.group_mail_mailbox_manager'):
            raise AccessError(_('Only a mailbox manager can change the internal domains.'))

    @api.model
    def save_proposed_domains(self):
        """Save Domains: the proposals that are on become the internal
        domains, which opens the gate, and the reader's own mailbox is made
        for the first run (`claim_first_mailbox`)."""
        self._check_domains_manager()
        wanted = [name for name, on in self.proposed_domains() if on]
        if not wanted:
            raise UserError(_('Turn on at least one domain.'))
        self.env['pan.mail.domain'].sudo().set_domains(wanted)
        self.env['ir.config_parameter'].sudo().set_param(PROPOSED_DOMAINS_PARAM, False)
        self.claim_first_mailbox(self.env.user)
        return wanted

    @api.model
    def claim_first_mailbox(self, user):
        """The reader's own mailbox, at the address they signed in with,
        made with its sync off: the first run sends its test mail from it
        and Start Sync switches it on. An address that has a mailbox already
        is left as it is. Also the notification mailbox while none is."""
        Account = self.env['pan.mail.account'].sudo()
        provider = self.env['pan.mail.provider'].current().provider
        account = Account.search([('user_id', '=', user.id), ('provider', '=', provider)],
                                 limit=1).filtered('connected')
        Mailbox = self.env['pan.mail.mailbox'].sudo()
        if not account or not account.email:
            return Mailbox.browse()
        wanted = account.email.strip().lower()
        existing = Mailbox.with_context(active_test=False).search(
            [('email', 'ilike', wanted.rpartition('@')[0] + '@')]).filtered(
            lambda mailbox: (mailbox.email or '').strip().lower() == wanted)[:1]
        if existing:
            return existing
        mailbox = Mailbox.create({
            'email': account.email,
            'provider': provider,
            'owner_user_id': user.id,
            'sync_enabled': self.first_run_done(),
            'sync_starts_on_send': not self.first_run_done(),
        })
        user.sudo().write({'x_default_mailbox_id': mailbox.id})
        self.propose_notification_mailbox(user, account.email)
        _logger.info('[Setup] Made %s for the first run', account.email)
        return mailbox

    # -------------------------------------------------------------------------
    # Something broke after setup
    # -------------------------------------------------------------------------

    @api.model
    def mailbox_alert(self):
        """One short phrase when a mailbox has stopped, or '' when none has.

        Not a phase and not a step of its own: mail still flows, one mailbox has
        stopped. It hangs off the mailboxes line of the checklist, which is the
        line that would otherwise show a green check while something is red.
        """
        broken = self._mailboxes_in_error()
        if broken:
            return _('%(count)s stopped syncing', count=len(broken))
        unreachable = self._mailboxes_refused()
        if unreachable:
            return _('%(count)s refused by the provider', count=len(unreachable))
        return ''

    @api.model
    def _mailboxes_in_error(self):
        return self.env['pan.mail.mailbox'].sudo().search([('state', '=', 'error')])

    @api.model
    def _mailboxes_refused(self):
        """The mailboxes the access table calls broken (`_access_problem`)."""
        mailboxes = self.env['pan.mail.mailbox'].sudo().search([('state', '!=', 'error')])
        return mailboxes.filtered(
            lambda m: (m._access_problem() or (None,))[0] == 'error')

    # -------------------------------------------------------------------------
    # The dots, and the end of the line
    # -------------------------------------------------------------------------
    #
    # Five answers, one word each, read by the heartbeat: `up_and_running`
    # is its `setup.done`, the moment the Pantalytics app walks the person
    # to the first mail. The settings page drew these as dots until #508;
    # its card of rows reads the same tables (`res.config.settings.
    # _setup_rows`).
    #
    # Five dots, not the phase's three answers (#415): the checklist is
    # configuration only. Step 4 is "a mailbox that works", step 5 "which one
    # sends Odoo's own email". The phase still reads `answers()`, whose
    # `mailboxes` is step 5's question, so sync starts when it always did.

    @api.model
    def step_dots(self):
        """One word per step: `ok`, `attention` (amber), `warn` (red) or `todo`.

        Keyed `account`, `provider`, `domains`, `mailboxes`, `notification`,
        in the order the page numbers them. Each rule is the one the settings page used to spell
        out in `invisible` expressions, and the docstrings of
        `res_config_settings.py` say why each colour is that colour.
        """
        return {
            'account': self._account_dot(),
            'provider': self._provider_dot(),
            'domains': 'ok' if self.env['pan.mail.domain'].is_configured() else 'todo',
            'mailboxes': self._mailboxes_dot(),
            'notification': self._notification_dot(),
        }

    @api.model
    def _account_dot(self):
        """Step 1: red once it was connected and broke, or while incoming
        is paused for want of a card; the open dot before it was connected."""
        License = self.env['pan.mail.license']
        link = License.current()
        if not link or link.status in ('not_connected', 'pending'):
            return 'todo'
        if not License.sync_allowed() or link.incoming_paused():
            return 'warn'
        return 'ok'

    @api.model
    def _provider_dot(self):
        """Step 2: the provider row's own status, amber while nobody signed
        in or while the row is still on an own Azure app (#369)."""
        provider = self.env['pan.mail.provider'].current()
        # Fresh, not cached: `status` reads `pan.mail.account`, which its
        # compute cannot declare.
        provider.invalidate_recordset(['status', 'connected', 'credentials_set'])
        status = provider.status or 'not_configured'
        on_own_app = provider.provider == 'outlook' and provider.registration == 'own'
        if on_own_app or status == 'not_connected':
            return 'attention'
        return 'ok' if status == 'connected' else 'todo'

    @api.model
    def _mailboxes_dot(self):
        """Step 4: red when a mailbox stopped or the provider refused it,
        green once one mailbox works: not archived, not stopped, and holding
        credentials that reach its provider (`_has_working_credentials`).
        A mailbox that has not synced yet counts; one that stopped does not."""
        if self.mailbox_alert():
            return 'warn'
        mailboxes = self.env['pan.mail.mailbox'].sudo().search([('state', '!=', 'error')])
        if any(mailbox._has_working_credentials() for mailbox in mailboxes):
            return 'ok'
        return 'todo'

    @api.model
    def _notification_dot(self):
        """Step 5: red when the provider refused the owner's sign-in on the
        notification mailbox, amber while a personal mailbox carries the
        system email (#387) -- an administrator's own while none is ticked
        (#509) -- green once the owner's sign-in was seen to read and send
        from a shared one. Red too while the administrator's stands in and
        mail waits that it may not send (`fallback_holds_mail`): the step
        is not done for the mail that needs it."""
        access, _sentence = self.notification_mailbox_verified()
        if access == 'broken':
            return 'warn'
        if not self.notification_mailbox_usable():
            return 'todo'
        if self.fallback_holds_mail():
            return 'warn'
        mailbox = self.env['mail.mail']._notification_mailbox()
        if not mailbox.is_notification_mailbox or mailbox.provider_type == 'personal':
            return 'attention'
        return 'ok' if access == 'ok' else 'todo'

    @api.model
    def up_and_running(self, dots=None):
        """The five steps done (#391, #415): the heartbeat's `setup.done`.

        Done is `ok`, and for the notification mailbox `attention` too: a
        personal mailbox carrying the system email works, and a shared one is
        a recommendation, not a failure (#387). Anything else blocks. It does
        not wait for the first mail: that is an onboarding moment, and the
        Pantalytics app walks the person to it once the heartbeat says
        `setup.done` (`pan.mail.license._setup_report`). Not sticky either.
        """
        if dots is None:
            dots = self.step_dots()
        return all(dot == 'ok' or (step, dot) == ('notification', 'attention')
                   for step, dot in dots.items())

    @api.model
    def not_ready_error(self):
        """The message shown to whoever tried to sync too early.

        During the first run the mailbox that sends the system email can be
        there and signed out: that is said, with its address, because "still
        being set up" sends the owner of another mailbox looking at their own."""
        blocking = self.blocking_step()
        mailbox = self.env['mail.mail']._notification_mailbox()
        if blocking and blocking[1] == 'mailboxes' and mailbox:
            return _(
                'Nothing is synced while %(address)s, the mailbox that sends the '
                'system email, is signed out. Sign it in again, or pick another one '
                'under Settings → Mail Pro → Email Provider → Notification Mailbox.',
                address=mailbox.email)
        return _(
            'Mail Pro is still being set up (%(step)s). Incoming mail is not '
            'synced until every setup step is done — Settings → Mail Pro.',
            step=self.blocking_step_label(),
        )
