# -*- coding: utf-8 -*-
"""
The error ledger: what a caught failure leaves behind, and what of it travels.

A failure used to be a line in a log file nobody opens. These tests pin the
four things that make `pan.mail.error` worth having: a caught failure leaves a
row with a code from the fixed list, every code a call site uses *is* on that
list, the heartbeat carries codes and counts and nothing that names anyone, and
a kind of failure the last day had not seen is reported within the minute.

`_record()` writes on a cursor of its own, which a TransactionCase cannot see
(its transaction is repeatable-read and the row's mailbox is not committed).
`tests/ledger.py` therefore routes the suite's calls into the test's own
transaction, and the tests below that exercise the real path ask for it with
`pan_mail_pro_real_ledger` inside `enter_registry_test_mode()`, where a new
cursor is a savepoint on the test's. The call-site tests (the send, the RPC
door) go through the routed path: they prove the wiring, not the cursor.
"""
import json
import re
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from psycopg2 import errors

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_mail_pro.models import ir_http as ir_http_module
from odoo.addons.pan_mail_pro.models.pan_mail_error import (
    CODES, FLOWS, MAX_CODES_REPORTED, RETENTION_DAYS,
)
from odoo.addons.pan_mail_pro.models.pan_mail_license import PanMailLicense
from .common import registry_test_mode

MODULE = Path(__file__).resolve().parent.parent
GUARDED = 'odoo.addons.pan_mail_pro.models.pan_mail_license.PanMailLicense._heartbeat_guarded'


