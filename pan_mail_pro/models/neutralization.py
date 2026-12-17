# -*- coding: utf-8 -*-
"""
Is this database a copy?

Odoo neutralizes a staging or restored database by deactivating every
`ir_mail_server`, inserting an invalid one, stopping the crons and setting
`database.is_neutralized`. That protection is SMTP-shaped, and Mail Pro is not:
it calls the Graph API, the Gmail API or its own SMTP host with credentials the
dump still carries, so it would pass every check Odoo has while mailing real
customers from the real address.

This one question is asked in two kinds of place, and the difference matters:

- `encryption_utils.decrypt_value` -- the hard gate. Every credential the module
  owns is read through that one function, so refusing there is the whole
  module's off switch, and it covers call sites nobody has written yet.
- The places that can say *why* -- routing an outgoing mail, the sync cron,
  "Sync Now". The gate below them makes the refusal certain; these make it
  readable.

It lives in its own file because it sits below both: encryption does not depend
on the provider contract, and the provider contract does not depend on
encryption, but both depend on this.

**On a copy, mail is shown, not sent** (pan_mail_pro#379). Outgoing mail is
routed as production would route it and handed to Odoo's own mail server, so
the host's catcher shows it (`mail.mail._send_on_staging`); incoming mail is
not read at all (ARCHITECTURE.md §9.9 says why). Every screen that would
offer something a copy refuses says so in one line instead (`copy_line`), and
shows what production configured without a red count the copy caused
(docs/plans/staging.md).

**A copy can be connected** (pan_mail_pro#384). Connect, Check approval and
the heartbeat run on a copy too, and say so with `staging: true`; the
platform links it as "staging of" a production and bills it nothing. Its
signed answer then says `staging: true` back, and that is the second way
`database_is_copy` answers yes: a database the platform treats as a copy
never sends through a provider and never reads a mailbox, neutralized or
not, because nobody pays for it. The license reads its own two secrets past
the gate (`encryption_utils.decrypt_link_secret`); they reach no mailbox.

**The host can say so too** (odoo-mcp-pro-admin#598). Odoo.sh sets
`ODOO_STAGE` on every branch, and a `staging` or `dev` branch runs on a copy
of production's database (`hosting.host_says_copy`). That is the third way
`database_is_copy` answers yes, and like the neutralization flag it is
something this database sees, so the start call and the heartbeat say
`staging: true` on it (`database_sees_a_copy`).
"""
import json

from .hosting import host_says_copy

# The mailbox a copy's outgoing mail would have left from, on the message the
# catcher shows. `ir.mail_server` reads the From back from it, and it is what
# still names the route when a host's mail server rewrites the From.
COPY_FROM_HEADER = 'X-Mail-Pro-Mailbox'


def copy_line(env):
    """The label a copy's screens carry (the Mail Pro canvas, V11): a word,
    not a sentence.
    The views that cannot call this (Settings, the mailbox, the provider, the
    Inbox) carry the same words, and `tests/test_copy_screens.py` holds them
    to it."""
    return env._('Staging')


def database_is_neutralized(env):
    """True when Odoo neutralized this database (staging, a test restore).

    The flag alone. What Mail Pro does differently on a copy asks
    `database_is_copy`, which also hears the platform."""
    return bool(env['ir.config_parameter'].sudo().get_param('database.is_neutralized'))


def database_sees_a_copy(env):
    """True when this database can tell from where it stands that it is a
    copy: Odoo neutralized it, or the host runs it as a staging or dev
    branch. What the start call and the heartbeat report as `staging`; never
    an echo of the platform's answer."""
    return database_is_neutralized(env) or host_says_copy()


