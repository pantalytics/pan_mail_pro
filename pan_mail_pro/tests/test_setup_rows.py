# -*- coding: utf-8 -*-
"""The settings card and the Email Provider level, as rows (#508).

docs/plans/setup-flow.md is the design. The card grows one row at a time
during the first set-up, shows "Set Up" on one row only and never red; red
is a count on a row whose step broke after set-up. The level is a choice of
three providers until one is signed in, then who, my mailbox, the domains,
the notification mailbox and Disconnect.
"""
import json

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged

from .common import MailProTestCase, groups_field


def _card(env):
    settings = env['res.config.settings'].create({})
    return json.loads(settings.x_setup_rows)['groups'][0]['rows']


def _by_key(rows):
    return {row['key']: row for row in rows}


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSetupRowsFirstSetUp(TransactionCase):
    """A database nothing was done on yet, walked to a provider signed in."""

    def setUp(self):
        super().setUp()
        self.env['pan.mail.mailbox'].sudo().with_context(active_test=False).search([]).unlink()
        self.env['pan.mail.account'].sudo().with_context(active_test=False).search([]).unlink()
        self.env['pan.mail.provider'].sudo().search([]).unlink()
        self.env['pan.mail.license'].sudo().search([]).unlink()
        self.env['pan.mail.domain'].sudo().search([]).unlink()

    def _connect_pantalytics(self):
        return self.env['pan.mail.license'].sudo().create(
            {'status': 'active', 'key_encrypted': 'stored-key'})

    def _sign_in(self):
        self.env['pan.mail.provider'].create({
            'provider': 'outlook', 'registration': 'pantalytics',
            'pantalytics_client_id': 'app-id'})
        admin = self.env.ref('base.user_admin')
        self.env['pan.mail.account'].sudo().create({
            'email': 'boss@acme.test', 'provider': 'outlook', 'user_id': admin.id,
            'refresh_token': 'fake-refresh', 'access_token': 'fake-access',
        })

    def assertNoRed(self, rows):
        for row in rows:
            self.assertFalse(row.get('count'), row)
            self.assertFalse(row.get('line'), row)

    def test_at_the_start_only_the_account_shows(self):
        rows = _card(self.env)
        self.assertEqual([row['key'] for row in rows], ['account'])
        self.assertEqual(rows[0]['value'], 'Set Up')
        self.assertEqual(rows[0]['tone'], 'link')
        self.assertNoRed(rows)

    def test_connected_adds_the_provider_as_the_next_step(self):
        self._connect_pantalytics()
        rows = _card(self.env)
        self.assertEqual([row['key'] for row in rows], ['account', 'provider'])
        account, provider = rows
        self.assertEqual(account['value'], 'Connected')
        self.assertNotIn('tone', account)
        self.assertEqual((provider['value'], provider['tone']), ('Set Up', 'link'))
        self.assertNoRed(rows)

    def test_signed_in_adds_domains_and_mailboxes_and_one_set_up(self):
        self._connect_pantalytics()
        self._sign_in()
        rows = _card(self.env)
        self.assertEqual([row['key'] for row in rows],
                         ['account', 'provider', 'domains', 'mailboxes'])
        rows = _by_key(rows)
        self.assertEqual(rows['provider']['value'], 'Microsoft 365')
        self.assertEqual((rows['domains']['value'], rows['domains']['tone']), ('Set Up', 'link'))
        self.assertEqual(rows['mailboxes']['value'], 'None')
        self.assertEqual([key for key, row in rows.items() if row.get('tone') == 'link'],
                         ['domains'], 'one Set Up at a time')
        self.assertNoRed(rows.values())

    def test_a_reached_row_stays_when_its_answer_goes(self):
        """The provider row once a provider row exists, even with the
        account disconnected again; it shows its reason, it does not hide."""
        self._sign_in()
        rows = _by_key(_card(self.env))
        self.assertIn('provider', rows)
        self.assertEqual(rows['account']['value'], 'Set Up')
        self.assertIn('domains', rows)

    def test_one_domain_is_its_name(self):
        self._connect_pantalytics()
        self._sign_in()
        self.env['pan.mail.domain'].set_domains(['acme.test'])
        self.assertEqual(_by_key(_card(self.env))['domains']['value'], 'acme.test')

    # --------------------------------------------------------- the level

    def test_the_level_offers_three_providers_until_one_is_signed_in(self):
        provider = self.env['pan.mail.provider'].create({'provider': 'outlook'})
        self.assertEqual(provider.level_title, 'Email Provider')
        rows = json.loads(provider.level_rows)['groups'][0]['rows']
        self.assertEqual([row['key'] for row in rows], ['outlook', 'gmail', 'imap'])
        self.assertTrue(rows[0]['disabled'], 'Microsoft 365 needs Pantalytics first')
        self.assertEqual(rows[0]['reason'], 'Connect Pantalytics First')

        self._connect_pantalytics()
        provider.invalidate_recordset()
        rows = json.loads(provider.level_rows)['groups'][0]['rows']
        self.assertFalse(rows[0].get('disabled'))

    def test_google_opens_its_own_level(self):
        provider = self.env['pan.mail.provider'].create({'provider': 'outlook'})
        action = provider.action_open_row('gmail')
        self.assertEqual(provider.provider, 'gmail')
        self.assertEqual(action['views'][0][0],
                         self.env.ref('pan_mail_pro.view_pan_mail_provider_google_form').id)
        self.assertEqual(action['context']['drill_title'], 'Google Workspace')
        self.assertEqual(provider.with_context(drill_title='Google Workspace').display_name,
                         'Google Workspace')

    def test_other_opens_the_imap_account_form(self):
        provider = self.env['pan.mail.provider'].create({'provider': 'outlook'})
        action = provider.action_open_row('imap')
        self.assertEqual(provider.provider, 'imap')
        self.assertEqual(action['res_model'], 'pan.mail.account')
        self.assertEqual(action['context']['default_provider'], 'imap')
        self.assertEqual(action['view_mode'], 'form')

    def test_the_provider_row_opens_the_level_titled_email_provider(self):
        action = self.env['res.config.settings'].action_open_row('provider')
        self.assertEqual(action['res_model'], 'pan.mail.provider')
        self.assertTrue(action['res_id'])
        self.assertEqual(action['context']['drill_title'], 'Email Provider')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSetupRowsAfterSetUp(MailProTestCase):
    """The fixture's database, set up, and what breaks afterwards."""

    def setUp(self):
        super().setUp()
        self.link = self.env['pan.mail.license'].sudo().create(
            {'status': 'active', 'key_encrypted': 'stored-key'})
        self.provider = self.env['pan.mail.provider'].create({
            'provider': 'outlook', 'registration': 'pantalytics',
            'pantalytics_client_id': 'app-id'})

    def test_set_up_is_values_and_no_set_up(self):
        rows = _by_key(_card(self.env))
        self.assertEqual(list(rows), ['account', 'provider', 'domains', 'mailboxes'])
        self.assertEqual(rows['account']['value'], 'Connected')
        self.assertEqual(rows['provider']['value'], 'Microsoft 365')
        self.assertEqual(rows['domains']['value'], 'gate-fixture.test')
        self.assertTrue(rows['mailboxes']['value'])
        for row in rows.values():
            self.assertNotIn('tone', row)
            self.assertFalse(row.get('count'))

    def test_a_broken_mailbox_is_a_count_and_a_line(self):
        self.shared_mailbox.sudo().state = 'error'
        row = _by_key(_card(self.env))['mailboxes']
        self.assertEqual(row['count'], 1)
        self.assertEqual(row['line'], '1 stopped syncing')
        self.assertNotIn('tone', row)

    def test_a_revoked_account_is_red_not_set_up(self):
        self.link.status = 'revoked'
        row = _by_key(_card(self.env))['account']
        self.assertEqual((row['count'], row['line']), (1, 'Disconnected'))
        self.assertNotIn('tone', row)

    def test_nobody_signed_in_after_mailboxes_exist_is_red(self):
        for user in (self.notif_owner, self.other_user, self.salesperson):
            self.disconnect(user)
        row = _by_key(_card(self.env))['provider']
        self.assertEqual((row['count'], row['line']), (1, 'Not Signed In'))

    def test_the_rows_open_their_tables(self):
        Settings = self.env['res.config.settings']
        self.assertEqual(Settings.action_open_row('domains')['res_model'], 'pan.mail.domain')
        self.assertEqual(Settings.action_open_row('mailboxes')['res_model'], 'pan.mail.mailbox')
        self.assertEqual(Settings.action_open_row('account')['res_model'], 'pan.mail.license',
                         'connected: the account page, where Disconnect is')

    def test_only_an_administrator_opens_a_row(self):
        with self.assertRaises(AccessError):
            self.env['res.config.settings'].with_user(self.salesperson).action_open_row('domains')

    # --------------------------------------------------------- the level

    def _groups(self, user=None):
        provider = self.provider.with_user(user).sudo() if user else self.provider
        provider.invalidate_recordset()
        return json.loads(provider.level_rows)['groups']

    def test_signed_in_the_level_is_the_providers(self):
        self.assertEqual(self.provider.level_title, 'Microsoft 365')
        first, notification, disconnect = self._groups(self.salesperson)
        rows = _by_key(first['rows'])
        self.assertEqual(list(rows), ['signed_in', 'my_mailbox', 'domains'])
        self.assertEqual(rows['signed_in']['value'], 'sales@company.test')
        self.assertIs(rows['signed_in']['chevron'], False)
        self.assertEqual(rows['my_mailbox']['value'], 'sales@company.test')
        self.assertEqual(rows['domains']['value'], 'gate-fixture.test')
        self.assertEqual(notification['rows'][0]['value'], 'notifications@company.test')
        self.assertNotIn('footer', notification)
        self.assertEqual(disconnect['rows'][0]['key'], 'disconnect')
        self.assertTrue(disconnect['rows'][0]['destructive'])

    def test_no_notification_mailbox_names_the_admin_fallback(self):
        """#509: with none ticked, an administrator's own mailbox sends; the
        row asks for a shared one and the footer says which goes out now."""
        self.salesperson.sudo().write({
            groups_field(self.env): [(4, self.env.ref('base.group_system').id)]})
        # Nothing ticked: the module never unticks the last one itself
        # (`_refuse_losing_notifications`), a database from before #509 can.
        self.env.cr.execute('UPDATE pan_mail_mailbox SET is_notification_mailbox = false '
                            'WHERE id = %s', [self.notification_mailbox.id])
        self.notification_mailbox.invalidate_recordset()
        notification = self._groups(self.salesperson)[1]
        self.assertEqual(notification['rows'][0]['value'], 'Set Up')
        self.assertEqual(notification['rows'][0]['tone'], 'link')
        self.assertEqual(notification['footer'],
                         'Notifications go out from sales@company.test for now.')

    def test_no_disconnect_for_someone_not_signed_in(self):
        groups = self._groups()
        self.assertEqual(len(groups), 2)
        self.assertEqual(_by_key(groups[0]['rows'])['my_mailbox']['value'], 'Set Up')
