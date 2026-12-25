# -*- coding: utf-8 -*-
"""Mail Pro no longer connects an Odoo itself: pan_apps does.

A code of its own that still waited for approval has nothing left to collect
it, so its row goes back to what it was before Connect: not connected, or the
key it still holds, which the next heartbeat gives its real status.
"""


def migrate(cr, version):
    if not version:
        return
    # A database from before the link to Pantalytics has no table yet: the ORM
    # makes it, and nothing waits in it.
    cr.execute("SELECT to_regclass('pan_mail_license')")
    if not cr.fetchone()[0]:
        return
    cr.execute("""
        UPDATE pan_mail_license
           SET status = CASE WHEN key_encrypted IS NULL
                             THEN 'not_connected' ELSE 'active' END
         WHERE status = 'pending'
    """)