def _module_sources():
    for folder in ('models', 'controllers'):
        yield from (MODULE / folder).rglob('*.py')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestErrorLedger(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        cls.Error = cls.env['pan.mail.error']
        cls.mailbox = cls.env['pan.mail.mailbox'].create({'email': 'support@company.test'})

    def _boom(self):
        raise ValueError('Mailbox boss@acme.example refused "Offerte 2024"')

    def _caught(self):
        try:
            self._boom()
        except ValueError as error:
            return error

    def record_for_real(self, *args, **kwargs):
        """The real `_record()`: its own cursor, which under registry test mode
        is a savepoint on this test's transaction."""
        with registry_test_mode(self):
            self.Error.with_context(pan_mail_pro_real_ledger=True)._record(*args, **kwargs)

    # --- the vocabulary ------------------------------------------------------

    def test_every_code_names_a_flow(self):
        flows = dict(FLOWS)
        for code in CODES:
            self.assertIn(code.split('.', 1)[0], flows, code)
            self.assertLessEqual(len(code), 40, code)

    def test_every_code_a_call_site_uses_is_in_the_list(self):
        """A code is a fixed string the server and PostHog group on. One typed
        at a call site and nowhere else is a chart with one row nobody
        recognises."""
        pattern = re.compile(r"""\._record\(\s*['"]([a-z_]+\.[a-z_]+)['"]""")
        used = set()
        for source in _module_sources():
            used.update(pattern.findall(source.read_text()))
        self.assertTrue(used, 'no call site records an error')
        self.assertLessEqual(used, set(CODES), used - set(CODES))

    # --- a row ---------------------------------------------------------------

    def test_a_caught_exception_leaves_a_row_with_its_traceback(self):
        self.record_for_real('incoming.mailbox_failed', self._caught(), mailbox=self.mailbox)
        row = self.Error.search([('code', '=', 'incoming.mailbox_failed')], limit=1)
        self.assertTrue(row)
        self.assertEqual(row.flow, 'incoming')
        self.assertEqual(row.level, 'error')
        self.assertEqual(row.mailbox_id, self.mailbox)
        self.assertEqual(row.provider, self.mailbox.provider)
        self.assertTrue(row.message.startswith('ValueError: Mailbox'))
        self.assertIn('_boom', row.traceback)
        self.assertEqual(row.description, CODES['incoming.mailbox_failed'])

    def test_a_detail_without_an_exception_is_a_row_too(self):
        self.record_for_real('outgoing.throttled', level='warning', detail='Retry after 60s')
        row = self.Error.search([('code', '=', 'outgoing.throttled')], limit=1)
        self.assertEqual(row.level, 'warning')
        self.assertEqual(row.message, 'Retry after 60s')
        self.assertFalse(row.traceback)

    def test_recording_never_raises(self):
        """A failure to record a failure is a log line, not a second failure."""
        with patch.object(type(self.Error), '_values', side_effect=RuntimeError('db gone')), \
                self.assertLogs('odoo.addons.pan_mail_pro.models.pan_mail_error', 'ERROR'):
            self.record_for_real('incoming.mailbox_failed', self._caught())

    def test_a_failed_send_is_recorded_under_its_code(self):
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'email_to': 'someone@example.com', 'body_html': '<p>x</p>',
        })
        mail._fail('The provider said no')
        row = self.Error.search([('code', '=', 'outgoing.send_failed')], limit=1)
        self.assertTrue(row)
        self.assertEqual(row.message, 'The provider said no')

    def _request(self, path='/web/dataset/call_kw/pan.mail.conversation.conversations',
                 model='pan.mail.conversation'):
        request = MagicMock()
        request.env = self.env
        request.httprequest.path = path
        request.params = {'model': model, 'method': 'conversations'} if model else {}
        return request

    def _record_failure(self, exception, request=None):
        """The door, with the schema check's own cursor a savepoint here."""
        with registry_test_mode(self), \
                patch.object(ir_http_module, 'request', request or self._request()):
            self.env['ir.http']._pan_mail_record_failure(exception)

    def _rpc_rows(self):
        return self.Error.search([('code', '=', 'inbox.rpc_failed')])

    def test_a_request_that_failed_inside_the_module_is_recorded(self):
        self._record_failure(self._caught())
        self.assertTrue(self._rpc_rows())

    def test_the_composer_the_inbox_sends_with_is_recorded(self):
        self._record_failure(self._caught(), self._request(
            '/web/dataset/call_button/mail.compose.message.action_send_mail',
            'mail.compose.message'))
        self.assertTrue(self._rpc_rows())

    def test_a_website_page_is_not_the_inbox(self):
        """15-12-2026: 23 rows of `Dot segments are not allowed`, a scanner's
        `..` failing inside Odoo's website error page. The only frame of ours
        was the error handler itself."""
        self._record_failure(self._caught(), self._request('/web/../etc/passwd', None))
        self.assertFalse(self._rpc_rows())

    def test_another_models_rpc_is_not_the_inbox(self):
        self._record_failure(self._caught(), self._request(
            '/web/dataset/call_kw/res.partner.web_read', 'res.partner'))
        self.assertFalse(self._rpc_rows())

    def test_the_error_handler_is_not_a_frame_of_the_module(self):
        self.assertFalse(ir_http_module._ours(ir_http_module.__file__))
        self.assertTrue(ir_http_module._ours(__file__))

    def test_a_database_behind_the_code_records_the_upgrade_once(self):
        """Pulled, `-u` not run: every Inbox call fails on the missing column.
        That is one `schema.behind` a day, not an `inbox.rpc_failed` per call."""
        self.env.flush_all()
        self.env.cr.execute(
            'ALTER TABLE pan_mail_mailbox RENAME COLUMN sync_enabled TO sync_enabled_before_u')
        self.env.invalidate_all()
        with self.assertLogs('odoo.addons.pan_mail_pro.models.ir_http', 'WARNING'):
            for _call in range(3):
                self._record_failure(errors.UndefinedColumn(
                    'column pan_mail_mailbox.sync_enabled does not exist'))
                self._record_failure(self._caught())
        self.assertFalse(self._rpc_rows())
        self.assertEqual(len(self.Error.search([('code', '=', 'schema.behind')])), 1)

    def test_a_missing_column_error_is_not_an_rpc_failure(self):
        """Raised by a column the check does not know about: still the schema."""
        self._record_failure(errors.UndefinedColumn('column x does not exist'))
        self.assertFalse(self._rpc_rows())

    def test_an_expected_refusal_is_not_an_error(self):
        try:
            raise UserError('Connect to Pantalytics first')
        except UserError as refusal:
            self._record_failure(refusal)
        self.assertFalse(self._rpc_rows())

    def test_old_rows_are_vacuumed(self):
        self.Error._record('license.heartbeat_failed', detail='old')
        row = self.Error.search([('code', '=', 'license.heartbeat_failed')], limit=1)
        self.assertTrue(row)
        self.env.cr.execute(
            'UPDATE pan_mail_error SET create_date = %s WHERE id = %s',
            (fields.Datetime.subtract(fields.Datetime.now(), days=RETENTION_DAYS + 1), row.id))
        self.Error.invalidate_model()
        self.Error._gc_errors()
        self.assertFalse(row.exists())

    # --- what the heartbeat carries ------------------------------------------

    def test_codes_since_counts_per_code_most_frequent_first(self):
        # `create_date` is the transaction's start in PostgreSQL, which is
        # before anything this test does: the window is the heartbeat's own
        # 24 hours, never "now".
        since = fields.Datetime.now() - timedelta(hours=24)
        for _ in range(3):
            self.Error._record('incoming.message_failed', detail='x', mailbox=self.mailbox)
        self.Error._record('outgoing.no_route', detail='y')
        codes = self.Error.codes_since(since)
        ours = [c for c in codes if c['code'] in ('incoming.message_failed', 'outgoing.no_route')]
        self.assertEqual(ours, [
            {'code': 'incoming.message_failed', 'count': 3},
            {'code': 'outgoing.no_route', 'count': 1},
        ])
        self.assertLessEqual(len(codes), MAX_CODES_REPORTED)
        signature = self.Error.signature_since(since).split(',')
        self.assertIn('incoming.message_failed', signature)
        self.assertIn('outgoing.no_route', signature)
        self.assertEqual(signature, sorted(signature))

    def test_the_heartbeat_carries_codes_and_counts_and_no_address(self):
        self.Error._record('incoming.mailbox_failed', self._caught(), mailbox=self.mailbox)
        body = self.env['pan.mail.license']._heartbeat_body()
        self.assertIn('incoming.mailbox_failed', [e['code'] for e in body['errors']])
        for entry in body['errors']:
            self.assertEqual(set(entry), {'code', 'count'})
            self.assertIn(entry['code'], CODES)
        self.assertNotIn('@', json.dumps(body['errors']))
        self.assertNotIn('Offerte', json.dumps(body))

    def test_a_new_kind_of_failure_is_reported_within_the_minute(self):
        """Same contract as the setup push: once per change, never once per
        failure, and not again once the heartbeat has carried the set."""
        License = self.env['pan.mail.license']
        link = License.sudo().create({'status': 'active', 'key_encrypted': 'stored-key'})
        self.assertEqual(License.current(), link)
        # The same window the method reads (see the test above for why).
        since = fields.Datetime.now() - timedelta(hours=24)
        with patch(GUARDED, autospec=True) as guarded:
            link.errors_reported = self.Error.signature_since(since)
            License._report_errors_if_new()
            self.assertEqual(guarded.call_count, 0, 'nothing new failed, nothing to report')
            self.Error._record('outgoing.send_failed', detail='no')
            self.Error._record('outgoing.send_failed', detail='no again')
            License._report_errors_if_new()
            self.assertEqual(guarded.call_count, 1)
            # The heartbeat stores what it carried; the same set is not news.
            link.errors_reported = self.Error.signature_since(since)
            link.last_check = False
            License._report_errors_if_new()
            self.assertEqual(guarded.call_count, 1)
            self.Error._record('oauth.token_revoked', detail='invalid_grant')
            License._report_errors_if_new()
            self.assertEqual(guarded.call_count, 2)

    def test_the_heartbeat_stores_the_codes_it_carried(self):
        self.assertTrue(hasattr(PanMailLicense, '_report_errors_if_new'))
        source = (MODULE / 'models' / 'pan_mail_license.py').read_text()
        self.assertIn("'errors_reported': errors_signature(report.get('errors') or []),", source)
        self.assertIn('signature = errors_signature(self._error_report(since))', source)

    # --- the browser side ----------------------------------------------------

    def test_the_inbox_reports_its_errors_with_the_message_scrubbed(self):
        """No JS runner in the suite; the shape is asserted on the source and
        the behaviour in the browser by tools/ui_check.py."""
        improve = (MODULE / 'static' / 'src' / 'js' / 'improve.js').read_text()
        self.assertIn('before_send: scrubExceptionEvent', improve)
        self.assertIn('capture_exceptions: false', improve,
                      'the SDK must not fetch its autocapture extension')
        self.assertIn('posthog.captureException(', improve)
        self.assertIn('addEventListener("unhandledrejection"', improve)
        view = (MODULE / 'static' / 'src' / 'js' / 'conversation_view' / 'conversation_view.js'
                ).read_text()
        self.assertGreaterEqual(view.count('this.improve.failed('), 7)
