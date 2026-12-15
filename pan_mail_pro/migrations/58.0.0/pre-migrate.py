# -*- coding: utf-8 -*-
"""The failing mailbox's next try, made before the ORM sees it.

`sync_retry_at` is new on `pan_mail_mailbox`, a table the fetch cron writes
every minute while `-u` runs next to it; made here without touching a row,
so the upgrade never holds that table longer than an ALTER.
"""
from odoo.addons.pan_mail_pro.upgrade import add_column


def migrate(cr, version):
    if not version:
        return
    add_column(cr, 'pan_mail_mailbox', 'sync_retry_at', 'datetime', None)
