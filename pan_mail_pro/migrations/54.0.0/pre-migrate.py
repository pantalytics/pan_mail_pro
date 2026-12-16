# -*- coding: utf-8 -*-
"""The first run's test mail on the mailbox, made before the ORM sees it.

`test_mail_to` and `test_mail_message_id` are new on `pan_mail_mailbox`, a
table the fetch cron writes every minute while `-u` runs next to it
(CLAUDE.md, *Upgrades run next to live crons*). Neither has a default, so
the ORM would fill nothing; made here all the same, without touching a row,
so the upgrade never holds that table longer than an ALTER.
"""
from odoo.addons.pan_mail_pro.upgrade import add_column


def migrate(cr, version):
    if not version:
        return
    add_column(cr, 'pan_mail_mailbox', 'test_mail_to', 'char', None)
    add_column(cr, 'pan_mail_mailbox', 'test_mail_message_id', 'many2one', None)
