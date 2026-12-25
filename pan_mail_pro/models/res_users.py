# -*- coding: utf-8 -*-
import json
import logging
from urllib.parse import urlsplit

from odoo import fields, models, api, _
from odoo.exceptions import AccessError, UserError
from odoo.http import request
from .neutralization import copy_line, database_is_copy
from .mail_provider_client import (
    PROVIDER_SELECTION,
    get_provider_client,
    oauth_redirect_uri,
)
from .pan_mail_sync_run import short_stamp

_logger = logging.getLogger(__name__)

# The Mail Pro page of Odoo's settings. The fragment is the `name` of the
# `<app>` element in `res_config_settings_views.xml`; anything else lands on
# the general settings page with no sign that a jump was intended.
SETTINGS_PATH = '/odoo/settings'
SETTINGS_URL = SETTINGS_PATH + '#pan_mail_pro'
INBOX_URL = '/odoo/action-pan_mail_pro.action_pan_mail_conversation'
# Where the sign-in in flight for this session started, so the callback lands
# back on it (#370). In the session beside the round's state, so it belongs
# to the browser that pressed the button.
SIGN_IN_BACK_KEY = 'pan_mail_back'
# The one line that screen shows once it is there: who signed in. Read and
# dropped by `ir.http.session_info` on the next page load.
SIGN_IN_NOTICE_KEY = 'pan_mail_notice'


def _referer_path():
    """The screen a button was pressed on: the path of the RPC's Referer,
    on this host only. A Referer carries no fragment, and the one fragment
    that matters is the Settings tab, so Settings is named in full."""
    httprequest = getattr(request, 'httprequest', None)
    if not httprequest or not httprequest.referrer:
        return False
    parts = urlsplit(httprequest.referrer)
    if parts.netloc != httprequest.host:
        return False
    if parts.path == SETTINGS_PATH:
        return SETTINGS_URL
    return parts.path + (f'?{parts.query}' if parts.query else '')


