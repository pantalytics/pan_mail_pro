# -*- coding: utf-8 -*-
"""A column on a table the fetch cron writes is added without touching a row.

Cloudpepper runs `-u` while the crons keep running. Odoo filling a new
defaulted column is an UPDATE of every mailbox, which met the fetch cron's
writes on Juffermans (26-11-2026) and rolled the upgrade back.
`migrations/hot_columns.py` adds the column metadata-only in a pre-migrate;
these tests hold the three things that make that safe: PostgreSQL rewrote no
row, existing rows read the default, and Odoo then leaves the column alone.
"""
import importlib.util
from pathlib import Path
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged
from odoo.tools import sql

MIGRATIONS = Path(__file__).resolve().parents[1] / 'migrations'


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hot_columns = _load(MIGRATIONS / 'hot_columns.py', 'pan_mail_pro_hot_columns_test')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestHotColumns(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['pan.mail.domain'].set_domains(['company.test'])
        cls.mailbox = cls.env['pan.mail.mailbox'].create({'email': 'hot@company.test'})

    def _before_the_release(self):
        """The database as a release that adds `sync_enabled` finds it: rows,
        no column. Rolled back with the test."""
        self.env.flush_all()
        self.env.cr.execute('ALTER TABLE pan_mail_mailbox DROP COLUMN sync_enabled')
        self.env.invalidate_all()

    def _rewrote_no_row(self, column):
        """PostgreSQL keeps a default added without a rewrite in the catalogue
        (`atthasmissing`) and hands it to the old rows on read."""
        self.env.cr.execute("""
            SELECT atthasmissing FROM pg_attribute
             WHERE attrelid = 'pan_mail_mailbox'::regclass AND attname = %s
        """, (column,))
        return self.env.cr.fetchone()[0]

    def test_the_column_is_metadata_only(self):
        self._before_the_release()
        self.assertTrue(hot_columns.add_column(
            self.env.cr, 'pan_mail_mailbox', 'sync_enabled', 'boolean', True))
        self.assertTrue(self._rewrote_no_row('sync_enabled'))
        self.env.cr.execute('SELECT sync_enabled FROM pan_mail_mailbox WHERE id = %s',
                            (self.mailbox.id,))
        self.assertIs(self.env.cr.fetchone()[0], True)

    def test_odoo_leaves_an_existing_column_alone(self):
        """The ORM's own schema pass: no fill, no type change, nothing to
        recompute. A fill here is the UPDATE that met the cron."""
        self._before_the_release()
        hot_columns.add_column(self.env.cr, 'pan_mail_mailbox', 'sync_enabled', 'boolean', True)
        Mailbox = self.env['pan.mail.mailbox']
        field = Mailbox._fields['sync_enabled']
        columns = sql.table_columns(self.env.cr, Mailbox._table)
        with patch.object(type(Mailbox), '_init_column',
                          side_effect=AssertionError('Odoo filled the column')), \
             patch.object(sql, 'convert_column',
                          side_effect=AssertionError('Odoo converted the column')):
            self.assertFalse(field.update_db(Mailbox, columns))

    def test_the_types_are_the_orms(self):
        """A column of another type is converted by the ORM, which rewrites
        the table: the map has to say what Odoo itself would create."""
        Mailbox = self.env['pan.mail.mailbox']
        for name, field in Mailbox._fields.items():
            if field.store and field.type in hot_columns.COLUMN_TYPES and field.column_type \
                    and not getattr(field, '_digits', None):
                with self.subTest(field=name):
                    self.assertEqual(field.column_type[0], hot_columns.COLUMN_TYPES[field.type])

    def test_an_existing_column_is_untouched(self):
        def column_default():
            self.env.cr.execute("""
                SELECT column_default FROM information_schema.columns
                 WHERE table_name = 'pan_mail_mailbox' AND column_name = 'sync_enabled'
            """)
            return self.env.cr.fetchone()[0]
        before = column_default()
        self.assertFalse(hot_columns.add_column(
            self.env.cr, 'pan_mail_mailbox', 'sync_enabled', 'boolean', False))
        self.assertEqual(column_default(), before)

    def test_no_sql_from_a_name(self):
        for table, column in (('pan_mail_mailbox; DROP', 'x'), ('pan_mail_mailbox', 'X"')):
            with self.subTest(table=table, column=column), self.assertRaises(ValueError):
                hot_columns.add_column(self.env.cr, table, column, 'boolean', True)

    def test_the_release_script_restores_sync_enabled(self):
        """19.0.42.3.0's pre-migrate, on a database from before 19.0.41.0.0."""
        self._before_the_release()
        script = _load(MIGRATIONS / '19.0.42.3.0' / 'pre-migrate.py', 'pan_mail_pro_pre_42_3')
        script.migrate(self.env.cr, '19.0.40.2.2')
        self.assertTrue(self._rewrote_no_row('sync_enabled'))
        self.env.invalidate_all()
        self.assertTrue(self.mailbox.sync_enabled)
