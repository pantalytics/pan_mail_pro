# -*- coding: utf-8 -*-
"""`mail_message.x_is_private` (#292), made before the ORM looks.

`mail_message` is the largest table in the database and the fetch cron writes
it every minute. `add_column` stores the constant default in the catalogue and
rewrites no row, so the upgrade has nothing to collide with, and Odoo skips
its own fill because the column is already there.

No backfill: rows imported before this version stay as readable as they were.
Marking them is a full-table UPDATE, which belongs in a release that switches
the fetch cron off first.
"""
from odoo.addons.pan_mail_pro.upgrade import add_column


def migrate(cr, version):
    if not version:
        return
    add_column(cr, 'mail_message', 'x_is_private', 'boolean', False)
