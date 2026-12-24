# -*- coding: utf-8 -*-
"""The setup page: one card of rows (#508, docs/plans/setup-flow.md).

Three rows in the order of the work: Pantalytics Account, Email Provider,
Mailboxes. The internal domains are a row of the Email Provider level. Each reports whether the next step can succeed,
not whether somebody filled in a field: a mailbox whose sign-in expired is
not a working mailbox.

A row is a label, a grey value and a chevron, and the whole row is the click
(`mailpro_rows`, `action_open_row`). Nothing is typed or done on this page:
the row opens the page where the action is. The one exception is the
Pantalytics account before it is connected, whose row starts the pairing
itself, because there is no page to open yet.

During the first set-up nothing is red: the first row not done says "Set Up"
in the link colour, and a row appears only once the step before it was
reached. After set-up (a mailbox exists) a row that broke carries Odoo's red
count in place of its value, and nothing under its label: what broke is
on the page the row opens.

The notification mailbox is not a row here: it is a setting on the
mailbox page.
Step 1 is the Pantalytics account (`pan_mail_license.py`); the phase the
other answers add up to lives in `pan_mail_setup.py`.
"""
import json
import logging

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from .neutralization import database_is_copy
from .pan_mail_license import BROKEN_STATUSES, IMPROVE_REFUSED_PARAM, STATUS_SELECTION
from .pan_mail_provider import PROVIDER_STATUS_SELECTION, notification_state, settle_set_up
from .pan_mail_setup import FIRST_RUN_STEPS

_logger = logging.getLogger(__name__)


def _counted(count, one, many):
    """A count as the answer on a checklist line: "1 domain", "3 domains"."""
    return one if count == 1 else many % count


