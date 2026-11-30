# -*- coding: utf-8 -*-
"""Add a column to a table a cron writes, without touching a row.

Cloudpepper (and any host that upgrades in place) runs
`odoo-bin -u pan_mail_pro --stop-after-init` while the live service and its
crons keep running; there is no way to pause them. A new stored field with a
default makes Odoo fill the new column with

    UPDATE pan_mail_mailbox SET <col> = <default> WHERE <col> IS NULL

inside the upgrade's REPEATABLE READ transaction. The fetch cron writes
mailbox rows every minute, so that UPDATE meets a row changed after the
upgrade's snapshot, PostgreSQL raises "could not serialize access due to
concurrent update", the upgrade rolls back, and the service restarts on code
whose column does not exist (Juffermans, 26-11-2026, five hours down).

`ADD COLUMN ... DEFAULT <constant>` is metadata-only on PostgreSQL 11+: no
row is rewritten, so there is nothing to conflict with. Odoo 19 finds the
column in place and skips its own fill (`Field.update_db` only initialises a
column it created, or a `required` one still lacking NOT NULL, which
`required=True` here adds).

Not a migration script itself: Odoo only runs `migrations/<version>/*.py`.
A pre-migrate loads it by path, because importing `odoo.addons.pan_mail_pro`
before Odoo does would skip the module's own load:

    import importlib.util
    from pathlib import Path

    _spec = importlib.util.spec_from_file_location(
        'pan_mail_pro_hot_columns', Path(__file__).parents[1] / 'hot_columns.py')
    hot_columns = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(hot_columns)

    def migrate(cr, version):
        if version:
            hot_columns.add_column(cr, 'pan_mail_mailbox', 'sync_enabled', 'boolean', True)

`tools/ci_hot_tables.py` fails a PR that adds such a field without it.
"""
import logging
import re

_logger = logging.getLogger(__name__)

IDENTIFIER = re.compile(r'[a-z_][a-z0-9_]*')

# The column type Odoo 19 gives each field type, as the `udt_name` the ORM
# compares a column against (`Field.column_type[0]`); any other type and the
# ORM converts the column, which rewrites the table. A float with `digits`
# is numeric, not float8. A stored compute is not here on purpose: give it a
# constant only if that is what it computes for every existing row.
COLUMN_TYPES = {
    'boolean': 'bool',
    'char': 'varchar',
    'selection': 'varchar',
    'text': 'text',
    'html': 'text',
    'integer': 'int4',
    'float': 'float8',
    'monetary': 'numeric',
    'date': 'date',
    'datetime': 'timestamp',
}


def add_column(cr, table, column, field_type, default, required=False):
    """Create `table.column` with a constant DEFAULT, rows untouched.

    Idempotent: a column that already exists is left exactly as it is.
    `default` is passed as a query parameter, never formatted into the SQL.
    Returns True when the column was created.
    """
    for name in (table, column):
        if not IDENTIFIER.fullmatch(name):
            raise ValueError(f'add_column: {name!r} is not a plain SQL identifier')
    if field_type not in COLUMN_TYPES:
        raise ValueError(f'add_column: no column type for field type {field_type!r}')
    if default is None:
        raise ValueError('add_column: a column without a default needs no helper')
    cr.execute("""
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name = %s AND column_name = %s
    """, (table, column))
    if cr.rowcount:
        return False
    # The DEFAULT stays on the column; Odoo never reads or drops it, and every
    # INSERT from the ORM names the column, so it only fills the rows that
    # existed before this upgrade.
    cr.execute(
        f'ALTER TABLE "{table}" ADD COLUMN IF NOT EXISTS "{column}" '
        f'{COLUMN_TYPES[field_type]} DEFAULT %s{" NOT NULL" if required else ""}',
        (default,),
    )
    _logger.info('[Mail Pro] %s.%s added with default %r; no row rewritten.',
                 table, column, default)
    return True
