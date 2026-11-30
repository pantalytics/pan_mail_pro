# -*- coding: utf-8 -*-
"""Where the fetch cron got to on one mailbox, kept off the mailbox row (#473).

The cron runs every minute and moves two folder cursors and a heartbeat. On
`pan_mail_mailbox` those writes raced Cloudpepper's `-u`, which runs next to
the live service: an upgrade that rewrote mailbox rows met a row the cron had
just written, PostgreSQL refused it, and the instance restarted on code its
database did not have (Juffermans prod, 26-11-2026). Here the cron writes a
table of its own, so `pan_mail_mailbox` changes only when a person or a state
change writes it, and an upgrade that touches it has nothing to race.

The mailbox still reads and writes `last_sync_date`, `last_sent_sync_date` and
`last_check_date` as its own fields (computed, with an inverse onto this row),
so the screens and a person's edit are unchanged. The cron goes around them
with `pan.mail.mailbox._write_sync_state`, because writing even an unstored
field on the mailbox stamps its `write_date`.
"""
from odoo import fields, models

from ..compat import Constraint

# The mailbox fields this row holds, in the names the mailbox shows them by.
SYNC_STATE_FIELDS = ('last_sync_date', 'last_sent_sync_date', 'last_check_date')


class PanMailMailboxCursor(models.Model):
    _name = 'pan.mail.mailbox.cursor'
    _description = 'Mail Pro: Sync Cursor'
    _log_access = False

    mailbox_id = fields.Many2one(
        'pan.mail.mailbox', required=True, ondelete='cascade', index=True)
    last_sync_date = fields.Datetime(
        help='Date of the newest message read from the inbox.')
    last_sent_sync_date = fields.Datetime(
        help='Date of the newest message read from the Sent folder.')
    last_check_date = fields.Datetime(
        help='When the last sync run on this mailbox finished.')

    _mailbox_uniq = Constraint(
        'UNIQUE (mailbox_id)',
        'A mailbox has one sync cursor.',
    )
