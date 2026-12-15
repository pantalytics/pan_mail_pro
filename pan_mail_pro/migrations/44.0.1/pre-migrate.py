# -*- coding: utf-8 -*-
"""`sync_enabled` on the mailbox, made before the ORM sees it.

19.0.41.0.0 added `pan.mail.mailbox.sync_enabled` with `default=True` and let
the ORM fill it: an UPDATE of every mailbox in the upgrade's transaction,
while the fetch cron writes those rows every minute. On Juffermans
(26-11-2026) the two met and the upgrade rolled back. A database still below
19.0.41.0.0 takes the same path on its next `-u`; this gives it the column
without a rewrite (`upgrade.add_column`). Anywhere else the column exists and
nothing happens.
"""
from odoo.addons.pan_mail_pro.upgrade import add_column


def migrate(cr, version):
    if not version:
        return
    add_column(cr, 'pan_mail_mailbox', 'sync_enabled', 'boolean', True)
