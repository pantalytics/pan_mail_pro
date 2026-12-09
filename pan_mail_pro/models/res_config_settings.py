# -*- coding: utf-8 -*-
"""The setup page: one card of rows (#508, docs/plans/setup-flow.md).

Four rows in the order of the work: Pantalytics Account, Email Provider,
Internal Domains, Mailboxes. Each reports whether the next step can succeed,
not whether somebody filled in a field: a mailbox whose sign-in expired is
not a working mailbox.

A row is a label, a grey value and a chevron, and the whole row is the click
(`mailpro_rows`, `action_open_row`). Nothing is typed or done on this page:
the row opens the page where the action is. The one exception is the
Pantalytics account before it is connected, whose row starts the pairing
itself, because there is no page to open yet.

During the first set-up nothing is red: the first row not done says "Set Up"
in the link colour, and a row appears only once the step before it was
reached. After set-up a row that broke carries Odoo's red count in place of
its value and one short red line under its label.

The notification mailbox is not a row here: it is a row of the Email
Provider level (`pan.mail.provider`) and a setting on the mailbox form.
Step 1 is the Pantalytics account (`pan_mail_license.py`); the phase the
other answers add up to lives in `pan_mail_setup.py`.
"""
import json
import logging

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from .mail_provider_client import get_provider_client
from .neutralization import database_is_copy
from .pan_mail_license import IMPROVE_REFUSED_PARAM, STATUS_SELECTION
from .pan_mail_provider import PROVIDER_STATUS_SELECTION

_logger = logging.getLogger(__name__)


