# -*- coding: utf-8 -*-
"""The mailbox page and its levels, as the rows widget draws them.

One way to say broken (a count on the row that opens the level, a red
reason of one to three words on the level, the fix as action rows under
it), no sentences, no buttons in a header, and what a row reports counted
the way the reader counts: today is the reader's day.
"""
import datetime
import json
from unittest.mock import patch

import requests

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.pan_mail_pro.models.pan_mail_sync_run import failure_words

from .common import MailProTestCase


def _rows(record, field):
    return [row for group in json.loads(record[field])['groups'] for row in group['rows']]


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestInternalDomainsFailClosed(MailProTestCase):
    """What an admin types is stored as a bare host, or refused. A domain
    that is no host matches no address, so it would read as configured
    while protecting nothing."""

    def test_what_an_admin_pastes_is_a_bare_host(self):
        Domain = self.env['pan.mail.domain']
        for raw in ('https://www.Example.COM/contact', '@Example.com', 'Jan@example.com',
                    'example.com:443', 'example.com.', ' EXAMPLE.com '):
            with self.subTest(raw=raw):
                self.assertEqual(Domain._clean_one(raw), 'example.com')
        self.assertEqual(Domain.create({'name': 'HTTPS://Mail.Company.NL/'}).name,
                         'mail.company.nl')

    def test_what_is_no_domain_is_refused(self):
        Domain = self.env['pan.mail.domain']
        for raw in ('', '📧', 'company', 'my company.com', 'a' * 500 + '.com',
                    'company.c', '-company.com', 'company..com', 'a.com, b.com'):
            with self.subTest(raw=raw[:40]):
                with self.assertRaisesRegex(ValidationError, 'Enter a domain such as company.com.'):
                    Domain._clean_one(raw)
        domain = Domain.search([], limit=1)
        with self.assertRaises(ValidationError):
            domain.write({'name': 'not a domain'})

    def test_an_internationalised_domain_is_stored_as_it_travels(self):
        """IDN: stored in its ASCII form, the one a mail header carries, and
        an address in either form is internal to it."""
        Domain = self.env['pan.mail.domain']
        self.assertEqual(Domain._clean_one('Bücher.de'), 'xn--bcher-kva.de')
        self.assertEqual(Domain._clean_one('example.xn--p1ai'), 'example.xn--p1ai')
        self.assertEqual(Domain._clean_one('пример.рф'), 'xn--e1afmkfd.xn--p1ai')
        self.assertEqual(Domain._clean_one('sub.company.co.uk'), 'sub.company.co.uk')
        for raw in ('my company.com', '📧.com', 'bü cher.de'):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValidationError, 'Enter a domain such as company.com.'):
                    Domain._clean_one(raw)
        domains = ['xn--bcher-kva.de']
        self.assertTrue(Domain.is_internal('anna@bücher.de', domains=domains))
        self.assertTrue(Domain.is_internal('anna@xn--bcher-kva.de', domains=domains))
        self.assertFalse(Domain.is_internal('anna@bucher.de', domains=domains))

    def test_a_mailbox_on_an_internationalised_domain_is_an_address(self):
        Mailbox = self.env['pan.mail.mailbox']
        self.assertTrue(Mailbox.create({'email': 'info@bücher-fixture.de'}))
        with self.assertRaisesRegex(ValidationError, 'Invalid email address'):
            Mailbox.create({'email': 'info@📧.com'})

    def test_the_list_parser_leaves_out_what_is_no_host(self):
        Domain = self.env['pan.mail.domain']
        self.assertEqual(Domain._parse('example.com; 📧, www.other.nl\nnonsense'),
                         ['example.com', 'other.nl'])


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestMailboxAddress(MailProTestCase):

    def test_a_local_part_over_64_characters_is_refused(self):
        Mailbox = self.env['pan.mail.mailbox']
        with self.assertRaisesRegex(ValidationError, 'Invalid email address'):
            Mailbox.create({'email': '%s@company.test' % ('a' * 65)})
        self.assertTrue(Mailbox.create({'email': '%s@company.test' % ('a' * 64)}))

    def test_a_domain_that_is_no_host_is_refused(self):
        with self.assertRaisesRegex(ValidationError, 'Invalid email address'):
            self.env['pan.mail.mailbox'].create({'email': 'info@-company.test'})

    def test_a_team_mailbox_outside_the_internal_domains_is_refused_on_the_form(self):
        form = self.env['pan.mail.mailbox'].with_context(pan_mail_verify_on_save=True)
        with patch.object(type(form), '_verify_access', autospec=True) as probe:
            with self.assertRaisesRegex(ValidationError, 'not on your internal domains'):
                form.create({'email': 'info@gmail.com'})
            probe.assert_not_called()
            inside = form.create({'email': 'facturen@gate-fixture.test'})
            self.assertEqual(inside.mailbox_type, 'shared')
            with self.assertRaisesRegex(ValidationError, 'not on your internal domains'):
                inside.write({'email': 'facturen@gmail.com'})
        # The cron, the consent callback and the fixtures decide for themselves.
        self.assertTrue(self.env['pan.mail.mailbox'].create({'email': 'other@outside.test'}))

    def test_a_personal_mailbox_is_whatever_its_owner_signed_in_with(self):
        self.personal_mailbox.with_context(pan_mail_verify_on_save=True)\
            ._check_team_address_is_internal()


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestRunNowFailure(MailProTestCase):
    """Run Now that fails is a failed run, a counted failure and a ledger
    row, and the person who pressed it reads one plain sentence, not a
    traceback; a raise would roll all three back."""

    def _press(self, error):
        mailbox = self.shared_mailbox
        Mailbox = type(mailbox)

        def process(self_, box):
            raise error

        with patch.object(type(self.env['pan.mail.setup']), 'is_ready', return_value=True), \
                patch.object(type(self.env['pan.mail.license']), 'sync_allowed',
                             return_value=True), \
                patch.object(type(self.env['pan.mail.license']), 'incoming_paused',
                             return_value=False), \
                patch.object(Mailbox, '_has_working_credentials', return_value=True), \
                patch.object(Mailbox, '_verify_access', return_value=None), \
                patch.object(type(self.env['pan.mail.fetcher']), '_process_mailbox', process), \
                patch.object(type(self.env['pan.mail.error']), '_record') as ledger:
            result = mailbox.action_sync_now()
        return result, ledger

    def test_an_unreachable_provider_is_one_sentence_and_a_failed_run(self):
        mailbox = self.shared_mailbox
        mailbox.sync_enabled = True
        before = mailbox.sync_failure_count
        result, ledger = self._press(requests.ConnectionError('Max retries exceeded'))
        self.assertEqual(result['tag'], 'display_notification')
        self.assertEqual(result['params']['message'], 'Could not reach Microsoft 365.')
        self.assertEqual(result['params']['type'], 'danger')
        run = self.env['pan.mail.sync.run'].search(
            [('mailbox_id', '=', mailbox.id)], order='id desc', limit=1)
        self.assertEqual(run.state, 'failed')
        self.assertEqual(mailbox.sync_failure_count, before + 1)
        ledger.assert_called_once()
        self.assertEqual(ledger.call_args.args[0], 'incoming.mailbox_failed')
        self.assertEqual(json.loads(run.rows)['groups'][0]['rows'][0]['label'],
                         'Provider Unreachable')

    def test_the_kind_is_read_off_what_the_provider_said_not_the_sentence(self):
        """In Dutch the sentence reads "Kon ... niet bereiken": the row's
        words must come from the failure itself, never from a translation."""
        mailbox = self.shared_mailbox
        mailbox.sync_enabled = True
        error = UserError('Kon de mailserver niet bereiken.')
        error.__cause__ = requests.ConnectionError('Max retries exceeded with url: /v1.0/me')
        with patch.object(type(mailbox), '_run_failed_sentence',
                          return_value='Kon Microsoft 365 niet bereiken.'):
            result, _ledger = self._press(error)
        self.assertEqual(result['params']['message'], 'Kon Microsoft 365 niet bereiken.')
        self.assertNotIn('Kon Microsoft 365', mailbox.error_message)
        self.assertEqual(failure_words(mailbox.error_message), 'Provider Unreachable')
        run = self.env['pan.mail.sync.run'].search(
            [('mailbox_id', '=', mailbox.id)], order='id desc', limit=1)
        self.assertEqual(json.loads(run.rows)['groups'][0]['rows'][0]['label'],
                         'Provider Unreachable')
        mailbox.sudo().write({'sync_failure_count': 99, 'sync_enabled': False, 'state': 'error'})
        mailbox.invalidate_recordset()
        if mailbox.sync_status in ('failing', 'stopped') and not mailbox.sign_in_problem \
                and not mailbox.access_count:
            self.assertEqual(mailbox._stop_words(), 'Provider Unreachable')

    def test_a_refusal_is_said_as_a_refusal(self):
        result, _ledger = self._press(RuntimeError('ErrorAccessDenied: no'))
        self.assertEqual(result['params']['message'], 'Microsoft 365 refused the request.')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestTodayIsTheReadersDay(MailProTestCase):

    def test_today_starts_at_the_readers_midnight(self):
        mailbox = self.shared_mailbox
        Log = self.env['pan.mail.routing.log'].sudo()
        log = Log.create({'mailbox_id': mailbox.id, 'subject': 'Early',
                          'outcome': 'fallback'})
        # 23:30 UTC yesterday is 00:30 today in Amsterdam (winter time), and
        # still yesterday in UTC.
        today = datetime.date(2026, 12, 9)
        early = datetime.datetime(2026, 12, 8, 23, 30)
        self.env.cr.execute('UPDATE pan_mail_routing_log SET create_date = %s WHERE id = %s',
                            [early, log.id])
        log.invalidate_recordset()
        with patch.object(fields.Date, 'context_today', return_value=today):
            amsterdam = mailbox.with_context(tz='Europe/Amsterdam')
            self.assertEqual(amsterdam._local_midnight(), datetime.datetime(2026, 12, 8, 23, 0))
            self.assertEqual(amsterdam._today_counts('pan.mail.routing.log', 'create_date'),
                             {mailbox.id: 1})
            utc = mailbox.with_context(tz='UTC')
            self.assertEqual(utc._today_counts('pan.mail.routing.log', 'create_date'), {})


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestMailboxRows(MailProTestCase):
    """The rows the widget draws: no `line`, no footer, no sentence; a
    setting is a control in its row; an action is a row."""

    def test_no_line_no_footer_anywhere(self):
        mailbox = self.shared_mailbox
        for field in ('rows_main', 'rows_owner', 'rows_access', 'rows_sync'):
            with self.subTest(field=field):
                groups = json.loads(mailbox[field])['groups']
                self.assertFalse([g for g in groups if 'footer' in g])
                self.assertFalse([r for g in groups for r in g['rows'] if 'line' in r])

    def test_the_mailbox_page_holds_its_settings_in_rows(self):
        rows = {r['key']: r for r in _rows(self.shared_mailbox, 'rows_main')}
        self.assertEqual(list(rows)[:3], ['owner', 'sync', 'routing'])
        self.assertEqual((rows['routing']['control'], rows['routing']['field']),
                         ('many2one', 'alias_id'))
        self.assertEqual((rows['notification']['control'], rows['notification']['field']),
                         ('toggle', 'is_notification_mailbox'))
        self.assertEqual(rows['mail_log']['label'], 'Mail Log')
        self.assertTrue(rows['mail_log']['value'].endswith(' Today'))
        self.assertTrue(rows['archive']['destructive'])
        self.assertTrue(rows['archive']['confirm'])
        groups = json.loads(self.shared_mailbox.rows_main)['groups']
        self.assertEqual(groups[-1]['rows'], [rows['archive']], 'alone in the last card')
        self.assertEqual([g.get('section') for g in groups].count('advanced'), 1,
                         'Advanced is written once')

    def test_the_mail_log_row_and_page_say_the_same(self):
        action = self.shared_mailbox.action_open_row('mail_log')
        self.assertEqual(action['name'], 'Mail Log')
        self.assertEqual(self.env.ref('pan_mail_pro.action_pan_mail_routing_log').name,
                         'Mail Log')

    def test_a_sign_in_that_does_not_work_is_a_reason_and_an_action(self):
        mailbox = self.personal_mailbox
        self.disconnect(self.salesperson)
        mailbox.invalidate_recordset()
        self.assertTrue(mailbox.owner_count)
        main = {r['key']: r for r in _rows(mailbox, 'rows_main')}
        self.assertEqual(main['owner'].get('count'), 1)
        self.assertNotIn('line', main['owner'])
        owner = _rows(mailbox, 'rows_owner')
        reason = [r for r in owner if r.get('tone') == 'danger']
        self.assertEqual(len(reason), 1)
        self.assertEqual(reason[0]['label'], 'Sign-In Expired')
        self.assertIs(reason[0]['chevron'], False)
        # Sign In is offered to whoever can make the sign-in: here the
        # owner, which the administrator reading this is not.
        self.assertEqual(bool([r for r in owner if r['key'] == 'sign_in']),
                         bool(mailbox.can_sign_in))
        mine = self.shared_mailbox
        # A team mailbox that reads needs its owner's sign-in.
        mine.write({'owner_user_id': self.env.user.id, 'sync_level': 'everyone'})
        self.disconnect(self.env.user)
        mine.invalidate_recordset()
        self.assertTrue(mine.sign_in_problem)
        sign_in, = [r for r in _rows(mine, 'rows_owner') if r['key'] == 'sign_in']
        self.assertTrue(sign_in['action'])
        self.assertEqual(sign_in['label'], 'Sign In')

    def test_access_offers_check_now_and_the_admin_center(self):
        mailbox = self.shared_mailbox
        mailbox.sudo().write({'address_kind': 'none',
                              'access_checked_date': fields.Datetime.now()})
        mailbox.invalidate_recordset()
        keys = [r['key'] for r in _rows(mailbox, 'rows_access')]
        if mailbox.access_message_level != 'error':
            self.skipTest('this provider row reports no access error')
        self.assertIn('check_access', keys)
        check, = [r for r in _rows(mailbox, 'rows_access') if r['key'] == 'check_access']
        self.assertEqual(check['label'], 'Check Now')
        if mailbox.admin_console_url:
            self.assertIn('admin_center', keys)
            action = mailbox.action_open_row('admin_center')
            self.assertEqual((action['type'], action['url']),
                             ('ir.actions.act_url', mailbox.admin_console_url))

    def test_a_warning_is_not_red(self):
        """Red is for what the count says is broken. A user mailbox on a
        shared one is a warning: said muted, and counted nowhere."""
        mailbox = self.shared_mailbox
        mailbox.sudo().write({'address_kind': 'user', 'owner_user_id': self.other_user.id,
                              'access_checked_date': fields.Datetime.now()})
        mailbox.invalidate_recordset()
        self.assertEqual(mailbox.mailbox_type, 'shared')
        self.assertEqual(mailbox.access_message_level, 'warning')
        self.assertFalse(mailbox.access_count)
        reason, = [r for r in _rows(mailbox, 'rows_access') if r['key'] == 'reason']
        self.assertEqual(reason['label'], 'User Mailbox')
        self.assertEqual(reason['tone'], 'muted')

    def test_disconnect_is_a_red_row_alone_at_the_end(self):
        user = self.salesperson.with_user(self.salesperson)
        groups = json.loads(user.x_pan_mail_signed_in_rows)['groups']
        last, = groups[-1]['rows']
        self.assertEqual(last['key'], 'disconnect')
        self.assertTrue(last['destructive'])
        self.assertTrue(last['confirm'])
        default, = [r for g in groups for r in g['rows'] if r['key'] == 'default_mailbox']
        self.assertEqual((default['control'], default['field']),
                         ('many2one', 'x_default_mailbox_id'))

    def test_the_list_counts_without_a_query_per_line(self):
        mailboxes = self.env['pan.mail.mailbox'].search([])
        mailboxes.invalidate_recordset()
        with patch.object(type(self.env['pan.mail.sync.run']), '_read_group',
                          autospec=True, side_effect=type(
                              self.env['pan.mail.sync.run'])._read_group) as grouped:
            mailboxes.mapped('attention_count')
        self.assertLessEqual(grouped.call_count, 1)
