# -*- coding: utf-8 -*-
"""The fetch cron writes its cursors and heartbeat off the mailbox row (#473).

Cloudpepper runs `-u` next to the live service. Every write the cron made on
`pan_mail_mailbox` was a row an upgrade touching that table could collide
with (Juffermans prod, 26-11-2026). #472 stopped the idle writes; these tests
hold the busy case: a run that reads mail moves the cursor on
`pan.mail.mailbox.cursor` and leaves the mailbox row alone.
"""
import importlib.util
import os
from datetime import datetime, timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import tagged

from .common import MailProTestCase, mailbox_writes, on_series
from ..models.mail_provider_client import FOLDER_INBOX

_MIGRATIONS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'migrations')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSyncCursor(MailProTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.processor = cls.env['pan.mail.fetcher']
        cls.mailbox = cls.personal_mailbox
        cls.mailbox.write({
            'sync_level': 'replies',
            'last_sync_date': datetime(2026, 5, 12, 9, 0, 0),
            'state': 'active', 'error_message': False, 'sync_failure_count': 0,
        })

    def _row_write_date(self):
        self.env.flush_all()
        self.env.cr.execute("SELECT write_date FROM pan_mail_mailbox WHERE id = %s",
                            [self.mailbox.id])
        return self.env.cr.fetchone()[0]

    def _sync(self, messages):
        IncomingProcessor = type(self.processor)
        GraphClient = type(self.env['microsoft.graph.client'])
        with patch.object(GraphClient, 'fetch_messages',
                          lambda self_, account, mailbox, folder, **kw: messages
                          if folder == FOLDER_INBOX else []), \
                patch.object(IncomingProcessor, '_process_message',
                             lambda self_, mailbox, message, folder: True):
            return self.processor._process_mailbox(self.mailbox)

    def test_a_run_that_reads_mail_writes_no_mailbox_row(self):
        arrived = datetime(2026, 5, 12, 10, 0, 0)
        # The heartbeat is due, so the run writes it too.
        self.mailbox.last_check_date = fields.Datetime.now() - timedelta(hours=1)
        before = self._row_write_date()

        with mailbox_writes(self.mailbox) as written:
            stall = self._sync([{'provider_message_id': 'g1', 'message_id': '<m1@test>',
                                 'subject': 'New', 'date': arrived}])
            self.mailbox._record_sync_success()

        self.assertFalse(stall)
        self.assertEqual(written, [], 'a run that read mail wrote the mailbox')
        self.assertEqual(self._row_write_date(), before, 'the mailbox row was updated')
        cursor = self.mailbox.cursor_ids
        self.assertEqual(len(cursor), 1)
        self.assertEqual(cursor.last_sync_date, arrived, 'the cursor did not move')
        self.assertEqual(self.mailbox.last_sync_date, arrived)
        self.assertGreater(self.mailbox.last_check_date,
                           fields.Datetime.now() - timedelta(minutes=1))

    def test_a_persons_edit_lands_on_the_cursor_row(self):
        when = datetime(2026, 1, 1)
        self.mailbox.write({'last_sync_date': when})
        self.assertEqual(self.mailbox.cursor_ids.last_sync_date, when)
        self.mailbox.write({'sync_start_date': datetime(2025, 6, 1)})
        self.assertEqual(self.mailbox.cursor_ids.last_sync_date, datetime(2025, 6, 1),
                         'rewinding the start date did not rewind the cursor')

    def test_a_new_mailbox_has_its_cursor_row(self):
        mailbox = self.env['pan.mail.mailbox'].create({'email': 'cursor-probe@company.test'})
        self.assertEqual(len(mailbox.cursor_ids), 1)
        self.assertFalse(mailbox.last_sync_date)

    def test_an_unchanged_value_writes_nothing(self):
        self.mailbox._write_sync_state({'last_sync_date': datetime(2026, 2, 2)})
        Cursor = type(self.env['pan.mail.mailbox.cursor'])
        with patch.object(Cursor, 'write', side_effect=AssertionError('wrote')):
            self.mailbox._write_sync_state({'last_sync_date': datetime(2026, 2, 2)})


@on_series('19.0')
@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSyncCursorMigration(MailProTestCase):

    def test_the_old_columns_are_copied(self):
        path = os.path.join(_MIGRATIONS, '19.0.43.0.0', 'post-migrate.py')
        spec = importlib.util.spec_from_file_location('pan_cursor_migration', path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        cr = self.env.cr
        mailbox = self.personal_mailbox
        # A fresh install has no stored columns left to copy; an upgraded one
        # does. Make them, the way the database before this version had them.
        for column in migration.COLUMNS:
            cr.execute(f"ALTER TABLE pan_mail_mailbox ADD COLUMN IF NOT EXISTS {column} timestamp")
        cr.execute("""UPDATE pan_mail_mailbox SET last_sync_date = %s,
                             last_sent_sync_date = NULL, last_check_date = %s
                       WHERE id = %s""",
                   [datetime(2026, 11, 25, 8, 0), datetime(2026, 11, 26, 9, 24), mailbox.id])
        cr.execute("DELETE FROM pan_mail_mailbox_cursor WHERE mailbox_id = %s", [mailbox.id])
        self.env.invalidate_all()

        migration.migrate(cr, '19.0.42.3.0')
        migration.migrate(cr, '19.0.42.3.0')  # twice: no second row

        self.env.invalidate_all()
        cursor = self.env['pan.mail.mailbox.cursor'].search([('mailbox_id', '=', mailbox.id)])
        self.assertEqual(len(cursor), 1)
        self.assertEqual(cursor.last_sync_date, datetime(2026, 11, 25, 8, 0))
        self.assertFalse(cursor.last_sent_sync_date)
        self.assertEqual(cursor.last_check_date, datetime(2026, 11, 26, 9, 24))
