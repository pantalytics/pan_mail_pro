# -*- coding: utf-8 -*-
"""The provider this database sends and receives on.

This is the application credential — the Azure app registration or the Google
Cloud OAuth client — not a person's login. A person's login is a
`pan.mail.account`. One provider can serve many accounts; every account of one
provider shares this one registration, because that is what the provider's
console actually asks for: one app, many users consenting to it.

**There is one row.** It used to be a row per provider with an `in_use`
toggle naming the chosen one, so that switching kept the credentials of the
provider you switched away from. Nobody switches back and forth: a database
runs on one provider, and the toggle was a second question ("which of these
is it?") on a table that only ever had one meaningful answer. Creating a
second row is refused, so "which provider is this database set up for" is
`current()` — the row, if there is one.

Switching providers now means changing `provider` on that row, or deleting it
and adding the other. The old registration's client secret is gone at that
point; the provider's console can issue a new one, and that is cheaper than a
toggle every reader has to reason about.

IMAP has no application registration — a server, a login and a password are
per-address by nature, so its row carries no credential fields at all.
"Configured" for IMAP means "at least one account exists"; `credentials_set`
says so per provider, and `pan.mail.setup` never has to know the difference.

**Whose app.** Microsoft 365 signs in through the Pantalytics Mail Pro app by
default (`registration = 'pantalytics'`): a multitenant public client that
Pantalytics registered once, so a customer registers nothing in Azure. Its
client id comes from our platform with every sign-in it starts
(`pan.mail.license.microsoft_start`) and is kept here for the refresh; there
is no secret, the round carries a PKCE verifier instead, and the redirect URI
is the platform's, which sends the browser on to `/mail_pro/microsoft/return`.
The customer's own app registration (`'own'`) is the advanced path and works
exactly as before. A row created with registration fields is an own-app row.

**Moving off an own app.** `action_switch_to_pantalytics` turns an own row
into a Pantalytics row and keeps the own app's client id, secret and tenant
on it: a refresh token is bound to the app that issued it, so every account
signed in through the own app (`pan.mail.account.registration`) keeps
refreshing with those until its person reconnects once through ours.
`own_account_count` is how many are left; when the last one has signed in
again, or left, the old credentials are cleared on their own
(`_forget_unused_own_registration`, called when an account changes and from
the daily heartbeat cron), never before (#369).

The secret is Fernet-encrypted at rest, like every other secret in the module,
and it is never handed back to the browser once saved: `client_secret` reads
back a placeholder, and re-saving the placeholder is a no-op rather than
encrypting the placeholder itself.
"""
import json
import logging
import time
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

from . import encryption_utils
from .neutralization import database_is_copy
from .mail_provider_client import (
    DEFAULT_PROVIDER,
    OAUTH_CALLBACK_PATHS,
    PROVIDER_SELECTION,
    get_provider_client,
    oauth_redirect_uri,
    pkce_pair,
)
from ..compat import Constraint

_logger = logging.getLogger(__name__)

SECRET_PLACEHOLDER = '********'

# Whose application a Microsoft 365 sign-in goes through.
REGISTRATION_SELECTION = [
    ('pantalytics', "Mail Pro's Microsoft app"),
    ('own', 'Your own app registration'),
]
# The fields only an own app registration has. A row created with any of them
# is an own-app row, whatever the default says.
OWN_REGISTRATION_FIELDS = ('client_id', 'client_secret', 'tenant_id')

# Where the platform sends the browser back to after Microsoft answered a
# sign-in through the Pantalytics app. Not registered anywhere: the platform
# is handed it as `return_url` with every start.
MS_APP_RETURN_PATH = '/mail_pro/microsoft/return'
# The one sign-in through the Pantalytics app in flight for this session: the
# state the platform issued, the PKCE verifier, the redirect URI the code is
# issued to, and whether it is an administrator's approval. In the session,
# like the confirm-it's-you round (controllers/main.py), so only the browser
# that started it can finish it.
MS_APP_SESSION_KEY = 'pan_mail_ms_app'
# How the last sign-in of this session ended when it ended on the Email
# Provider level rather than signed in (the Mail Pro canvas, E1): `{'kind':
# 'approval'}` while Microsoft asks for an administrator's approval. Set by
# the consent callback, cleared by the next sign-in that works.
SIGN_IN_OUTCOME_KEY = 'pan_mail_sign_in_outcome'
# A sign-in through the Pantalytics app that has not come back this long
# after it started reads as the same approval (#519): Microsoft's "Admin
# approval required" page has no way back to Odoo but a sign-in as an
# administrator, so a person who closes it leaves no callback and no log
# line. The start's time rides in `MS_APP_SESSION_KEY`; any answer at all
# spends that entry, and a new start puts a fresh time in it.
SIGN_IN_UNANSWERED_AFTER = 5 * 60


# What Azure accepts as the first path segment of a login URL: the directory
# GUID, a verified domain, or one of the three multi-tenant literals. Anything
# else is a value pasted into the wrong field, and the only place we can catch
# it is before it is saved -- once it is, it leaves the building as a path
# segment of a request to login.microsoftonline.com.
_GUID_RE = re.compile(r'^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$')
_DOMAIN_RE = re.compile(r'^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?'
                        r'(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$')
TENANT_LITERALS = ('common', 'organizations', 'consumers')

# The provider as Settings' Email Provider level names it (#508): the
# product the customer knows, not the protocol.
LEVEL_LABELS = [
    ('outlook', 'Microsoft 365'),
    ('gmail', 'Google Workspace'),
    ('imap', 'Other (IMAP/SMTP)'),
]

# The provider's one status. The form's badge shows it and Settings step 2
# draws its dot from it (`res.config.settings.x_provider_status`), so the two
# can never disagree: "Die status moet gedeeld zijn".
PROVIDER_STATUS_SELECTION = [
    ('not_configured', 'Not Configured'),
    ('not_connected', 'Not Connected'),
    ('connected', 'Connected'),
]


def pantalytics_not_connected():
    """Why the Pantalytics app cannot be used right now. A function so the
    sentence is translated in the caller's language, not at import."""
    return _('Signing in with Microsoft needs this Odoo connected to '
             'Pantalytics. An administrator connects it under Settings, '
             'Mail Pro, Pantalytics Account.')


def settle_set_up(env, rows):
    """"Set Up" in the link colour on the first row not done, and on no
    other (#508): a row that is still to do says it by its key `todo`,
    popped here. The rest of the rows not done read "None"."""
    todo = next((row for row in rows if row.pop('todo', False)), None)
    for row in rows:
        row.pop('todo', None)
        if row is todo:
            row.update(value=env._('Set Up'), tone='link')
        elif not row.get('value') and not row.get('count'):
            row['value'] = env._('None')
    return rows


