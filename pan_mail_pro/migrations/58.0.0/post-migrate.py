# -*- coding: utf-8 -*-
"""A sync the module stopped itself is on again.

From 19.0.41.0.0 a mailbox that failed SYNC_FAILURE_LIMIT runs in a row had
its switch turned off, and stayed off until a person turned it on. A failing
mailbox now backs off and stays on, so the ones it stopped are turned back
on, with a fresh count: the cron catches each up from its cursor. A switch
a person turned off has a count of 0 (turning it off does not count), and
is left alone.
"""

SYNC_FAILURE_LIMIT = 5


def migrate(cr, version):
    if not version:
        return
    cr.execute("""
        UPDATE pan_mail_mailbox
           SET sync_enabled = TRUE, sync_failure_count = 0, sync_retry_at = NULL
         WHERE sync_enabled IS NOT TRUE
           AND sync_failure_count >= %s
           AND active
    """, (SYNC_FAILURE_LIMIT,))
