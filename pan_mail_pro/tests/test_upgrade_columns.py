# -*- coding: utf-8 -*-
"""`upgrade.add_column`: a new column with a default, made while a cron writes.

Juffermans prod, 26-11-2026: `-u` filled `pan_mail_mailbox.sync_enabled` with
`UPDATE ... WHERE sync_enabled IS NULL` while the fetch cron wrote the same
rows, PostgreSQL aborted the upgrade and the host restarted on the new code.
The concurrency case below replays that on two real connections: the ORM's
fill fails the way the upgrade did, and `add_column` does not.
"""
import psycopg2

from odoo.sql_db import db_connect
from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_mail_pro.upgrade import SQL_TYPES, add_column


def _column(cr, table, column):
    cr.execute("""
        SELECT udt_name, is_nullable, column_default
          FROM information_schema.columns
         WHERE table_name = %s AND column_name = %s
    """, (table, column))
    return cr.fetchone()


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestUpgradeColumns(TransactionCase):

    def test_sql_types_are_the_orms(self):
        """A type that differs from the ORM's makes Odoo convert the column after."""
        seen = set()
        for model in self.env.registry.values():
            for field in model._fields.values():
                # A translated char, text or html field is jsonb; add_column
                # is not for those.
                if field.type in SQL_TYPES and field.store and field.column_type \
                        and not getattr(field, 'translate', False) \
                        and field.type not in seen:
                    seen.add(field.type)
                    self.assertEqual(
                        field.column_type[0], SQL_TYPES[field.type],
                        "%s: Odoo makes %s, add_column %s"
                        % (field, field.column_type[0], SQL_TYPES[field.type]))
        self.assertEqual(seen, set(SQL_TYPES), "a type in SQL_TYPES has no field to check")

    def test_fills_existing_rows_and_is_idempotent(self):
        cr = self.env.cr
        cr.execute("CREATE TABLE pan_upgrade_probe (id int PRIMARY KEY)")
        cr.execute("INSERT INTO pan_upgrade_probe SELECT generate_series(1, 5)")

        self.assertTrue(add_column(cr, 'pan_upgrade_probe', 'enabled', 'boolean', True))
        self.assertTrue(add_column(cr, 'pan_upgrade_probe', 'kind', 'selection', 'personal',
                                   required=True))
        self.assertFalse(add_column(cr, 'pan_upgrade_probe', 'enabled', 'boolean', False),
                         "an existing column is left alone")

        cr.execute("SELECT count(*) FROM pan_upgrade_probe WHERE enabled AND kind = 'personal'")
        self.assertEqual(cr.fetchone()[0], 5)
        self.assertEqual(_column(cr, 'pan_upgrade_probe', 'enabled')[:2], ('bool', 'YES'))
        self.assertEqual(_column(cr, 'pan_upgrade_probe', 'kind')[:2], ('varchar', 'NO'))

    def test_unknown_type_is_refused(self):
        with self.assertRaises(ValueError):
            add_column(self.env.cr, 'pan_mail_mailbox', 'x_probe', 'monetary', 0)

    def test_survives_a_cron_writing_the_rows(self):
        """Two real connections: the upgrade's snapshot, then the cron's commit."""
        db = db_connect(self.env.cr.dbname)
        setup = db.cursor()
        setup.execute("DROP TABLE IF EXISTS pan_upgrade_race")
        setup.execute("CREATE TABLE pan_upgrade_race (id int PRIMARY KEY, last_sync timestamp)")
        setup.execute("INSERT INTO pan_upgrade_race SELECT g, now() FROM generate_series(1, 20) g")
        setup.commit()

        def cleanup():
            setup.execute("DROP TABLE IF EXISTS pan_upgrade_race")
            setup.commit()
            setup.close()
        self.addCleanup(cleanup)

        def race(upgrade_step):
            upgrade, cron = db.cursor(), db.cursor()  # Odoo cursors: repeatable read
            try:
                upgrade.execute("SELECT count(*) FROM pan_upgrade_race")  # -u's snapshot
                cron.execute("UPDATE pan_upgrade_race SET last_sync = now()")
                cron.commit()
                upgrade_step(upgrade)
                upgrade.commit()
            finally:
                upgrade.close()
                cron.close()

        def orm_fill(cr):
            cr.execute("ALTER TABLE pan_upgrade_race ADD COLUMN by_orm bool")
            cr.execute("UPDATE pan_upgrade_race SET by_orm = true WHERE by_orm IS NULL")

        # Odoo's cursor logs the refused UPDATE as a bad query; it is the point.
        with self.assertLogs('odoo.sql_db', 'ERROR'), \
                self.assertRaises(psycopg2.errors.SerializationFailure):
            race(orm_fill)

        race(lambda cr: add_column(cr, 'pan_upgrade_race', 'by_helper', 'boolean', True))
        setup.execute("SELECT count(*) FROM pan_upgrade_race WHERE by_helper")
        self.assertEqual(setup.fetchone()[0], 20)
