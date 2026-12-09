# -*- coding: utf-8 -*-
"""Mail that failed for want of a notification mailbox goes back in the queue.

Before 19.0.50.0.0 a mail with no internal user behind it, and one the
administrator's mailbox may not send (#509), failed for good on the
notification route, with a sentence saying no notification mailbox was there
yet. 19.0.50.0.0 holds such mail in the queue instead, and the count on the
Notification Mailbox row re-routed up to a hundred of the old failures on
every Settings render to include them. Nothing ever sent them.

This puts exactly those back: `exception`, `mail_from_missing` (the routing
failure, `FAILURE_TYPES['outgoing.no_route']`), no sender chosen, and one of
the three sentences the notification route has said when *no mailbox* was
there to send from. A failure with a mailbox's own reason (an expired
sign-in) is not one of them and stays failed. They wait under the held
reason, which the count reads, and leave once a mailbox can send them.

Only the last three days. A password reset, an invitation or an auto-reply
from weeks ago is no longer the mail anybody is waiting for, and sending it
right after the upgrade would surprise its reader more than its absence did:
older failures stay failed, where Errors shows them.

One UPDATE. The mail-queue cron, which keeps running during `-u`, writes
`outgoing` rows and never touches an `exception` one, so the two do not meet
on a row (CLAUDE.md, *Upgrades run next to live crons*).
"""
import logging

from odoo.addons.pan_mail_pro.models.mail_mail import NOTIFICATION_PENDING_REASON

_logger = logging.getLogger(__name__)

# The opening words of each sentence `_notification_route` raised when there
# was no mailbox to send from: before #509, between #509 and 19.0.49, and
# the fallback's refusal (followed by the administrator's address).
NO_NOTIFICATION_MAILBOX = (
    'No Notification mailbox configured. %',
    'No mailbox to send system email from yet. %',
    'No Notification Mailbox to send this from yet. %',
)


def migrate(cr, version):
    if not version:
        return
    cr.execute("""
        UPDATE mail_mail
           SET state = 'outgoing', failure_reason = %s, failure_type = NULL
         WHERE state = 'exception'
           AND failure_type = 'mail_from_missing'
           AND x_send_from_mailbox_id IS NULL
           AND failure_reason LIKE ANY(%s)
           AND create_date > now() - interval '3 days'
    """, [NOTIFICATION_PENDING_REASON, list(NO_NOTIFICATION_MAILBOX)])
    if cr.rowcount:
        _logger.info('[Outgoing Mail] Put %s mail(s) that failed for want of a '
                     'notification mailbox back in the queue', cr.rowcount)
