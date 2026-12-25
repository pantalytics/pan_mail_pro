# -*- coding: utf-8 -*-
"""The first run (Setup v3, the Mail Pro canvas V1 to V18).

From install to the first reply on a record: the card counts its steps, the
internal domains are proposed by the sign-in and saved by the admin (the
gate stays closed until then), the admin's own mailbox sends a test mail to
an outside address and waits for its reply on that contact, and Start Sync
ends the run. On a copy the test mail goes to the test inbox and the run
carries on.
"""
import json
import time
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged

from .common import fake_request, groups_field, push_request

from odoo.addons.pan_mail_pro.models.pan_mail_provider import (
    MS_APP_SESSION_KEY, SIGN_IN_OUTCOME_KEY, SIGN_IN_UNANSWERED_AFTER)
from odoo.addons.pan_mail_pro.models.pan_mail_setup import (
    FIRST_RUN_DONE_PARAM, REPLY_WAIT, TEST_INBOX_URL_PARAM)


def _groups(raw):
    return json.loads(raw or '{}').get('groups', [])


def _rows(raw):
    return {row['key']: row for group in _groups(raw) for row in group['rows']}


class _FirstRun(TransactionCase):
    """A database nothing was done on yet."""

    def setUp(self):
        super().setUp()
        for model in ('pan.mail.mailbox', 'pan.mail.account'):
            self.env[model].sudo().with_context(active_test=False).search([]).unlink()
        for model in ('pan.mail.provider', 'pan.mail.license', 'pan.mail.domain'):
            self.env[model].sudo().search([]).unlink()
        self.env['ir.config_parameter'].sudo().set_param(FIRST_RUN_DONE_PARAM, False)
        self.admin = self.env.ref('base.user_admin')
        self.admin.email = 'rene@jmbbv.test'
        # The admin walks the first run, not the superuser the case runs as.
        self.env = self.env(user=self.admin)
        self.setup_model = self.env['pan.mail.setup']

    def connect_pantalytics(self):
        return self.env['pan.mail.license'].sudo().create(
            {'status': 'active', 'key_encrypted': 'stored-key',
             'valid_until': fields.Datetime.add(fields.Datetime.now(), days=14)})

    def sign_in(self, email='rene@jmbbv.test'):
        provider = self.env['pan.mail.provider'].current() or \
            self.env['pan.mail.provider'].create({
                'provider': 'outlook', 'registration': 'pantalytics',
                'pantalytics_client_id': 'app-id'})
        self.env['pan.mail.account'].sudo().create({
            'email': email, 'provider': 'outlook', 'user_id': self.admin.id,
            'refresh_token': 'fake-refresh', 'access_token': 'fake-access'})
        provider.invalidate_recordset()
        return provider

    def card(self):
        settings = self.env['res.config.settings'].create({})
        return _groups(settings.x_setup_rows)[0]

    def save_domains(self):
        self.setup_model.propose_internal_domains(
            self.admin, 'rene@jmbbv.test', ['jmbbv.test', 'jmbbv.onmicrosoft.test'])
        return self.setup_model.save_proposed_domains()


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestFirstRunCard(_FirstRun):

    def test_the_count_follows_the_rows_shown(self):
        group = self.card()
        self.assertEqual([row['key'] for row in group['rows']], ['account'])
        self.assertEqual(group['title'], '1 of 3 · Mail on your records')

        self.connect_pantalytics()
        group = self.card()
        self.assertEqual([row['key'] for row in group['rows']], ['account', 'provider'])
        self.assertEqual(group['title'], '2 of 3 · Mail on your records')

        self.sign_in()
        self.assertEqual(self.card()['title'], '2 of 3 · Mail on your records',
                         'signed in, the domains are still the provider step')
        self.save_domains()
        group = self.card()
        self.assertEqual([row['key'] for row in group['rows']],
                         ['account', 'provider', 'mailboxes'])
        self.assertEqual(group['title'], '3 of 3 · Mail on your records')

    def test_the_mailboxes_row_is_the_step_until_start_sync(self):
        self.connect_pantalytics()
        self.sign_in()
        self.save_domains()
        rows = {row['key']: row for row in self.card()['rows']}
        self.assertEqual((rows['mailboxes']['value'], rows['mailboxes']['tone']),
                         ('Set Up', 'link'), 'a mailbox exists, its test mail does not')
        mailbox = self.setup_model.first_run_mailbox()
        action = self.env['res.config.settings'].action_open_row('mailboxes')
        self.assertEqual((action['res_id'], action['view_mode']), (mailbox.id, 'form'))

        mailbox.action_start_sync()
        group = self.card()
        self.assertNotIn('title', group, 'the count goes once the first run is over')
        rows = {row['key']: row for row in group['rows']}
        self.assertNotEqual(rows['mailboxes'].get('value'), 'Set Up')

    def test_later_rows_are_hidden(self):
        self.assertEqual([row['key'] for row in self.card()['rows']], ['account'])

    def test_the_account_row_names_the_workspace_or_staging(self):
        self.connect_pantalytics()
        License = type(self.env['pan.mail.license'])
        with patch.object(License, 'workspace_name', return_value='Juffermans Machinebouw'):
            settings = self.env['res.config.settings'].create({})
            self.assertEqual(settings._account_row(False)['value'], 'Juffermans Machinebouw')
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
        settings = self.env['res.config.settings'].create({})
        self.assertEqual(settings._account_row(False)['value'], 'Staging')

    def test_a_database_with_a_syncing_mailbox_is_past_it(self):
        self.connect_pantalytics()
        self.sign_in()
        self.env['pan.mail.domain'].set_domains(['jmbbv.test'])
        self.env['pan.mail.mailbox'].sudo().create({
            'email': 'sales@jmbbv.test', 'provider': 'outlook'})
        self.assertTrue(self.setup_model.first_run_done())
        self.assertNotIn('title', self.card())

    def test_once_past_it_a_database_stays_past_it(self):
        # A mailbox that synced ends the run for good: the day every mailbox
        # is off (stopped by failures), the card must not count steps again
        # nor the admin's mailbox show the test mail in place of what broke.
        self.connect_pantalytics()
        self.sign_in()
        self.env['pan.mail.domain'].set_domains(['jmbbv.test'])
        mailbox = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'rene@jmbbv.test', 'provider': 'outlook',
            'owner_user_id': self.admin.id})
        mailbox.write({'sync_enabled': False})
        self.assertTrue(self.setup_model.first_run_done())
        self.assertFalse(self.setup_model.first_run_mailbox())
        self.assertNotIn('title', self.card())


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestFirstRunDomains(_FirstRun):

    def test_proposed_and_not_saved_the_gate_stays_closed(self):
        names = self.setup_model.propose_internal_domains(
            self.admin, 'rene@jmbbv.test', ['jmbbv.test', 'gmail.com', 'JMBBV.onmicrosoft.test'])
        self.assertEqual(names, ['jmbbv.test', 'jmbbv.onmicrosoft.test'])
        self.assertEqual(self.setup_model._proposed_domains(),
                         [('jmbbv.test', True), ('jmbbv.onmicrosoft.test', True)])
        self.assertFalse(self.env['pan.mail.domain'].is_configured())
        self.assertTrue(self.env['pan.mail.domain'].configuration_error())

    def test_a_plain_user_proposes_nothing(self):
        user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Plain', 'login': 'plain@jmbbv.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])]})
        self.assertEqual(self.setup_model.propose_internal_domains(user, 'plain@jmbbv.test'), [])
        self.assertEqual(self.setup_model._proposed_domains(), [])

    def test_save_opens_the_gate_and_makes_the_admin_s_mailbox(self):
        self.sign_in()
        self.setup_model.propose_internal_domains(
            self.admin, 'rene@jmbbv.test', ['jmbbv.onmicrosoft.test'])
        self.setup_model.toggle_proposed_domain('jmbbv.onmicrosoft.test')
        saved = self.setup_model.save_proposed_domains()
        self.assertEqual(saved, ['jmbbv.test'])
        self.assertEqual(self.env['pan.mail.domain'].get_domains(), ['jmbbv.test'])
        self.assertFalse(self.env['pan.mail.domain'].configuration_error())
        self.assertEqual(self.setup_model._proposed_domains(), [], 'saved, nothing is proposed')
        mailbox = self.setup_model.first_run_mailbox()
        self.assertEqual(mailbox.email, 'rene@jmbbv.test')
        self.assertFalse(mailbox.sync_enabled, 'its sync waits for Start Sync')
        self.assertEqual(self.admin.x_default_mailbox_id, mailbox)

    def test_nothing_on_refuses_to_save(self):
        self.setup_model.propose_internal_domains(self.admin, 'rene@jmbbv.test')
        self.setup_model.toggle_proposed_domain('jmbbv.test')
        with self.assertRaises(UserError):
            self.setup_model.save_proposed_domains()
        self.assertFalse(self.env['pan.mail.domain'].is_configured())

    def test_the_provider_level_opens_the_proposals(self):
        provider = self.sign_in()
        self.setup_model.propose_internal_domains(self.admin, 'rene@jmbbv.test')
        provider.invalidate_recordset()
        rows = _rows(provider.level_rows)
        self.assertEqual((rows['domains']['value'], rows['domains']['tone']), ('Set Up', 'link'))
        self.assertEqual(rows['signed_in_as']['value'], 'rene@jmbbv.test')
        action = provider.action_open_row('domains')
        self.assertEqual(action['views'][0][0],
                         self.env.ref('pan_mail_pro.view_pan_mail_provider_domains_form').id)
        level = _rows(provider.domain_rows)
        self.assertTrue(level['domain:jmbbv.test']['check'])
        self.assertFalse(level['save_domains']['disabled'])
        provider.action_open_row('domain:jmbbv.test')
        provider.invalidate_recordset()
        self.assertFalse(_rows(provider.domain_rows)['domain:jmbbv.test']['check'])
        self.assertTrue(_rows(provider.domain_rows)['save_domains']['disabled'])

    def test_the_tenant_s_domains_come_from_the_provider(self):
        client = self.env['microsoft.graph.client']

        class Answer:
            def raise_for_status(self):
                pass

            def json(self):
                return {'value': [{'verifiedDomains': [
                    {'name': 'JMBBV.test'}, {'name': 'jmbbv.onmicrosoft.test'}]}]}

        with patch('requests.get', return_value=Answer()):
            self.assertEqual(client.tenant_domains('token'),
                             ['jmbbv.test', 'jmbbv.onmicrosoft.test'])
        with patch('requests.get', side_effect=OSError('down')):
            self.assertEqual(client.tenant_domains('token'), [])
        self.assertEqual(self.env['google.gmail.client'].tenant_domains('token'), [])


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestFirstRunProviderLevel(_FirstRun):

    def test_the_provider_is_a_pop_up_and_the_sign_in_follows_it(self):
        self.connect_pantalytics()
        provider = self.env['pan.mail.provider'].create({'provider': 'outlook'})
        rows = _rows(provider.level_rows)
        self.assertEqual((rows['provider']['control'], rows['provider']['field']),
                         ('select', 'provider'))
        self.assertEqual(rows['sign_in']['label'], 'Sign In with Microsoft')
        self.assertFalse(rows['sign_in'].get('disabled'))

        provider.provider = 'gmail'
        rows = _rows(provider.level_rows)
        self.assertEqual(rows['sign_in']['label'], 'Sign In with Google')
        self.assertTrue(rows['sign_in']['disabled'], 'no Google app yet')
        self.assertEqual(rows['app']['value'], 'Set Up')

        provider.provider = 'imap'
        rows = _rows(provider.level_rows)
        self.assertEqual(rows['sign_in']['label'], 'Sign In')
        self.assertEqual(provider.action_open_row('sign_in')['res_model'], 'pan.mail.account')

    def test_microsoft_waits_for_pantalytics(self):
        provider = self.env['pan.mail.provider'].create({'provider': 'outlook'})
        sign_in = _rows(provider.level_rows)['sign_in']
        self.assertEqual((sign_in['disabled'], sign_in['reason']),
                         (True, 'Connect Pantalytics First'))

    def test_admin_approval_needed_is_a_state_of_the_level(self):
        self.connect_pantalytics()
        provider = self.env['pan.mail.provider'].create({'provider': 'outlook'})
        session = {SIGN_IN_OUTCOME_KEY: {'kind': 'approval'}}
        with push_request(fake_request(session, self.env)):
            provider.invalidate_recordset()
            rows = _rows(provider.level_rows)
            self.assertEqual(rows['approval']['count'], 1)
            self.assertEqual(rows['approval']['label'], 'Admin Approval Needed')
            self.assertIn('copy_approval', rows)
            action = provider.action_open_row('copy_approval')
        self.assertEqual(action['tag'], 'pan_mail_pro.copy_text')
        self.assertTrue(action['params']['text'].endswith('/mail_pro/connect?admin_consent=1'))

    def _level_after_start(self, seconds_ago, admin_consent=False):
        """The level's rows while this session has a sign-in through the
        Pantalytics app out since `seconds_ago` with no answer (#519)."""
        self.connect_pantalytics()
        provider = self.env['pan.mail.provider'].create({'provider': 'outlook'})
        session = {MS_APP_SESSION_KEY: {
            'state': 'platform-state-1', 'code_verifier': 'v', 'redirect_uri': 'r',
            'admin_consent': admin_consent, 'started': time.time() - seconds_ago}}
        with push_request(fake_request(session, self.env)):
            provider.invalidate_recordset()
            return _rows(provider.level_rows)

    def test_a_sign_in_that_never_came_back_needs_approval(self):
        rows = self._level_after_start(SIGN_IN_UNANSWERED_AFTER + 60)
        self.assertEqual(rows['approval']['label'], 'Admin Approval Needed')
        self.assertEqual(rows['approval']['count'], 1)
        self.assertIn('copy_approval', rows)
        self.assertIn('sign_in', rows, 'trying again stays possible')

    def test_a_sign_in_just_started_is_not_yet_a_problem(self):
        rows = self._level_after_start(30)
        self.assertNotIn('approval', rows)
        self.assertNotIn('copy_approval', rows)

    def test_an_unanswered_approval_round_is_not_a_sign_in(self):
        rows = self._level_after_start(SIGN_IN_UNANSWERED_AFTER + 60, admin_consent=True)
        self.assertNotIn('approval', rows)

    def test_another_account_is_red_until_taken_or_signed_in_again(self):
        self.connect_pantalytics()
        provider = self.sign_in(email='info@jmbbv.test')
        rows = _rows(provider.level_rows)
        self.assertEqual((rows['other_account']['value'], rows['other_account']['count']),
                         ('info@jmbbv.test', 1))
        self.assertIn('sign_in_again', rows)
        self.assertNotIn('domains', rows)
        provider.action_open_row('other_account')
        provider.invalidate_recordset()
        rows = _rows(provider.level_rows)
        self.assertNotIn('other_account', rows)
        self.assertEqual(rows['signed_in_as']['value'], 'info@jmbbv.test')

    def test_signed_in_as_opens_a_page_not_a_dialog(self):
        self.connect_pantalytics()
        provider = self.sign_in()
        action = provider.action_open_row('signed_in_as')
        self.assertEqual(action['target'], 'current')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestFirstRunTestMail(_FirstRun):

    def setUp(self):
        super().setUp()
        self.connect_pantalytics()
        self.sign_in()
        self.save_domains()
        self.mailbox = self.setup_model.first_run_mailbox()
        self.assertTrue(self.mailbox)

    def send(self, address='rene.klercq@gmail.com'):
        self.mailbox.test_mail_to = address
        return self.mailbox.action_send_test_mail()

    def rows(self):
        self.mailbox.invalidate_recordset()
        return _rows(self.mailbox.rows_main)

    def reply(self, partner, sent):
        return self.env['mail.message'].sudo().create({
            'model': 'res.partner', 'res_id': partner.id, 'message_type': 'email',
            'author_id': partner.id, 'email_from': partner.email,
            'subject': 'Re: Mail Pro Test Mail', 'body': 'It works', 'parent_id': sent.id})

    def test_before_the_test_mail(self):
        rows = self.rows()
        self.assertEqual(rows['address']['value'], 'rene@jmbbv.test')
        self.assertEqual(rows['sync_level']['value'], 'Replies')
        self.assertTrue(rows['send_test']['action'])
        action = self.mailbox.action_open_row('send_test')
        self.assertEqual(action['target'], 'new')

    def test_every_step_shows_from_the_start_and_grey_until_its_turn(self):
        rows = self.rows()
        self.assertEqual(list(rows), [
            'address', 'sync_level', 'send_test', 'reply', 'start_sync'])
        self.assertEqual([key for key, row in rows.items() if row.get('disabled')],
                         ['reply', 'start_sync'])
        self.assertFalse([row for row in rows.values() if row.get('reason') or row.get('count')],
                         'grey without a word, and nothing is broken')
        self.send()
        rows = self.rows()
        self.assertEqual(list(rows), ['address', 'sync_level', 'test_mail', 'reply_waiting',
                                      'open_webmail', 'check_now', 'start_sync'])
        self.assertEqual(rows['test_mail']['value'], 'rene.klercq@gmail.com')
        self.assertTrue(rows['start_sync']['disabled'])
        sent = self.mailbox.test_mail_message_id
        self.reply(self.env['res.partner'].browse(sent.res_id), sent)
        rows = self.rows()
        self.assertEqual(list(rows), ['address', 'sync_level', 'test_mail', 'reply',
                                      'open_record', 'start_sync'])
        self.assertFalse([row for row in rows.values() if row.get('disabled')])

    def second(self, **vals):
        return self.env['pan.mail.mailbox'].create(dict({
            'email': 'info@jmbbv.test', 'provider': 'outlook',
            'owner_user_id': self.admin.id, 'sync_enabled': False,
            'sync_starts_on_send': True}, **vals))

    def test_a_second_mailbox_shows_the_steps_until_it_syncs(self):
        self.mailbox.action_start_sync()
        second = self.second()
        self.assertIn('send_test', _rows(second.rows_main))
        self.assertIn('owner', self.rows(), 'the first has its ordinary page')
        second.action_start_sync()
        second.invalidate_recordset()
        self.assertNotIn('send_test', _rows(second.rows_main))
        self.assertIn('owner', _rows(second.rows_main))

    def test_a_mailbox_that_cannot_take_the_steps_keeps_its_page(self):
        self.mailbox.action_start_sync()
        old = self.second(sync_starts_on_send=False)
        self.assertIn('owner', _rows(old.rows_main), 'from before: no mark')
        old.unlink()
        second = self.second()
        with patch.object(type(second), '_has_working_credentials', lambda self: False):
            second.invalidate_recordset()
            self.assertIn('owner', _rows(second.rows_main), 'no sign-in')
        second.unlink()
        ownerless = self.second(owner_user_id=False)
        self.assertIn('owner', _rows(ownerless.rows_main), 'no owner')
        _colleague, theirs = self.colleague_mailbox()
        theirs.sync_enabled = False
        theirs.sync_starts_on_send = True
        self.assertIn('owner', _rows(theirs.with_user(self.admin).rows_main),
                      'only its owner may send from it')

    def test_the_test_mail_is_on_the_contact_and_goes_from_this_mailbox(self):
        self.send()
        sent = self.mailbox.test_mail_message_id
        partner = self.env['res.partner'].browse(sent.res_id)
        self.assertEqual((sent.model, partner.email), ('res.partner', 'rene.klercq@gmail.com'))
        mails = self.env['mail.mail'].sudo().search([('mail_message_id', '=', sent.id)])
        self.assertTrue(mails, 'the mail is queued')
        self.assertEqual(mails.mapped('x_send_from_mailbox_id'), self.mailbox)
        rows = self.rows()
        self.assertEqual(rows['reply_waiting']['label'], 'Reply from rene.klercq@gmail.com')
        self.assertEqual(rows['reply_waiting']['value'], 'Waiting')
        self.assertEqual(rows['open_webmail']['label'], 'Open Gmail')
        self.assertIn('check_now', rows)

    def test_an_internal_address_is_refused(self):
        with self.assertRaises(UserError):
            self.send('someone@jmbbv.test')
        self.assertFalse(self.mailbox.test_mail_message_id)

    def test_the_reply_on_the_contact_is_the_proof(self):
        self.send()
        sent = self.mailbox.test_mail_message_id
        partner = self.env['res.partner'].browse(sent.res_id)
        self.reply(partner, sent)
        rows = self.rows()
        self.assertEqual(rows['reply']['label'], 'Reply from %s' % self.mailbox.test_mail_to)
        self.assertEqual(rows['reply']['value'], 'On %s' % partner.name)
        action = self.mailbox.action_open_row('open_record')
        self.assertEqual((action['res_model'], action['res_id']), ('res.partner', partner.id))
        self.assertIn('start_sync', rows)

    def test_no_reply_after_the_wait(self):
        self.send()
        sent = self.mailbox.test_mail_message_id
        sent.sudo().date = fields.Datetime.now() - REPLY_WAIT - timedelta(minutes=1)
        rows = self.rows()
        self.assertEqual(rows['no_reply']['count'], 1)
        self.assertEqual(rows['send_test']['label'], 'Send Again')
        self.assertEqual(rows['mail_log']['value'], '1 sent')
        self.assertIn('start_sync', rows)

    def test_check_now_runs_the_mailbox(self):
        self.send()
        with patch.object(type(self.mailbox), 'action_sync_now', return_value=True) as run:
            self.assertFalse(self.mailbox.action_open_row('check_now'))
        run.assert_called_once()

    def test_start_sync_ends_the_first_run(self):
        action = self.mailbox.action_open_row('start_sync')
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertTrue(self.mailbox.sync_enabled)
        self.assertTrue(self.setup_model.first_run_done())
        self.assertFalse(self.setup_model.first_run_mailbox())
        self.assertIn('owner', self.rows(), 'the mailbox page is the ordinary one again')

    def colleague_mailbox(self):
        colleague = self.env['res.users'].sudo().with_context(no_reset_password=True).create({
            'name': 'Colleague', 'login': 'colleague@jmbbv.test',
            'email': 'colleague@jmbbv.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])]})
        self.env['pan.mail.account'].sudo().create({
            'email': 'colleague@jmbbv.test', 'provider': 'outlook', 'user_id': colleague.id,
            'refresh_token': 'fake-refresh', 'access_token': 'fake-access'})
        # As `_claim_personal_mailbox` makes it during the first run.
        mailbox = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'colleague@jmbbv.test', 'provider': 'outlook',
            'owner_user_id': colleague.id, 'sync_enabled': False})
        return colleague, mailbox

    def test_a_colleague_s_held_mailbox_syncs_once_the_run_ends(self):
        colleague, mailbox = self.colleague_mailbox()
        self.assertFalse(self.setup_model.with_user(colleague).first_run_mailbox(),
                         'the test mail is not a plain user\'s step')
        self.mailbox.action_start_sync()
        self.assertTrue(mailbox.sync_enabled, 'nothing else would ever switch it on')

    def test_the_test_mail_goes_only_from_a_mailbox_the_reader_may_send_from(self):
        _colleague, mailbox = self.colleague_mailbox()
        mailbox.test_mail_to = 'rene.klercq@gmail.com'
        with self.assertRaises(AccessError):
            mailbox.with_user(self.admin).action_send_test_mail()
        self.assertFalse(mailbox.test_mail_message_id)

    def test_on_a_copy_the_test_mail_goes_to_the_test_inbox(self):
        self.send()
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
        rows = self.rows()
        self.assertEqual(rows['test_inbox']['value'], 'Test Inbox')
        self.assertNotIn('open_test_inbox', rows, 'no catcher named')
        self.assertIn('start_sync', rows)
        self.env['ir.config_parameter'].sudo().set_param(
            TEST_INBOX_URL_PARAM, 'https://mailhog.example.test')
        self.assertEqual(self.mailbox.action_open_row('open_test_inbox')['url'],
                         'https://mailhog.example.test')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestNewMailboxSteps(_FirstRun):
    """New, after the first run: the sync is on from Save, and the page
    offers the test mail under its ordinary rows until mail came in."""

    ORDINARY = ['owner', 'sync', 'routing', 'mail_log', 'notification', 'access', 'archive']

    def setUp(self):
        super().setUp()
        self.connect_pantalytics()
        self.sign_in()
        self.save_domains()
        self.setup_model.first_run_mailbox().action_start_sync()
        with patch.object(type(self.env['pan.mail.mailbox']), '_verify_access'):
            self.mailbox = self.env['pan.mail.mailbox'].with_context(
                pan_mail_verify_on_save=True).create({
                    'email': 'info@jmbbv.test', 'provider': 'outlook',
                    'owner_user_id': self.admin.id}).with_context(
                        pan_mail_verify_on_save=False)

    def rows(self, mailbox=None):
        mailbox = mailbox or self.mailbox
        mailbox.invalidate_recordset()
        return _rows(mailbox.rows_main)

    def steps(self):
        # Errors: the test mail that cannot leave a test database is one.
        return [key for key in self.rows() if key not in self.ORDINARY + ['errors']]

    def incoming(self, **vals):
        return self.env['mail.message'].sudo().create(dict({
            'model': 'res.partner', 'message_type': 'email', 'body': 'x',
            'x_mailbox_id': self.mailbox.id, 'x_direction': 'incoming'}, **vals))

    def send(self):
        self.mailbox.test_mail_to = 'rene.klercq@gmail.com'
        self.mailbox.action_send_test_mail()
        return self.mailbox.test_mail_message_id

    def test_it_syncs_and_offers_the_test_mail(self):
        self.assertTrue(self.mailbox.sync_enabled)
        rows = self.rows()
        self.assertEqual(list(rows), self.ORDINARY[:4] + ['send_test', 'reply']
                         + self.ORDINARY[4:], 'the ordinary rows stay where they are')
        self.assertTrue(rows['reply']['disabled'])
        self.assertNotIn('start_sync', rows)

    def test_the_reply_opened_ends_the_steps(self):
        sent = self.send()
        self.assertEqual(self.steps(), ['test_mail', 'reply_waiting', 'open_webmail', 'check_now'])
        self.incoming(res_id=sent.res_id, author_id=sent.res_id, parent_id=sent.id)
        self.assertEqual(self.steps(), ['test_mail', 'reply', 'open_record'])
        action = self.mailbox.action_open_row('open_record')
        self.assertEqual((action['res_model'], action['res_id']), ('res.partner', sent.res_id))
        self.assertEqual(self.steps(), [])

    def test_no_reply_yet_offers_send_again(self):
        self.send().sudo().date = fields.Datetime.now() - REPLY_WAIT - timedelta(minutes=1)
        self.assertEqual(self.steps(), ['test_mail', 'no_reply', 'send_test'])
        self.assertEqual(self.rows()['mail_log']['value'], '0 Today', 'the ordinary one')

    def test_any_other_mail_that_came_in_ends_the_steps(self):
        self.incoming(res_id=self.admin.partner_id.id, x_direction='outgoing')
        self.assertIn('send_test', self.steps(), 'mail that went out proves nothing')
        self.incoming(res_id=self.admin.partner_id.id)
        self.assertEqual(list(self.rows()), self.ORDINARY)

    def test_who_keeps_the_ordinary_page(self):
        other = self.env['pan.mail.mailbox'].create({
            'email': 'old@jmbbv.test', 'provider': 'outlook', 'owner_user_id': self.admin.id})
        self.assertEqual(list(self.rows(other)), self.ORDINARY, 'from before: no mark')
        with patch.object(type(other), '_has_working_credentials', lambda self: False):
            self.assertEqual(self.steps(), [], 'no sign-in')
        self.mailbox.sync_enabled = False
        self.assertEqual(self.steps(), [], 'switched off')
        self.mailbox.sync_enabled = True
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
        self.assertEqual(self.steps(), [], 'a copy')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestFirstSendStartsSync(_FirstRun):
    """Somebody skips the test mail and writes a customer: the answer has to
    come in, so that mail starts the sync. Only that mail."""

    def setUp(self):
        super().setUp()
        self.connect_pantalytics()
        self.sign_in()
        self.save_domains()
        self.mailbox = self.setup_model.first_run_mailbox()
        self.customer = self.env['res.partner'].create(
            {'name': 'Customer', 'email': 'customer@client.test'})
        client = type(self.env['microsoft.graph.client'])
        sender = patch.object(client, 'send_message', autospec=True, return_value={
            'success': True, 'error': None, 'error_code': None,
            'message_id': '<sent@test>', 'thread_id': 'CONV'})
        self.sender = sender.start()
        self.addCleanup(sender.stop)

    def mail(self, user=None, to=None, mailbox=None, **vals):
        """One chatter message, sent."""
        to = to or self.customer
        message = self.customer.with_user(user or self.admin).with_context(
            send_from_mailbox_id=(mailbox or self.mailbox).id, mail_post_autofollow=False,
        ).sudo().message_post(**dict({
            'body': 'Hello', 'partner_ids': to.ids, 'message_type': 'comment',
            'subtype_xmlid': 'mail.mt_comment',
            'author_id': (user or self.admin).partner_id.id}, **vals))
        self.env['mail.mail'].sudo().search(
            [('mail_message_id', '=', message.id), ('state', '=', 'outgoing')]).send()
        self.assertTrue(self.sender.called, 'the mail went out')
        self.mailbox.invalidate_recordset()
        return message

    def lines(self, mailbox):
        return [m for m in mailbox.sudo().message_ids.mapped('body') if 'Sync started' in m]

    def test_the_first_mail_a_person_sends_starts_the_sync(self):
        self.assertFalse(self.mailbox.sync_enabled)
        self.mail()
        self.assertTrue(self.mailbox.sync_enabled)
        self.assertEqual(self.mailbox.sync_level, 'replies')
        self.assertTrue(self.setup_model.first_run_done())
        self.mail()
        self.assertEqual(len(self.lines(self.mailbox)), 1, 'said once')

    def test_an_ordinary_user_s_mailbox_starts_too(self):
        colleague = self.env['res.users'].sudo().with_context(no_reset_password=True).create({
            'name': 'Colleague', 'login': 'colleague@jmbbv.test',
            'email': 'colleague@jmbbv.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])]})
        self.env['pan.mail.account'].sudo().create({
            'email': 'colleague@jmbbv.test', 'provider': 'outlook', 'user_id': colleague.id,
            'refresh_token': 'fake-refresh', 'access_token': 'fake-access'})
        mailbox = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'colleague@jmbbv.test', 'provider': 'outlook',
            'owner_user_id': colleague.id, 'sync_enabled': False,
            'sync_starts_on_send': True})
        self.mail(user=colleague, mailbox=mailbox)
        mailbox.invalidate_recordset()
        self.assertTrue(mailbox.sync_enabled)
        self.assertEqual(len(self.lines(mailbox)), 1)

    def test_a_sync_somebody_switched_off_stays_off(self):
        self.mailbox.sync_enabled = True
        self.mailbox.sync_enabled = False
        self.mail()
        self.assertFalse(self.mailbox.sync_enabled)

    def test_a_mailbox_from_before_this_version_stays_off(self):
        """After an upgrade the mark is NULL on every row."""
        self.env.flush_all()
        self.env.cr.execute('UPDATE pan_mail_mailbox SET sync_starts_on_send = NULL')
        self.env.invalidate_all()
        self.mail()
        self.assertFalse(self.mailbox.sync_enabled)

    def test_the_test_mail_keeps_its_own_step(self):
        self.mailbox.test_mail_to = 'rene.klercq@gmail.com'
        self.mailbox.action_send_test_mail()
        self.env['mail.mail'].sudo().search([('state', '=', 'outgoing'), (
            'mail_message_id', '=', self.mailbox.test_mail_message_id.id)]).send()
        self.assertTrue(self.sender.called)
        self.mailbox.invalidate_recordset()
        self.assertFalse(self.mailbox.sync_enabled)

    def test_odoo_s_own_mail_starts_nothing(self):
        """The admin's mailbox also carries the notifications by now."""
        self.assertTrue(self.mailbox.is_notification_mailbox)
        self.mail(message_type='notification')
        self.mail(author_id=self.env.ref('base.partner_root').id)
        colleague = self.env['res.users'].sudo().with_context(no_reset_password=True).create({
            'name': 'Colleague', 'login': 'colleague@jmbbv.test',
            'email': 'colleague@jmbbv.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])]})
        self.mail(to=colleague.partner_id)
        self.assertFalse(self.mailbox.sync_enabled)

    def test_a_mailbox_that_cannot_sync_starts_nothing(self):
        License = type(self.env['pan.mail.license'])
        Mailbox = type(self.mailbox)
        Domain = type(self.env['pan.mail.domain'])
        with patch.object(License, 'sync_allowed', lambda self: False):
            self.assertFalse(self.mailbox.sudo()._start_sync_after_send())
        with patch.object(Mailbox, '_has_working_credentials', lambda self: False):
            self.assertFalse(self.mailbox.sudo()._start_sync_after_send())
        with patch.object(Domain, 'configuration_error', lambda self: 'no domains'):
            self.assertFalse(self.mailbox.sudo()._start_sync_after_send())
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
        self.assertFalse(self.mailbox.sudo()._start_sync_after_send())
        self.assertFalse(self.mailbox.sync_enabled)

    def test_a_start_that_fails_leaves_the_mail_sent(self):
        with patch.object(type(self.mailbox), '_start_sync_after_send',
                          side_effect=ValueError('broken')):
            message = self.mail()
        self.assertEqual(message.sudo().notification_ids.mapped('notification_status'), ['sent'])
        self.assertEqual(message.sudo().x_direction, 'outgoing', 'its bookkeeping stands')
        self.assertFalse(self.mailbox.sync_enabled)

    def test_a_locked_row_is_left_for_the_next_mail(self):
        """SKIP LOCKED: no row answered, nothing waited for."""
        cr = self.env.cr
        execute = cr.execute

        def locked(query, *args, **kwargs):
            if 'SKIP LOCKED' in str(query):
                query = 'SELECT id FROM pan_mail_mailbox WHERE FALSE'
            return execute(query, *args, **kwargs)

        with patch.object(cr, 'execute', locked):
            self.assertFalse(self.mailbox.sudo()._start_sync_after_send())
        self.assertTrue(self.mailbox.sudo()._start_sync_after_send())
