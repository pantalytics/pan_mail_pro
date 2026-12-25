# -*- coding: utf-8 -*-
"""Who gets asked to connect their mailbox, and who is left alone.

The banner itself is four lines of OWL. The decision behind it is the part
worth guarding: it is shown on every screen, so every case where the button
would not work is a case where the module nags about something the reader
cannot do.
"""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.addons.pan_mail_pro.controllers.main import SETTINGS_URL
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, TransactionCase, tagged
from .common import groups_field


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestConnectBanner(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['pan.mail.domain'].set_domains(['company.test'])
        cls.user = cls.env['res.users'].create({
            'name': 'Nora Employee',
            'login': 'nora@company.test',
            'email': 'nora@company.test',
            groups_field(cls.env): [(6, 0, [cls.env.ref('base.group_user').id])],
        })

    def _set_up_provider(self, provider='gmail', **overrides):
        vals = {
            'provider': provider,
            'client_id': 'id', 'client_secret': 'secret',
        }
        vals.update(overrides)
        return self.env['pan.mail.provider'].create(vals)

    def test_no_provider_no_banner(self):
        """`action_connect_mailbox` raises without one, so the button is a
        dead end and the banner would be an invitation to an error dialog."""
        self.assertFalse(self.user._pan_mail_should_prompt_connect())

    def test_incomplete_registration_no_banner(self):
        """Half a provider is no provider: the consent URL cannot be built."""
        self._set_up_provider(client_secret=False)
        self.assertFalse(self.user._pan_mail_should_prompt_connect())

    def test_a_usable_provider_asks_the_user(self):
        self._set_up_provider()
        self.assertTrue(self.user._pan_mail_should_prompt_connect())

    def test_setup_being_unfinished_does_not_silence_it(self):
        """The first person to connect is usually the admin on step 3, who
        needs an owner for the notification mailbox. A banner that waits for
        setup waits for the thing it exists to unblock."""
        self._set_up_provider()
        self.assertFalse(self.env['pan.mail.setup'].is_ready())
        self.assertTrue(self.user._pan_mail_should_prompt_connect())

    def test_a_password_provider_has_nothing_to_click(self):
        """IMAP credentials are typed in by an administrator on the account.
        There is no sign-in screen to send this user to."""
        self._set_up_provider(provider='imap', client_id=False, client_secret=False)
        self.assertFalse(self.user._pan_mail_should_prompt_connect())

    def test_a_connected_user_is_left_alone(self):
        self._set_up_provider()
        self.env['pan.mail.account'].create({
            'email': 'nora@company.test',
            'provider': 'gmail',
            'user_id': self.user.id,
            'refresh_token': 'token',
        })
        self.assertTrue(self.user.x_pan_mail_connected)
        self.assertFalse(self.user._pan_mail_should_prompt_connect())

    def test_a_copy_never_invites_anyone(self):
        """Connecting on a staging restore hands a throwaway database real
        credentials. Same question `decrypt_value` asks, asked earlier."""
        self._set_up_provider()
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
        self.assertFalse(self.user._pan_mail_should_prompt_connect())

    def test_an_unconnected_instance_asks_nobody(self):
        """A new account is refused until the instance is connected to
        Pantalytics, so the button would end in a refusal after the consent
        screen. The banner stays away, and the button refuses first."""
        self._set_up_provider()
        real_gate = self.user.with_context(pan_mail_pro_real_gate=True)
        self.assertFalse(real_gate._pan_mail_should_prompt_connect())
        with self.assertRaisesRegex(UserError, 'Not connected to Pantalytics'):
            real_gate.action_connect_mailbox('gmail')
        self.env['pan.mail.license'].sudo().create({
            'status': 'active', 'valid_until': fields.Datetime.now() + timedelta(days=1)})
        self.assertTrue(real_gate._pan_mail_should_prompt_connect())
        self.assertEqual(real_gate.action_connect_mailbox('gmail')['type'], 'ir.actions.act_url')

    def test_no_internal_domains_no_banner(self):
        """The callback cannot claim the personal mailbox without them, so
        the user would end up connected with no mailbox and no way to see why."""
        self._set_up_provider()
        self.env['pan.mail.domain'].set_domains([])
        self.assertFalse(self.user._pan_mail_should_prompt_connect())

    def test_a_plain_user_is_sent_to_their_administrator(self):
        """Not to Settings > Mail Pro, which they cannot open."""
        blocker = self.user.with_user(self.user).x_pan_mail_connect_blocker
        self.assertIn('administrator', blocker)
        self.assertNotIn('Settings', blocker)

    def test_an_administrator_is_sent_to_the_setup(self):
        self.assertTrue(self.user.x_pan_mail_finish_setup)
        self.assertEqual(self.user.action_pan_mail_finish_setup()['url'],
                         '/odoo/settings#pan_mail_pro')
        self.assertFalse(self.user.with_user(self.user).x_pan_mail_finish_setup)

    def test_a_password_provider_names_the_account(self):
        self._set_up_provider(provider='imap', client_id=False, client_secret=False)
        self.assertEqual(self.user.x_pan_mail_connect_blocker, 'Set by an administrator')
        self.assertFalse(self.user.x_pan_mail_finish_setup)

    def test_nothing_blocks_a_ready_instance(self):
        self._set_up_provider()
        self.assertFalse(self.user.x_pan_mail_connect_blocker)

    def test_a_portal_user_may_not_connect_a_mailbox(self):
        portal = self.env['res.users'].create({
            'name': 'Customer',
            'login': 'customer-connect@example.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_portal').id])],
        })
        self._set_up_provider()
        with self.assertRaises(AccessError):
            portal.action_connect_mailbox('gmail')

    def test_a_portal_user_is_not_asked(self):
        portal = self.env['res.users'].create({
            'name': 'Customer',
            'login': 'customer@example.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_portal').id])],
        })
        self._set_up_provider()
        self.assertFalse(portal._pan_mail_should_prompt_connect())


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestConnectBannerSession(HttpCase):
    """The flag reaches the browser in `session_info`.

    The banner reads it there rather than making an RPC of its own, so it draws
    with the first paint instead of appearing a moment after the screen has
    settled. That only holds while the key is actually in the session payload,
    which is what this asks.
    """

    def setUp(self):
        super().setUp()
        # A connected instance, as a row rather than as the suite's stub
        # (tests/connected.py): `ir.http` reads the entitlement off the row
        # it already holds, which is the one lookup a page load pays, and a
        # stubbed `sync_allowed` is not on that path.
        self.env['pan.mail.license'].sudo().create({
            'status': 'active',
            'valid_until': fields.Datetime.now() + timedelta(days=14),
        })

    def test_the_session_carries_the_answer(self):
        self.env['pan.mail.domain'].set_domains(['company.test'])
        self.env['pan.mail.provider'].create({
            'provider': 'gmail',
            'client_id': 'id', 'client_secret': 'secret',
        })
        self.env['res.users'].create({
            'name': 'Nora Employee',
            'login': 'nora@company.test',
            'password': 'nora@company.test',
            'email': 'nora@company.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })
        self.authenticate('nora@company.test', 'nora@company.test')

        info = self.make_jsonrpc_request('/web/session/get_session_info', {})

        self.assertTrue(info['pan_mail_connect_prompt'])
        # The Inbox is every internal user's; the one gate the session
        # carries is whether this Odoo is connected, below.
        self.assertNotIn('pan_mail_inbox', info)

    def test_the_session_says_whether_the_inbox_opens(self):
        self.env['pan.mail.domain'].set_domains(['company.test'])
        self.env['res.users'].create({
            'name': 'Mira Manager',
            'login': 'mira@company.test',
            'password': 'mira@company.test',
            'email': 'mira@company.test',
            groups_field(self.env): [(6, 0, [
                self.env.ref('base.group_user').id,
                self.env.ref('pan_mail_pro.group_mail_mailbox_manager').id,
            ])],
        })
        self.authenticate('mira@company.test', 'mira@company.test')

        info = self.make_jsonrpc_request('/web/session/get_session_info', {})

        # Whether the Inbox opens at all rides the session payload. The row
        # `setUp` made is a live entitlement, so the answer here is yes; the
        # no, and the screen it draws, is tools/ui_check.py's.
        self.assertIn('pan_mail_connected', info)
        self.assertTrue(info['pan_mail_connected'])


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSessionFlagsCost(TransactionCase):
    """The session flags look the Pantalytics link up once.

    Three of them are questions about that row, and `session_info` runs for
    every internal user on every page load. Each question used to search
    for the row itself -- four times a page, and `improve_config` a search
    of the module table on top. `_pan_mail_session_flags` finds the row
    once now and hands it to every question, and the answers are the ones
    the questions give when asked on their own.
    """

    def setUp(self):
        super().setUp()
        # The real gate (tests/connected.py answers yes without looking), on
        # a connected instance that said yes to Help improve Mail Pro: the
        # state in which every flag has the row to read.
        self.env = self.env(context=dict(self.env.context, pan_mail_pro_real_gate=True))
        self.env['pan.mail.domain'].set_domains(['company.test'])
        self.env['pan.mail.provider'].create({
            'provider': 'gmail', 'client_id': 'id', 'client_secret': 'secret',
        })
        self.env['pan.mail.license'].sudo().create({
            'status': 'active',
            'valid_until': fields.Datetime.now() + timedelta(days=14),
            'improve': True,
            'improve_host': 'https://mcp.pantalytics.test/i/7-abc',
            'improve_token': 'phc_test',
            'replay_sample': 0.5,
        })
        user = self.env['res.users'].create({
            'name': 'Nora Employee',
            'login': 'nora@company.test',
            'email': 'nora@company.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })
        self.env = self.env(user=user)

    def test_the_flags_cost_one_lookup_and_say_what_the_questions_say(self):
        License = self.env['pan.mail.license']
        expected = {
            'pan_mail_connect_prompt': self.env.user._pan_mail_should_prompt_connect(),
            'pan_mail_reconnect_prompt': self.env.user._pan_mail_should_prompt_reconnect(),
            'pan_mail_improve': License.improve_config(),
            'pan_mail_connected': License.sync_allowed(),
        }
        # The state the test is about: every question has a yes to find.
        self.assertTrue(expected['pan_mail_connect_prompt'])
        self.assertTrue(expected['pan_mail_connected'])
        self.assertEqual(expected['pan_mail_improve']['token'], 'phc_test')

        current = type(License).current
        with patch.object(type(License), 'current', autospec=True,
                          side_effect=current) as lookups:
            flags = self.env['ir.http']._pan_mail_session_flags()

        self.assertEqual(lookups.call_count, 1)
        self.assertEqual(flags, expected)

    def test_an_unconnected_instance_answers_no_the_same_way(self):
        """And at the same price. An instance that has never connected has
        no row, and `sync_allowed()` asked of an empty row looks it up again
        -- so the page load that draws the gate used to pay three searches
        where the connected one paid one."""
        self.env['pan.mail.license'].sudo().search([]).unlink()
        License = self.env['pan.mail.license']
        current = type(License).current
        with patch.object(type(License), 'current', autospec=True,
                          side_effect=current) as lookups:
            flags = self.env['ir.http']._pan_mail_session_flags()
        self.assertEqual(lookups.call_count, 1)
        self.assertFalse(flags['pan_mail_connect_prompt'])
        self.assertFalse(flags['pan_mail_improve'])
        self.assertFalse(flags['pan_mail_connected'])


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestConnectRoute(HttpCase):
    """The button behind the banner, followed.

    Everything above asks whether the banner is *shown*. Nothing asked where
    it goes, and it went nowhere: `get_provider_client` returns a recordset,
    an empty recordset is falsy, and `if not client` was therefore true for
    every provider that exists. Every click landed on the settings page --
    which for the employee the banner is aimed at is a page they cannot open,
    so the button read as dead.
    """

    def _connect(self):
        return self.url_open('/mail_pro/connect', allow_redirects=False)

    def setUp(self):
        super().setUp()
        self.env['pan.mail.domain'].set_domains(['company.test'])
        self.env['res.users'].create({
            'name': 'Nora Employee',
            'login': 'nora@company.test',
            'password': 'nora@company.test',
            'email': 'nora@company.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })
        self.authenticate('nora@company.test', 'nora@company.test')

    def test_the_button_reaches_the_consent_screen(self):
        self.env['pan.mail.provider'].create({
            'provider': 'gmail', 'client_id': 'id', 'client_secret': 'secret',
        })

        response = self._connect()

        self.assertEqual(response.status_code, 303)
        self.assertTrue(
            response.headers['Location'].startswith(
                'https://accounts.google.com/o/oauth2/v2/auth'),
            'the connect button does not reach the provider: %s'
            % response.headers['Location'])

    def test_a_password_provider_goes_to_the_settings_page(self):
        """IMAP has no consent screen, so there is nowhere else to send."""
        self.env['pan.mail.provider'].create({'provider': 'imap'})

        response = self._connect()

        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers['Location'].endswith(SETTINGS_URL))

    def test_no_provider_goes_to_the_settings_page(self):
        response = self._connect()

        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers['Location'].endswith(SETTINGS_URL))


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestConnectInvites(TransactionCase):
    """Who receives the invitation, and who is spared it.

    The button is reached by selecting rows in the user list, and the natural
    gesture there is "select all". So the filter has to be in the code: an
    invitation to somebody who has already connected, or who is on a provider
    where an administrator types the password, is a mail that can only confuse
    the reader.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['pan.mail.domain'].set_domains(['company.test'])
        cls.env['pan.mail.provider'].create({
            'provider': 'gmail', 'client_id': 'id', 'client_secret': 'secret',
        })
        cls.employee = cls.env['res.users'].create({
            'name': 'Nora Employee',
            'login': 'nora@company.test',
            'email': 'nora@company.test',
            groups_field(cls.env): [(6, 0, [cls.env.ref('base.group_user').id])],
        })
        cls.connected = cls.env['res.users'].create({
            'name': 'Sam Connected',
            'login': 'sam@company.test',
            'email': 'sam@company.test',
            groups_field(cls.env): [(6, 0, [cls.env.ref('base.group_user').id])],
        })
        cls.env['pan.mail.account'].create({
            'provider': 'gmail',
            'user_id': cls.connected.id,
            'email': 'sam@company.test',
            'refresh_token': 'token',
        })

    def test_an_unconnected_user_is_invited(self):
        self.assertEqual(self.employee._send_connect_invites(), 1)

    def test_a_connected_user_is_not_invited(self):
        self.assertTrue(self.connected.x_pan_mail_connected)
        self.assertEqual(self.connected._send_connect_invites(), 0)

    def test_selecting_everybody_only_mails_who_needs_it(self):
        both = self.employee | self.connected
        self.assertEqual(both._send_connect_invites(), 1)

    def test_a_user_without_an_address_is_not_invited(self):
        self.employee.partner_id.email = False
        self.assertEqual(self.employee._send_connect_invites(), 0)
