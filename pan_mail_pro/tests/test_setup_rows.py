# -*- coding: utf-8 -*-
"""The settings card and the Email Provider level, as rows (#508).

docs/plans/setup-flow.md is the design. The card grows one row at a time
during the first set-up, shows "Set Up" on one row only and never red; red
is a count on a row whose step broke after set-up; a row for a step nobody
can take yet is not drawn. The card is three rows: the account, the
provider, the mailboxes. The level is a choice of three providers until one
is signed in, then what is the company's: the provider, its app when it is
the customer's own, the internal domains, and Disconnect for everybody.
"""
import json
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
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
            {'status': 'active', 'key_encrypted': 'stored-key',
             'valid_until': fields.Datetime.add(fields.Datetime.now(), days=14)})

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

    def test_signed_in_the_provider_stays_the_step_until_the_domains(self):
        """The internal domains are the provider level's: signed in without
        them, the provider row still says Set Up and nothing comes after."""
        self._connect_pantalytics()
        self._sign_in()
        rows = _card(self.env)
        self.assertEqual([row['key'] for row in rows], ['account', 'provider'])
        self.assertEqual((rows[1]['value'], rows[1]['tone']), ('Set Up', 'link'))
        self.assertNoRed(rows)

    def test_with_domains_the_mailboxes_are_the_one_set_up(self):
        self._connect_pantalytics()
        self._sign_in()
        self.env['pan.mail.domain'].set_domains(['acme.test'])
        rows = _card(self.env)
        self.assertEqual([row['key'] for row in rows], ['account', 'provider', 'mailboxes'])
        rows = _by_key(rows)
        self.assertEqual(rows['provider']['value'], 'Microsoft 365')
        self.assertEqual((rows['mailboxes']['value'], rows['mailboxes']['tone']),
                         ('Set Up', 'link'))
        self.assertEqual([key for key, row in rows.items() if row.get('tone') == 'link'],
                         ['mailboxes'], 'one Set Up at a time')
        self.assertNoRed(rows.values())

    def test_no_row_reads_none(self):
        """A step nobody can take yet is not drawn: no grey None."""
        self._connect_pantalytics()
        for rows in (_card(self.env),):
            self.assertFalse([row for row in rows if row.get('value') == 'None'], rows)
        self._sign_in()
        self.assertFalse([row for row in _card(self.env) if row.get('value') == 'None'])

    def test_a_reached_row_stays_when_its_answer_goes(self):
        """The provider row once it was done, even with the account
        disconnected again; it shows its reason, it does not hide."""
        self._sign_in()
        self.env['pan.mail.domain'].set_domains(['acme.test'])
        rows = _card(self.env)
        self.assertEqual([row['key'] for row in rows], ['account', 'provider'])
        self.assertEqual(rows[0]['value'], 'Set Up')
        self.assertEqual(rows[1]['value'], 'Microsoft 365')

    def test_one_domain_is_its_name(self):
        """On the Email Provider level, where the domains are."""
        self._connect_pantalytics()
        self._sign_in()
        self.env['pan.mail.domain'].set_domains(['acme.test'])
        provider = self.env['pan.mail.provider'].current()
        provider.invalidate_recordset()
        rows = _by_key(json.loads(provider.level_rows)['groups'][0]['rows'])
        self.assertEqual(rows['domains']['value'], 'acme.test')

    # --------------------------------------------------------- the level

    def test_the_level_offers_the_provider_as_a_pop_up_until_one_is_signed_in(self):
        """The Mail Pro canvas, V3: the Provider in its row, the sign-in
        under it; Microsoft's waits for Pantalytics."""
        provider = self.env['pan.mail.provider'].create({'provider': 'outlook'})
        self.assertEqual(provider.level_title, 'Email Provider')
        groups = json.loads(provider.level_rows)['groups']
        self.assertEqual([(row['key'], row.get('control')) for row in groups[0]['rows']],
                         [('provider', 'select')])
        sign_in = groups[1]['rows'][0]
        self.assertEqual(sign_in['label'], 'Sign In with Microsoft')
        self.assertTrue(sign_in['disabled'], 'Microsoft 365 needs Pantalytics first')
        self.assertEqual(sign_in['reason'], 'Connect Pantalytics First')

        self._connect_pantalytics()
        provider.invalidate_recordset()
        sign_in = json.loads(provider.level_rows)['groups'][1]['rows'][0]
        self.assertFalse(sign_in.get('disabled'))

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

    def test_the_first_onchange_fills_the_card(self):
        """18 computes, in the web client's first onchange, only what
        depends on a field the form had (`_compute_is_copy`): the card
        has to be in that answer, or the page is empty on 18."""
        answer = self.env['res.config.settings'].onchange(
            {}, [], {'x_setup_rows': {}, 'company_id': {}})
        rows = json.loads(answer.get('value', {}).get('x_setup_rows') or '{}')
        self.assertEqual([row['key'] for row in rows['groups'][0]['rows']], ['account'])

    def test_a_tile_switches_a_provider_nothing_uses(self):
        provider = self.env['pan.mail.provider'].create({'provider': 'outlook'})
        provider.action_open_row('imap')
        self.assertEqual(provider.provider, 'imap')

    def test_provider_on_imap_opens_my_account_form(self):
        """IMAP/SMTP has no sign-in screen: the Provider row opens the
        reader's own account, address filled in, not a Microsoft round."""
        provider = self.env['pan.mail.provider'].create({'provider': 'imap'})
        admin = self.env.ref('base.user_admin')
        self.env['pan.mail.account'].sudo().create({
            'email': 'other@acme.test', 'provider': 'imap', 'user_id': admin.id,
            'imap_host': 'imap.acme.test', 'smtp_host': 'smtp.acme.test',
            'password': 'secret'})
        provider.invalidate_recordset()
        self.assertEqual(provider.status, 'connected')
        rows = _by_key(json.loads(provider.level_rows)['groups'][0]['rows'])
        self.assertEqual(rows['provider_name']['value'], 'Other (IMAP/SMTP)')
        user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Ivy', 'login': 'ivy@acme.test', 'email': 'ivy@acme.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_system').id])]})
        action = provider.with_user(user).action_open_row('provider_name')
        self.assertEqual((action['res_model'], action['view_mode']), ('pan.mail.account', 'form'))
        self.assertEqual(action['context']['default_provider'], 'imap')
        self.assertEqual(action['context']['default_email'], 'ivy@acme.test')
        self.assertEqual(action['context']['default_user_id'], user.id)

    def test_provider_on_imap_opens_the_sign_in_i_already_have(self):
        """Signed in already: the Provider row opens the reader's own
        Signed In As, as on every provider, not a second account form the
        one-per-provider rule would refuse at Save."""
        provider = self.env['pan.mail.provider'].create({'provider': 'imap'})
        admin = self.env.ref('base.user_admin')
        mine = self.env['pan.mail.account'].sudo().create({
            'email': 'admin@acme.test', 'provider': 'imap', 'user_id': admin.id,
            'imap_host': 'imap.acme.test', 'smtp_host': 'smtp.acme.test',
            'password': 'secret'})
        self.assertTrue(mine.connected)
        action = provider.with_user(admin).action_open_row('provider_name')
        self.assertEqual((action['res_model'], action.get('res_id'), action['name']),
                         ('res.users', admin.id, 'Signed In As'))

    def test_google_sign_in_names_what_is_missing(self):
        """Nothing on the Google level is marked required, so a fresh level
        is not red; Sign In says which value is missing instead."""
        arch = self.env.ref('pan_mail_pro.view_pan_mail_provider_google_form').arch
        self.assertNotIn('required=', arch)
        self.assertNotIn('<button', arch, 'Sign In is a row, not a button')
        self.assertNotIn('role="listitem" href', arch)
        provider = self.env['pan.mail.provider'].create({'provider': 'gmail'})
        with self.assertRaisesRegex(UserError, '^Client ID and Client Secret are missing'):
            provider.action_sign_in()
        provider.client_id = 'id.apps.googleusercontent.com'
        with self.assertRaisesRegex(UserError, '^Client Secret is missing'):
            provider.action_sign_in()
        provider.client_secret = 'shh'
        with patch.object(type(provider), 'action_connect_myself',
                          return_value={'signed_in': True}):
            self.assertEqual(provider.action_sign_in(), {'signed_in': True})

    def test_the_own_azure_app_asks_for_its_three_values(self):
        provider = self.env['pan.mail.provider'].create({
            'provider': 'outlook', 'registration': 'own', 'client_id': 'app'})
        with self.assertRaisesRegex(UserError, 'Client Secret and Tenant ID'):
            provider.action_sign_in()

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
            {'status': 'active', 'key_encrypted': 'stored-key',
             'valid_until': fields.Datetime.add(fields.Datetime.now(), days=14)})
        self.provider = self.env['pan.mail.provider'].create({
            'provider': 'outlook', 'registration': 'pantalytics',
            'pantalytics_client_id': 'app-id'})

    def test_set_up_is_values_and_no_set_up(self):
        rows = _by_key(_card(self.env))
        self.assertEqual(list(rows), ['account', 'provider', 'mailboxes'])
        self.assertEqual(rows['account']['value'], 'Connected')
        self.assertEqual(rows['provider']['value'], 'Microsoft 365')
        self.assertTrue(rows['mailboxes']['value'])
        for row in rows.values():
            self.assertNotIn('tone', row)
            self.assertFalse(row.get('count'))

    def assertBadgeOnly(self, row, count):
        """Red is a count in place of the value, and nothing else: no line
        under the label, no Set Up, no value beside it."""
        self.assertEqual(row.get('count'), count, row)
        for key in ('line', 'tone', 'value'):
            self.assertNotIn(key, row)

    def test_a_broken_mailbox_is_a_count(self):
        self.shared_mailbox.sudo().state = 'error'
        self.assertBadgeOnly(_by_key(_card(self.env))['mailboxes'], 1)

    def test_stopped_and_refused_mailboxes_add_up(self):
        """The count is every mailbox that broke, stopped or refused."""
        self.shared_mailbox.sudo().state = 'error'
        Mailbox = type(self.env['pan.mail.mailbox'])
        refused = self.personal_mailbox

        def problem(mailbox):
            return ('error', 'no') if mailbox == refused else None

        with patch.object(Mailbox, '_access_problem', problem):
            self.assertBadgeOnly(_by_key(_card(self.env))['mailboxes'], 2)

    def test_a_revoked_account_is_red_not_set_up(self):
        self.link.status = 'revoked'
        self.assertBadgeOnly(_by_key(_card(self.env))['account'], 1)

    def test_a_lost_link_after_set_up_is_red_not_set_up(self):
        """Mailboxes exist: the link going away broke something that worked."""
        self.link.unlink()
        rows = _by_key(_card(self.env))
        self.assertBadgeOnly(rows['account'], 1)
        self.assertFalse([row for row in rows.values() if row.get('tone') == 'link'])

    def test_emptied_domains_after_set_up_are_red_not_set_up(self):
        self.env['pan.mail.domain'].sudo().search([]).unlink()
        self.assertBadgeOnly(_by_key(_card(self.env))['provider'], 1)
        domains = _by_key(self._groups()[0]['rows'])['domains']
        self.assertBadgeOnly(domains, 1)
        self.assertEqual(self.provider.level_count(), 1)

    def test_nobody_signed_in_after_mailboxes_exist_is_red(self):
        for user in (self.notif_owner, self.other_user, self.salesperson):
            self.disconnect(user)
        self.assertBadgeOnly(_by_key(_card(self.env))['provider'], 1)
        # The level is that provider's Sign In Again, not three tiles.
        self.provider.invalidate_recordset()
        self.assertEqual(self.provider.level_title, 'Microsoft 365')
        group, = self._groups()
        row, = group['rows']
        self.assertEqual((row['key'], row['label'], row['action'], row['count']),
                         ('sign_in', 'Sign In Again', True, 1))
        with patch.object(type(self.provider), 'action_connect_myself',
                          return_value={'signed_in': True}):
            self.assertEqual(self.provider.action_open_row('sign_in'), {'signed_in': True})

    def test_a_provider_in_use_is_not_switched_by_a_tile(self):
        """Mailboxes and sign-ins on Microsoft 365: a click on another
        provider's tile must not move them all with it."""
        for user in (self.notif_owner, self.other_user, self.salesperson):
            self.disconnect(user)
        with self.assertRaises(UserError):
            self.provider.action_open_row('gmail')
        self.assertEqual(self.provider.provider, 'outlook')

    def test_a_broken_notification_mailbox_is_red_on_the_mailboxes_row(self):
        """Its sign-in died: the notification mailbox is a mailbox's switch,
        so the count is on Settings' Mailboxes row, not the provider's."""
        self.disconnect(self.notif_owner)
        rows = _by_key(_card(self.env))
        self.assertBadgeOnly(rows['mailboxes'], 1)
        self.assertFalse(rows['provider'].get('count'))

    def test_a_notification_mailbox_the_provider_refused_is_red(self):
        Setup = type(self.env['pan.mail.setup'])
        with patch.object(Setup, 'notification_mailbox_verified',
                          lambda self: ('broken', 'refused')):
            self.assertEqual(_by_key(_card(self.env))['mailboxes']['count'], 1)

    def test_the_level_holds_no_one_person_s_rows(self):
        """Who is signed in, my mailbox and the notification mailbox are not
        the company's provider: none of them is on its level."""
        keys = [row['key'] for group in self._groups(self.salesperson) for row in group['rows']]
        for gone in ('signed_in', 'my_mailbox', 'notification'):
            self.assertNotIn(gone, keys)
        self.assertFalse([g for g in self._groups(self.salesperson) if g.get('footer')])

    def test_provider_opens_my_sign_in_or_signs_me_in(self):
        """Connected: the reader's own Signed In As. Not yet: the sign-in."""
        action = self.provider.with_user(self.salesperson).action_open_row('provider_name')
        self.assertEqual((action['res_model'], action['res_id']),
                         ('res.users', self.salesperson.id))
        self.assertEqual(action['views'][0][0],
                         self.env.ref('pan_mail_pro.view_users_pan_mail_signed_in').id)
        with patch.object(type(self.provider), 'action_connect_myself',
                          return_value={'sign_in': True}):
            self.assertEqual(self.provider.action_open_row('provider_name'), {'sign_in': True})

    def test_notification_opens_the_picker_and_new_mailbox_a_ticked_one(self):
        """The row opens a level of its own name listing the mailboxes; its
        last row, New Mailbox, opens a new one ticked already."""
        action = self.provider.action_open_row('notification')
        self.assertEqual((action['res_model'], action['res_id'], action['name']),
                         ('pan.mail.provider', self.provider.id, 'Notification Mailbox'))
        self.assertEqual(action['views'][0][0], self.env.ref(
            'pan_mail_pro.view_pan_mail_provider_notification_form').id)
        action = self.provider.action_open_row('new_mailbox')
        self.assertEqual((action['res_model'], action['view_mode']), ('pan.mail.mailbox', 'form'))
        self.assertFalse(action.get('res_id'), 'nothing ticked: a new one')
        self.assertTrue(action['context']['default_is_notification_mailbox'])
        self.assertEqual(action['context']['default_owner_user_id'], self.env.uid,
                         'a notification mailbox needs an owner to send with')

    def test_the_new_notification_mailbox_saves_as_it_opens(self):
        """Set Up's defaults are a mailbox that saves: an owner, which
        `_check_owner_required` wants of a notification mailbox."""
        self.env.cr.execute('UPDATE pan_mail_mailbox SET is_notification_mailbox = false '
                            'WHERE id = %s', [self.notification_mailbox.id])
        self.notification_mailbox.invalidate_recordset()
        provider = self.provider.with_user(self.notif_owner)
        self.notif_owner.sudo().write({
            groups_field(self.env): [(4, self.env.ref('base.group_system').id)]})
        action = provider.action_open_row('new_mailbox')
        Mailbox = self.env['pan.mail.mailbox'].with_user(self.notif_owner).with_context(
            **action['context'])
        with patch.object(type(Mailbox), '_verify_access', return_value=None):
            mailbox = Mailbox.create({'email': 'alerts@gate-fixture.test'})
        self.assertTrue(mailbox.is_notification_mailbox)
        self.assertEqual(mailbox.owner_user_id, self.notif_owner)

    def test_sign_in_again_with_a_value_gone_opens_the_level_that_names_it(self):
        """An own Azure app or Google client whose value went missing: the
        level that asks for it, not a sign-in the provider would refuse."""
        self.provider.write({'registration': 'own', 'client_id': 'app', 'tenant_id': False})
        self.provider.invalidate_recordset()
        self.assertEqual(self.provider.status, 'not_configured')
        with patch.object(type(self.provider), 'action_connect_myself',
                          side_effect=AssertionError('no sign-in round')):
            action = self.provider.action_open_row('sign_in')
        self.assertEqual(action['views'][0][0],
                         self.env.ref('pan_mail_pro.view_pan_mail_provider_azure_form').id)

    def test_a_link_without_a_key_is_not_connected_anywhere(self):
        """One definition of connected (`_pantalytics_connected`): the
        account row and the Microsoft sign-in agree."""
        self.link.key_encrypted = False
        self.assertFalse(self.provider._pantalytics_connected())
        account = _by_key(_card(self.env))['account']
        self.assertNotEqual(account.get('value'), 'Connected')
        self.assertEqual(account.get('count'), 1, 'after set-up: red, not Set Up')
        self.link.key_encrypted = 'stored-key'
        self.assertTrue(self.provider._pantalytics_connected())
        self.assertEqual(_by_key(_card(self.env))['account']['value'], 'Connected')

    def test_no_message_points_at_a_step_number(self):
        from ..models.pan_mail_provider import pantalytics_not_connected
        self.assertIn('Not connected to Pantalytics', pantalytics_not_connected())
        self.assertNotIn('step', pantalytics_not_connected().lower())

    def test_disconnect_lets_go_of_every_sign_in_on_the_provider(self):
        """Company-wide: everybody's credentials on this provider go, the
        accounts stay for the next sign-in."""
        Account = self.env['pan.mail.account'].sudo().with_context(active_test=False)
        before = Account.search([('provider', '=', 'outlook')])
        self.assertTrue(before.filtered('connected'))
        action = self.provider.action_open_row('disconnect')
        self.assertEqual(action['tag'], 'display_notification')
        after = Account.search([('provider', '=', 'outlook')])
        self.assertEqual(after, before)
        self.assertFalse(after.filtered('connected'))

    def test_only_an_administrator_disconnects_the_provider(self):
        with self.assertRaises(UserError):
            self.provider.with_user(self.salesperson).action_disconnect_provider()

    def test_the_disconnect_confirm_says_it_is_everybody_s(self):
        disconnect = self._groups(self.salesperson)[-1]['rows'][0]
        self.assertEqual(disconnect['key'], 'disconnect')
        self.assertIn('All sign-ins', disconnect['confirm'])

    def test_the_rows_open_their_tables(self):
        Settings = self.env['res.config.settings']
        self.assertFalse(Settings.action_open_row('domains'), 'not a row of the card')
        self.assertEqual(self.provider.action_open_row('domains')['res_model'],
                         'pan.mail.domain')
        self.assertEqual(Settings.action_open_row('mailboxes')['res_model'], 'pan.mail.mailbox')
        self.assertEqual(Settings.action_open_row('account')['res_model'], 'pan.mail.license',
                         'connected: the account page, Mail Pro\'s plan and usage')

    def test_only_an_administrator_opens_a_row(self):
        with self.assertRaises(AccessError):
            self.env['res.config.settings'].with_user(self.salesperson).action_open_row('mailboxes')

    # --------------------------------------------------------- the level

    def _groups(self, user=None):
        provider = self.provider.with_user(user).sudo() if user else self.provider
        provider.invalidate_recordset()
        return json.loads(provider.level_rows)['groups']

    def test_signed_in_the_level_is_the_providers(self):
        self.assertEqual(self.provider.level_title, 'Microsoft 365')
        first, disconnect = self._groups(self.salesperson)
        rows = _by_key(first['rows'])
        # Mail Pro's own Microsoft app: nothing to configure, no app row.
        # Signed In As is the reader's own sign-in (the Mail Pro canvas, V8).
        self.assertEqual(list(rows), ['provider_name', 'signed_in_as', 'domains'])
        self.assertEqual(rows['provider_name']['value'], 'Microsoft 365')
        self.assertEqual(rows['domains']['value'], 'gate-fixture.test')
        self.assertEqual(disconnect['rows'][0]['key'], 'disconnect')
        self.assertTrue(disconnect['rows'][0]['destructive'])

    def test_google_names_its_app_by_the_end_of_its_client_id(self):
        self.provider.write({'provider': 'gmail', 'client_id': 'abc-1234.apps.example',
                             'client_secret': 'shh'})
        row = self.provider._app_row()
        self.assertEqual(row['label'], 'Your Google App')
        self.assertEqual(row['value'], 'Client ID \u2026mple')
        action = self.provider.action_open_row('app')
        self.assertEqual(action['views'][0][0],
                         self.env.ref('pan_mail_pro.view_pan_mail_provider_google_form').id)

    def test_mail_pro_s_own_microsoft_app_has_no_app_row(self):
        self.assertIsNone(self.provider._app_row())

    def test_the_choice_draws_three_logos(self):
        self.assertEqual([row.get('glyph') for row in self.provider._choice_rows()],
                         ['microsoft', 'google', 'envelope'])


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestAccountPagesAreRows(TransactionCase):
    """The Pantalytics account page and the IMAP account form: rows, no
    buttons. Actions in the link colour, each row calling the method its
    button did; the IMAP form ends in Disconnect, red and alone behind a
    confirm, the Pantalytics page in the Connection row, which is pan_apps'."""

    def test_the_pantalytics_account_page_is_rows(self):
        arch = self.env.ref('pan_mail_pro.view_pan_mail_license_form').arch
        self.assertNotIn('<button', arch)
        self.assertNotIn('<header', arch)
        self.env['pan.mail.license'].sudo().search([]).unlink()
        link = self.env['pan.mail.license'].sudo().create(
            {'status': 'active', 'key_encrypted': 'stored-key',
             'valid_until': fields.Datetime.add(fields.Datetime.now(), days=14), 'plan': 'Pro',
             'connected_account': 'boss@acme.test'})
        groups = json.loads(link.rows)['groups']
        facts = _by_key(groups[0]['rows'])
        self.assertEqual(facts['connected_by']['value'], 'boss@acme.test')
        self.assertEqual(facts['plan']['value'], 'Pro')
        self.assertEqual(facts['status']['value'], 'Active')
        self.assertTrue(all(row['chevron'] is False for row in facts.values()))
        dashboard = groups[-2]['rows'][0]
        self.assertEqual((dashboard['key'], dashboard['label'], dashboard['action']),
                         ('dashboard', 'Usage and Billing', True))
        # The connection is pan_apps': a row out to it, no Disconnect here.
        connection, = groups[-1]['rows']
        self.assertEqual((connection['key'], connection['label'], connection['value']),
                         ('connection', 'Connect Apps', 'Optional'))
        self.assertNotIn('destructive', connection)
        self.assertNotIn('chevron', connection, 'a row that opens: the chevron')
        link.status = 'canceled'
        link.invalidate_recordset(['rows'])
        reason = json.loads(link.rows)['groups'][0]['rows']
        self.assertEqual([(r['key'], r['label']) for r in reason],
                         [('status_reason', 'No Subscription'), ('dashboard', 'Choose a Plan')])
        License = type(link)
        with patch.object(License, 'dashboard_url', return_value='https://x.test/d'):
            self.assertEqual(link.action_open_row('dashboard')['url'], 'https://x.test/d')
        with patch.object(License, 'action_check_approval', return_value=False) as check:
            link.action_open_row('check_again')
        check.assert_called_once()
        Apps = type(self.env['pan.apps.link'])
        with patch.object(Apps, 'action_connect', return_value={'pan_apps': 'connect'}) as connect:
            self.assertEqual(link.action_open_row('connection'), {'pan_apps': 'connect'})
        connect.assert_called_once()
        self.assertFalse(link.action_open_row('disconnect'), 'Mail Pro disconnects nothing')
        self.assertEqual(link.status, 'canceled')

    def test_the_imap_account_form_tests_from_a_row(self):
        arch = self.env.ref('pan_mail_pro.view_pan_mail_account_form').arch
        self.assertNotIn('<button', arch)
        account = self.env['pan.mail.account'].sudo().create({
            'email': 'imap-row@acme.test', 'provider': 'imap',
            'imap_host': 'imap.acme.test', 'smtp_host': 'smtp.acme.test', 'password': 's'})
        row, = json.loads(account.action_rows)['groups'][0]['rows']
        self.assertEqual((row['key'], row['label'], row['action']),
                         ('test_connection', 'Test Connection', True))
        with patch.object(type(account), 'action_test_connection',
                          return_value={'tested': True}):
            self.assertEqual(account.action_open_row('test_connection'), {'tested': True})
