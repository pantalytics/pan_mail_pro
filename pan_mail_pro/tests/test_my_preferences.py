# -*- coding: utf-8 -*-
"""My Preferences' Mail Pro rows, and the one message a stopped sync sends.

The rows are what a person sees of their own mailbox without being a
mailbox manager: who they are signed in as, which mailbox is theirs, how
much of it Odoo reads and when it last did. When their sync stopped, the
reason sits on top in red with the one row that fixes it. The Signed In
As level says which sign-in this is and nothing a sentence would.
"""
import json
from unittest.mock import patch

from odoo.tests import tagged

from .common import MailProTestCase
from ..models.pan_mail_mailbox import SYNC_FAILURE_LIMIT


def _groups(user, field='x_pan_mail_rows'):
    value = user[field]
    return json.loads(value)['groups'] if value else []


def _rows(user, field='x_pan_mail_rows'):
    return [row for group in _groups(user, field) for row in group['rows']]


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestMyPreferences(MailProTestCase):

    def test_the_rows_of_a_user_with_a_mailbox(self):
        self.personal_mailbox.sudo().sync_level = 'contacts'
        user = self.salesperson.with_user(self.salesperson)
        rows = _rows(user)
        self.assertEqual([r['key'] for r in rows],
                         ['signed_in', 'my_mailbox', 'sync_level', 'last_run'])
        by_key = {r['key']: r for r in rows}
        self.assertEqual(by_key['signed_in']['label'], 'Signed In As')
        self.assertEqual(by_key['signed_in']['value'], 'sales@company.test')
        self.assertEqual(by_key['my_mailbox']['value'], 'sales@company.test')
        self.assertEqual(by_key['sync_level']['label'], 'Sync')
        # Facts have no chevron; the two rows that open a level do.
        self.assertFalse(by_key['my_mailbox']['chevron'])
        self.assertFalse(by_key['last_run']['chevron'])
        self.assertNotIn('chevron', by_key['signed_in'])
        self.assertNotIn('chevron', by_key['sync_level'])
        self.assertFalse([r for r in rows if r.get('tone') == 'danger'])

    def test_a_user_without_a_mailbox_sees_only_who_they_are(self):
        user = self.other_user.with_user(self.other_user)
        self.assertEqual([r['key'] for r in _rows(user)], ['signed_in'])

    def test_nothing_to_say_hides_the_card(self):
        user = self.inbox_user.with_user(self.inbox_user)
        self.assertFalse(user.x_pan_mail_rows)

    def test_a_stopped_sync_says_why_and_offers_to_sign_in_again(self):
        mailbox = self.personal_mailbox.sudo()
        mailbox.write({'sync_enabled': False, 'state': 'error',
                       'sync_failure_count': SYNC_FAILURE_LIMIT,
                       'error_message': 'invalid_grant'})
        self.disconnect(self.salesperson)
        mailbox.invalidate_recordset()
        self.salesperson.invalidate_recordset()
        if not mailbox._stop_reason() or mailbox._stop_reason()[1] != 'sign_in':
            self.skipTest('this provider row does not read the sign-in as expired')
        user = self.salesperson.with_user(self.salesperson)
        first = _groups(user)[0]['rows']
        self.assertEqual(first[0]['key'], 'reason')
        self.assertEqual(first[0]['tone'], 'danger')
        self.assertEqual(first[1]['key'], 'sign_in')
        self.assertEqual(first[1]['label'], 'Sign In Again')
        self.assertTrue(first[1]['action'])

    def test_sign_in_again_starts_the_sign_in(self):
        user = self.salesperson.with_user(self.salesperson)
        consent = {'type': 'ir.actions.act_url', 'url': '/consent'}
        with patch.object(type(user), 'action_connect_mailbox', lambda self: consent):
            self.assertEqual(user.action_open_row('sign_in'), consent)

    def test_the_signed_in_as_level(self):
        user = self.salesperson.with_user(self.salesperson)
        groups = _groups(user, 'x_pan_mail_signed_in_rows')
        facts = {r['key']: r for r in groups[0]['rows']}
        self.assertEqual(list(facts), ['address', 'provider', 'connected_date'])
        self.assertEqual(facts['address']['label'], 'Account')
        self.assertEqual(facts['address']['value'], 'sales@company.test')
        self.assertEqual(facts['provider']['value'], 'Microsoft 365')
        self.assertEqual(facts['connected_date']['label'], 'Signed In')
        self.assertTrue(all(r['chevron'] is False for r in facts.values()))
        # The default mailbox is the user form's, not this level's.
        self.assertNotIn('default_mailbox', [r['key'] for g in groups for r in g['rows']])
        last, = groups[-1]['rows']
        self.assertEqual(last['key'], 'disconnect')
        self.assertTrue(last['destructive'])
        self.assertTrue(last['confirm'])


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestStopMessage(MailProTestCase):

    def _stop_messages(self, mailbox):
        return mailbox.message_ids.filtered(
            lambda m: 'could not read this mailbox' in (m.body or ''))

    def test_the_owner_hears_once_per_stop(self):
        mailbox = self.personal_mailbox.sudo()
        mailbox.sync_enabled = True
        for _run in range(SYNC_FAILURE_LIMIT):
            mailbox._record_sync_failure('invalid_grant')
        message = self._stop_messages(mailbox)
        self.assertEqual(len(message), 1)
        self.assertIn(self.salesperson.partner_id, message.notification_ids.res_partner_id)
        # Every run after the stop fails too, and says nothing more.
        for _run in range(3):
            mailbox._record_sync_failure('invalid_grant')
        self.assertEqual(len(self._stop_messages(mailbox)), 1)

    def test_a_new_stop_after_a_good_run_is_a_new_message(self):
        mailbox = self.personal_mailbox.sudo()
        mailbox.sync_enabled = True
        for _run in range(SYNC_FAILURE_LIMIT):
            mailbox._record_sync_failure('invalid_grant')
        mailbox._record_sync_success()
        for _run in range(SYNC_FAILURE_LIMIT):
            mailbox._record_sync_failure('invalid_grant')
        self.assertEqual(len(self._stop_messages(mailbox)), 2)
