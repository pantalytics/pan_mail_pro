# -*- coding: utf-8 -*-
"""Issues: the error ledger learns whether a row still needs somebody.

`pan_mail_error.state` is new, open or resolved, with a default. The
ledger is written by every cron that fails (on a cursor of its own), so
the column is made here without touching a row (`upgrade.add_column`,
CLAUDE.md *Upgrades run next to live crons*). Every row that was there
before is history and starts resolved; the newest row per mailbox and
code from the last day is what the Issues list would have shown, and
opens. A later run that goes through resolves it the ordinary way.

`run_ref` has no default and needs no fill.
"""
import logging

from odoo.addons.pan_mail_pro.upgrade import add_column

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    # A database from before the ledger (19.0.33) has no table yet: the ORM
    # makes it with the column, and there is no history to open.
    cr.execute("SELECT to_regclass('pan_mail_error')")
    if not cr.fetchone()[0]:
        return
    if not add_column(cr, 'pan_mail_error', 'state', 'selection', 'resolved', required=True):
        return
    # The default was for the rows already there; a new row is open, and
    # the ORM writes that itself.
    cr.execute("ALTER TABLE pan_mail_error ALTER COLUMN state DROP DEFAULT")
    # The crons only insert into the ledger, so this UPDATE meets no row a
    # running cron writes.
    cr.execute("""
        UPDATE pan_mail_error
           SET state = 'open'
         WHERE id IN (
            SELECT DISTINCT ON (COALESCE(mailbox_id, 0), code) id
              FROM pan_mail_error
             WHERE create_date > (now() at time zone 'utc') - interval '1 day'
             ORDER BY COALESCE(mailbox_id, 0), code, create_date DESC, id DESC)
    """)
    _logger.info('[Issues] %s recent error rows open after the upgrade', cr.rowcount)