def domains_row(env, seen, domains=None):
    """The Internal Domains row, on Settings and on the Email Provider
    level alike. `seen`: a mailbox exists, so an empty list is something
    that broke after set-up, a red count, not the next step."""
    if domains is None:
        domains = env['pan.mail.domain'].sudo().search([])
    row = {'key': 'domains', 'label': env._('Internal Domains')}
    if len(domains) == 1:
        row['value'] = display_host(domains.name)
    elif domains:
        row['value'] = env._('%s domains') % len(domains)
    elif seen:
        row['count'] = 1
    else:
        row['todo'] = True
    return row


def notification_state(env, access_state=None):
    """The mailbox Odoo's own email goes out from, and whether it broke:
    its sign-in died, or the provider refused it
    (`pan.mail.setup.notification_mailbox_verified`)."""
    mailbox = env['mail.mail']._notification_mailbox()
    if not mailbox:
        return mailbox, False
    if access_state is None:
        access_state = env['pan.mail.setup'].notification_mailbox_verified()[0]
    broken = access_state == 'broken' or notification_problem(mailbox) is not None
    return mailbox, broken


def notification_problem(mailbox):
    """Why `mailbox` cannot send Odoo's notifications, as one sentence, or
    None while it can: no working sign-in, or the provider refused it. The
    red count on the Notification Mailbox row and on its line in the
    picker, and the refusal when somebody picks it."""
    if mailbox._needs_credentials() and not mailbox._has_working_credentials():
        try:
            return mailbox._no_credentials_error()
        except Exception:  # noqa: BLE001 - a broken provider row says so elsewhere
            return _('%s has no working sign-in.') % mailbox.email
    if not mailbox._has_working_credentials():
        return _('%s has no working sign-in.') % mailbox.email
    problem = mailbox._access_problem()
    if problem and problem[0] == 'error':
        return mailbox._access_sentence() or problem[1]
    if mailbox.owner_count:
        return _('%(mailbox)s: %(problem)s.', mailbox=mailbox.email,
                 problem=mailbox.sign_in_problem)
    return None


from .pan_mail_domain import display_host


