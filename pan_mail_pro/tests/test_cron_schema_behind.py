# -*- coding: utf-8 -*-
"""Code pulled, `-u` not yet run: the crons wait and say why (#280).

Cloudpepper and Odoo.sh restart on the new code before (or without) the
module upgrade. A stored field the upgrade has not added yet made every run
of the fetch cron and the heartbeat raise `UndefinedColumn`: a traceback a
minute and no sync, with nothing saying what to do. They now ask the schema
first and log one warning naming the fix.
"""
import logging
from datetime import timedelta
from unittest.mock import MagicMock, patch

from psycopg2 import errors

from odoo import fields, release
from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_mail_pro.models.ir_http import missing_columns, warn_if_schema_behind

# A database behind (and ahead of) whatever series this checkout is cut for:
# 19.0.1.0.0 is not behind 18.0.44.0.0.
OLD = f'{release.series}.1.0.0'
NEWER = f'{release.series}.999.0.0'

FETCHER_LOG = 'odoo.addons.pan_mail_pro.models.pan_mail_fetcher'
LICENSE_LOG = 'odoo.addons.pan_mail_pro.models.pan_mail_license'


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestCronSchemaBehind(TransactionCase):

    def _behind(self):
        """The column a release adds, as it is before `-u`: not there.
        Rolled back with the test."""
        self.env.flush_all()
        self.env.cr.execute(
            'ALTER TABLE pan_mail_mailbox RENAME COLUMN sync_enabled TO sync_enabled_before_u')
        self.env.invalidate_all()

    def test_a_healthy_schema_misses_nothing(self):
        self.assertEqual(missing_columns(self.env), [])

    def test_the_missing_column_is_named(self):
        self._behind()
        self.assertIn('pan_mail_mailbox.sync_enabled', missing_columns(self.env))

    def test_the_setup_is_real(self):
        """Without the check, the cron's reads do raise: the case is not
        stood in, it is the one Juffermans and odoo.pantalytics.com had."""
        self._behind()
        # The bad query is the point; caught here so the log stays clean for
        # tools/ci_assert_tests.sh.
        with self.assertRaises(errors.UndefinedColumn), \
                self.assertLogs('odoo.sql_db', 'ERROR'), self.env.cr.savepoint():
            self.env['pan.mail.mailbox'].search_count([('sync_enabled', '=', True)])

    def test_the_fetch_cron_warns_once_and_reads_nothing(self):
        self._behind()
        License = type(self.env['pan.mail.license'])
        with patch.object(License, '_retry_if_stuck') as retry, \
                self.assertLogs(FETCHER_LOG, 'WARNING') as logs:
            self.env['pan.mail.fetcher']._cron_fetch_incoming_mail()
        retry.assert_not_called()
        self.assertEqual(len(logs.output), 1, logs.output)
        self.assertIn('run -u pan_mail_pro', logs.output[0])
        self.assertIn('pan_mail_mailbox.sync_enabled', logs.output[0])

    def test_the_heartbeat_cron_warns_once_and_reads_nothing(self):
        """Behind on a table the heartbeat itself reads: it waits for `-u`."""
        self.env.flush_all()
        self.env.cr.execute(
            'ALTER TABLE pan_mail_license RENAME COLUMN last_error TO last_error_before_u')
        self.env.invalidate_all()
        License = type(self.env['pan.mail.license'])
        with patch.object(License, 'current') as current, \
                self.assertLogs(LICENSE_LOG, 'WARNING') as logs:
            self.env['pan.mail.license']._cron_heartbeat()
        current.assert_not_called()
        self.assertEqual(len(logs.output), 1, logs.output)
        self.assertIn('run -u pan_mail_pro', logs.output[0])


    def test_outgoing_mail_stays_queued(self):
        """#247: the chatter's Send and the mail queue read the mailbox. Behind
        the code, the mail waits in the queue instead of a 500 at the sender,
        and goes once `-u` has run."""
        partner = self.env['res.partner'].create({'name': 'Customer', 'email': 'c@example.test'})
        mail = self.env['mail.mail'].create({
            'subject': 'Quote', 'body_html': '<p>Hi</p>',
            'email_from': 'sales@company.test', 'recipient_ids': [(4, partner.id)],
        })
        self._behind()
        with self.assertLogs('odoo.addons.pan_mail_pro.models.mail_mail', 'WARNING') as logs:
            self.assertTrue(mail.send())
        self.assertIn('run -u pan_mail_pro', logs.output[0])
        self.assertEqual(mail.state, 'outgoing')

