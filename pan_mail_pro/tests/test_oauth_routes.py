# -*- coding: utf-8 -*-
"""The five routes this module opens, and the one that hands over credentials.

The OAuth callback is where a consent grant turns into a stored refresh token
and a mailbox. It had no test of any kind: `tests/test_connect_banner.py`
followed the button as far as the provider's consent screen and stopped there,
which is the half that cannot leak anything.

Two things are guarded here. The route surface, so a new route cannot land
`auth='public'` without somebody saying so out loud. And the callback itself,
whose failure modes are all silent by design: it renders a page either way, so
"it worked" and "it refused" look the same from the outside unless the test
looks at what was written.
"""
import ast
import os
from unittest.mock import patch
from urllib.parse import quote

from odoo.tests import HttpCase, TransactionCase, tagged

from odoo.addons.pan_mail_pro.models.res_users import (
    INBOX_URL,
    SETTINGS_URL,
    SIGN_IN_BACK_KEY,
    SIGN_IN_NOTICE_KEY,
)
from .common import groups_field
from .common import session_store

GRAPH = 'odoo.addons.pan_mail_pro.models.providers.microsoft.graph_client.MicrosoftGraphClient'
CONTROLLER = 'odoo.addons.pan_mail_pro.controllers.main.MailProOAuthController'

CONTROLLERS = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'controllers')