class ResUsers(models.Model):
    """A user's side of Mail Pro: their credentials, and where they send from.

    Credentials themselves live on `pan.mail.account`, one record per provider.
    This model used to mirror Microsoft's tokens in five unstored proxy fields
    so that callers written before accounts existed kept working; those callers
    are gone and so are the proxies. There is likewise one "connected" flag
    rather than one per provider - the question every caller actually asks is
    "can this person send mail", not "did they authorize Microsoft".
    """
    _inherit = 'res.users'

    x_pan_mail_account_ids = fields.One2many(
        'pan.mail.account',
        'user_id',
        string='Email Accounts',
        # Archived users get archived accounts; their credentials must still be
        # readable, or a stored recompute would silently report them disconnected.
        context={'active_test': False},
    )

    x_pan_mail_connected = fields.Boolean(
        string='Email Account Connected',
        compute='_compute_pan_mail_connected',
        store=True,
        help='Whether this user has a connected email account on any provider.',
    )

    # The address the provider reported at consent, which is not necessarily
    # the user's own: a person who signs in to Odoo as a colleague connects
    # whichever identity they consent with, and until this field nothing on
    # any screen said which. The account row always knew.
    x_pan_mail_connected_as = fields.Char(
        string='Connected as',
        compute='_compute_pan_mail_connected',
        store=True,
        help='The address the provider reported when this user signed in.',
    )
    # The mailbox this user sends from unless they pick another one in the
    # composer.
    x_default_mailbox_id = fields.Many2one(
        'pan.mail.mailbox',
        user_writeable=True,
        string='Default mailbox',
        help='Default sender for this user.',
    )

    # CSRF nonce for one authorization round trip. It lives here rather than on
    # the account because it is written when the flow *starts* - before the
    # account exists - and storing it there would create an empty account every
    # time somebody opened the connect page and walked away.
    x_pan_mail_oauth_state = fields.Char(
        string='OAuth State',
        groups='base.group_system',
        copy=False,
    )

    # The one mailbox setting a user owns. Everything else about a mailbox is
    # the workspace's (which address, whose credentials, which team an alias
    # routes to); how much of their own inbox Odoo reads back is theirs, and
    # asking an administrator for it makes a privacy decision somebody else's.
    # It is the mailbox's own `sync_level`, read and written through here so
    # there is one ladder and not a second copy of it.
    # This user's own address. Shared mailboxes are the workspace's and are
    # configured under Settings.
    x_pan_mail_personal_mailbox_id = fields.Many2one(
        'pan.mail.mailbox',
        string='My Mailbox',
        compute='_compute_pan_mail_personal_mailbox',
        help="This user's own address.",
    )

    x_pan_mail_sync_level = fields.Selection(
        user_writeable=True,
        selection=lambda self: self.env['pan.mail.mailbox']._fields['sync_level'].selection,
        string='Sync level',
        compute='_compute_pan_mail_sync_level',
        inverse='_inverse_pan_mail_sync_level',
    )

    # Why Connect mailbox is not offered right now, in the reader's words,
    # or empty when it is. A plain user is sent to their administrator and
    # nowhere else: Settings > Mail Pro is a page they cannot open.
    x_pan_mail_connect_blocker = fields.Char(
        compute='_compute_pan_mail_connect_blocker',
    )
    # The blocker is the setup, and the reader can finish it: a button.
    x_pan_mail_finish_setup = fields.Boolean(compute='_compute_pan_mail_connect_blocker')

    # A copy starts no sign-in, so the Mail Pro tab of somebody who is not
    # signed in holds nothing there: no tab, rather than one with a lone word.
    x_pan_mail_tab_hidden = fields.Boolean(compute='_compute_pan_mail_tab_hidden')

    @api.model
    def _valid_field_parameter(self, field, name):
        # `user_writeable` is how 20 marks a field a user may set on their own
        # record; 18 and 19 read the two lists below instead and would log an
        # unknown-parameter warning for it without this.
        return name == 'user_writeable' or super()._valid_field_parameter(field, name)

    # My Preferences' Mail Pro rows (`mailpro_rows`): when the user's own
    # sync stopped, the reason in red and Sign In Again under it; then
    # Signed In As and, once the user has a mailbox of their own, My
    # Mailbox, Sync and Last Run. The Signed In As level: the account, its
    # provider, when it signed in, and Disconnect, red and alone at the end.
    x_pan_mail_rows = fields.Text(compute='_compute_pan_mail_rows')
    x_pan_mail_signed_in_rows = fields.Text(compute='_compute_pan_mail_rows')

    @api.depends('x_pan_mail_connected_as', 'x_pan_mail_sync_level')
    @api.depends_context('uid')
    def _compute_pan_mail_rows(self):
        levels = dict(self.env['pan.mail.mailbox']._fields['sync_level']
                      ._description_selection(self.env))
        providers = dict(PROVIDER_SELECTION)
        for user in self:
            groups = []
            mailbox = user.x_pan_mail_personal_mailbox_id.sudo()
            if mailbox:
                reason = mailbox._stop_reason()
                if reason:
                    stop = [{'key': 'reason', 'label': reason[0], 'tone': 'danger',
                             'chevron': False}]
                    if reason[1] == 'sign_in':
                        stop.append({'key': 'sign_in', 'label': _('Sign In Again'),
                                     'action': True, 'chevron': False})
                    groups.append({'rows': stop})
            rows = []
            if not user.x_pan_mail_connected and user == self.env.user \
                    and self.env['pan.mail.provider']._sign_in_outcome() == 'approval':
                # The reader's own sign-in waits for an administrator (#519).
                groups.append({'rows': [
                    {'key': 'approval', 'label': _('Admin Approval Needed'), 'count': 1,
                     'chevron': False},
                    {'key': 'copy_approval', 'label': _('Copy Approval Link'),
                     'action': True, 'chevron': False},
                ]})
            if user.x_pan_mail_connected:
                rows.append({'key': 'signed_in', 'label': _('Signed In As'),
                             'value': user.x_pan_mail_connected_as or ''})
                if mailbox:
                    rows += [
                        {'key': 'my_mailbox', 'label': _('My Mailbox'),
                         'value': mailbox.email or '', 'chevron': False},
                        {'key': 'sync_level', 'label': _('Sync'),
                         'value': levels.get(user.x_pan_mail_sync_level, '')},
                        {'key': 'last_run', 'label': _('Last Run'),
                         'value': mailbox.last_run_text or '', 'chevron': False},
                    ]
            if rows:
                groups.append({'rows': rows})
            # Empty when there is nothing to say, so the view hides the card.
            user.x_pan_mail_rows = json.dumps({'groups': groups}) if groups else False

            account = user.sudo().x_pan_mail_account_ids.filtered('connected')[:1]
            user.x_pan_mail_signed_in_rows = json.dumps({'groups': [
                {'rows': [
                    {'key': 'address', 'label': _('Account'),
                     'value': account.email or '', 'chevron': False},
                    {'key': 'provider', 'label': _('Provider'),
                     'value': providers.get(account.provider, '') if account else '',
                     'chevron': False},
                    {'key': 'connected_date', 'label': _('Signed In'),
                     'value': short_stamp(user, account.connected_date), 'chevron': False},
                ]},
                {'rows': [
                    {'key': 'disconnect', 'label': _('Disconnect'), 'destructive': True,
                     'chevron': False,
                     'confirm': _('Sending and receiving stop for this account.')},
                ]},
            ]})

    @property
    def SELF_READABLE_FIELDS(self):
        return super().SELF_READABLE_FIELDS + [
            'x_pan_mail_rows',
            'x_pan_mail_signed_in_rows',
            'x_pan_mail_tab_hidden',
            'x_default_mailbox_id',
            'x_pan_mail_connect_blocker',
            'x_pan_mail_finish_setup',
            'x_pan_mail_connected',
            'x_pan_mail_connected_as',
            'x_pan_mail_personal_mailbox_id',
            'x_pan_mail_sync_level',
        ]

    @property
    def SELF_WRITEABLE_FIELDS(self):
        return super().SELF_WRITEABLE_FIELDS + [
            'x_default_mailbox_id',
            'x_pan_mail_sync_level',
        ]

    @api.depends('x_pan_mail_account_ids.connected', 'x_pan_mail_account_ids.email')
    def _compute_pan_mail_connected(self):
        for user in self:
            connected = user.x_pan_mail_account_ids.filtered('connected')
            user.x_pan_mail_connected = bool(connected)
            # One account per provider, and almost always one provider: the
            # first connected one is the identity this user sends as.
            user.x_pan_mail_connected_as = connected[:1].email or False

    # Not the mailbox's own fields: a dependency on a path through an unstored
    # many2one makes the ORM search `res.users` by that field to find whose
    # value to invalidate, and an unstored field cannot go in a WHERE clause.
    # Every write to any mailbox raises then. Connecting is the moment the row
    # appears, which is the only change of this answer the ORM can see.
    @api.depends('x_pan_mail_connected')
    def _compute_pan_mail_personal_mailbox(self):
        """The mailbox for this user's own address, if they have one.

        Searched rather than related: a personal mailbox is one whose owner
        signed in with that very address (`_compute_mailbox_type`), so the link
        runs the other way and there is no field on `res.users` to follow.
        Unstored for the same reason the mailbox cron stopped caching this kind
        of answer: a stored compute over a searched relation needs invalidation
        written by hand, and the hand-written half is what goes stale.

        The notification mailbox counts too when it is the owner's own
        address (#387). The first mailbox anyone adds is their own, and it
        becomes the notification mailbox on its own; leaving it out took its
        owner's sync setting away from them. A `notifications@` that somebody
        merely owns is not theirs: the sending policy calls every notification
        mailbox personal, so the owner rule is asked instead.
        """
        Mailbox = self.env['pan.mail.mailbox'].sudo()
        for user in self:
            user.x_pan_mail_personal_mailbox_id = Mailbox.search([
                ('owner_user_id', '=', user.id),
                ('mailbox_type', '=', 'personal'),
            ]).filtered(lambda m: not m.is_notification_mailbox
                        or m._owner_rule_type() == 'personal')[:1]

    def _pan_mail_own_senders(self, archived_ok=False):
        """This user's own mailboxes that can send, for a mail nobody chose a
        sender for and an author without a default.

        Own is the owner rule, as in `_compute_pan_mail_personal_mailbox`:
        never a shared mailbox, a colleague's, or a notifications@ they only
        own. Can send is the credentials, not the access row: one refusal
        would otherwise end the sends that could ever clear it. `archived_ok`
        for a copy, which has the mailboxes and no credentials
        (`mail.mail._resolve_route`).
        """
        self.ensure_one()
        mailboxes = self.env['pan.mail.mailbox'].sudo().with_context(active_test=False).search([
            ('owner_user_id', '=', self.id), ('mailbox_type', '=', 'personal'),
            ('active', 'in', (True, False) if archived_ok else (True,)),
        ]).filtered(lambda m: not m.is_notification_mailbox
                    or m._owner_rule_type() == 'personal')
        if archived_ok:
            return mailboxes
        return mailboxes.filtered(lambda m: m._get_client().resolve_sending_account(
            m, author_user=self).connected)

    def _pan_mail_default_sender(self, archived_ok=False):
        """The mailbox this user sends from when nobody picked one: the
        default, or without one the only mailbox of their own that can send.
        Two of them is a question, so it answers none."""
        self.ensure_one()
        if self.x_default_mailbox_id:
            return self.x_default_mailbox_id
        own = self._pan_mail_own_senders(archived_ok=archived_ok)
        return own if len(own) == 1 else own.browse()

    def _pan_mail_no_sender_error(self, archived_ok=False):
        """Why this user has no mailbox to send from, and the one place that
        changes it which they, or their administrator, really have."""
        self.ensure_one()
        if len(self._pan_mail_own_senders(archived_ok=archived_ok)) > 1:
            return _(
                '%s has several mailboxes and no default. Pick Send From, or '
                'set the Default Mailbox on the user.', self.name)
        client = get_provider_client(self.env, self.env['pan.mail.provider'].current_code())
        if client.uses_oauth and not self.x_pan_mail_connected:
            return _(
                '%s has no connected mailbox. Connect it under My Preferences '
                '> Mail Pro.', self.name)
        return _(
            '%s has no mailbox to send from. An administrator adds one under '
            'Settings > Mail Pro.', self.name)

    @api.depends('x_pan_mail_personal_mailbox_id')
    def _compute_pan_mail_sync_level(self):
        for user in self:
            user.x_pan_mail_sync_level = (
                user.x_pan_mail_personal_mailbox_id.sync_level or False)

    def _inverse_pan_mail_sync_level(self):
        """Write the ladder onto the mailbox itself.

        `sudo()` because the ACL gives write on `pan.mail.mailbox` to mailbox
        managers only, and this is the one field an ordinary user decides. The row is their own
        by construction of the compute, and `_check_mailbox_is_mine` is what
        stops the same write being aimed at a colleague over RPC.
        """
        for user in self:
            user._check_mailbox_is_mine()
            mailbox = user.x_pan_mail_personal_mailbox_id
            if mailbox and user.x_pan_mail_sync_level:
                mailbox.sudo().sync_level = user.x_pan_mail_sync_level

    # -------------------------------------------------------------------------
    # Connecting a mailbox
    #
    # One pair of actions for every provider. The provider decides what its
    # consent screen looks like and what a token means; this only decides who is
    # connecting and where they come back to.
    # -------------------------------------------------------------------------

    def _check_mailbox_is_mine(self):
        """Refuse to change somebody else's mailbox from their user record.

        These are public methods and self-writeable fields on `res.users`, so
        they are reachable over RPC for any id the caller can browse — and an
        internal user can browse every other user. Without this check, one
        employee could call `action_disconnect_mailbox()` on a colleague and
        wipe their tokens: that person cannot send until they walk through
        consent again, and aimed at whoever owns notifications@ it stops every
        system mail in the database. `action_connect_mailbox` is the same hole
        from the other side — it overwrites the CSRF nonce, which cancels a
        consent round somebody else is in the middle of. `x_pan_mail_sync_level`
        is the third: its inverse writes a colleague's mailbox under `sudo()`,
        so nothing below it would object.

        Administrators are exempt because reconnecting a mailbox on a user's
        behalf is a real support task, and so is `sudo()` for the setup flow.
        """
        self.ensure_one()
        if self.id == self.env.uid or self.env.su:
            return
        if self.env.user.has_group('base.group_system'):
            return
        _logger.warning(
            "[Mail Pro] User %s (id=%s) tried to change the mailbox of %s",
            self.env.user.login, self.env.user.id, self.login,
        )
        raise AccessError(_(
            'Only %(user)s can change that mailbox.', user=self.name))

    def action_connect_mailbox(self, provider=None):
        """Send this user to their provider's consent screen."""
        self.ensure_one()
        self._check_mailbox_is_mine()
        if self.share:
            # A portal login is a customer. Nothing in the OAuth round trip
            # asks who consented, so this is where a customer's Gmail is kept
            # from becoming a company mailbox the cron syncs.
            raise AccessError(_('Only internal users can connect a mailbox.'))
        provider = provider or self.env['pan.mail.provider'].current().provider
        if not provider:
            raise UserError(_(
                'No email provider. An administrator adds one under Settings > '
                'Mail Pro.'
            ))
        client = get_provider_client(self.env, provider)
        if not client.uses_oauth:
            raise UserError(_(
                'IMAP/SMTP mailboxes are set by an administrator.'
            ))
        License = self.env['pan.mail.license']
        account = self.sudo().x_pan_mail_account_ids.filtered(
            lambda account: account.provider == provider)[:1]
        if not License.sync_allowed() and not account:
            # Refused here, before the consent screen, with the same sentence
            # the account's create() would refuse with after it. Walking a
            # person through Microsoft's consent and then telling them no is
            # the one order this must never happen in.
            raise UserError(License.not_allowed_error())

        # Through the Pantalytics app: the platform issues the state, and the
        # proof that this browser started the round (the state and the PKCE
        # verifier) lives in its session, not on this row. Same tab: the
        # browser opens a new one only on the click itself, and this answer
        # arrives after an RPC, so Brave and Safari block a new tab here.
        # A reconnect opens on the address this user is connected as, so the
        # move off an own app registration is one click on Microsoft's side
        # too rather than an account picker.
        self._pan_mail_remember_back()
        # Sign In Again after the wrong account (the Mail Pro canvas, E2):
        # the provider's account picker, not the address signed in before.
        prompt = self.env.context.get('pan_mail_prompt') or None
        login_hint = None if prompt else (account.email or None)
        app_row = self.env['pan.mail.provider']._pantalytics_row(provider)
        if app_row:
            url, _state = app_row._pantalytics_sign_in(login_hint=login_hint, prompt=prompt)
            return {'type': 'ir.actions.act_url', 'url': url, 'target': 'self'}

        state = client.generate_oauth_state()
        self.sudo().write({'x_pan_mail_oauth_state': state})

        # Same tab as well: the callback lands back on the screen this
        # started from, so a tab of its own would end in a second Odoo.
        return {
            'type': 'ir.actions.act_url',
            'url': client.get_authorization_url(
                oauth_redirect_uri(self.env, provider), state=state,
                login_hint=login_hint, prompt=prompt),
            'target': 'self',
        }

    def _pan_mail_remember_back(self):
        """Keep where this sign-in started, for the callback to land on.

        `/mail_pro/connect` says so in the context (the banner's `back`, or
        nothing for the link in the invitation mail). A button press is an
        RPC, whose Referer is the screen it was pressed on. Checked on the
        way out (`_safe_back`), never trusted here.
        """
        if not request:
            return
        back = self.env.context.get('pan_mail_back')
        if back is None:
            back = _referer_path()
        request.session[SIGN_IN_BACK_KEY] = back or False

    @api.depends('x_pan_mail_connected')
    def _compute_pan_mail_tab_hidden(self):
        on_copy = database_is_copy(self.env)
        for user in self:
            user.x_pan_mail_tab_hidden = on_copy and not user.x_pan_mail_connected

    @api.depends_context('uid')
    def _compute_pan_mail_connect_blocker(self):
        blocker = self._pan_mail_connect_blocker()
        finish = blocker == _('Setup not finished')
        for user in self:
            user.x_pan_mail_connect_blocker = blocker
            user.x_pan_mail_finish_setup = finish

    def action_pan_mail_finish_setup(self):
        """Settings, Mail Pro: what is left of the setup is there."""
        return {'type': 'ir.actions.act_url', 'url': SETTINGS_URL, 'target': 'self'}

    @api.model
    def _pan_mail_connect_blocker(self, link=None, sync_allowed=None):
        """What stops `action_connect_mailbox` from reaching a consent screen.

        One sentence addressed to whoever is reading, or False when the button
        works. Four things have to be true, and each one is a way the button
        would otherwise end in an error dialog:

        - a provider is chosen *and* its application registration is complete,
          because the consent screen cannot be built without one
        - that provider has a consent screen at all: an IMAP/SMTP password is
          typed in by an administrator, so there is nothing for the user to click
        - the instance is connected to Pantalytics, because a new account is
          refused on one that is not
        - the internal domains are set, because the callback cannot claim the
          personal mailbox without them and the user would end up connected
          with no mailbox

        Deliberately not asked: whether the notification mailbox exists. The
        first person to connect is usually the administrator who is on that
        step and needs an owner for it, so a rule that waits for setup to be
        done waits for the thing it is meant to unblock.

        `link` is the Pantalytics link when the caller has it (`ir.http`
        resolves it once per page load and asks every question of that row);
        left out, `sync_allowed` looks it up. `sync_allowed` is that row's
        answer when the caller has already asked it -- `ir.http` again, which
        needs the same answer for a flag of its own -- and `None` means ask.
        """
        if database_is_copy(self.env):
            # A copy holds no credential and starts no sign-in: the copy's
            # one line takes the button's place (docs/plans/staging.md).
            return copy_line(self.env)
        if self.env.user.has_group('base.group_system'):
            # With the button Finish Setup under it (`x_pan_mail_finish_setup`).
            setup = _('Setup not finished')
        else:
            setup = _('Setup not finished. Ask your administrator.')
        provider = self.env['pan.mail.provider'].current().provider
        if not provider:
            return setup
        if not get_provider_client(self.env, provider).uses_oauth:
            return _('Set by an administrator')
        if not self.env['pan.mail.setup'].credentials_set(provider):
            return setup
        if sync_allowed is None:
            License = self.env['pan.mail.license'] if link is None else link
            if not License.sync_allowed():
                return License.waiting_message() if License.checking() else setup
        elif not sync_allowed:
            # The page load brings the answer and asks only whether, on one
            # lookup of the link: which sentence is a question for the tab.
            return setup
        if not self.env['pan.mail.domain'].is_configured():
            return setup
        return False

    def _pan_mail_should_prompt_connect(self, link=None, sync_allowed=None):
        """Should this user be shown the "connect your mailbox" banner?

        Only where the button behind it would work: the user is internal and
        not connected yet, the database is not a neutralized copy (where
        connecting would hand a staging database real credentials), and
        `_pan_mail_connect_blocker` has nothing to say.
        """
        self.ensure_one()
        if not self._is_internal() or self.x_pan_mail_connected:
            return False
        if database_is_copy(self.env):
            return False
        return not self._pan_mail_connect_blocker(link=link, sync_allowed=sync_allowed)

    def _pan_mail_should_prompt_reconnect(self, link=None):
        """Should this user be asked to sign in once more, through the
        Pantalytics app?

        Only after the provider row moved off the customer's own app
        registration (`pan.mail.provider.action_switch_to_pantalytics`), and
        only for a user whose connected Microsoft account was still issued
        by the own app. Their token keeps working meanwhile, so this is a
        nudge and never a gate. Not on a copy, and not while this Odoo
        cannot start a sign-in through the app: a button that ends in "not
        connected to Pantalytics" is a nudge towards an error.
        """
        self.ensure_one()
        if not self._is_internal() or database_is_copy(self.env):
            return False
        account = self.sudo().x_pan_mail_account_ids.filtered(
            lambda account: account.registration == 'own' and account.connected)
        if not account:
            return False
        Provider = self.env['pan.mail.provider']
        for provider in set(account.mapped('provider')):
            if Provider._pantalytics_row(provider):
                return Provider._pantalytics_connected(link=link)
        return False

    def _pan_mail_open_level(self, view, name, page=False):
        """A level of My Preferences' Mail Pro rows (15-drill-down.md). Over
        the Preferences dialog rather than in place of it when the level
        edits what Preferences saves (the Sync Level). `page`: a level that
        only shows (Signed In As) opens as a page, never a dialog on a
        dialog, and from the Email Provider level it sits in that level's
        breadcrumb."""
        self.ensure_one()
        self._check_mailbox_is_mine()
        action = {
            'type': 'ir.actions.act_window',
            'name': name,
            'res_model': 'res.users',
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(self.env.ref(view).id, 'form')],
            'target': 'current' if page else 'new',
        }
        if page:
            action['context'] = {'drill_title': name}
        return action

    def action_pan_mail_open_signed_in(self):
        """Signed In As: the account, its provider, when it signed in, and
        Disconnect. The default mailbox stays on the user's own form."""
        return self._pan_mail_open_level(
            'pan_mail_pro.view_users_pan_mail_signed_in', _('Signed In As'), page=True)

    def action_open_row(self, key):
        """What a Mail Pro row of My Preferences opens (`mailpro_rows`)."""
        if key == 'signed_in':
            return self.action_pan_mail_open_signed_in()
        if key == 'sync_level':
            return self.action_pan_mail_open_sync_level()
        if key == 'disconnect':
            return self.action_disconnect_mailbox()
        if key == 'sign_in':
            return self.action_connect_mailbox()
        if key == 'copy_approval':
            return self.env['pan.mail.provider']._copy_approval_link()
        return False

    def action_pan_mail_open_sync_level(self):
        """Sync Level: the slider and its grid, for the user's own mailbox."""
        return self._pan_mail_open_level(
            'pan_mail_pro.view_users_pan_mail_sync_level', _('Sync Level'))

    def action_disconnect_mailbox(self, provider=None):
        """Forget this user's stored credentials.

        Named provider, or all of them. It used to fall back to the database's
        setup provider, which reads as harmless until nobody has picked one:
        the domain then became `('provider', '=', False)`, matched no account,
        wiped nothing — and still returned "Your email account has been
        disconnected." A user who had just revoked access in Azure was told
        Odoo had let go of the tokens while it still held them.

        Disconnecting everything is also what the button claims: it says the
        account is disconnected, and `x_pan_mail_connected` — the flag it
        clears below — counts every provider, not the configured one.
        """
        self.ensure_one()
        self._check_mailbox_is_mine()

        domain = [('user_id', '=', self.id)]
        if provider:
            domain.append(('provider', '=', provider))

        self.env['pan.mail.account'].sudo().with_context(
            active_test=False).search(domain).write({
                'access_token_encrypted': False,
                'refresh_token_encrypted': False,
                'token_expiry': False,
                # IMAP's credential is a password, and "disconnected" has to
                # mean the same thing whichever provider issued the credential.
                'password_encrypted': False,
            })

        vals = {'x_pan_mail_oauth_state': False}
        # Only let go of the Send from mailbox once nothing is left to send
        # with. Disconnecting one of two providers is not a reason to forget a
        # choice the other one can still honour.
        if not self.x_pan_mail_connected:
            vals['x_default_mailbox_id'] = False
        self.sudo().write(vals)

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Disconnected'),
                'message': _('Mailbox disconnected'),
                'type': 'info',
                'sticky': False,
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    # -------------------------------------------------------------------------
    # Asking users to connect
    # -------------------------------------------------------------------------

    def action_send_connect_invite(self):
        """Button wrapper around `_send_connect_invites` for the user list.

        Asking colleagues to connect is an administrator's job, and this one
        sends mail to whoever it is pointed at — so it asks for the group
        rather than trusting the button it is normally reached from.
        """
        if not self.env.su and not self.env.user.has_group(
                'pan_mail_pro.group_mail_mailbox_manager'):
            raise AccessError(_(
                'Only mailbox managers can invite users.'))
        sent = self._send_connect_invites()
        skipped = len(self) - sent
        message = _('Invitations sent: %d.') % sent
        if skipped:
            message += ' ' + _(
                'Skipped: %d.'
            ) % skipped
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Invitations Sent'),
                'message': message,
                'type': 'success' if sent else 'warning',
                'sticky': False,
            },
        }

    def _send_connect_invites(self):
        """Email these users a one-click link to connect their mailbox.

        Only the users the link would actually help. Selecting everyone in the
        user list is the normal way to reach this, so the filter is here rather
        than in the admin's head: the same predicate that decides whether to
        show somebody the connect banner decides whether to mail them about it.
        Asking somebody who is already connected -- or who is on a provider with
        no consent screen, where an administrator types the password -- is a
        mail that can only confuse them.

        Queued rather than force-sent: during onboarding the notification
        mailbox may not be usable yet, and a queued invitation goes out by
        itself once it is. A force-send would just raise at the admin.

        Returns:
            int: number of invitations queued
        """
        template = self.env.ref(
            'pan_mail_pro.mail_template_connect_mailbox', raise_if_not_found=False
        )
        if not template:
            _logger.warning('[Mail Pro] Connect-invite template missing, nothing sent')
            return 0

        sent = 0
        for user in self:
            if not user.partner_id.email:
                _logger.info(f'[Mail Pro] Skipping connect invite for {user.name}: no email address')
                continue
            if not user._pan_mail_should_prompt_connect():
                _logger.info(
                    f'[Mail Pro] Skipping connect invite for {user.name}: '
                    'nothing for them to connect')
                continue
            template.send_mail(user.id, force_send=False)
            sent += 1

        _logger.info(f'[Mail Pro] Queued {sent} connect invitation(s)')
        return sent