@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSchemaBehindIsReported(TransactionCase):
    """#479: on 30-11-2026 a release reached 17 instances and none ran `-u`.
    The release added no column, so nothing paused, nothing was logged above
    a warning, and the heartbeat said the version on disk. Now the gap is an
    ERROR line and a `schema.behind` row once a day, and the heartbeat's
    `errors` carries the code to Pantalytics."""

    LOG = 'odoo.addons.pan_mail_pro.models.pan_mail_fetcher'

    def _database_on(self, version):
        """What a host that pulled the code and never ran `-u` has: the old
        version in `latest_version`. Rolled back with the test."""
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE ir_module_module SET latest_version = %s WHERE name = 'pan_mail_pro'",
            [version])
        self.env.invalidate_all()

    def _rows(self):
        return self.env['pan.mail.error'].sudo().search([('code', '=', 'schema.behind')])

    def _check(self):
        logger = logging.getLogger(self.LOG)
        return warn_if_schema_behind(self.env, logger, 'Incoming Mail')

    def test_a_database_behind_the_code_is_recorded(self):
        self._database_on(OLD)
        with self.assertLogs(self.LOG, 'ERROR') as logs:
            paused = self._check()
        self.assertFalse(paused, 'every column is there: nothing to pause')
        self.assertIn('run -u pan_mail_pro', logs.output[0])
        self.assertIn(OLD, logs.output[0])
        row = self._rows()
        self.assertEqual(len(row), 1)
        self.assertIn(f'database on {OLD}', row.message)

    def test_the_heartbeat_carries_the_code(self):
        self._database_on(OLD)
        with self.assertLogs(self.LOG, 'ERROR'):
            self._check()
        since = fields.Datetime.now() - timedelta(hours=24)
        codes = [row['code'] for row in self.env['pan.mail.license']._error_report(since)]
        self.assertIn('schema.behind', codes)

    def test_a_database_on_the_code_is_not_recorded(self):
        with self.assertNoLogs(self.LOG, 'WARNING'):
            self.assertFalse(self._check())
        self.assertFalse(self._rows())

    def test_a_database_ahead_of_the_code_is_not_recorded(self):
        """A rollback of the code without a restore: not this issue."""
        self._database_on(NEWER)
        with self.assertNoLogs(self.LOG, 'WARNING'):
            self._check()
        self.assertFalse(self._rows())

    def test_once_a_day_not_once_a_minute(self):
        self._database_on(OLD)
        with self.assertLogs(self.LOG, 'ERROR'):
            self._check()
        with self.assertNoLogs(self.LOG, 'WARNING'):
            for _minute in range(3):
                self._check()
        self.assertEqual(len(self._rows()), 1)

    def test_a_missing_column_is_recorded_once_and_still_pauses(self):
        self.env.flush_all()
        self.env.cr.execute(
            'ALTER TABLE pan_mail_mailbox RENAME COLUMN sync_enabled TO sync_enabled_before_u')
        self.env.invalidate_all()
        with self.assertLogs(self.LOG, 'WARNING') as first:
            self.assertTrue(self._check())
        with self.assertLogs(self.LOG, 'WARNING') as second:
            self.assertTrue(self._check())
        self.assertEqual([r.levelname for r in first.records], ['ERROR'])
        self.assertIn('pan_mail_mailbox.sync_enabled', first.output[0])
        self.assertEqual([r.levelname for r in second.records], ['WARNING'])
        self.assertEqual(len(self._rows()), 1)

    def test_nothing_is_recorded_without_the_ledger(self):
        """A database from before the error table: the line, and no write
        that would fail on a table that is not there."""
        self._database_on(OLD)
        with patch('odoo.addons.pan_mail_pro.models.ir_http.missing_columns',
                   return_value=['pan_mail_error.code']), \
                self.assertLogs(self.LOG, 'WARNING') as logs:
            self.assertTrue(self._check())
        self.assertEqual([r.levelname for r in logs.records], ['WARNING'])
        self.assertFalse(self._rows())


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestHeartbeatWhileBehind(TransactionCase):
    """#479: a table the heartbeat does not need is behind the code (a new
    column on the mailbox, or 19.0.43.0.0's new `pan_mail_mailbox_cursor`
    table). The fetch cron waits for `-u`; the heartbeat goes out, says
    `schema.behind` and leaves out what it cannot read."""

    def _mailbox_column_behind(self):
        self.env.flush_all()
        self.env.cr.execute(
            'ALTER TABLE pan_mail_mailbox RENAME COLUMN sync_enabled TO sync_enabled_before_u')
        self.env.invalidate_all()

    def _cursor_table_behind(self):
        self.env.flush_all()
        self.env.cr.execute(
            'ALTER TABLE pan_mail_mailbox_cursor RENAME TO pan_mail_mailbox_cursor_before_u')
        self.env.invalidate_all()

    def _assert_body_says_behind(self, left_out, kept):
        body = self.env['pan.mail.license']._heartbeat_body()
        self.assertIn('schema.behind', [e['code'] for e in body['errors']])
        self.assertTrue(body['module_version'])
        for key in left_out:
            self.assertNotIn(key, body, 'not reported, rather than a guess')
        for key in kept:
            self.assertIn(key, body, 'its tables are in step with the code')

    def test_a_mailbox_column_behind_still_builds_the_heartbeat(self):
        self._mailbox_column_behind()
        self._assert_body_says_behind(
            left_out=('sync_ok', 'setup', 'mails_by_day', 'mails_sent_24h'),
            kept=('mailboxes_connected', 'coverage', 'rules'))

    def test_a_missing_table_still_builds_the_heartbeat(self):
        self._cursor_table_behind()
        self.assertIn('pan_mail_mailbox_cursor.mailbox_id', missing_columns(self.env))
        # The mail counts read the mailbox, not its cursor: they still go.
        self._assert_body_says_behind(
            left_out=('sync_ok', 'setup'),
            kept=('mails_by_day', 'mails_sent_24h', 'mailboxes_connected'))

    def test_the_fetch_cron_pauses_and_the_heartbeat_cron_sends(self):
        self._cursor_table_behind()
        License = type(self.env['pan.mail.license'])
        Provider = type(self.env['pan.mail.provider'])
        with patch.object(License, '_retry_if_stuck') as retry, \
                self.assertLogs(FETCHER_LOG, 'WARNING'):
            self.env['pan.mail.fetcher']._cron_fetch_incoming_mail()
        retry.assert_not_called()
        link = MagicMock()
        with patch.object(License, 'current', return_value=link), \
                patch.object(Provider, '_forget_unused_own_registration') as forget, \
                self.assertLogs(LICENSE_LOG, 'WARNING'):
            self.env['pan.mail.license']._cron_heartbeat()
        link._heartbeat_guarded.assert_called_once()
        forget.assert_not_called()

    def test_a_healthy_database_reports_everything(self):
        body = self.env['pan.mail.license']._heartbeat_body()
        self.assertNotIn('schema.behind', [e['code'] for e in body['errors']])
        for key in ('sync_ok', 'setup', 'mails_by_day', 'mailboxes_connected',
                    'coverage', 'rules'):
            self.assertIn(key, body)


