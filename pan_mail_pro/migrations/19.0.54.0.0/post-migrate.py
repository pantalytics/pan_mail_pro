# -*- coding: utf-8 -*-
"""A database set up before the first run (Setup v3) is past it.

`pan.mail.setup.first_run_done` also answers yes for any mailbox whose sync
is on; a database whose every mailbox is off (stopped, or switched off by a
person) would otherwise be walked through the test mail again. Any mailbox
at all says the set-up happened. One parameter, no row of a cron's table.
"""


def migrate(cr, version):
    if not version:
        return
    cr.execute("SELECT 1 FROM pan_mail_mailbox LIMIT 1")
    if not cr.fetchone():
        return
    cr.execute("""
        INSERT INTO ir_config_parameter (key, value, create_uid, create_date,
                                         write_uid, write_date)
        VALUES ('pan_mail_pro.first_run_done', 'True', 1, now() at time zone 'UTC',
                1, now() at time zone 'UTC')
        ON CONFLICT (key) DO NOTHING
    """)