def entitlement_says_staging(env):
    """True when the last signed answer from Pantalytics says this Odoo is a
    copy (staging, pan_mail_pro#384).

    Read with SQL rather than through the ORM: it is asked on every page load
    and by every decryption, and the ORM would load the whole row, whose
    newer columns may not exist yet on a database that runs the code before
    its `-u` (ir_http's SCHEMA_BEHIND). A database from before the link
    existed has no table at all, and every send decrypts through this: it is
    asked for first, so such a database sends as it did instead of failing on
    a query. Only a verified answer is ever stored in `entitlement_json`
    (`pan.mail.license._untrusted`), so nothing unsigned can say yes.
    """
    env.cr.execute("SELECT to_regclass('pan_mail_license') IS NOT NULL")
    if not env.cr.fetchone()[0]:
        return False
    env['pan.mail.license'].flush_model(['entitlement_json'])
    env.cr.execute('SELECT entitlement_json FROM pan_mail_license ORDER BY id LIMIT 1')
    row = env.cr.fetchone()
    if not row or not row[0]:
        return False
    try:
        payload = json.loads(row[0])
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get('staging') is True


def pan_apps_says_staging(env):
    """True when pan_apps, connected, holds a signed answer that says this
    Odoo is staging (its `pan.apps.link.staging`, docs/plans/
    pan-apps-as-base.md). The Mail Pro answer pan_apps carries says so as
    well and lands in `entitlement_json`, but pan_apps' own answer arrives
    first and stands without it. SQL and a table check first, for the
    reasons `entitlement_says_staging` gives."""
    env.cr.execute("SELECT to_regclass('pan_apps_link') IS NOT NULL")
    if not env.cr.fetchone()[0]:
        return False
    env['pan.apps.link'].flush_model(['staging', 'status'])
    env.cr.execute(
        "SELECT staging FROM pan_apps_link WHERE status = 'active' ORDER BY id LIMIT 1")
    row = env.cr.fetchone()
    return bool(row and row[0])


PAIRED_UUID_PARAM = 'pan_mail_pro.paired_db_uuid'


def _named_uuid(env, table):
    """The `db_uuid` the stored signed answer in `table` names, or ''.
    SQL and a table check first, for the reasons `entitlement_says_staging`
    gives."""
    env.cr.execute("SELECT to_regclass(%s) IS NOT NULL", (table,))
    if not env.cr.fetchone()[0]:
        return ''
    model = table.replace('_', '.')
    if model in env:
        env[model].flush_model(['entitlement_json'])
    env.cr.execute(f'SELECT entitlement_json FROM {table} ORDER BY id LIMIT 1')  # noqa: S608
    row = env.cr.fetchone()
    try:
        payload = json.loads(row[0]) if row and row[0] else {}
    except ValueError:
        return ''
    named = payload.get('db_uuid') if isinstance(payload, dict) else None
    return named if isinstance(named, str) else ''


def answer_names_another_database(env):
    """True when a signed answer this database keeps was issued to another
    database: Odoo's Duplicate, or a restore as a copy, gave it a new
    `database.uuid` and nobody ticked Neutralize. Every credential would
    still decrypt, and the copy would read and send as production until the
    next heartbeat is refused, a day later, and send for as long as it runs.

    Mail Pro's own answer and pan_apps' (its `belongs_here`, read here so
    a released pan_apps without it answers the same). A refusal clears Mail
    Pro's own answer, so the database it was paired for is kept beside it
    (`PAIRED_UUID_PARAM`) until an answer for this database arrives."""
    here = env['ir.config_parameter'].sudo().get_param('database.uuid') or ''
    named = [_named_uuid(env, 'pan_mail_license'), _named_uuid(env, 'pan_apps_link'),
             env['ir.config_parameter'].sudo().get_param(PAIRED_UUID_PARAM) or '']
    return any(uuid and uuid != here for uuid in named)


def database_is_copy(env):
    """True when Mail Pro behaves as on a copy: outgoing mail goes to Odoo's
    own mail server, nothing is read, no credential is decrypted.

    Odoo neutralized it, the host runs it as a staging or dev branch, or the
    platform's signed answer says it is staging. The last two matter where
    the first is missing: a copy the platform bills nothing, or an Odoo.sh
    branch that is not production, must not send as production does,
    whatever its host left set. pan_apps' own answer counts the same
    (`pan_apps_says_staging`): one signed say-so from Pantalytics is enough.
    """
    return (database_sees_a_copy(env) or entitlement_says_staging(env)
            or pan_apps_says_staging(env) or answer_names_another_database(env))