# The stored columns this module puts on the models Odoo reads on every
# request (`res.users`: the logged-in user, before any module code runs) or
# on every chatter (`mail.message`, `res.partner`). A column on one of these
# that `-u` has not added yet is a 500 on every page or every record, and no
# savepoint of ours can catch it: the read is Odoo's own (#255, #247).
PER_REQUEST_COLUMNS = {
    'res.users': {'x_default_mailbox_id', 'x_pan_mail_connected',
                  'x_pan_mail_connected_as', 'x_pan_mail_oauth_state'},
    'res.partner': {'x_email_sync_blocked'},
    'mail.message': {'x_account_id', 'x_direction', 'x_email_cc', 'x_email_to',
                     'x_is_read', 'x_mailbox_id', 'x_provider_message_id',
                     'x_provider_thread_id', 'x_res_model_id'},
}


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestNoNewPerRequestColumns(TransactionCase):
    """Not a runtime fix, because there is none: a guard on the change.

    A new stored field on `res.users` puts per-user state in a model of its
    own instead (`pan.mail.account` is the example). One on `mail.message` or
    `res.partner` may be worth it, but only with the upgrade run on every
    instance the moment it is deployed: add it to the list on purpose, and
    say so in the release.
    """

    def test_no_new_stored_field_on_a_per_request_model(self):
        new = {}
        for model, allowed in PER_REQUEST_COLUMNS.items():
            found = {name for name, field in self.env[model]._fields.items()
                     if field.store and field.column_type
                     and field._module == 'pan_mail_pro'}
            if found - allowed:
                new[model] = sorted(found - allowed)
        self.assertEqual(
            new, {},
            'A new stored field of pan_mail_pro on a model Odoo reads on every '
            'request: until `-u pan_mail_pro` runs, every such request fails '
            'on the missing column (#255). Put the state in a model of its '
            'own, or add it to PER_REQUEST_COLUMNS knowing every instance '
            'needs the upgrade at once.')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestCleanupWhileBehind(TransactionCase):
    """#477: Odoo's autovacuum and the routing log cron ran the cleanup on a
    table the upgrade had not made yet (`pan_mail_sync_run` on Juffermans
    staging, 27-11-2026): a traceback a day per method until `-u`. They now
    ask the schema first, like the fetch cron, and leave the rows alone."""

    def _rename(self, sql):
        self.env.flush_all()
        self.env.cr.execute(sql)
        self.env.invalidate_all()

    def _assert_waits(self, model, method, logger):
        with self.assertLogs(logger, 'WARNING') as logs:
            self.assertIsNone(getattr(self.env[model], method)())
        self.assertIn('run -u pan_mail_pro', logs.output[0])

    def test_the_setup_is_real(self):
        """Without the check, the cleanup's search raises."""
        self._rename('ALTER TABLE pan_mail_sync_run RENAME TO pan_mail_sync_run_before_u')
        with self.assertRaises(errors.UndefinedTable), \
                self.assertLogs('odoo.sql_db', 'ERROR'), self.env.cr.savepoint():
            self.env['pan.mail.sync.run'].sudo().search_count([])

    def test_the_run_cleanup_waits_for_a_missing_table(self):
        self._rename('ALTER TABLE pan_mail_sync_run RENAME TO pan_mail_sync_run_before_u')
        self._assert_waits('pan.mail.sync.run', '_gc_runs',
                           'odoo.addons.pan_mail_pro.models.pan_mail_sync_run')

    def test_the_error_cleanup_waits_for_a_missing_column(self):
        self._rename('ALTER TABLE pan_mail_error RENAME COLUMN code TO code_before_u')
        self._assert_waits('pan.mail.error', '_gc_errors',
                           'odoo.addons.pan_mail_pro.models.pan_mail_error')

    def test_the_routing_log_cleanup_waits_for_a_missing_column(self):
        self._rename(
            'ALTER TABLE pan_mail_routing_log RENAME COLUMN needs_review TO needs_review_before_u')
        self._assert_waits('pan.mail.routing.log', '_gc_routing_logs',
                           'odoo.addons.pan_mail_pro.models.pan_mail_routing_log')

