# -*- coding: utf-8 -*-
"""Issues: the error ledger read as a list of things to do.

A row says its problem in plain words and the one row that fixes it, the
run it happened in, and whether it is still open. A run that goes through
resolves its mailbox's open issues, a delivered mail its outgoing ones,
and a week settles the rest. No second table: the ledger already knew the
mailbox, the severity and what the provider said.
"""
import json
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import tagged

from .common import MailProTestCase
from ..models.pan_mail_error import OPEN_DAYS, SEND_FLOWS, CODES


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestIssues(MailProTestCase):

    def setUp(self):
        super().setUp()
        self.Error = self.env['pan.mail.error'].sudo()
        self.mailbox = self.shared_mailbox

    def _last(self, code):
        return self.Error.search([('code', '=', code)], order='id desc', limit=1)

    def test_a_new_row_is_open_and_knows_its_run(self):
        run = self.env['pan.mail.sync.run']._start(self.mailbox)
        self.Error._record('incoming.mailbox_failed', mailbox=self.mailbox,
                           detail='invalid_grant: token expired', run=run)
        row = self._last('incoming.mailbox_failed')
        self.assertEqual(row.state, 'open')
        self.assertEqual(row.run_ref, run.id)
        self.assertEqual(row.run_id, run)
        self.assertTrue(row.run_text)

    def test_the_problem_is_said_in_words_and_names_its_fix(self):
        self.Error._record('incoming.mailbox_failed', mailbox=self.mailbox,
                           detail='AADSTS70008: invalid_grant, the refresh token expired')
        row = self._last('incoming.mailbox_failed')
        self.assertIn(self.mailbox.email, row.problem)
        self.assertEqual(row.fix_key, 'sign_in')
        self.assertTrue(row.fix_label)
        self.assertNotIn('AADSTS', row.problem)

    def test_every_code_has_a_problem_and_a_fix(self):
        for code in CODES:
            row = self.Error.create({'code': code, 'flow': code.split('.')[0],
                                     'mailbox_id': self.mailbox.id})
            self.assertTrue(row.problem, code)
            self.assertTrue(row.fix_key, code)

    def test_the_fix_row_opens_an_action(self):
        self.Error._record('incoming.rule_failed', mailbox=self.mailbox)
        row = self._last('incoming.rule_failed')
        action = row.action_open_row('fix')
        self.assertEqual(action['res_model'], 'pan.mail.routing.log')

    def test_only_who_may_read_an_issue_opens_its_fix(self):
        self.Error._record('incoming.rule_failed', mailbox=self.mailbox)
        row = self._last('incoming.rule_failed')
        with self.assertRaises(AccessError):
            row.with_user(self.salesperson).action_fix()

    def test_a_run_that_goes_through_resolves_its_mailbox(self):
        self.Error._record('incoming.mailbox_failed', mailbox=self.mailbox, detail='503')
        self.Error._record('incoming.mailbox_failed', mailbox=self.personal_mailbox,
                           detail='503')
        mine = self._last('incoming.mailbox_failed')
        run = self.env['pan.mail.sync.run']._start(self.mailbox)
        run._finish()
        resolved = self.Error.search([('mailbox_id', '=', self.mailbox.id),
                                      ('code', '=', 'incoming.mailbox_failed')])
        self.assertEqual(set(resolved.mapped('state')), {'resolved'})
        # Another mailbox's issue is not this run's to resolve.
        self.assertEqual(mine.state, 'open')

    def test_a_failed_run_resolves_nothing(self):
        self.Error._record('incoming.mailbox_failed', mailbox=self.mailbox, detail='503')
        run = self.env['pan.mail.sync.run']._start(self.mailbox)
        run._finish(error='503 Service Unavailable')
        self.assertEqual(self._last('incoming.mailbox_failed').state, 'open')

    def test_a_delivered_mail_resolves_the_outgoing_ones(self):
        self.Error._record('outgoing.send_failed', mailbox=self.mailbox, detail='403')
        self.Error._record('incoming.mailbox_failed', mailbox=self.mailbox, detail='503')
        self.Error._resolve(self.mailbox, SEND_FLOWS)
        self.assertEqual(self._last('outgoing.send_failed').state, 'resolved')
        self.assertEqual(self._last('incoming.mailbox_failed').state, 'open')

    def test_a_week_settles_what_nothing_resolved(self):
        self.Error._record('incoming.mailbox_failed', mailbox=self.mailbox, detail='503')
        row = self._last('incoming.mailbox_failed')
        old = fields.Datetime.now() - timedelta(days=OPEN_DAYS + 1)
        self.env.cr.execute('UPDATE pan_mail_error SET create_date = %s WHERE id = %s',
                            (old, row.id))
        row.invalidate_recordset()
        self.Error._gc_settle_issues()
        self.assertEqual(row.state, 'resolved')

    def test_a_resolved_row_offers_no_fix(self):
        self.Error._record('incoming.sync_stale', mailbox=self.mailbox)
        row = self._last('incoming.sync_stale')
        row.state = 'resolved'
        keys = [r['key'] for g in json.loads(row.rows)['groups']
                for r in g['rows']]
        self.assertNotIn('fix', keys)

    def test_the_list_opens_on_what_is_open(self):
        action = self.env['ir.actions.act_window']._for_xml_id(
            'pan_mail_pro.action_pan_mail_error')
        self.assertEqual(action['name'], 'Issues')
        self.assertIn('search_default_open', action['context'])