class PanMailProvider(models.Model):
    _name = 'pan.mail.provider'
    _description = 'Provider Registration'
    _order = 'provider'
    _rec_name = 'provider'

    provider = fields.Selection(
        PROVIDER_SELECTION,
        required=True,
        help='Where your company\'s email lives.',
    )

    client_id = fields.Char(string='Client ID')
    client_secret_encrypted = fields.Char(
        string='Client Secret (Encrypted)',
        groups='base.group_system',
        copy=False,
        help='Stored encrypted.',
    )
    client_secret = fields.Char(
        string='Client Secret',
        compute='_compute_client_secret',
        inverse='_inverse_client_secret',
        store=False,
        groups='base.group_system',
        copy=False,
    )
    tenant_id = fields.Char(string='Tenant ID', help='Microsoft 365 only.')

    registration = fields.Selection(
        REGISTRATION_SELECTION, string='Sign in through', default='pantalytics',
        help='Microsoft 365 only. The Pantalytics app needs no setup in Azure.',
    )
    pantalytics_client_id = fields.Char(
        string='Microsoft app ID', readonly=True, copy=False,
        help='The Microsoft app Mail Pro signs in with. Set by Pantalytics.',
    )
    pantalytics_connected = fields.Boolean(compute='_compute_pantalytics_connected')
    # The move off an own app registration (`action_switch_to_pantalytics`):
    # whether the row still holds one, and how many connected accounts are
    # still refreshing with it.
    has_own_registration = fields.Boolean(compute='_compute_own_registration')
    own_account_count = fields.Integer(
        string='Still on your own app', compute='_compute_own_registration',
        help='Accounts still signed in through your own app. They move when they reconnect.')

    redirect_uri = fields.Char(
        string='Redirect URI', compute='_compute_redirect_uri', readonly=True,
        help='Paste this exactly into the provider\'s redirect URIs.',
    )
    uses_oauth = fields.Boolean(compute='_compute_uses_oauth')
    # For IMAP these three read `pan.mail.account`, a different model, so
    # nothing declares that dependency to Odoo and nothing invalidates the
    # cache when an account changes. Fine for a view badge, which reads fresh
    # on every page load; wrong for a caller inside a longer transaction, who
    # should call `_credentials_present()` / `_has_connected_account()`
    # directly instead of trusting the field. `pan.mail.setup` does exactly
    # that.
    credentials_set = fields.Boolean(
        compute='_compute_status',
        help='Is there an application registration this provider can use?',
    )
    connected = fields.Boolean(
        compute='_compute_status',
        help='Has at least one account on this provider actually signed in?',
    )
    status = fields.Selection(PROVIDER_STATUS_SELECTION, compute='_compute_status')
    # Whether the person reading the form holds a connected account on this
    # provider: the form's Disconnect is theirs to press, never a colleague's.
    my_account_connected = fields.Boolean(compute='_compute_my_account_connected')
    # The level Settings' Email Provider row opens (#508): its title and its
    # rows, drawn by `mailpro_rows`. Nothing signed in: the three providers
    # to choose from. Signed in: who, my mailbox, the internal domains, the
    # notification mailbox, and Disconnect.
    level_title = fields.Char(compute='_compute_level')
    level_rows = fields.Text(compute='_compute_level')
    # The Internal Domains level of the first run (the Mail Pro canvas, V9):
    # the proposed domains as rows, ticked or not, and Save Domains.
    domain_rows = fields.Text(compute='_compute_domain_rows')
    # A copy (docs/plans/staging.md): the level shows who production signed
    # in as, under one line saying so, with nothing red and no sign-in.
    is_copy = fields.Boolean(compute='_compute_is_copy')

    @api.depends('provider')
    def _compute_is_copy(self):
        is_copy = database_is_copy(self.env)
        for record in self:
            record.is_copy = is_copy
    # The Notification Mailbox level: every mailbox as a row, a check on the
    # one that sends, a red count on one that could not; a click moves it.
    notification_rows = fields.Text(compute='_compute_notification_rows')
    # A customer's own Azure app, when its row counts: why, in one to three
    # words, and the key of the row that fixes it (`sign_in`). Only what broke.
    registration_reason = fields.Char(compute='_compute_registration_reason')
    registration_fix = fields.Char(compute='_compute_registration_reason')

    _provider_uniq = Constraint(
        'UNIQUE(provider)',
        'Each provider can only be registered once — edit the existing row.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        """A row created with an app registration's fields is an own-app row.

        The default is the Pantalytics app, which is right for a row created
        from the settings page. A row that arrives with a client id, secret
        or tenant (an import, a script, a test fixture, the seed) is somebody
        else's registration, and making it the Pantalytics app would drop
        what they typed.
        """
        for vals in vals_list:
            if 'registration' not in vals and any(
                    vals.get(name) for name in OWN_REGISTRATION_FIELDS):
                vals['registration'] = 'own'
        return super().create(vals_list)

    # -------------------------------------------------------------------------
    # Name
    # -------------------------------------------------------------------------

    @api.depends('provider')
    @api.depends_context('drill_title')
    def _compute_display_name(self):
        """The provider's label, never its code.

        `_rec_name = 'provider'` hands the raw selection value to every place a
        record shows its name — a dropdown, a breadcrumb, the setup checklist —
        so the settings page read "outlook" where the provider's own form says
        "Microsoft 365". One compute fixes all of them at once.
        """
        labels = dict(PROVIDER_SELECTION)
        # A level's crumb names the part, "Settings / Email Provider".
        title = self.env.context.get('drill_title')
        for record in self:
            record.display_name = title or labels.get(record.provider) or _('New Provider')

    # -------------------------------------------------------------------------
    # Application credentials
    # -------------------------------------------------------------------------

    @api.depends('client_secret_encrypted')
    def _compute_client_secret(self):
        for record in self:
            record.client_secret = SECRET_PLACEHOLDER if record.client_secret_encrypted else False

    def _inverse_client_secret(self):
        for record in self:
            if record.client_secret == SECRET_PLACEHOLDER:
                continue  # untouched by the admin
            record.client_secret_encrypted = encryption_utils.encrypt_value(
                self.env, record.client_secret,
            ) if record.client_secret else False
        # `create()` seeds this field's cache with the raw value it was given
        # rather than waiting for a compute, so the placeholder never
        # overwrites it on its own the way a `write()` would. Force it.
        self.invalidate_recordset(['client_secret'])

    @api.depends('provider', 'registration')
    def _compute_redirect_uri(self):
        for record in self:
            record.redirect_uri = (
                oauth_redirect_uri(self.env, record.provider)
                if record.provider in OAUTH_CALLBACK_PATHS
                and not record.uses_pantalytics_app() else False
            )

    @api.depends('provider')
    def _compute_uses_oauth(self):
        for record in self:
            # An AbstractModel is an empty recordset, so the client itself is
            # falsy — `provider` is what says whether there is one to ask.
            client = get_provider_client(
                self.env, record.provider) if record.provider else None
            record.uses_oauth = bool(client is not None and client.uses_oauth)

    def action_connect_myself(self):
        """Sign in as the administrator who is on this level.

        Only a real sign-in proves an application registration: that the
        Redirect URI matches the one in the provider console, that the
        permissions were granted, and that this tenant lets users consent at
        all. It is also the first connected account, which is what the
        mailboxes need next. The round lands back on Settings, not on this
        level (`_sign_in_from_form`). IMAP/SMTP has no sign-in screen: the
        reader's own account form opens instead, their address filled in.
        """
        self.ensure_one()
        if not self.uses_oauth:
            return self._open_imap_account(mine=True)
        return self._sign_in_from_form()

    def action_sign_in(self):
        """The Sign In row of the Google Workspace and own Azure app levels:
        the values that level asks for are there, then the sign-in. Checked
        here rather than marked required, so a fresh level is not red before
        anybody typed."""
        self.ensure_one()
        labels = {'client_id': _('Client ID'), 'client_secret': _('Client Secret'),
                  'tenant_id': _('Tenant ID')}
        needed = ('client_id', 'client_secret', 'tenant_id') if self.provider == 'outlook' \
            else ('client_id', 'client_secret')
        values = {'client_id': self.client_id, 'tenant_id': self.tenant_id,
                  'client_secret': self.sudo().client_secret_encrypted}
        missing = [labels[name] for name in needed if not values[name]]
        if missing:
            if len(missing) == 1:
                raise UserError(_('%s is missing.') % missing[0])
            raise UserError(_('%(first)s and %(last)s are missing.') % {
                'first': ', '.join(missing[:-1]), 'last': missing[-1]})
        return self.action_connect_myself()

    def _sign_in_from_form(self):
        """A sign-in started on a level of the Email Provider, landing on
        Settings > Mail Pro, where the next step is (#370). Every other
        place a sign-in starts (a mailbox, My Preferences, the banner) keeps
        landing where it was pressed (`res.users._pan_mail_remember_back`).
        """
        self.ensure_one()
        # Here rather than at the top: importing res_users first would move
        # its model class ahead of the ones it points at in this module.
        from .res_users import SETTINGS_URL
        return self.env.user.with_context(pan_mail_back=SETTINGS_URL).action_connect_mailbox(
            provider=self.provider)

    # -------------------------------------------------------------------------
    # Status
    # -------------------------------------------------------------------------

    @api.depends('provider', 'client_id', 'client_secret_encrypted', 'tenant_id',
                 'registration', 'pantalytics_client_id')
    def _compute_status(self):
        for record in self:
            record.credentials_set = record._credentials_present()
            record.connected = record._has_connected_account()
            if not record.credentials_set:
                record.status = 'not_configured'
            elif not record.connected:
                record.status = 'not_connected'
            else:
                record.status = 'connected'

    @api.depends_context('uid')
    def _compute_my_account_connected(self):
        accounts = self.env['pan.mail.account'].sudo().with_context(active_test=False).search(
            [('user_id', '=', self.env.uid), ('connected', '=', True)])
        for record in self:
            record.my_account_connected = record.provider in accounts.mapped('provider')

    def action_disconnect_myself(self):
        """The form's Disconnect: the reader's own sign-in on this provider,
        the one My Preferences' Disconnect lets go of. Somebody else's stays,
        and so does the badge while anybody is still signed in."""
        self.ensure_one()
        return self.env.user.action_disconnect_mailbox(provider=self.provider)

    def _credentials_present(self):
        """Whether this provider has what it needs to be used.

        Microsoft and Google are judged by the application registration; IMAP
        has none, so it is judged by whether at least one account exists —
        the same question `pan.mail.setup` asked before this model existed.
        """
        self.ensure_one()
        if self.uses_pantalytics_app():
            return self._pantalytics_ready()
        if self.provider == 'outlook':
            return bool(self.client_id and self.client_secret_encrypted and self.tenant_id)
        if self.provider == 'gmail':
            return bool(self.client_id and self.client_secret_encrypted)
        if self.provider == 'imap':
            return bool(self._imap_accounts())
        return False

    def _has_connected_account(self):
        self.ensure_one()
        if not self.provider:
            return False
        accounts = self._imap_accounts() if self.provider == 'imap' else (
            self.env['pan.mail.account'].sudo().with_context(active_test=False).search(
                [('provider', '=', self.provider)]))
        return any(accounts.mapped('connected'))

    def _imap_accounts(self):
        self.ensure_one()
        return self.env['pan.mail.account'].sudo().with_context(active_test=False).search(
            [('provider', '=', 'imap')])

    # -------------------------------------------------------------------------
    # The Pantalytics app
    # -------------------------------------------------------------------------

    def uses_pantalytics_app(self):
        """Does this row sign in through the Pantalytics Mail Pro app?"""
        self.ensure_one()
        return self.provider == 'outlook' and self.registration == 'pantalytics'

    @api.depends_context('uid')
    def _compute_pantalytics_connected(self):
        connected = self._pantalytics_connected()
        for record in self:
            record.pantalytics_connected = connected

    @api.model
    def _pantalytics_connected(self, link=None):
        """Is this Odoo connected to Pantalytics, with a key our platform
        still accepts? The one definition: Settings' Pantalytics Account row
        says Connected on exactly this answer, so the row and a sign-in
        through the app can never disagree. `link` is the row when the
        caller already holds it (`ir.http`, once per page load).

        Mail Pro's own key, or pan_apps' (`pan.mail.license._pan_apps_connects`):
        the platform's Microsoft start takes either."""
        License = self.env['pan.mail.license']
        if link is None:
            link = License.current()
        own = bool(link) and bool(link.key_encrypted) and link.status not in (
            'not_connected', 'pending', 'invalid', 'revoked')
        return own or License._pan_apps_connects()

    def _pantalytics_ready(self):
        """Usable: connected to Pantalytics, or holding the app's id from an
        earlier sign-in, which is all a refresh needs. A lapsed connection
        must not read as a missing registration: sending is never gated on
        the connection (ARCHITECTURE.md §9.17), and the phase reads this."""
        self.ensure_one()
        return bool(self.pantalytics_client_id) or self._pantalytics_connected()

    @api.model
    def _pantalytics_row(self, provider):
        """The row of `provider` when it signs in through the Pantalytics
        app, or an empty recordset: the one question every sign-in start
        asks before it picks a path."""
        row = self.sudo().search([('provider', '=', provider)], limit=1)
        return row if row and row.uses_pantalytics_app() else self.browse()

    def _pantalytics_sign_in(self, login_hint=None, prompt=None, admin_consent=False):
        """Start one sign-in through the Pantalytics app: ``(url, state)``.

        Our platform issues the state and names the app and its redirect URI
        (`pan.mail.license.microsoft_start`); the authorization URL is built
        here, by the client, with a PKCE challenge whose verifier stays in
        this session. With `admin_consent` it is the organization-wide
        approval instead, which has no code and so no verifier.
        """
        self.ensure_one()
        if not request:
            raise UserError(_('A sign-in starts from a browser.'))
        base_url = self.env['ir.config_parameter'].sudo().get_param('web.base.url', '')
        answer = self.env['pan.mail.license'].microsoft_start(base_url + MS_APP_RETURN_PATH)
        if self.pantalytics_client_id != answer['client_id']:
            self.sudo().pantalytics_client_id = answer['client_id']
        client = get_provider_client(self.env, self.provider)
        verifier = False
        if admin_consent:
            url = client.get_admin_consent_url(answer['redirect_uri'], answer['state'])
        else:
            verifier, challenge = pkce_pair()
            url = client.get_authorization_url(
                answer['redirect_uri'], state=answer['state'], login_hint=login_hint,
                prompt=prompt, code_challenge=challenge, registration='pantalytics')
        request.session[MS_APP_SESSION_KEY] = {
            'state': answer['state'],
            'code_verifier': verifier,
            'redirect_uri': answer['redirect_uri'],
            'admin_consent': bool(admin_consent),
            'started': time.time(),
        }
        return url, answer['state']

    # -------------------------------------------------------------------------
    # Moving off an own app registration
    # -------------------------------------------------------------------------

    @api.depends('provider', 'registration', 'client_id', 'client_secret_encrypted',
                 'tenant_id')
    def _compute_own_registration(self):
        for record in self:
            record.has_own_registration = record.provider == 'outlook' and any(
                record[name] for name in ('client_id', 'client_secret_encrypted', 'tenant_id'))
            record.own_account_count = record._own_accounts_left() \
                if record.uses_pantalytics_app() else 0

    def _own_accounts_left(self):
        """How many connected accounts still refresh with the own app."""
        self.ensure_one()
        return self.env['pan.mail.account'].sudo().with_context(active_test=False).search_count([
            ('provider', '=', self.provider), ('registration', '=', 'own'),
            ('connected', '=', True)])

    def action_switch_to_pantalytics(self):
        """Move an own-app row to the Pantalytics app, in one click.

        Needs this Odoo connected to Pantalytics, because every sign-in from
        now on starts at our platform. The own app's client id, secret and
        tenant stay on the row: the accounts it issued tokens to keep
        refreshing with them, and their people are asked to reconnect once
        (`res.users._pan_mail_should_prompt_reconnect`).

        The administrator who switches signs in through the app straight
        away, in the same transaction: a platform that cannot start the
        round undoes the switch, and a tenant that wants an administrator to
        approve the app says so on that first round, where the person most
        likely to approve it is the one reading (§9.20).
        """
        self.ensure_one()
        if self.provider != 'outlook' or self.registration != 'own':
            raise UserError(_('Only a Microsoft 365 provider on its own Azure '
                              'app moves off it.'))
        if not self._pantalytics_connected():
            raise UserError(pantalytics_not_connected())
        self.registration = 'pantalytics'
        _logger.info('[OAuth] Microsoft 365 switched to the Pantalytics app by %s; %s '
                     'account(s) still refresh with the own app',
                     self.env.user.login, self._own_accounts_left())
        return self._sign_in_from_form()

    @api.model
    def _forget_unused_own_registration(self):
        """Clear the own app's client id, secret and tenant once nothing
        refreshes with them any more (#369).

        The row has moved to the Pantalytics app and no connected account is
        still `own`: the last person signed in again, disconnected or was
        removed. Nobody presses anything for this; a button that could only
        ever be pressed at one moment is the system's to do at that moment.
        Called by `pan.mail.account` when an account changes, and by the
        daily heartbeat cron as the net under it. Returns whether it cleared.
        """
        row = self.current()
        if not row or not row.uses_pantalytics_app() or not row.has_own_registration:
            return False
        if row._own_accounts_left():
            return False
        row.write({'client_id': False, 'client_secret': False, 'tenant_id': False})
        _logger.info('[OAuth] Nobody signs in through the own app registration any '
                     'more; its credentials were removed')
        return True

    # -------------------------------------------------------------------------
    # One row
    # -------------------------------------------------------------------------

    @api.model
    def current(self):
        """The provider this database is set up for, or an empty recordset.

        Every caller that used to search for the in-use row asks this instead,
        so "which provider" is answered in one place rather than by a domain
        repeated across the module.
        """
        return self.sudo().search([], limit=1)

    @api.model
    def action_open_current(self):
        """The row as a form, made first when there is none yet.

        Settings step 2's row opens this. A form with `res_id` is the saved
        row and never a new one: `current()` is the only row the single-row
        constraint allows, and a create-mode form saved next to it is refused
        by that same constraint after the admin typed into it. With no row
        yet, one is made as `DEFAULT_PROVIDER` (Microsoft 365 through Mail
        Pro's app, nothing to type) and saved, so the form opens on a
        record and on its Sign in button, not on `/new` with an unsaved
        record's icons (3 Nov, #382). The form's Provider field is the
        choice for anybody on Google Workspace or IMAP/SMTP.
        """
        action = self.env['ir.actions.act_window']._for_xml_id(
            'pan_mail_pro.action_pan_mail_provider')
        row = self.current() or self.create({'provider': DEFAULT_PROVIDER})
        action.update({
            'name': _('Email Provider'),
            'res_id': row.id,
            'view_mode': 'form',
            'views': [(self.env.ref('pan_mail_pro.view_pan_mail_provider_form').id, 'form')],
            'context': {'drill_title': _('Email Provider')},
        })
        return action

    # -------------------------------------------------------------------------
    # The level (#508, docs/plans/setup-flow.md)
    # -------------------------------------------------------------------------

    def level_label(self):
        """The provider as the level names it: the provider's own product."""
        self.ensure_one()
        return dict(LEVEL_LABELS).get(self.provider) or _('Email Provider')

    @api.depends('provider', 'client_id', 'client_secret_encrypted', 'tenant_id',
                 'registration', 'pantalytics_client_id')
    @api.depends_context('uid')
    def _compute_level(self):
        on_copy = database_is_copy(self.env)
        for record in self:
            record.invalidate_recordset(['status', 'connected', 'credentials_set'])
            if on_copy and (record.status == 'connected' or record._in_use()):
                # A copy dropped every credential on purpose: production's
                # sign-ins, read and not red, and nothing to sign in with.
                record.level_title = record.level_label()
                groups = record._signed_in_groups(on_copy=True)
            elif record.status == 'connected':
                record.level_title = record.level_label()
                groups = record._signed_in_groups()
            elif record._in_use():
                # Mailboxes or sign-ins on this provider: it is the one, and
                # nobody is signed in to it now. A choice would offer to
                # move every mailbox to another provider with one click.
                record.level_title = record.level_label()
                groups = [{'rows': [{
                    'key': 'sign_in', 'label': _('Sign In Again'), 'action': True,
                    'chevron': False, 'count': 1}]}]
            else:
                record.level_title = _('Email Provider')
                groups = record._choice_groups()
            record.level_rows = json.dumps({'groups': groups})

    @api.depends_context('uid')
    def _compute_domain_rows(self):
        setup = self.env['pan.mail.setup']
        for record in self:
            proposed = setup._proposed_domains()
            rows = [{'key': 'domain:%s' % name, 'label': display_host(name),
                     'pick': True, 'check': on, 'chevron': False}
                    for name, on in proposed]
            groups = [{'rows': rows}] if rows else []
            groups.append({'rows': [{'key': 'save_domains', 'label': _('Save Domains'),
                                     'action': True, 'chevron': False,
                                     'disabled': not any(on for _name, on in proposed)}]})
            record.domain_rows = json.dumps({'groups': groups})

    @api.depends_context('uid')
    def _compute_notification_rows(self):
        Mailbox = self.env['pan.mail.mailbox'].sudo()
        on_copy = database_is_copy(self.env)
        for record in self:
            rows = []
            for mailbox in Mailbox.search([('email', '!=', False)]):
                row = {'key': 'notify:%s' % mailbox.id, 'label': mailbox.email,
                       'chevron': False, 'pick': True}
                if mailbox.is_notification_mailbox:
                    row['check'] = True
                if not on_copy and notification_problem(mailbox) is not None:
                    row['count'] = 1
                rows.append(row)
            groups = [{'rows': rows}] if rows else []
            groups.append({'rows': [{'key': 'new_mailbox', 'label': _('New Mailbox'),
                                     'action': True, 'chevron': False}]})
            record.notification_rows = json.dumps({'groups': groups})

    @api.depends('provider', 'registration', 'client_id', 'client_secret_encrypted',
                 'tenant_id')
    @api.depends_context('uid')
    def _compute_registration_reason(self):
        """Why a customer's own Azure app needs somebody, from what the
        module saw: Microsoft refused its secret (`pan.mail.error`, since
        the row last changed), or a sign-in through it died. Only what broke
        after the first set-up (a mailbox exists) is a reason: a working own
        app is no fault, and the move to Mail Pro's app is an ordinary row
        on its level (#369, DESIGN_SYSTEM.md *Red only for what broke*)."""
        for record in self:
            record.registration_reason = False
            record.registration_fix = False
            if record.provider != 'outlook' or record.registration != 'own':
                continue
            reason = record._registration_problem()
            if reason:
                record.registration_reason, record.registration_fix = reason

    def _registration_problem(self):
        self.ensure_one()
        if not self.env['pan.mail.mailbox'].sudo().search_count([], limit=1):
            return None
        errors = self.env['pan.mail.error'].sudo().search([
            ('provider', 'in', ('outlook', False)),
            ('create_date', '>=', self.write_date or fields.Datetime.now()),
        ], order='id desc', limit=20)
        text = ' '.join((error.message or '').lower() for error in errors)
        if 'aadsts7000222' in text or ('client secret' in text and 'expired' in text):
            return _('Secret Expired'), 'sign_in'
        if 'aadsts7000215' in text or 'client secret value is wrong' in text:
            return _('Secret Refused'), 'sign_in'
        if 'application credentials' in text or 'invalid_client' in text:
            return _('App Refused'), 'sign_in'
        own = self.env['pan.mail.account'].sudo().with_context(active_test=False).search([
            ('provider', '=', 'outlook'), ('registration', '=', 'own')])
        if own and not any(own.mapped('connected')):
            return _('Sign-In Expired'), 'sign_in'
        return None

    def _in_use(self):
        """Does anything already belong to this provider: a sign-in, or a
        mailbox? Then it is not a choice any more."""
        self.ensure_one()
        if not self.provider:
            return False
        domain = [('provider', '=', self.provider)]
        return bool(
            self.env['pan.mail.account'].sudo().search_count(domain, limit=1)
            or self.env['pan.mail.mailbox'].sudo().search_count(domain, limit=1))

    def _choice_rows(self):
        """The three providers, as the Provider pop-up offers them."""
        return [
            {'key': 'outlook', 'label': _('Microsoft 365'), 'glyph': 'microsoft'},
            {'key': 'gmail', 'label': _('Google Workspace'), 'glyph': 'google'},
            {'key': 'imap', 'label': _('Other (IMAP/SMTP)'), 'glyph': 'envelope'},
        ]

    def _choice_groups(self):
        """Nothing signed in yet (the Mail Pro canvas, V3, V6 and V7): the
        Provider as a pop-up in its row, then the sign-in that provider asks
        for. Google Workspace first wants its own app, one level down;
        IMAP/SMTP its server and login, on the account. A sign-in that ended
        on Microsoft's approval screen says so in red (E1)."""
        self.ensure_one()
        groups = [{'rows': [{'key': 'provider', 'label': _('Provider'),
                             'control': 'select', 'field': 'provider'}]}]
        if self.provider == 'gmail':
            app = {'key': 'app', 'label': _('Client ID')}
            if self.client_id:
                app['value'] = '\u2026' + self.client_id[-12:]
            else:
                app['todo'] = True
            settle_set_up(self.env, [app])
            groups.append({'title': _('Your Google App'), 'rows': [app]})
            sign_in = {'key': 'sign_in', 'label': _('Sign In with Google'),
                       'action': True, 'chevron': False}
            if not self.credentials_set:
                sign_in.update(disabled=True, reason=_('Set Up Your Google App First'))
            groups.append({'rows': [sign_in]})
        elif self.provider == 'imap':
            groups.append({'rows': [{'key': 'sign_in', 'label': _('Sign In'),
                                     'action': True, 'chevron': False}]})
        else:
            sign_in = {'key': 'sign_in', 'label': _('Sign In with Microsoft'),
                       'action': True, 'chevron': False}
            if self.registration != 'own' and not self._pantalytics_connected():
                sign_in.update(disabled=True, reason=_('Connect Pantalytics First'))
            if self._sign_in_outcome() == 'approval':
                groups[0]['rows'].append({
                    'key': 'approval', 'label': _('Admin Approval Needed'), 'count': 1})
                groups.append({'rows': [{
                    'key': 'copy_approval', 'label': _('Copy Approval Link'),
                    'action': True, 'chevron': False}, sign_in]})
            else:
                groups.append({'rows': [sign_in]})
        return groups

    @api.model
    def _sign_in_outcome(self):
        """`approval` while this session's last sign-in ended on Microsoft
        asking for an administrator's approval (`SIGN_IN_OUTCOME_KEY`), or
        never came back at all (`SIGN_IN_UNANSWERED_AFTER`)."""
        if not request:
            return None
        outcome = (request.session.get(SIGN_IN_OUTCOME_KEY) or {}).get('kind')
        if outcome:
            return outcome
        pending = request.session.get(MS_APP_SESSION_KEY) or {}
        started = pending.get('started')
        if started and not pending.get('admin_consent') \
                and time.time() - started > SIGN_IN_UNANSWERED_AFTER:
            return 'approval'
        return None

    def _other_account(self):
        """The address the reader signed in with when it is not the one on
        their user, while the first run has made no mailbox yet (the Mail
        Pro canvas, E2): a shared address such as info@ signed in by mistake
        would become the admin's own mailbox. None otherwise."""
        self.ensure_one()
        setup = self.env['pan.mail.setup']
        if setup.first_run_done() or self.env['pan.mail.mailbox'].sudo().search_count(
                [], limit=1):
            return None
        own = (self.env.user.email or '').strip().lower()
        if '@' not in own:
            return None
        account = self.env['pan.mail.account'].sudo().search([
            ('user_id', '=', self.env.uid), ('provider', '=', self.provider),
            ('connected', '=', True)], limit=1)
        if account.email and account.email.strip().lower() != own:
            return account
        return None

    def _signed_in_groups(self, on_copy=False):
        """Signed in: what is the company's and nobody's own (the Mail Pro
        canvas, S5 and G3). The provider; the app it signs in through when
        it is the customer's (Your Google App, Your Azure App; none for
        Mail Pro's own Microsoft app); the internal domains; and Disconnect,
        red and alone at the end, for every sign-in on it. Who is signed in
        and their own mailbox are each person's, on My Preferences.

        `on_copy`: what production set up, nothing red, no Set Up and no
        Disconnect: a copy starts and drops no sign-in."""
        self.ensure_one()
        seen = bool(self.env['pan.mail.mailbox'].sudo().search_count([], limit=1))
        provider = {'key': 'provider_name', 'label': _('Provider'),
                    'value': self.level_label(), 'chevron': False}
        rows = [provider]
        other = None if on_copy else self._other_account()
        if other:
            # E2: signed in as another address than the reader's own. The
            # red row takes it as theirs after all; Sign In Again picks
            # another account.
            return [{'rows': rows + [{
                'key': 'other_account', 'label': _('Other Account'),
                'value': other.email, 'count': 1, 'chevron': False,
                'confirm': _('Use %s as your own address in Odoo?', other.email),
            }]}, {'rows': [{'key': 'sign_in_again', 'label': _('Sign In Again'),
                            'action': True, 'chevron': False}]}]
        mine = self.env['pan.mail.account'].sudo().search([
            ('user_id', '=', self.env.uid), ('provider', '=', self.provider),
            ('connected', '=', True)], limit=1)
        if mine and not on_copy:
            rows.append({'key': 'signed_in_as', 'label': _('Signed In As'),
                         'value': mine.email})
        app = self._app_row(on_copy)
        if app:
            rows.append(app)
        domains = domains_row(self.env, seen)
        if on_copy:
            domains['chevron'] = False
        rows.append(domains)
        settle_set_up(self.env, rows)
        groups = [{'rows': rows}]
        if not on_copy:
            groups.append({'rows': [{
                'key': 'disconnect', 'label': _('Disconnect'), 'destructive': True,
                'chevron': False,
                'confirm': _('Every sign-in with %s is removed, for everybody. Mail '
                             'stops until someone signs in again.', self.level_label()),
            }]})
        return groups

    def _app_row(self, on_copy=False):
        """The customer's own app registration as a row: Google Workspace's
        OAuth client, or an own Azure app. None on Mail Pro's own app, which
        has nothing to configure. Red with the reason one level down."""
        self.ensure_one()
        if self.provider == 'gmail':
            label = _('Your Google App')
        elif self.provider == 'outlook' and self.registration == 'own':
            label = _('Your Azure App')
        else:
            return None
        row = {'key': 'app', 'label': label}
        if self.registration_reason and not on_copy:
            row['count'] = 1
        elif self.client_id:
            row['value'] = _('Client ID %s', '\u2026' + self.client_id[-4:])
        return row

    def level_count(self):
        """The red count Settings' Email Provider row carries: the sum of
        the counts on this level, so the number leads to where it is."""
        self.ensure_one()
        groups = json.loads(self.level_rows or '{}').get('groups', [])
        return sum(row.get('count') or 0 for group in groups for row in group['rows'])

    def action_open_row(self, key):
        """What a row of the level opens (`mailpro_rows`)."""
        self.ensure_one()
        if key in ('outlook', 'gmail', 'imap'):
            if self.provider != key:
                if self._in_use():
                    raise UserError(_(
                        'Mailboxes and sign-ins already use %s. Sign in again '
                        'there, or remove them first.') % self.level_label())
                self.provider = key
            if key == 'outlook':
                if self.registration == 'own':
                    return self.action_switch_to_pantalytics()
                return self.action_connect_myself()
            if key == 'gmail':
                return self._open_registration_level()
            return self._open_imap_account()
        if key == 'sign_in':
            if not self.uses_oauth:
                return self._open_imap_account()
            if self.status == 'not_configured' and not self.uses_pantalytics_app():
                # A value of the registration is gone: the level that names
                # it, rather than a sign-in the provider would refuse.
                return self._open_registration_level()
            return self.action_connect_myself()
        if key in ('signed_in', 'azure_app', 'app'):
            if self.provider == 'gmail' or (
                    self.provider == 'outlook' and self.registration == 'own'):
                return self._open_registration_level()
            return False
        if key == 'provider_name':
            return self._open_my_sign_in()
        if key == 'signed_in_as':
            return self.env.user.action_pan_mail_open_signed_in()
        if key == 'copy_approval':
            return self._copy_approval_link()
        if key == 'approval':
            return {'type': 'ir.actions.act_url', 'target': 'self',
                    'url': '/mail_pro/connect?admin_consent=1'}
        if key == 'other_account':
            other = self._other_account()
            if other:
                self.env.user.sudo().email = other.email
            return False
        if key == 'sign_in_again':
            return self.with_context(pan_mail_prompt='select_account')._sign_in_from_form()
        if key.startswith('domain:'):
            self.env['pan.mail.setup'].toggle_proposed_domain(key[len('domain:'):])
            return False
        if key == 'save_domains':
            self.env['pan.mail.setup'].save_proposed_domains()
            from .res_users import SETTINGS_URL
            return {'type': 'ir.actions.act_url', 'target': 'self', 'url': SETTINGS_URL}
        if key == 'my_mailbox':
            personal = self.env.user.x_pan_mail_personal_mailbox_id
            if not personal:
                return self.action_connect_myself()
            return self._open_mailbox(personal)
        if key == 'domains':
            if self.env['pan.mail.setup']._proposed_domains():
                return self._open_domains_level()
            return self.env['ir.actions.act_window']._for_xml_id(
                'pan_mail_pro.action_pan_mail_domain')
        if key == 'notification':
            if self.env['pan.mail.mailbox'].sudo().search_count([], limit=1):
                return self._open_notification_level()
            return self._new_notification_mailbox()
        if key == 'new_mailbox':
            return self._new_notification_mailbox()
        if key.startswith('notify:'):
            return self._make_notification_mailbox(int(key[len('notify:'):]))
        if key == 'disconnect':
            return self.action_disconnect_provider()
        return False

    def _open_domains_level(self):
        """The Internal Domains level of the first run: the domains the
        sign-in proposed, each ticked or not, and Save Domains."""
        title = _('Internal Domains')
        return {
            'type': 'ir.actions.act_window',
            'name': title,
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(self.env.ref(
                'pan_mail_pro.view_pan_mail_provider_domains_form').id, 'form')],
            'target': 'current',
            'context': {'drill_title': title},
        }

    def _copy_approval_link(self):
        """Copy Approval Link (the Mail Pro canvas, E1): the address an
        administrator of the Microsoft organization opens to approve Mail Pro
        once, for everybody. It is this Odoo's own approval route, so they
        sign in to Odoo first and the round comes back here."""
        base = self.env['ir.config_parameter'].sudo().get_param('web.base.url') or ''
        return {
            'type': 'ir.actions.client',
            'tag': 'pan_mail_pro.copy_text',
            'params': {'text': base.rstrip('/') + '/mail_pro/connect?admin_consent=1',
                       'message': _('Approval link copied. Send it to an administrator '
                                    'of your Microsoft 365 organization.')},
        }

    def _open_my_sign_in(self):
        """The Provider row: the reader's own sign-in on it (Signed In As,
        My Preferences' level), or the sign-in itself while they have none."""
        self.ensure_one()
        mine = self.env['pan.mail.account'].sudo().search([
            ('user_id', '=', self.env.uid), ('provider', '=', self.provider),
            ('connected', '=', True)], limit=1)
        if not mine:
            if not self.uses_oauth:
                return self._open_imap_account(mine=True)
            return self.action_connect_myself()
        return self.env.user.action_pan_mail_open_signed_in()

    def action_disconnect_provider(self):
        """Disconnect, on the Email Provider level: every sign-in on this
        provider lets go of its credentials, everybody's. The accounts stay,
        so a person who signs in again finds their mailbox as it was."""
        self.ensure_one()
        if not self.env.user.has_group('base.group_system'):
            raise UserError(_('Only an administrator can disconnect the email provider.'))
        accounts = self.env['pan.mail.account'].sudo().with_context(active_test=False).search(
            [('provider', '=', self.provider)])
        accounts.write({
            'access_token_encrypted': False,
            'refresh_token_encrypted': False,
            'token_expiry': False,
            'password_encrypted': False,
        })
        _logger.info('[OAuth] %s disconnected every sign-in on %s (%s accounts)',
                     self.env.user.login, self.provider, len(accounts))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Disconnected'),
                'message': _('Every sign-in with %s is removed.', self.level_label()),
                'type': 'info',
                'sticky': False,
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    def _open_notification_level(self):
        """The Notification Mailbox level: the mailboxes as rows, the one
        that sends ticked."""
        title = _('Notification Mailbox')
        return {
            'type': 'ir.actions.act_window',
            'name': title,
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(self.env.ref(
                'pan_mail_pro.view_pan_mail_provider_notification_form').id, 'form')],
            'target': 'current',
            'context': {'drill_title': title},
        }

    def _make_notification_mailbox(self, mailbox_id):
        """A row of the picker: that mailbox sends the notifications from
        now on, in one write that unticks the other (`_hand_over_
        notifications`), and the level closes. A mailbox that could not
        send them is refused, naming why."""
        mailbox = self.env['pan.mail.mailbox'].browse(mailbox_id).exists()
        if not mailbox:
            raise UserError(_('That mailbox no longer exists.'))
        if not mailbox.is_notification_mailbox:
            problem = notification_problem(mailbox.sudo())
            if problem:
                raise UserError(_('%(mailbox)s cannot send the notifications. %(why)s',
                                  mailbox=mailbox.email, why=problem))
            mailbox.write({'is_notification_mailbox': True})
        return {'type': 'ir.actions.act_window_close', 'mailpro_back': True}

    def _new_notification_mailbox(self):
        """A new mailbox, ticked already. A notification mailbox needs an
        owner whose sign-in sends with it (`_check_owner_required`): the
        person setting it up, which they can change before saving. It is
        shared all the same, since it is not an address they signed in
        with."""
        action = self.env['ir.actions.act_window']._for_xml_id(
            'pan_mail_pro.action_pan_mail_mailbox')
        action.update({'name': _('New Mailbox'), 'view_mode': 'form',
                       'views': [(False, 'form')],
                       'context': {'pan_mail_verify_on_save': True,
                                   'default_is_notification_mailbox': True,
                                   'default_owner_user_id': self.env.uid}})
        return action

    def _open_mailbox(self, mailbox):
        action = self.env['ir.actions.act_window']._for_xml_id(
            'pan_mail_pro.action_pan_mail_mailbox')
        action.update({'res_id': mailbox.id, 'view_mode': 'form',
                       'views': [(False, 'form')]})
        return action

    def _open_registration_level(self):
        """One level down: the application registration's values and Sign
        In. Google Workspace's OAuth client, or a customer's own Azure app."""
        if self.provider == 'gmail':
            title, view = _('Google Workspace'), 'pan_mail_pro.view_pan_mail_provider_google_form'
        else:
            title, view = _('Your Azure App'), 'pan_mail_pro.view_pan_mail_provider_azure_form'
        return {
            'type': 'ir.actions.act_window',
            'name': title,
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(self.env.ref(view).id, 'form')],
            'target': 'current',
            'context': {'drill_title': title},
        }

    def _open_imap_account(self, mine=False):
        """Other (IMAP/SMTP): the account form, a server, login and password
        per address. The list once there is an account. `mine`: the
        reader's own account, their address and their user filled in."""
        action = self.env['ir.actions.act_window']._for_xml_id(
            'pan_mail_pro.action_pan_mail_account')
        action['context'] = {'default_provider': 'imap'}
        own = self._imap_accounts().filtered(lambda a: a.user_id == self.env.user)[:1] \
            if mine else None
        if own:
            # Already there: their account, not a second one the one-per-
            # provider rule would refuse at Save.
            action.update({'res_id': own.id, 'view_mode': 'form',
                           'views': [(False, 'form')]})
            return action
        if mine:
            action['context'].update(default_email=self.env.user.email or False,
                                     default_user_id=self.env.uid)
        if mine or not self._imap_accounts():
            action.update({'view_mode': 'form', 'views': [(False, 'form')]})
        return action

    @api.model
    def current_code(self):
        """The provider code a new mailbox or account belongs to.

        A database runs on one provider, so asking again on every mailbox is a
        question with one possible answer. `DEFAULT_PROVIDER` is the fallback
        for the window before setup, where nothing has said yet.
        """
        return self.current().provider or DEFAULT_PROVIDER

    @api.constrains('provider')
    def _check_single_row(self):
        """A second provider is refused rather than silently ignored.

        Without this the table would hold rows nothing reads: `current()`
        takes the first, and the second would sit there looking configured.
        """
        if self.search_count([]) > 1:
            existing = self.search([('id', 'not in', self.ids)], limit=1)
            raise ValidationError(_(
                'Mail Pro runs on one provider. Change the existing "%s" row, '
                'or delete it first.'
            ) % dict(PROVIDER_SELECTION).get(existing.provider, existing.provider))

    @api.constrains('provider', 'tenant_id')
    def _check_tenant_id(self):
        """Refuse a Tenant ID that cannot be one.

        Azure shows the Directory (tenant) ID, the Application (client) ID and
        the client secret on one screen, and the secret sits visually next to
        the other two. Pasting the secret into Tenant ID used to get as far as
        Microsoft, which answered AADSTS900023 -- their error, naming none of
        our fields, so the admin had to guess which of the three was wrong.
        Worse, the secret travelled there as a path segment of the login URL
        and has to be rotated afterwards.

        Same reasoning as the fail-closed domain gate: gate the configuration,
        not only the runtime. This is the last point at which the value is
        still inside the database.
        """
        for record in self:
            if record.provider != 'outlook':
                continue
            tenant = (record.tenant_id or '').strip()
            if tenant and not (
                tenant.lower() in TENANT_LITERALS
                or _GUID_RE.match(tenant)
                or _DOMAIN_RE.match(tenant)
            ):
                raise ValidationError(_(
                    'That is not a Tenant ID. Azure calls it the '
                    '"Directory (tenant) ID" on the app registration overview: '
                    'a GUID, or your verified domain. It is not the client '
                    'secret, which belongs in the Client Secret field.'
                ))