# Every route this module declares, with the authentication it is allowed to
# use. Adding a row here is the moment to ask who may call the thing.
DECLARED_ROUTES = {
    '/mail_pro/connect': 'user',
    '/microsoft_oauth/callback': 'user',
    '/google_oauth/callback': 'user',
    '/mail_pro/pantalytics/return': 'user',
    '/mail_pro/microsoft/return': 'user',
}


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestRouteSurface(TransactionCase):
    """What this module exposes over HTTP, listed on purpose.

    Read from the source rather than from the registry: a decorator is a fact
    about the file, and the file is what a reviewer looks at. It also means
    this keeps working when Odoo moves its routing internals, which it does.
    """

    def _routes(self):
        found = {}
        for name in sorted(os.listdir(CONTROLLERS)):
            if not name.endswith('.py'):
                continue
            with open(os.path.join(CONTROLLERS, name), encoding='utf-8') as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for decorator in node.decorator_list:
                    if not isinstance(decorator, ast.Call):
                        continue
                    attribute = decorator.func
                    if getattr(attribute, 'attr', None) != 'route':
                        continue
                    auth = 'none'
                    for keyword in decorator.keywords:
                        if keyword.arg == 'auth':
                            auth = ast.literal_eval(keyword.value)
                    for argument in decorator.args:
                        for route in ([ast.literal_eval(argument)]
                                      if isinstance(argument, ast.Constant)
                                      else ast.literal_eval(argument)):
                            found[route] = auth
        return found

    def test_every_route_is_declared_here(self):
        """A new route arrives with a decision about who may call it.

        The list above is the decision. A route that is not on it fails this
        test rather than shipping with whatever `auth` was copied from its
        neighbour.
        """
        self.assertEqual(self._routes(), DECLARED_ROUTES)

    def test_nothing_is_public(self):
        """Every one of them is behind a login.

        The callback writes credentials, the connect route reads the user's
        provider, and the return route takes an approval key. None of that has
        an anonymous version.
        """
        public = [route for route, auth in self._routes().items()
                  if auth != 'user']
        self.assertFalse(public, 'routes reachable without a login: %s' % public)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestOAuthCallback(HttpCase):
    """The route that turns a consent grant into a mailbox."""

    def setUp(self):
        super().setUp()
        self.env['pan.mail.domain'].set_domains(['company.test'])
        self.env['pan.mail.provider'].create({
            'provider': 'outlook',
            'client_id': 'id',
            'client_secret': 'secret',
            'tenant_id': '11111111-2222-3333-4444-555555555555',
        })
        self.user = self.env['res.users'].create({
            'name': 'Nora Employee',
            'login': 'nora@company.test',
            'password': 'nora@company.test',
            'email': 'nora@company.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })
        self.authenticate('nora@company.test', 'nora@company.test')

    def _arm_state(self, state='nonce-123'):
        self.user.sudo().x_pan_mail_oauth_state = state
        return state

    def _callback(self, **params):
        query = '&'.join(f'{key}={value}' for key, value in params.items())
        return self.url_open(f'/microsoft_oauth/callback?{query}', allow_redirects=False)

    def _stored(self):
        return session_store().get(self.session.sid)

    def _started_from(self, back):
        """A sign-in in flight that started on `back`, as
        `res.users._pan_mail_remember_back` leaves it."""
        self.session[SIGN_IN_BACK_KEY] = back
        session_store().save(self.session)

    def _accounts(self):
        return self.env['pan.mail.account'].sudo().search(
            [('user_id', '=', self.user.id)])

    def _ledger(self):
        """What the callback wrote to the error ledger (tests/ledger.py keeps
        the rows in this transaction)."""
        return self.env['pan.mail.error'].sudo().search(
            [('code', '=', 'oauth.callback_failed')])

    def _grant(self, email, tokens=None):
        """The provider's side of a consent: a code that exchanges, and a /me
        that names `email` -- or, when it is None, a /me that failed, which
        every client reports as no address rather than by raising."""
        tokens = tokens or {'access_token': 'at', 'refresh_token': 'rt',
                            'token_expiry': '2030-01-01 00:00:00'}
        return (patch(f'{GRAPH}._exchange_code_for_tokens', return_value=tokens),
                patch(f'{GRAPH}.read_user_info', return_value={'email': email, 'name': None}))

    # ------------------------------------------------------------------ happy

    def test_a_grant_becomes_an_account_and_a_mailbox(self):
        self._arm_state()
        tokens = {'access_token': 'at', 'refresh_token': 'rt',
                  'token_expiry': '2030-01-01 00:00:00'}
        with patch(f'{GRAPH}._exchange_code_for_tokens', return_value=tokens), \
             patch(f'{GRAPH}.read_user_info', return_value={'email': 'nora@company.test', 'name': None}):
            response = self._callback(code='authcode', state='nonce-123')

        self.assertEqual(response.status_code, 303)
        self.assertEqual(self._stored()[SIGN_IN_NOTICE_KEY], {
            'type': 'success', 'message': 'Signed in as nora@company.test'})

        account = self._accounts()
        self.assertEqual(len(account), 1)
        self.assertEqual(account.email, 'nora@company.test')

        mailbox = self.env['pan.mail.mailbox'].sudo().search(
            [('email', '=ilike', 'nora@company.test')])
        self.assertEqual(len(mailbox), 1, 'one click, one mailbox')
        self.assertEqual(mailbox.owner_user_id, self.user)
        self.assertEqual(self.user.sudo().x_default_mailbox_id, mailbox)

    def test_a_user_with_no_email_gets_the_signed_in_address(self):
        """A fresh Odoo.sh admin has no email on the user (3 Nov); the
        address the provider vouched for fills it."""
        self.user.sudo().email = False
        self._arm_state()
        exchange, me = self._grant('nora@company.test')
        with exchange, me:
            self._callback(code='authcode', state='nonce-123')
        self.user.invalidate_recordset()
        self.assertEqual(self.user.email, 'nora@company.test')

    def test_an_email_already_there_stays(self):
        """Different from the sign-in, and still the user's: "Signed in as"
        shows the difference, nothing here enforces one."""
        self.user.sudo().email = 'nora.private@elsewhere.test'
        self._arm_state()
        exchange, me = self._grant('nora@company.test')
        with exchange, me:
            response = self._callback(code='authcode', state='nonce-123')
        self.assertEqual(response.status_code, 303)
        self.user.invalidate_recordset()
        self.assertEqual(self.user.email, 'nora.private@elsewhere.test')
        self.assertEqual(self._accounts().email, 'nora@company.test')

    def test_a_mailbox_that_failed_for_want_of_a_token_gets_another_go(self):
        mailbox = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'nora@company.test',
            'provider': 'outlook',
            'owner_user_id': self.user.id,
        })
        mailbox.write({'state': 'error', 'error_message': 'No token'})

        self._arm_state()
        tokens = {'access_token': 'at', 'refresh_token': 'rt',
                  'token_expiry': '2030-01-01 00:00:00'}
        with patch(f'{GRAPH}._exchange_code_for_tokens', return_value=tokens), \
             patch(f'{GRAPH}.read_user_info', return_value={'email': 'nora@company.test', 'name': None}):
            self._callback(code='authcode', state='nonce-123')

        mailbox.invalidate_recordset()
        self.assertEqual(mailbox.state, 'draft')
        self.assertFalse(mailbox.error_message)

    # ----------------------------------------------------------- where it lands

    def test_a_sign_in_that_works_lands_where_it_started(self):
        """No page in between (#370): straight back to the screen the button
        was on, which says who signed in, once."""
        self._started_from('/odoo/action-42/7?view_type=form')
        self._arm_state()
        exchange, me = self._grant('nora@company.test')
        with exchange, me:
            response = self._callback(code='authcode', state='nonce-123')
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers['Location'].endswith(
            '/odoo/action-42/7?view_type=form'), response.headers['Location'])
        self.assertNotIn(SIGN_IN_BACK_KEY, self._stored(), 'good once')

        info = self.make_jsonrpc_request('/web/session/get_session_info', {})
        self.assertEqual(info['pan_mail_notice']['message'], 'Signed in as nora@company.test')
        again = self.make_jsonrpc_request('/web/session/get_session_info', {})
        self.assertFalse(again['pan_mail_notice'], 'shown on one page load, not every one')

    def test_a_failed_sign_in_links_back_where_it_started(self):
        self._started_from('/odoo/action-42/7')
        self._arm_state()
        response = self._callback(error='access_denied', error_description='User+said+no',
                                  state='nonce-123')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Connection Failed', response.text)
        self.assertIn('href="/odoo/action-42/7"', response.text)
        self.assertNotIn('href="/odoo"', response.text)

    def test_a_back_on_another_host_is_refused(self):
        exchange, me = self._grant('nora@company.test')
        for back in ('https://evil.test/odoo', '//evil.test/odoo', '/\\evil.test/odoo',
                     'odoo/settings'):
            with self.subTest(back=back), exchange, me:
                self._started_from(back)
                self._arm_state()
                response = self._callback(code='authcode', state='nonce-123')
                self.assertEqual(response.status_code, 303)
                self.assertTrue(response.headers['Location'].endswith(INBOX_URL),
                                response.headers['Location'])
                self.assertNotIn('evil.test', response.headers['Location'])

    def test_no_known_start_lands_an_administrator_on_settings(self):
        self.authenticate('admin', 'admin')
        self.env.ref('base.user_admin').sudo().x_pan_mail_oauth_state = 'nonce-admin'
        exchange, me = self._grant('admin@company.test')
        with exchange, me:
            response = self._callback(code='authcode', state='nonce-admin')
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers['Location'].endswith(SETTINGS_URL),
                        response.headers['Location'])

    def test_the_banner_s_start_is_kept(self):
        """`/mail_pro/connect?back=` from the banner, and the same tab."""
        back = '/odoo/action-pan_mail_pro.action_pan_mail_conversation?mailbox=3'
        response = self.url_open(f'/mail_pro/connect?back={quote(back, safe="")}',
                                 allow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn('login.microsoftonline.com', response.headers['Location'])
        self.assertEqual(self._stored()[SIGN_IN_BACK_KEY], back)

    def test_a_button_s_start_is_the_screen_it_was_pressed_on(self):
        """A button is an RPC: its Referer is the screen. Settings loses its
        tab in a Referer, so it is named in full."""
        for screen, kept in (('/odoo/action-42/7', '/odoo/action-42/7'),
                             ('/odoo/settings', SETTINGS_URL)):
            with self.subTest(screen=screen):
                action = self.make_jsonrpc_request(
                    '/web/dataset/call_button/res.users/action_connect_mailbox', {
                        'model': 'res.users', 'method': 'action_connect_mailbox',
                        'args': [[self.user.id]], 'kwargs': {}},
                    headers={'Referer': self.base_url() + screen})
                self.assertEqual(action['target'], 'self', 'same tab, so it can come back')
                self.assertEqual(self._stored()[SIGN_IN_BACK_KEY], kept)

    # ----------------------------------------------------------------- refusal

    def test_the_provider_s_own_error_stores_nothing(self):
        self._arm_state()
        response = self._callback(error='access_denied',
                                  error_description='User+said+no',
                                  state='nonce-123')

        self.assertIn('Connection Failed', response.text)
        self.assertFalse(self._accounts())

    def test_a_replayed_state_is_refused(self):
        """The nonce is good once. A callback URL in somebody's history, or
        pasted from a log, is not a second grant."""
        self._arm_state()
        tokens = {'access_token': 'at', 'refresh_token': 'rt',
                  'token_expiry': '2030-01-01 00:00:00'}
        with patch(f'{GRAPH}._exchange_code_for_tokens', return_value=tokens), \
             patch(f'{GRAPH}.read_user_info', return_value={'email': 'nora@company.test', 'name': None}):
            self._callback(code='authcode', state='nonce-123')
            replay = self._callback(code='authcode', state='nonce-123')

        self.assertIn('Security validation failed', replay.text)

    def test_a_foreign_state_is_refused(self):
        self._arm_state()
        response = self._callback(code='authcode', state='somebody-elses-nonce')

        self.assertIn('Security validation failed', response.text)
        self.assertFalse(self._accounts())

    def test_no_state_at_all_is_refused(self):
        self._arm_state()
        response = self._callback(code='authcode')

        self.assertIn('Security validation failed', response.text)
        self.assertFalse(self._accounts())

    def test_a_grant_with_no_code_stores_nothing(self):
        self._arm_state()
        response = self._callback(state='nonce-123')

        self.assertIn('Connection Failed', response.text)
        self.assertFalse(self._accounts())

    def test_a_failed_exchange_says_so_and_stores_nothing(self):
        """The provider accepted the redirect and then refused the code. The
        page has to say that rather than claiming a connection."""
        self._arm_state()
        with patch(f'{GRAPH}._exchange_code_for_tokens',
                   side_effect=Exception('invalid_grant')):
            response = self._callback(code='expired', state='nonce-123')

        self.assertIn('Connection Failed', response.text)
        self.assertFalse(self._accounts())

    def test_a_grant_that_names_no_address_stores_nothing(self):
        """The guard that keeps B's tokens off A's row compares addresses,
        so a consent with no address is no consent: nothing stored, a page
        that says so, and a row in the ledger."""
        self._arm_state()
        exchange, me = self._grant(None)
        with exchange, me:
            response = self._callback(code='authcode', state='nonce-123')

        self.assertIn('Connection Failed', response.text)
        self.assertIn('did not say which address', response.text)
        self.assertFalse(self._accounts())
        row = self._ledger()
        self.assertEqual(len(row), 1)
        self.assertEqual(row.level, 'error')
        self.assertIn('did not say which address', row.message)

    def test_a_blank_address_never_lands_on_another_identity_s_tokens(self):
        """Connected as A, then a second consent whose /me fails. The tokens
        in hand may be B's, and with no address to compare, A's row used to
        take them unchallenged. A keeps what A had."""
        self._arm_state()
        exchange, me = self._grant('nora@company.test', tokens={
            'access_token': 'at-a', 'refresh_token': 'rt-a',
            'token_expiry': '2030-01-01 00:00:00'})
        with exchange, me:
            self._callback(code='authcode', state='nonce-123')

        self._arm_state('nonce-456')
        exchange, me = self._grant(None, tokens={
            'access_token': 'at-b', 'refresh_token': 'rt-b',
            'token_expiry': '2030-01-01 00:00:00'})
        with exchange, me:
            response = self._callback(code='authcode', state='nonce-456')

        self.assertIn('Connection Failed', response.text)
        account = self._accounts()
        account.invalidate_recordset()
        self.assertEqual(len(account), 1)
        self.assertEqual(account.email, 'nora@company.test')
        self.assertEqual(account._get_access_token(), 'at-a')
        self.assertEqual(account._get_refresh_token(), 'rt-a')

    def test_a_mailbox_that_cannot_be_claimed_is_said_and_in_the_ledger(self):
        """The credentials are the point and the mailbox the convenience: a
        claim the mailbox constraint refuses keeps the account, tells the
        person a mailbox is missing rather than claiming one, and leaves the
        reason in the ledger as a warning, where an administrator finds it."""
        self._arm_state()
        exchange, me = self._grant('nora@company.test')
        with exchange, me, patch(f'{CONTROLLER}._claim_personal_mailbox',
                                 side_effect=ValueError('the constraint said no')):
            response = self._callback(code='authcode', state='nonce-123')

        self.assertEqual(response.status_code, 303, 'signed in all the same')
        notice = self._stored()[SIGN_IN_NOTICE_KEY]
        self.assertEqual(notice['type'], 'warning')
        self.assertIn('Your mailbox is not set up yet', notice['message'])
        self.assertEqual(len(self._accounts()), 1)
        self.assertFalse(self.env['pan.mail.mailbox'].sudo().with_context(
            active_test=False).search([('owner_user_id', '=', self.user.id)]))
        row = self._ledger()
        self.assertEqual(len(row), 1)
        self.assertEqual(row.level, 'warning')
        self.assertIn('the constraint said no', row.message)

    def test_a_grant_before_the_domains_are_set_connects_the_account_and_no_mailbox(self):
        """Users are invited before setup is done, on purpose. The consent
        stores the credentials; the mailbox waits for the domain list, and the
        refusal of the mailbox must not read as a failed connection or leave
        a row past the gate."""
        self.env['pan.mail.domain'].sudo().search([]).unlink()
        self._arm_state()
        tokens = {'access_token': 'at', 'refresh_token': 'rt',
                  'token_expiry': '2030-01-01 00:00:00'}
        with patch(f'{GRAPH}._exchange_code_for_tokens', return_value=tokens), \
             patch(f'{GRAPH}.read_user_info', return_value={'email': 'nora@company.test', 'name': None}):
            response = self._callback(code='authcode', state='nonce-123')
        self.assertEqual(response.status_code, 303)
        self.assertEqual(len(self._accounts()), 1)
        self.assertFalse(self.env['pan.mail.mailbox'].sudo().with_context(
            active_test=False).search([('owner_user_id', '=', self.user.id)]))

    def test_the_first_run_proposes_the_domains_and_claims_nothing_yet(self):
        """Setup v3 (the Mail Pro canvas, V8 and V9): during the first run
        the sign-in proposes the internal domains and the admin saves them,
        so the gate stays closed and no mailbox is made until then."""
        self.env['pan.mail.domain'].sudo().search([]).unlink()
        self.env['pan.mail.mailbox'].sudo().with_context(active_test=False).search([]).unlink()
        self.env['ir.config_parameter'].sudo().set_param('pan_mail_pro.first_run_done', False)
        self.user.sudo().write({groups_field(self.env): [
            (4, self.env.ref('pan_mail_pro.group_mail_mailbox_manager').id)]})
        self._arm_state()
        exchange, me = self._grant('nora@company.test')
        with exchange, me:
            response = self._callback(code='authcode', state='nonce-123')
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.env['pan.mail.domain'].sudo().get_domains(), [])
        self.assertEqual(self.env['pan.mail.setup']._proposed_domains(), [('company.test', True)])
        self.assertFalse(self.env['pan.mail.mailbox'].sudo().search(
            [('email', '=ilike', 'nora@company.test')]))

    def test_an_admins_first_grant_proposes_the_domain_and_claims_the_mailbox(self):
        """#508 point 8: after the first run, the first sign-in of a mailbox
        manager fills an empty domain list with the signed-in domain, and
        then the mailbox claim the empty list would have refused goes
        through."""
        self.env['ir.config_parameter'].sudo().set_param('pan_mail_pro.first_run_done', 'True')
        self.env['pan.mail.domain'].sudo().search([]).unlink()
        self.user.sudo().write({groups_field(self.env): [
            (4, self.env.ref('pan_mail_pro.group_mail_mailbox_manager').id)]})
        self._arm_state()
        exchange, me = self._grant('nora@company.test')
        with exchange, me:
            response = self._callback(code='authcode', state='nonce-123')
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.env['pan.mail.domain'].sudo().get_domains(), ['company.test'])
        mailbox = self.env['pan.mail.mailbox'].sudo().search(
            [('email', '=ilike', 'nora@company.test')])
        self.assertEqual(mailbox.owner_user_id, self.user)

    def test_a_sign_in_after_a_provider_change_adds_its_domain_and_says_so(self):
        """The list still names the old provider's domains only: the new one
        joins it, the notice names it, and a reconnect never puts back a
        domain the admin took off afterwards."""
        Domain = self.env['pan.mail.domain'].sudo()
        Domain.set_domains(['old-tenant.test'])
        self.user.sudo().write({groups_field(self.env): [
            (4, self.env.ref('pan_mail_pro.group_mail_mailbox_manager').id)]})
        exchange, me = self._grant('nora@company.test')
        with exchange, me:
            self._arm_state()
            self._callback(code='authcode', state='nonce-123')
            self.assertEqual(sorted(Domain.get_domains()), ['company.test', 'old-tenant.test'])
            self.assertIn('company.test was added to the internal domains',
                          self._stored()[SIGN_IN_NOTICE_KEY]['message'])
            Domain.set_domains(['old-tenant.test'])
            self._arm_state()
            self._callback(code='authcode', state='nonce-123')
        self.assertEqual(Domain.get_domains(), ['old-tenant.test'])

    def test_a_portal_user_is_refused_at_the_callback(self):
        """A customer with a portal login and the callback URL: no account."""
        portal = self.env['res.users'].create({
            'name': 'Customer',
            'login': 'customer@example.test',
            'password': 'customer@example.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_portal').id])],
        })
        portal.sudo().x_pan_mail_oauth_state = 'nonce-portal'
        self.authenticate('customer@example.test', 'customer@example.test')
        tokens = {'access_token': 'at', 'refresh_token': 'rt',
                  'token_expiry': '2030-01-01 00:00:00'}
        with patch(f'{GRAPH}._exchange_code_for_tokens', return_value=tokens), \
             patch(f'{GRAPH}.read_user_info', return_value={'email': 'customer@example.test', 'name': None}):
            response = self._callback(code='authcode', state='nonce-portal')
        self.assertIn('Only internal users', response.text)
        self.assertFalse(self.env['pan.mail.account'].sudo().search(
            [('user_id', '=', portal.id)]))

    def test_a_shared_mailbox_is_never_repurposed(self):
        """Somebody configured `info@` on purpose. A personal grant for that
        address connects the account and leaves the mailbox alone."""
        shared = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'info@company.test',
            'provider': 'outlook',
        })
        self._arm_state()
        tokens = {'access_token': 'at', 'refresh_token': 'rt',
                  'token_expiry': '2030-01-01 00:00:00'}
        with patch(f'{GRAPH}._exchange_code_for_tokens', return_value=tokens), \
             patch(f'{GRAPH}.read_user_info', return_value={'email': 'info@company.test', 'name': None}):
            self._callback(code='authcode', state='nonce-123')

        shared.invalidate_recordset()
        self.assertFalse(shared.owner_user_id, 'still shared')
        self.assertTrue(self._accounts(), 'but the account was stored')

    # ------------------------------------------------------ an alias (#506/#507)

    def _alias_grant(self):
        """Nora signs in as nora@company.test; Microsoft lists her second
        domain on the same mailbox."""
        tokens = {'access_token': 'at', 'refresh_token': 'rt',
                  'token_expiry': '2030-01-01 00:00:00'}
        return (patch(f'{GRAPH}._exchange_code_for_tokens', return_value=tokens),
                patch(f'{GRAPH}.read_user_info', return_value={
                    'email': 'nora@company.test', 'name': None,
                    'addresses': ['nora@company.test', 'nora@company.nl']}))

    def test_a_plain_user_connects_their_own_alias_mailbox(self):
        """Sabine's case (#507): an administrator made her mailbox on the
        other domain, she is no mailbox manager, and her sign-in is the
        address on her login. The connect succeeds, the mailbox is her
        personal one, and no second mailbox appears for the same mail."""
        self.assertFalse(self.user.has_group('pan_mail_pro.group_mail_mailbox_manager'))
        self.env['pan.mail.domain'].set_domains(['company.test', 'company.nl'])
        mailbox = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'nora@company.nl', 'provider': 'outlook',
            'owner_user_id': self.user.id,
        })
        self.assertEqual(mailbox.mailbox_type, 'shared', 'the string match alone')
        self._arm_state()
        exchange, me = self._alias_grant()
        with exchange, me:
            response = self._callback(code='authcode', state='nonce-123')

        self.assertEqual(response.status_code, 303)
        self.assertEqual(self._stored()[SIGN_IN_NOTICE_KEY], {
            'type': 'success', 'message': 'Signed in as nora@company.test'})
        self.assertFalse(self._ledger())
        account = self._accounts()
        self.assertEqual(account.own_addresses, 'nora@company.test nora@company.nl')
        mailbox.invalidate_recordset()
        self.assertEqual(mailbox.mailbox_type, 'personal')
        self.assertEqual(mailbox.owner_user_id, self.user)
        self.assertEqual(self.env['pan.mail.mailbox'].sudo().with_context(
            active_test=False).search_count([('owner_user_id', '=', self.user.id)]), 1,
            'one mailbox: the alias is the same mail')

    def _signed_in_mailbox(self):
        return self.env['pan.mail.mailbox'].sudo().with_context(active_test=False).search(
            [('email', '=', 'nora@company.test')])

    def test_an_unowned_mailbox_at_an_alias_is_left_alone(self):
        """Somebody made or archived it without an owner, perhaps as a
        shared mailbox. A sign-in whose alias it turns out to be does not
        take it, nor wake it; the address signed in with gets its own."""
        self.env['pan.mail.domain'].set_domains(['company.test', 'company.nl'])
        mailbox = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'nora@company.nl', 'provider': 'outlook', 'active': False,
        })
        self._arm_state()
        exchange, me = self._alias_grant()
        with exchange, me:
            response = self._callback(code='authcode', state='nonce-123')

        self.assertEqual(response.status_code, 303)
        mailbox.invalidate_recordset()
        self.assertFalse(mailbox.owner_user_id)
        self.assertFalse(mailbox.active)
        own = self._signed_in_mailbox()
        self.assertEqual(own.owner_user_id, self.user)
        self.assertEqual(self.user.sudo().x_default_mailbox_id, own)

    def _sign_in_over(self, email, **vals):
        """A mailbox at `email` nobody owns, then Nora signs in as it."""
        mailbox = self.env['pan.mail.mailbox'].sudo().create(dict(
            {'email': email, 'provider': 'outlook'}, **vals))
        self.assertEqual(mailbox.mailbox_type, 'shared')
        self._arm_state()
        tokens = {'access_token': 'at', 'refresh_token': 'rt',
                  'token_expiry': '2030-01-01 00:00:00'}
        with patch(f'{GRAPH}._exchange_code_for_tokens', return_value=tokens), \
                patch(f'{GRAPH}.read_user_info', return_value={
                    'email': email, 'name': None, 'addresses': [email]}):
            self._callback(code='authcode', state='nonce-123')
        mailbox.invalidate_recordset()
        return mailbox

    def test_a_mailbox_made_before_its_person_signed_in_becomes_theirs(self):
        """An administrator made the mailbox weeks before its person signed
        in, and it stayed ownerless: Shared, unchecked, not synced."""
        mailbox = self._sign_in_over('nora@company.test')
        self.assertEqual(mailbox.owner_user_id, self.user)
        self.assertEqual(mailbox.mailbox_type, 'personal')
        self.assertEqual(mailbox.sync_level, 'replies')
        self.assertEqual(self.user.sudo().x_default_mailbox_id, mailbox)

    def test_an_ownerless_team_mailbox_stays_the_teams(self):
        mailbox = self._sign_in_over('info@company.test')
        self.assertFalse(mailbox.owner_user_id)
        self.assertEqual(mailbox.mailbox_type, 'shared')

    def test_a_blank_address_filled_in_by_the_sign_in_claims_nothing(self):
        """An admin with no address signs in as info@: the sign-in fills the
        address in, and that does not make the team's mailbox theirs."""
        self.user.sudo().email = False
        mailbox = self._sign_in_over('info@company.test')
        self.assertEqual(self.user.sudo().email, 'info@company.test')
        self.assertFalse(mailbox.owner_user_id)

    def test_an_archived_ownerless_mailbox_is_left_alone(self):
        mailbox = self._sign_in_over('nora@company.test', active=False)
        self.assertFalse(mailbox.owner_user_id)
        self.assertFalse(mailbox.active)

    def test_a_colleagues_default_sender_is_not_taken(self):
        colleague = self.env['res.users'].create({
            'name': 'Colleague', 'login': 'colleague@company.test',
            'email': 'colleague@company.test'})
        mailbox = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'nora@company.test', 'provider': 'outlook'})
        colleague.sudo().x_default_mailbox_id = mailbox
        self._arm_state()
        exchange, me = self._alias_grant()
        with exchange, me:
            self._callback(code='authcode', state='nonce-123')
        mailbox.invalidate_recordset()
        self.assertFalse(mailbox.owner_user_id)

    def test_an_alias_owned_by_somebody_else_still_gets_her_a_mailbox(self):
        """Left for an administrator, and no reason for Nora to end up with
        no default mailbox at all."""
        self.env['pan.mail.domain'].set_domains(['company.test', 'company.nl'])
        colleague = self.env['res.users'].create({
            'name': 'Colleague', 'login': 'colleague@company.test',
            'email': 'colleague@company.test',
        })
        theirs = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'nora@company.nl', 'provider': 'outlook',
            'owner_user_id': colleague.id,
        })
        self._arm_state()
        exchange, me = self._alias_grant()
        with exchange, me:
            self._callback(code='authcode', state='nonce-123')

        theirs.invalidate_recordset()
        self.assertEqual(theirs.owner_user_id, colleague)
        own = self._signed_in_mailbox()
        self.assertEqual(own.owner_user_id, self.user)
        self.assertEqual(self.user.sudo().x_default_mailbox_id, own)

    def test_an_alias_is_matched_whole_not_as_a_pattern(self):
        """`n_ra@` is not `nora@`: `=ilike` read the underscore as a
        wildcard, reactivated her other mailbox and made none for the
        address she signed in with."""
        self.env['pan.mail.domain'].set_domains(['company.test', 'company.nl'])
        other = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'nora@company.nl', 'provider': 'outlook',
            'owner_user_id': self.user.id, 'active': False,
        })
        self._arm_state()
        tokens = {'access_token': 'at', 'refresh_token': 'rt',
                  'token_expiry': '2030-01-01 00:00:00'}
        with patch(f'{GRAPH}._exchange_code_for_tokens', return_value=tokens), \
             patch(f'{GRAPH}.read_user_info', return_value={
                 'email': 'nora@company.test', 'name': None,
                 'addresses': ['nora@company.test', 'n_ra@company.nl']}):
            self._callback(code='authcode', state='nonce-123')

        other.invalidate_recordset()
        self.assertFalse(other.active)
        self.assertEqual(self._signed_in_mailbox().owner_user_id, self.user)
