# -*- coding: utf-8 -*-
"""The fetch cron's cursors and heartbeat move to `pan_mail_mailbox_cursor` (#473).

The ORM made the table; this copies what each mailbox had. It only reads
`pan_mail_mailbox`, so it cannot collide with the old service's cron, which
keeps writing the old columns until Cloudpepper restarts on this code. A
minute of cursor lost that way is read again on the next run and dropped by
the Message-ID dedup. The old columns stay where they are: nothing reads them
from this version on, and dropping them would take a lock on the table the
old service is still writing.
"""
import logging

from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)

COLUMNS = ('last_sync_date', 'last_sent_sync_date', 'last_check_date')


def migrate(cr, version):
    if not version:
        return
    present = [c for c in COLUMNS if column_exists(cr, 'pan_mail_mailbox', c)]
    if not present:
        return
    names = ', '.join(present)
    cr.execute(f"""
        INSERT INTO pan_mail_mailbox_cursor (mailbox_id, {names})
        SELECT mailbox.id, {', '.join('mailbox.' + c for c in present)}
          FROM pan_mail_mailbox mailbox
         WHERE NOT EXISTS (SELECT 1 FROM pan_mail_mailbox_cursor cursor
                            WHERE cursor.mailbox_id = mailbox.id)
           AND ({' OR '.join('mailbox.' + c + ' IS NOT NULL' for c in present)})
    """)
    _logger.info("[Incoming Mail] Moved the sync cursors of %s mailbox(es) to their own table",
                 cr.rowcount)
