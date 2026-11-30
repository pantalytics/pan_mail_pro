# -*- coding: utf-8 -*-
"""Schema changes a pre-migrate makes so the upgrade never rewrites a live row.

Cloudpepper runs `-u` next to the running service, and the fetch cron writes
`pan_mail_mailbox` every minute. When the ORM adds a stored field with a
default it fills the new column with `UPDATE t SET c = <default> WHERE c IS
NULL`, inside the upgrade's repeatable-read transaction. A row the cron wrote
after that transaction began makes PostgreSQL abort the upgrade ("could not
serialize access due to concurrent update"), the host restarts on the new code
anyway, and every request fails on the missing column. That was Juffermans
prod on 26-11-2026 (`sync_enabled`, 19.0.42.1.0).

`add_column` makes the column before the ORM looks. PostgreSQL 11+ stores a
constant default in the catalogue and rewrites no row, so there is nothing for
a concurrent write to collide with, and Odoo skips its own fill because the
column already exists (`Field.update_db`). The SQL type has to be the one the
ORM would pick, or Odoo converts the column afterwards; `SQL_TYPES` is that
map, and `tests/test_upgrade_columns.py` holds it to the ORM's own answer.
A translated field is jsonb and has no constant default to give; it is not
for this helper.

`tools/ci_upgrade_columns.py` fails a branch that adds a stored field with a
default and no pre-migrate naming its column.
"""
from odoo.tools import SQL
from odoo.tools.sql import column_exists

# Field type -> PostgreSQL type, as Odoo's `column_type` names it.
SQL_TYPES = {
    'boolean': 'bool',
    'char': 'varchar',
    'selection': 'varchar',
    'text': 'text',
    'html': 'text',
    'integer': 'int4',
    'many2one': 'int4',
    'date': 'date',
    'datetime': 'timestamp',
}


def add_column(cr, table, column, field_type, default, required=False):
    """Add `column` to `table` with a constant `default`, touching no row.

    Idempotent: an existing column is left as it is, so the script can run
    twice and a database that already has the column is not altered.
    Returns True when the column was added.
    """
    if field_type not in SQL_TYPES:
        raise ValueError(
            "add_column has no SQL type for a %r field; add it to SQL_TYPES "
            "with the type Odoo's column_type gives it" % field_type)
    if column_exists(cr, table, column):
        return False
    cr.execute(SQL(
        "ALTER TABLE %s ADD COLUMN %s %s DEFAULT %s%s",
        SQL.identifier(table),
        SQL.identifier(column),
        SQL(SQL_TYPES[field_type]),
        default,
        SQL(" NOT NULL") if required else SQL(""),
    ))
    return True
