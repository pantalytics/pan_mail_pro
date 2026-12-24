# -*- coding: utf-8 -*-
"""A red count leads to its reason, and the reason to its fix (improve3).

Every level a red count opens starts with a short red row in plain words
and the one row that fixes it under it: the own Azure app, a mailbox's
Sync page, a failed run, the Pantalytics account. The words are read off
what the provider said, which stays raw in the ledger; the screens show a
plain sentence. Plus the Notification Mailbox picker, the Mail Log's words
and the one spelling of an address.
"""
import json
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.pan_mail_pro.models.pan_mail_provider import display_host
from odoo.addons.pan_mail_pro.models.pan_mail_sync_run import failure_kind, failure_text

from .common import MailProTestCase

UNREACHABLE = ("ConnectionError: HTTPSConnectionPool(host='graph.microsoft.com', "
               "port=443): Max retries exceeded with url: /v1.0/users")


def _groups(record, field):
    return json.loads(record[field])['groups']


def _rows(record, field):
    return [row for group in _groups(record, field) for row in group['rows']]


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestFailureKinds(MailProTestCase):

    def test_each_kind_has_words_a_sentence_and_a_fix(self):
        for message, words, fix in (
                (UNREACHABLE, 'Provider Unreachable', 'run_now'),
                ('503 Service Unavailable', 'Provider Busy', 'run_now'),
                ('ErrorAccessDenied: Access is denied.', 'Access Denied', 'check_access'),
                ('ErrorItemNotFound: The specified object was not found in the store., '
                 'Default folder Inbox not found.', 'No Mailbox at This Address',
                 'check_access'),
                ('ErrorItemNotFound: The specified object was not found in the store.',
                 'Access Denied', 'check_access'),
                ('invalid_grant: AADSTS70043 token expired', 'Sign-In Expired', 'sign_in'),
                ('Owner "X" has no connected Microsoft 365 account.',
                 'No Sign-In for This Address', 'sign_in'),
                ('info@x.test has no sign-in of its own. Gmail needs one for a '
                 'shared address.', 'No Sign-In for This Address', 'sign_in'),
                ('Setup not finished (Step 1 of 3: Domains).', 'Setup Not Finished',
                 'provider'),
                # As rows from before 19.0.60.4.0 say it.
                ('Mail Pro is still being set up (Step 1 of 3).', 'Setup Not Finished',
                 'provider'),
                ('LOGIN failed: authentication failed', 'Login Refused', 'server_login'),
                ('Refused', 'Provider Refused', 'check_access')):
            with self.subTest(message=message):
                got_words, sentence, got_fix = failure_text(failure_kind(message))
                self.assertEqual((got_words, got_fix), (words, fix))
                self.assertNotIn('Error', sentence)
                self.assertNotIn('HTTPSConnectionPool', sentence)


    def test_a_number_inside_a_trace_id_is_no_status(self):
        """Azure ends every error_description in ids; a 403 or a 503 in
        their hex is not an answer from the provider."""
        message = ('AADSTS50000: There was an error issuing a token. Trace ID: '
                   '4031a2b3-5030-4c42-9e5d-429f8a1b503c Correlation ID: '
                   'a502b504-0000-4000-8000-000000000429 Timestamp: 2026-12-09')
        self.assertEqual(failure_kind(message), 'refused')
        self.assertEqual(failure_kind('HTTP 403: Forbidden'), 'access_denied')
        self.assertEqual(failure_kind('Graph answered 429'), 'busy')
        self.assertEqual(failure_kind('(535, b"5.7.8 Error: authentication")'),
                         'login_refused')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSyncReason(MailProTestCase):
    """The Sync page of a mailbox whose runs fail: the reason in plain
    words, one fix under it, and a plain sentence on the form and in the
    Inbox, never the exception."""

    def _failing(self, message):
        mailbox = self.personal_mailbox.sudo()
        mailbox.write({'sync_enabled': True, 'sync_failure_count': 2,
                       'error_message': message})
        mailbox.invalidate_recordset()
        return mailbox

    def test_open_email_provider_is_offered_to_an_administrator_only(self):
        """The Email Provider level is an administrator's; anybody else who
        clicked Open Email Provider met an AccessError. They see the red
        words and no row that cannot open."""
        mailbox = self._failing('invalid_client: AADSTS7000215 secret refused')
        keys = [row['key'] for row in _groups(mailbox, 'rows_sync')[0]['rows']]
        self.assertEqual(keys, ['reason', 'provider'])
        as_owner = mailbox.with_user(self.salesperson)
        self.assertFalse(self.salesperson.has_group('base.group_system'))
        first = _groups(as_owner, 'rows_sync')[0]['rows']
        self.assertEqual([row['key'] for row in first], ['reason'])
        self.assertEqual(first[0]['label'], 'App Sign-In Refused')

    def test_unreachable_is_said_plainly_with_run_now_under_it(self):
        mailbox = self._failing(UNREACHABLE)
        self.assertEqual(mailbox.sync_status, 'failing')
        first = _groups(mailbox, 'rows_sync')[0]['rows']
        self.assertEqual([(r['key'], r['label']) for r in first],
                         [('reason', 'Provider Unreachable'), ('run_now', 'Run Now')])
        self.assertEqual(first[0]['tone'], 'danger')
        keys = [row['key'] for row in _rows(mailbox, 'rows_sync')]
        self.assertEqual(keys.count('run_now'), 1, 'Run Now once, under the reason')
        self.assertEqual(mailbox.sync_onoff, 'Provider Unreachable')
        self.assertEqual(mailbox.error_message, UNREACHABLE, 'what was said stays raw')
        self.assertNotIn('HTTPSConnectionPool', mailbox.status_message)
        self.assertNotIn('ConnectionError', mailbox.status_message)

    def test_access_denied_offers_check_access(self):
        mailbox = self._failing('ErrorAccessDenied: Access is denied.')
        first = _groups(mailbox, 'rows_sync')[0]['rows']
        self.assertEqual([(r['key'], r['label']) for r in first],
                         [('reason', 'Access Denied'), ('check_access', 'Check Access')])
        with patch.object(type(mailbox), 'action_check_access', return_value=True) as check:
            mailbox.action_open_row('check_access')
        check.assert_called_once()

    def test_a_sign_in_that_is_somebody_elses_offers_another_owner(self):
        mailbox = self.personal_mailbox.sudo()
        mailbox.write({'sync_enabled': True, 'sync_failure_count': 1})
        self.disconnect(self.salesperson)
        mailbox.invalidate_recordset()
        reason = _groups(mailbox, 'rows_sync')[0]['rows']
        self.assertEqual(reason[0]['label'], 'Sign-In Expired')
        # The test runs as the administrator, who is not the owner.
        self.assertEqual((reason[1]['key'], reason[1]['label']),
                         ('pick_owner', 'Pick Another Owner'))
        action = mailbox.action_open_row('pick_owner')
        self.assertEqual(action['name'], 'Owner')
        self.assertEqual(mailbox.sync_onoff, 'Sign-In Needed')

    def test_a_mailbox_that_never_ran_is_not_failing(self):
        mailbox = self.shared_mailbox.sudo()
        mailbox.write({'state': 'error', 'sync_enabled': True})
        mailbox.invalidate_recordset()
        self.assertFalse(mailbox.last_check_date)
        self.assertFalse(mailbox.run_ids)
        self.assertNotEqual(mailbox.sync_status, 'failing')
        self.assertNotIn('Failing', [r.get('label') for r in _rows(mailbox, 'rows_sync')])

    def test_a_failed_run_says_why_and_what_fixes_it(self):
        run = self.env['pan.mail.sync.run'].sudo().create({
            'mailbox_id': self.personal_mailbox.id, 'state': 'failed',
            'message': UNREACHABLE})
        reason = _groups(run, 'rows')[0]['rows']
        self.assertEqual([(r['key'], r['label']) for r in reason],
                         [('reason', 'Provider Unreachable'), ('run_now', 'Run Now')])
        with patch.object(type(self.personal_mailbox), 'action_sync_now',
                          return_value={'ran': True}):
            self.assertEqual(run.action_open_row('run_now'), {'ran': True})

    def test_the_list_says_the_state_of_a_broken_line(self):
        mailbox = self.personal_mailbox.sudo()
        mailbox.write({'sync_enabled': False, 'sync_failure_count': 5, 'state': 'error'})
        mailbox.invalidate_recordset()
        self.assertEqual(mailbox.sync_onoff, 'Stopped')
        self.assertTrue(mailbox.attention_count)
        arch = self.env.ref('pan_mail_pro.view_pan_mail_mailbox_list').arch
        self.assertNotIn('invisible="attention_count"', arch)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestOwnAzureApp(MailProTestCase):

    def setUp(self):
        super().setUp()
        self.env['pan.mail.license'].sudo().search([]).unlink()
        self.env['pan.mail.license'].sudo().create(
            {'status': 'active', 'key_encrypted': 'stored-key',
             'valid_until': fields.Datetime.add(fields.Datetime.now(), days=14)})
        self.env['pan.mail.provider'].sudo().search([]).unlink()
        self.provider = self.env['pan.mail.provider'].create({
            'provider': 'outlook', 'client_id': 'app', 'client_secret': 'shh',
            'tenant_id': '11111111-2222-3333-4444-555555555555'})

    def _level(self):
        self.provider.invalidate_recordset()
        return {row['key']: row for row in _rows(self.provider, 'level_rows')}

    def test_the_row_is_named_after_the_level_it_opens(self):
        rows = self._level()
        self.assertEqual(rows['app']['label'], 'Your Azure App')
        action = self.provider.action_open_row('app')
        self.assertEqual(action['name'], 'Your Azure App')

    def test_a_working_own_app_is_not_red(self):
        """Red only for what broke: an own app that works shows its client id,
        and the move to Mail Pro's app is an ordinary row on its level."""
        self.assertFalse(self.provider.registration_reason)
        self.assertFalse(self.provider.registration_fix)
        rows = self._level()
        self.assertNotIn('count', rows['app'])
        self.assertEqual(rows['app']['value'], 'Client ID \u2026app')
        self.assertEqual(self.provider.level_count(), 0)
        arch = self.env.ref('pan_mail_pro.view_pan_mail_provider_azure_form').arch
        self.assertNotIn("registration_fix == 'switch'", arch)
        self.assertNotIn("registration_fix != 'switch'", arch)

    def test_nothing_is_red_before_the_first_mailbox(self):
        self.env['pan.mail.account'].sudo().search([('provider', '=', 'outlook')]).write(
            {'registration': 'own', 'refresh_token_encrypted': False})
        with patch.object(type(self.env['pan.mail.mailbox']), 'search_count',
                          lambda *args, **kwargs: 0):
            self.provider.invalidate_recordset()
            self.assertFalse(self.provider.registration_reason)

    def test_a_dead_sign_in_through_it_puts_the_count_on_the_row(self):
        accounts = self.env['pan.mail.account'].sudo().search([('provider', '=', 'outlook')])
        still = accounts.filtered(lambda a: a.user_id == self.other_user)
        (accounts - still).write({'registration': 'own', 'refresh_token_encrypted': False})
        still.write({'registration': 'pantalytics'})
        rows = self._level()
        self.assertEqual(rows['app'].get('count'), 1)

    def test_a_sign_in_through_it_that_died_is_sign_in_expired(self):
        self.env['pan.mail.account'].sudo().search([('provider', '=', 'outlook')]).write(
            {'registration': 'own', 'refresh_token_encrypted': False})
        self.provider.invalidate_recordset()
        self.assertEqual((self.provider.registration_reason, self.provider.registration_fix),
                         ('Sign-In Expired', 'sign_in'))

    def test_an_expired_secret_is_named(self):
        self.env['pan.mail.error'].sudo().create({
            'code': 'incoming.mailbox_failed', 'flow': 'incoming', 'level': 'error',
            'provider': 'outlook',
            'message': 'UserError: Microsoft refused the application credentials '
                       '(The Client Secret Value has expired. Create a new secret)'})
        self.provider.invalidate_recordset()
        self.assertEqual(self.provider.registration_reason, 'Secret Expired')

    def test_the_level_leads_with_the_reason(self):
        arch = self.env.ref('pan_mail_pro.view_pan_mail_provider_azure_form').arch
        self.assertLess(arch.index('registration_reason'), arch.index('name="client_id"'))


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestNotificationPicker(MailProTestCase):

    def setUp(self):
        super().setUp()
        self.env['pan.mail.provider'].sudo().search([]).unlink()
        self.provider = self.env['pan.mail.provider'].create({
            'provider': 'outlook', 'registration': 'pantalytics',
            'pantalytics_client_id': 'app-id'})

    def _picker(self):
        self.provider.invalidate_recordset()
        return _groups(self.provider, 'notification_rows')

    def test_every_mailbox_a_row_the_current_one_checked(self):
        mailboxes, new = self._picker()
        rows = {row['label']: row for row in mailboxes['rows']}
        self.assertTrue(rows['notifications@company.test'].get('check'))
        self.assertFalse(rows['sales@company.test'].get('check'))
        self.assertTrue(all(row['pick'] for row in rows.values()))
        self.assertEqual([(r['key'], r['label'], r['action']) for r in new['rows']],
                         [('new_mailbox', 'New Mailbox', True)])

    def test_a_click_moves_the_job_and_goes_back(self):
        action = self.provider.action_open_row('notify:%s' % self.personal_mailbox.id)
        self.assertEqual(action, {'type': 'ir.actions.act_window_close', 'mailpro_back': True})
        self.assertTrue(self.personal_mailbox.is_notification_mailbox)
        self.notification_mailbox.invalidate_recordset()
        self.assertFalse(self.notification_mailbox.is_notification_mailbox)
        # And back.
        self.provider.action_open_row('notify:%s' % self.notification_mailbox.id)
        self.assertTrue(self.notification_mailbox.is_notification_mailbox)
        self.personal_mailbox.invalidate_recordset()
        self.assertFalse(self.personal_mailbox.is_notification_mailbox)

    def test_a_mailbox_that_cannot_send_is_red_and_refused_with_why(self):
        self.disconnect(self.salesperson)
        rows = {row['label']: row for row in self._picker()[0]['rows']}
        self.assertEqual(rows['sales@company.test'].get('count'), 1)
        with self.assertRaisesRegex(UserError, 'sales@company.test cannot send the notifications'):
            self.provider.action_open_row('notify:%s' % self.personal_mailbox.id)
        self.assertTrue(self.notification_mailbox.is_notification_mailbox)

    def test_unticking_the_last_one_says_where_to_pick(self):
        with self.assertRaisesRegex(UserError, 'Switch on Notification Mailbox on another'):
            self.notification_mailbox.write({'is_notification_mailbox': False})

    def test_a_broken_ticked_one_is_red_on_the_mailboxes_row(self):
        self.disconnect(self.notif_owner)
        settings = self.env['res.config.settings'].create({})
        self.assertGreaterEqual(settings.x_mailboxes_broken, 1)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestPantalyticsAccountPage(MailProTestCase):

    def setUp(self):
        super().setUp()
        self.env['pan.mail.license'].sudo().search([]).unlink()
        self.link = self.env['pan.mail.license'].sudo().create(
            {'status': 'active', 'key_encrypted': 'stored-key',
             'valid_until': fields.Datetime.add(fields.Datetime.now(), days=14)})

    def test_a_failed_payment_is_red_with_its_fix(self):
        self.link.status = 'past_due'
        self.link.invalidate_recordset(['rows'])
        groups = _groups(self.link, 'rows')
        self.assertEqual([(r['key'], r['label']) for r in groups[0]['rows']],
                         [('status_reason', 'Payment Failed'), ('dashboard', 'Update Payment')])
        # One way to say broken: the red reason row. The Status fact stays
        # grey, and the count is on the Settings row that opens this page.
        status = {row['key']: row for row in _rows(self.link, 'rows')}['status']
        self.assertNotIn('count', status)
        self.assertNotIn('tone', status)
        self.assertEqual(sum(row.get('count') or 0 for row in _rows(self.link, 'rows')), 0)
        settings = self.env['res.config.settings'].create({})
        account = json.loads(settings.x_setup_rows)['groups'][0]['rows'][0]
        self.assertEqual(account.get('count'), 1)

    def test_a_revoked_key_offers_connect_again(self):
        self.link.status = 'revoked'
        self.link.invalidate_recordset(['rows'])
        reason = _groups(self.link, 'rows')[0]['rows']
        self.assertEqual(reason[-1]['key'], 'connect_again')

    def test_the_connection_is_pan_apps_row(self):
        connection = _groups(self.link, 'rows')[-1]['rows'][0]
        self.assertEqual(connection['key'], 'connection')
        self.assertNotIn('confirm', connection, 'nothing is disconnected from here')
        self.assertEqual(self.link.display_name, 'Pantalytics Account')
        self.assertEqual(self.link.action_open()['name'], 'Pantalytics Account')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestMailLogWords(MailProTestCase):

    def test_a_fallback_lands_on_the_contact_in_plain_words(self):
        labels = dict(self.env['pan.mail.routing.log']._fields['outcome']
                      ._description_selection(self.env))
        self.assertEqual(labels['fallback'], 'On the contact, no matching record')
        for label in labels.values():
            self.assertNotIn('chatter', label.lower())
        message = self.external_partner.message_post(body='Hallo', message_type='email')
        log = self.env['pan.mail.routing.log'].sudo().create({
            'mailbox_id': self.shared_mailbox.id, 'outcome': 'fallback',
            'mail_message_id': message.id, 'subject': 'Hallo'})
        self.assertFalse(log.target_name)
        self.assertEqual(log.landed_on, self.external_partner.display_name)
        action = log.action_open_target()
        self.assertEqual((action['res_model'], action['res_id']),
                         ('res.partner', self.external_partner.id))


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestOneSpellingPerAddress(MailProTestCase):

    def _create(self, email):
        Mailbox = self.env['pan.mail.mailbox']
        with patch.object(type(Mailbox), '_verify_access', return_value=None):
            return Mailbox.create({'email': email})

    def test_a_pasted_address_is_stored_stripped_with_its_domain_in_lower_case(self):
        mailbox = self._create(' Info@Gate-Fixture.TEST\n')
        self.assertEqual(mailbox.email, 'Info@gate-fixture.test')

    def test_both_spellings_of_an_internationalised_domain_are_one_address(self):
        self._create('info@xn--bcher-kva.de')
        with self.assertRaisesRegex(ValidationError, 'already in use'):
            self._create('info@bücher.de')

    def test_the_domain_row_shows_the_domain_as_read(self):
        self.env['pan.mail.domain'].search([]).unlink()
        self.env['pan.mail.domain'].create({'name': 'bücher.de'})
        from odoo.addons.pan_mail_pro.models.pan_mail_provider import domains_row
        row = domains_row(self.env, True)
        self.assertEqual(row['value'], display_host('xn--bcher-kva.de'))
        arch = self.env.ref('pan_mail_pro.view_pan_mail_domain_list').arch
        self.assertIn('widget="mailpro_host"', arch)
