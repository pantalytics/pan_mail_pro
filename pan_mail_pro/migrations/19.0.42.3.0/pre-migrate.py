# -*- coding: utf-8 -*-
"""`sync_enabled` on the mailbox, made before the ORM sees it.

19.0.41.0.0 added `pan.mail.mailbox.sync_enabled` with `default=True`, and
let Odoo fill it: an UPDATE of every mailbox in the upgrade's transaction,
while the fetch cron writes those rows every minute. On Juffermans
(26-11-2026) the two met, the upgrade rolled back on a serialization error
and the service ran five hours on code whose column was not there. A
database still below 19.0.41.0.0 would take the same path; this gives it the
column without a rewrite (`hot_columns.py`). On any other database the
column exists and nothing happens.
"""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    'pan_mail_pro_hot_columns', Path(__file__).parents[1] / 'hot_columns.py')
hot_columns = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hot_columns)


def migrate(cr, version):
    if not version:
        return
    hot_columns.add_column(cr, 'pan_mail_mailbox', 'sync_enabled', 'boolean', True)