def _own_key_live(link):
    """A key Mail Pro paired itself, which the platform has not refused: the
    running path for a database paired that way, until pan_apps connects."""
    return bool(link) and bool(link.sudo().key_encrypted) and not link.pairing_expired() \
        and link.status not in ('not_connected', 'pending', 'invalid', 'revoked')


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
    # How many mailboxes broke after set-up: stopped, or refused by the
    # provider. The red count on the Mailboxes row; the detail is on the
    # list it opens.
    x_mailboxes_broken = fields.Integer(compute='_compute_setup_status')
    # Whether any mailbox works: not stopped, and holding credentials that
    # reach its provider (`pan.mail.setup._mailboxes_dot`).
    x_mailboxes_working = fields.Boolean(compute='_compute_setup_status')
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
        help='Applies to this Odoo instance only.',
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
        apps = self.env['pan.apps.link'].current()
        expired = bool(link) and link.pairing_expired()
        if self.env['pan.mail.license']._pan_apps_connected() or _own_key_live(link):
            # pan_apps is the connection (decision 2026-12-10); a database
            # paired through Mail Pro's own Connect keeps its key running
            # until pan_apps connects.
            state = 'connected'
        elif apps.status == 'pending' or (link.status == 'pending' and not expired):
            state = 'pending'
        else:
            state = 'not_connected'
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
        # pan_apps' Connect: the one connection to Pantalytics.
        return self.env['pan.mail.license'].action_open_pan_apps()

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
        """What the card reads, asked once per page load.

        Every mailbox is looked at once here: which stopped, which the
        provider refused, and whether one works. The card used to ask
        `pan.mail.setup` three times over (the alert, the broken set and
        the dot), each a scan of every mailbox and its access rows. The
        provider and the mailboxes are read from their own tables: neither
        is edited on this page, so there is nothing of theirs on screen
        but not saved.
        """
        Setup = self.env['pan.mail.setup']
        mailboxes = self.env['pan.mail.mailbox'].sudo().search([])
        if database_is_copy(self.env):
            # A copy (docs/plans/staging.md): production's mailboxes, none
            # of them red, because their health is production's and no
            # credential survives the copy.
            stopped = refused = mailboxes.browse()
            working = bool(mailboxes)
        else:
            stopped = mailboxes.filtered(lambda m: m.state == 'error')
            running = mailboxes - stopped
            refused = running.filtered(
                lambda m: (m._access_problem() or (None,))[0] == 'error')
            working = any(m._has_working_credentials() for m in running - refused)
        access_state, access_msg = Setup.notification_mailbox_verified()
        notification = self.env['mail.mail']._notification_mailbox()
        # The notification mailbox is a mailbox's switch, so what is wrong
        # with it counts on the Mailboxes row: it broke (and is not already
        # counted as stopped or refused), or nothing is ticked and mail
        # waits that the stand-in may not send (#509).
        notification_trouble = 0
        if notification and not database_is_copy(self.env):
            broken = notification_state(self.env, access_state)[1]
            if broken and notification not in (stopped | refused):
                notification_trouble = 1
            elif not notification.is_notification_mailbox and Setup.fallback_holds_mail():
                notification_trouble = 1
        notification_type = notification.provider_type or False
        notification_done = Setup.notification_mailbox_usable()
        active_provider = self.env['pan.mail.provider'].current()
        summary = _counted(len(mailboxes), _('1 mailbox'), _('%s mailboxes'))
        on_own_app = active_provider.provider == 'outlook' and \
            active_provider.registration == 'own'
        # Fresh, not cached: `status` reads `pan.mail.account`, which its
        # compute cannot declare, and the form reads it fresh on every load.
        active_provider.invalidate_recordset(['status', 'connected', 'credentials_set'])
        provider_status = active_provider.status or 'not_configured'

        for record in self:
            record.x_active_provider_id = active_provider
            record.x_setup_provider_done = bool(active_provider) and active_provider.credentials_set
            record.x_provider_status = provider_status
            record.x_microsoft_on_own_app = on_own_app
            record.x_setup_domains_done = bool(record.x_internal_domain_ids)
            record.x_setup_notification_done = notification_done
            record.x_notification_access_state = access_state
            record.x_notification_access_msg = access_msg
            record.x_notification_mailbox_type = notification_type
            record.x_mailboxes_summary = summary
            record.x_notification_mailbox_email = notification.email or False
            record.x_mailboxes_broken = len(stopped | refused) + notification_trouble
            record.x_mailboxes_working = working

    # -------------------------------------------------------------------------
    # The card (#508)
    # -------------------------------------------------------------------------

    # The rows read the computes above, and those read other tables; the
    # dependency is for 18's first onchange (see `_compute_is_copy`).
    @api.depends('company_id', 'x_internal_domain_ids')
    def _compute_setup_rows(self):
        done = self.env['pan.mail.setup'].first_run_done()
        for record in self:
            rows = record._setup_rows()
            group = {'rows': rows}
            if not done:
                # The first run counts its steps over the card (the Mail Pro
                # canvas, V1 to V10): the rows shown are the steps reached.
                group['title'] = _('%(step)s of %(steps)s \u00b7 Mail on your records',
                                   step=len(rows), steps=FIRST_RUN_STEPS)
            record.x_setup_rows = json.dumps({'groups': [group]})

    def _setup_rows(self):
        """The card, in the order of the work (the Mail Pro canvas, S1, S2
        and S6): Pantalytics Account, Email Provider, Mailboxes.

        A row is `key`, `label`, `value`; `tone` is `link` on the one row
        that is the next step of the first set-up, `count` is what broke
        after it, red in place of the value. No line under the label: the
        detail is on the page the row opens. While the first set-up runs
        the card shows the rows up to and including the next step, and no
        further: a row for a step nobody can take yet is a grey "None" that
        reads as missing. Once a mailbox exists (`seen`) the first set-up
        is over: every row shows, and a step that empties again is red.
        The internal domains are part of the provider's step: they are on
        its level, and the provider is done once they are answered.
        """
        self.ensure_one()
        provider = self.x_active_provider_id
        seen = bool(self.env['pan.mail.mailbox'].sudo().search_count([], limit=1))
        done = self.env['pan.mail.setup'].first_run_done()
        rows = [self._account_row(seen)]
        if self.x_license_state == 'connected' or provider or seen:
            rows.append(self._provider_row(seen))
        if (self.x_provider_status == 'connected' and self.x_setup_domains_done) or seen:
            rows.append(self._mailboxes_row(done))
        if not done:
            # Up to and including the next step. A row after it stays only
            # when its step was reached (it has a value or a count): a row
            # never leaves, but nothing reads "None".
            todo = next((index for index, row in enumerate(rows) if row.get('todo')), None)
            if todo is not None:
                rows = rows[:todo + 1] + [row for row in rows[todo + 1:] if not row.get('todo')]
        return settle_set_up(self.env, rows)

    def _account_row(self, seen):
        """`seen`: a mailbox exists, so a link that is gone was lost after
        set-up, not a step still to take."""
        row = {'key': 'account', 'label': _('Pantalytics Account')}
        if self.x_license_state != 'connected':
            if seen:
                row['count'] = 1
            else:
                row['todo'] = True
        elif self.env['pan.mail.license'].checking() \
                and not self.env['pan.mail.license'].current().valid_until:
            # Linked, the first answer not in yet: its level says when it is
            # asked again. Not red: nothing broke.
            row['value'] = _('Checking')
        elif self.x_license_status in BROKEN_STATUSES \
                or self.x_license_sync_blocked or self.x_license_mail_paused:
            row['count'] = 1
        elif self.x_is_copy:
            # A copy says so here and nowhere above the card (V11).
            row['value'] = _('Staging')
        else:
            row['value'] = self.x_license_workspace_name or _('Connected')
        return row

    def _provider_row(self, seen):
        """The level's own red counts, added up (`level_count`): Sign In
        Again, an own app that broke, emptied internal domains. With none,
        its name once signed in and the domains answered, and Set Up
        before that. Nothing red
        before the first mailbox: that is still the first set-up."""
        row = {'key': 'provider', 'label': _('Email Provider')}
        provider = self.x_active_provider_id
        count = provider.level_count() if provider and seen else 0
        if count:
            row['count'] = count
        elif self.x_provider_status == 'connected' and not seen \
                and not self.x_setup_domains_done:
            # Signed in, the internal domains not answered yet: still the
            # provider's step, finished on its level.
            row['todo'] = True
        elif self.x_provider_status == 'connected' or (
                self.x_is_copy and provider and (seen or provider._in_use())):
            # On a copy no sign-in survives, on purpose: the provider
            # production uses, not Sign In Again.
            row['value'] = provider.level_label()
        elif seen:
            row['count'] = 1
        else:
            row['todo'] = True
        return row

    def _mailboxes_row(self, done=True):
        """`done`: the first run is over. Until then the row is its last
        step, whatever the mailbox says: the test mail and Start Sync are on
        the admin's own mailbox, which the row opens."""
        row = {'key': 'mailboxes', 'label': _('Mailboxes')}
        if self.x_mailboxes_broken:
            row['count'] = self.x_mailboxes_broken
        elif not done:
            row['todo'] = True
        elif self.x_mailboxes_working:
            row['value'] = self.x_mailboxes_summary
        else:
            row['todo'] = True
        return row

    def action_open_row(self, key):
        """What a row of the card opens (`mailpro_rows`). Called on an empty
        recordset: the settings record is not saved for a click."""
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only administrators can open the Mail Pro '
                                'settings.'))
        if key == 'account':
            return self._open_account_row()
        if key == 'provider':
            return self.env['pan.mail.provider'].action_open_current()
        if key == 'mailboxes':
            first = self.env['pan.mail.setup'].first_run_mailbox()
            action = self.env['ir.actions.act_window']._for_xml_id(
                'pan_mail_pro.action_pan_mail_mailbox')
            if first:
                # The first run proves mail on the admin's own mailbox (V12).
                action.update({'res_id': first.id, 'view_mode': 'form',
                               'views': [(False, 'form')]})
            return action
        return False

    def _open_account_row(self):
        """pan_apps is the connection (decision 2026-12-10). Connected
        (through pan_apps, or through a key Mail Pro paired before): the
        account page, Mail Pro's plan and usage, whose Connection row is
        pan_apps'. pan_apps waiting for approval: the key is collected if it
        was approved, else its approval page opens again. Otherwise pan_apps'
        Connect. Mail Pro's own pairing is offered nowhere; one already
        pending is still collected here."""
        License = self.env['pan.mail.license']
        link = License.current()
        apps = self.env['pan.apps.link'].current()
        if License._pan_apps_connected() or _own_key_live(link):
            return License.action_open_account()
        if apps.status == 'pending':
            apps.action_check_approval()
            if apps.status == 'pending' and apps.verify_url:
                return {'type': 'ir.actions.act_url', 'url': apps.verify_url, 'target': 'self'}
            return {'type': 'ir.actions.client', 'tag': 'reload'}
        if link.status == 'pending' and not link.pairing_expired():
            link.collect_on_return()
            if link.status == 'pending' and link.verify_url:
                return {'type': 'ir.actions.act_url', 'url': link.verify_url, 'target': 'self'}
            return {'type': 'ir.actions.client', 'tag': 'reload'}
        return License.action_open_pan_apps()