def _counted(count, one, many):
    """A count as the answer on a checklist line: "1 domain", "3 domains"."""
    return one if count == 1 else many % count


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    # -------------------------------------------------------------------------
    # Step 2 — the provider. Credentials and status live on `pan.mail.provider`,
    # its own table; this is a read-only pointer to the in-use row.
    # -------------------------------------------------------------------------
    x_active_provider_id = fields.Many2one(
        'pan.mail.provider', string='Email provider',
        compute='_compute_setup_status', readonly=True,
    )
    x_setup_provider_done = fields.Boolean(compute='_compute_setup_status')
    # What step 2's dot and answer show: the provider row's own `status`,
    # the one its form's badge shows, read off the row and never worked out
    # a second time here. Green once somebody signed in, amber while the
    # registration is there and nobody has, the open dot before that. The
    # phase is not this: it reads the credentials (`x_setup_provider_done`,
    # `pan.mail.setup.answers`), so sync is not held up for a sign-in.
    x_provider_status = fields.Selection(
        PROVIDER_STATUS_SELECTION, compute='_compute_setup_status')
    # What the open step says, and whether its arrow points at the accounts
    # list rather than the provider form: IMAP/SMTP has no registration, its
    # first step is done when the first account exists.
    x_setup_provider_todo = fields.Char(compute='_compute_setup_status')
    x_setup_provider_needs_account = fields.Boolean(compute='_compute_setup_status')
    # The move off an own Azure app registration (§9.20), as step 2 reports
    # it: amber and one line while the row is on its own app. The move itself
    # is on the provider form behind the arrow. Accounts still refreshing
    # through the old app after the move are each mailbox's status and their
    # person's nudge, not this step's (#369).
    x_microsoft_on_own_app = fields.Boolean(compute='_compute_setup_status')

    # -------------------------------------------------------------------------
    # Step 3 — internal domains
    #
    # The one setting whose absence leaks data, so it is a gate rather than a
    # preference: incoming sync cannot be switched on until it is answered, one
    # way or the other. See pan_mail_domain.py.
    # -------------------------------------------------------------------------
    x_internal_domain_ids = fields.Many2many(
        'pan.mail.domain',
        string='Internal domains',
        help='Your own email domains. Email between them stays out of Odoo.',
    )
    # The count, not the list: "3 domains". What can be suggested is on the
    # Internal domains list the arrow opens (`pan.mail.domain.action_add_suggested`).
    x_internal_domains_summary = fields.Char(compute='_compute_internal_domains_status')

    # -------------------------------------------------------------------------
    # Step 4, the mailboxes. Done when one of them works (`pan.mail.setup.
    # _mailboxes_dot`); the answer is how many there are.
    # Step 5, the notification mailbox, the one Odoo's own email goes out
    # from. Done when one is ticked and can send, or while none is, when an
    # administrator's own mailbox can (#509); the answer is its address.
    # -------------------------------------------------------------------------
    x_mailboxes_summary = fields.Char(compute='_compute_setup_status')
    x_notification_mailbox_email = fields.Char(compute='_compute_setup_status')

    # -------------------------------------------------------------------------
    # Checklist state
    # -------------------------------------------------------------------------
    # A mailbox that stopped, in one sentence, on the mailboxes line of the
    # checklist. Empty when nothing is wrong.
    x_mailboxes_alert = fields.Char(compute='_compute_setup_status')
    x_setup_domains_done = fields.Boolean(compute='_compute_setup_status')
    x_setup_notification_done = fields.Boolean(compute='_compute_setup_status')
    # Whether the notification mailbox's owner has been *seen* to read and
    # send from it (`pan.mail.setup.notification_mailbox_verified`). The dot
    # on step 5 reads this; the phase reads the credentials answer above.
    x_notification_access_state = fields.Selection(
        [('ok', 'Verified'), ('open', 'Not yet'), ('broken', 'Refused')],
        compute='_compute_setup_status')
    x_notification_access_msg = fields.Char(compute='_compute_setup_status')
    # The notification mailbox's own Type (`provider_type`, what the provider
    # says it is, the owner rule until it has), read off the row (#387). Not
    # `mailbox_type`: the sending policy makes every notification mailbox
    # personal.
    # Personal is amber on step 5: password resets and follower mail go out
    # from a person's address, and their replies land in that person's inbox.
    # A shared mailbox carrying the flag turns it green.
    x_notification_mailbox_type = fields.Selection(
        [('personal', 'Personal'), ('shared', 'Shared')], compute='_compute_setup_status')

    # -------------------------------------------------------------------------
    # Step 1 — the Pantalytics account, see pan_mail_license.py. Done when the
    # link is entitled; a link that lapsed or was revoked is the red dot, not
    # the open one: it was answered and then broke, like a stopped mailbox.
    # -------------------------------------------------------------------------
    x_setup_account_done = fields.Boolean(compute='_compute_license')
    x_license_state = fields.Selection([
        ('not_connected', 'Not Connected'),
        ('pending', 'Pending'),
        ('connected', 'Connected'),
    ], compute='_compute_license')
    x_license_status = fields.Selection(
        STATUS_SELECTION, string='Status', compute='_compute_license')
    # The code expired unapproved: step 1 is back to Connect, with one line
    # on why (#456).
    x_license_pairing_expired = fields.Boolean(compute='_compute_license')
    x_license_user_code = fields.Char(string='Code', compute='_compute_license')
    x_license_verify_url = fields.Char(string='Approve at', compute='_compute_license')
    x_license_last_error = fields.Char(compute='_compute_license')
    x_license_sync_blocked = fields.Boolean(compute='_compute_license')
    # Connected, and the month's included mails are used with no card on the
    # workspace: step 1 stays done (steps 2 to 5 keep working, sending too)
    # and says what to do. pan_mail_license.incoming_paused().
    x_license_mail_paused = fields.Boolean(compute='_compute_license')
    x_license_mail_paused_msg = fields.Char(compute='_compute_license')
    # The Pantalytics workspace this Odoo is connected to, as the signed
    # answer names it (`pan.mail.license.workspace_name`, #418): step 1's
    # answer while it is done. Empty reads "Connected", as before.
    x_license_workspace_name = fields.Char(compute='_compute_license')

    # Help improve Mail Pro, as the Pantalytics workspace decided it. This
    # page can only say no: the yes lives where the contract was signed.
    x_improve_on = fields.Boolean(compute='_compute_license')
    x_improve_refused = fields.Boolean(
        config_parameter=IMPROVE_REFUSED_PARAM,
        help='Send nothing from this Odoo, whatever the workspace chose.',
    )
    # The toggle on the page. It reads the positive way round, so what is
    # stored is its inverse: off here is the refusal.
    x_improve = fields.Boolean(
        string='Help improve Mail Pro',
        compute='_compute_improve', inverse='_inverse_improve',
    )

    # -------------------------------------------------------------------------
    # The card (#508): the four rows the page draws, as JSON for the
    # `mailpro_rows` widget. Decided here from the computes above, so a test
    # reads the same answers the screen draws.
    # -------------------------------------------------------------------------
    x_setup_rows = fields.Text(compute='_compute_setup_rows')

    # -------------------------------------------------------------------------
    # A copy (pan_mail_pro#379): one line above the checklist, no switch. The
    # copy is detected, never declared, the way `neutralization.py` does it.
    # -------------------------------------------------------------------------
    x_is_copy = fields.Boolean(compute='_compute_is_copy')

    @api.depends('company_id')
    def _compute_is_copy(self):
        is_copy = database_is_copy(self.env)
        for record in self:
            record.x_is_copy = is_copy

    def get_values(self):
        """Seed the domains tag field from the stored rows.

        `res.config.settings` is transient — a Many2many field is not filled in
        by `default_get()` the way a `config_parameter=` field would be, so it
        has to be read here explicitly.
        """
        res = super().get_values()
        res['x_internal_domain_ids'] = [
            (6, 0, self.env['pan.mail.domain'].sudo().search([]).ids)]
        return res

    # -------------------------------------------------------------------------
    # Pantalytics account
    # -------------------------------------------------------------------------

    @api.depends('company_id')
    def _compute_license(self):
        link = self.env['pan.mail.license'].current()
        expired = bool(link) and link.pairing_expired()
        if not link or link.status == 'not_connected' or expired:
            state = 'not_connected'
        elif link.status == 'pending':
            state = 'pending'
        else:
            state = 'connected'
        blocked = not self.env['pan.mail.license'].sync_allowed()
        paused = state == 'connected' and not blocked and link.incoming_paused()
        paused_msg = link.incoming_paused_message() if paused else False
        workspace = link.workspace_name() if link else ''
        for record in self:
            record.x_license_mail_paused = paused
            record.x_license_mail_paused_msg = paused_msg
            record.x_license_workspace_name = workspace or False
            record.x_license_sync_blocked = blocked
            record.x_license_state = state
            record.x_license_pairing_expired = expired
            record.x_setup_account_done = state == 'connected' and not blocked
            record.x_license_status = link.status or 'not_connected'
            record.x_license_user_code = link.user_code
            record.x_license_verify_url = link.verify_url
            record.x_license_last_error = link.last_error
            record.x_improve_on = bool(
                link.improve and link.improve_host and link.improve_token)

    @api.depends('x_improve_on', 'x_improve_refused')
    def _compute_improve(self):
        for record in self:
            record.x_improve = record.x_improve_on and not record.x_improve_refused

    def _inverse_improve(self):
        for record in self:
            record.x_improve_refused = not record.x_improve

    def action_license_connect(self):
        # The approval page in this tab, and back to Settings after Approve
        # (the Referer of this call is what `_remember_back` keeps).
        return self.env['pan.mail.license'].action_connect_open()

    def action_license_check(self):
        return self.env['pan.mail.license'].current().action_check_approval()

    def action_license_disconnect(self):
        link = self.env['pan.mail.license'].current()
        if link:
            link.action_disconnect()

    def action_license_open(self):
        """The arrow on step 1: the account page."""
        return self.env['pan.mail.license'].current().action_open()

    # -------------------------------------------------------------------------
    # Email provider
    # -------------------------------------------------------------------------

    def action_open_provider(self):
        """Step 2's arrow: the provider row itself, as a form.

        The overview only reports; what to do about it (choosing one, the
        move off an own Azure app) is on the row (#369, #382). A list action
        opened from here could land on a new, unsaved form, and saving that
        one is a second provider row.
        """
        self.ensure_one()
        return self.env['pan.mail.provider'].action_open_current()

    # -------------------------------------------------------------------------
    # Internal domains
    # -------------------------------------------------------------------------

    @api.depends('x_internal_domain_ids')
    def _compute_internal_domains_status(self):
        """The list as a count, read off the record's own selection."""
        for record in self:
            record.x_internal_domains_summary = _counted(
                len(record.x_internal_domain_ids), _('1 domain'), _('%s domains'))

    # -------------------------------------------------------------------------
    # Checklist
    # -------------------------------------------------------------------------

    @api.depends('x_internal_domain_ids')
    def _compute_setup_status(self):
        """Ask `pan.mail.setup` for the phase, with the form's answers on top.

        The domains answer can change while the admin is still typing — a tag
        added but not yet saved — so the record's own selection wins for that
        one. The provider and the mailboxes are read straight from their own
        tables: neither is edited on this page any more, so there is nothing
        of theirs still "on screen but not saved".
        """
        Setup = self.env['pan.mail.setup']
        alert = Setup.mailbox_alert()
        answers = Setup.answers()
        access_state, access_msg = Setup.notification_mailbox_verified()
        notification = self.env['mail.mail']._notification_mailbox()
        notification_type = notification.provider_type or False
        active_provider = self.env['pan.mail.provider'].current()
        mailboxes = _counted(self.env['pan.mail.mailbox'].sudo().search_count([]),
                             _('1 mailbox'), _('%s mailboxes'))
        microsoft = active_provider if active_provider.provider == 'outlook' else \
            active_provider.browse()
        on_own_app = bool(microsoft) and microsoft.registration == 'own'
        # Fresh, not cached: `status` reads `pan.mail.account`, which its
        # compute cannot declare, and the form reads it fresh on every load.
        active_provider.invalidate_recordset(['status', 'connected', 'credentials_set'])
        provider_status = active_provider.status or 'not_configured'

        for record in self:
            record.x_active_provider_id = active_provider
            record.x_setup_provider_done = bool(active_provider) and active_provider.credentials_set
            record.x_provider_status = provider_status
            needs_account = bool(active_provider) and not get_provider_client(
                self.env, active_provider.provider).uses_oauth and not record.x_setup_provider_done
            record.x_setup_provider_needs_account = needs_account
            record.x_setup_provider_todo = (
                _('IMAP/SMTP: add the first account') if needs_account
                else _('Not set up yet'))
            record.x_microsoft_on_own_app = on_own_app
            record.x_setup_domains_done = bool(record.x_internal_domain_ids)
            record.x_setup_notification_done = answers['mailboxes']
            record.x_notification_access_state = access_state
            record.x_notification_access_msg = access_msg
            record.x_notification_mailbox_type = notification_type
            record.x_mailboxes_summary = mailboxes
            record.x_notification_mailbox_email = notification.email or False
            record.x_mailboxes_alert = alert

    # -------------------------------------------------------------------------
    # The card (#508)
    # -------------------------------------------------------------------------

    # The rows read the computes above, and those read other tables; the
    # dependency is for 18's first onchange (see `_compute_is_copy`).
    @api.depends('company_id', 'x_internal_domain_ids')
    def _compute_setup_rows(self):
        for record in self:
            record.x_setup_rows = json.dumps({'groups': [{'rows': record._setup_rows()}]})

    def _setup_rows(self):
        """The card, in the order of the work (docs/plans/setup-flow.md).

        A row is `key`, `label`, `value`; `tone` is `link` on the one row
        that is the next step of the first set-up, `count` and `line` are
        what broke after it. Rows appear one step at a time while the
        first set-up runs, and a row whose step was reached stays: the
        provider row once there is a provider row, the last two once
        either has something in it.
        """
        self.ensure_one()
        provider = self.x_active_provider_id
        mailboxes = self.env['pan.mail.mailbox'].sudo().search_count([])
        account = self._account_row()
        rows = [account]
        if self.x_license_state == 'connected' or provider:
            rows.append(self._provider_row(seen=bool(mailboxes)))
        if self.x_provider_status == 'connected' or self.x_setup_domains_done or mailboxes:
            rows.append(self._domains_row())
            rows.append(self._mailboxes_row())
        # "Set Up" on the first row not done, and only there.
        todo = next((row for row in rows if row.pop('todo', False)), None)
        for row in rows:
            if row is todo:
                row.update(value=_('Set Up'), tone='link')
            elif not row.get('value') and not row.get('count'):
                row['value'] = _('None')
        return rows

    def _account_row(self):
        row = {'key': 'account', 'label': _('Pantalytics Account')}
        if self.x_license_state != 'connected':
            row['todo'] = True
        elif self.x_license_status in ('invalid', 'revoked'):
            row.update(count=1, line=_('Disconnected'))
        elif self.x_license_status == 'canceled':
            row.update(count=1, line=_('No Plan'))
        elif self.x_license_sync_blocked or self.x_license_mail_paused:
            row.update(count=1, line=_('Incoming Paused'))
        else:
            row['value'] = _('Connected')
        return row

    def _provider_row(self, seen):
        """`seen`: a mailbox exists, so this provider was signed in once,
        and nobody signed in now is something that broke, not a step."""
        row = {'key': 'provider', 'label': _('Email Provider')}
        if self.x_microsoft_on_own_app:
            row.update(count=1, line=_('Sign In Again'))
        elif self.x_provider_status == 'connected':
            row['value'] = self.x_active_provider_id.level_label()
        elif seen:
            row.update(count=1, line=_('Not Signed In'))
        else:
            row['todo'] = True
        return row

    def _domains_row(self):
        row = {'key': 'domains', 'label': _('Internal Domains')}
        domains = self.x_internal_domain_ids
        if len(domains) == 1:
            row['value'] = domains.name
        elif domains:
            row['value'] = self.x_internal_domains_summary
        else:
            row['todo'] = True
        return row

    def _mailboxes_row(self):
        Setup = self.env['pan.mail.setup']
        row = {'key': 'mailboxes', 'label': _('Mailboxes')}
        if self.x_mailboxes_alert:
            broken = Setup._mailboxes_in_error() or Setup._mailboxes_refused()
            row.update(count=len(broken), line=self.x_mailboxes_alert)
        elif Setup._mailboxes_dot() == 'ok':
            row['value'] = self.x_mailboxes_summary
        else:
            row['todo'] = True
        return row

    def action_open_row(self, key):
        """What a row of the card opens (`mailpro_rows`). Called on an empty
        recordset: the settings record is not saved for a click."""
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only an administrator can open the Mail Pro settings.'))
        if key == 'account':
            return self._open_account_row()
        if key == 'provider':
            return self.env['pan.mail.provider'].action_open_current()
        if key == 'domains':
            return self.env['ir.actions.act_window']._for_xml_id(
                'pan_mail_pro.action_pan_mail_domain')
        if key == 'mailboxes':
            return self.env['ir.actions.act_window']._for_xml_id(
                'pan_mail_pro.action_pan_mail_mailbox')
        return False

    def _open_account_row(self):
        """Not connected: the pairing starts, the same call the Inbox's gate
        makes. Waiting for approval: the key is collected if it was
        approved, otherwise the approval page opens again. A key that died:
        a new pairing. Otherwise the account page, where Disconnect is."""
        License = self.env['pan.mail.license']
        link = License.current()
        expired = bool(link) and link.pairing_expired()
        if not link or expired or link.status in ('not_connected', 'invalid', 'revoked'):
            return License.action_connect_open()
        if link.status == 'pending':
            link.collect_on_return()
            if link.status == 'pending' and link.verify_url:
                return {'type': 'ir.actions.act_url', 'url': link.verify_url, 'target': 'self'}
            return {'type': 'ir.actions.client', 'tag': 'reload'}
        return link.action_open()
