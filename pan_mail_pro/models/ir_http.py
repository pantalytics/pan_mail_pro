# -*- coding: utf-8 -*-
"""Four things in the session: does this user still have to connect a
mailbox, or reconnect it through the Pantalytics app, is this Odoo connected
to a Pantalytics account, and may the Inbox report how it is used. And once,
after a sign-in, the line that says who signed in (`pan_mail_notice`). And
whether this database is a copy (`pan_mail_copy`), which the Inbox says in
one line. And whether this user may link mail to a record
(`pan_mail_can_link`), so the Inbox only offers the buttons that work.

The webclient asks nothing extra for it. `session_info` is already fetched once
per page load, so the banner knows whether to draw itself before the first
paint -- an RPC of its own would show every user a banner that appears a moment
after the screen has settled, which is how a nudge turns into a flicker.

Stale by one page load, on purpose: the answer only changes when somebody
finishes a consent round, and that round comes back through
`/microsoft_oauth/callback`, which is a full page load.

Every page load runs this, so a failure here is a 500 on every screen. That is
what a host gets when it pulls new code without running `-u pan_mail_pro`: the
flags read a table or column the upgrade has not made yet. The flags then fall
back to "no" and the log says to upgrade, so Odoo itself keeps working and only
Mail Pro waits for the upgrade.
"""
import logging
import traceback

from psycopg2 import errors
from werkzeug.exceptions import HTTPException

from odoo import models
from odoo.exceptions import AccessDenied, UserError
from odoo.http import request
from odoo.tools import parse_version

from .neutralization import database_is_copy
from .res_users import SIGN_IN_NOTICE_KEY

_logger = logging.getLogger(__name__)

SCHEMA_BEHIND = (errors.UndefinedTable, errors.UndefinedColumn)
SCHEMA_BEHIND_CODE = 'schema.behind'


def missing_columns(env):
    """The stored fields this module declares that the database has no
    column for yet: the code was pulled and `-u pan_mail_pro` has not run.

    The crons ask before they read anything (#280). Their first ORM read of a
    model with a missing column would raise `UndefinedColumn` and leave a
    traceback in the log every minute until somebody upgrades; asking first
    is one query, and leaves the cron's transaction clean to say why.
    """
    # What the code declares changes only with the registry, so it is worked
    # out once per registry; `mail.mail.send` asks on every send.
    wanted = getattr(env.registry, '_pan_mail_stored_columns', None)
    if wanted is None:
        wanted = {}
        for model in env.registry.values():
            if model._abstract or not model._auto:
                continue
            for field in model._fields.values():
                if field.store and field.column_type and field._module == 'pan_mail_pro':
                    wanted.setdefault(model._table, set()).add(field.name)
        env.registry._pan_mail_stored_columns = wanted
    if not wanted:
        return []
    env.cr.execute("""
        SELECT table_name, column_name
          FROM information_schema.columns
         WHERE table_schema = current_schema() AND table_name IN %s
    """, [tuple(wanted)])
    have = set(env.cr.fetchall())
    return sorted(f'{table}.{column}' for table, columns in wanted.items()
                  for column in columns if (table, column) not in have)


def database_version(env):
    """The version the last upgrade wrote into the database, as a string.

    Odoo's names are the other way round: `latest_version` is this one,
    `installed_version` is the manifest on disk. SQL, because the base
    table is the one thing a database behind the code is sure to have.
    """
    env.cr.execute(
        "SELECT latest_version FROM ir_module_module WHERE name = 'pan_mail_pro'")
    row = env.cr.fetchone()
    return (row and row[0]) or ''


def version_behind(env):
    """`(database, code)` when the database runs an older version of this
    module than the code on disk, else None.

    The 30-11-2026 shape (#479): a release pulled, `-u` never run, and no
    column missing because the release added none. Nothing paused and
    nothing said so, while the heartbeat reported the version on disk.
    """
    in_database = database_version(env)
    on_disk = env['pan.mail.license']._module_version()
    if in_database and on_disk and parse_version(in_database) < parse_version(on_disk):
        return in_database, on_disk
    return None


def _schema_behind_recorded_today(env, missing):
    """True when `schema.behind` cannot be recorded, or already was in the
    last 24 hours. The ledger is a table of this module too: a database that
    predates it, or misses one of its columns, records nothing."""
    if any(column.startswith('pan_mail_error.') for column in missing):
        return True
    env.cr.execute("SELECT to_regclass('pan_mail_error')")
    if not env.cr.fetchone()[0]:
        return True
    env.cr.execute("""
        SELECT 1 FROM pan_mail_error
         WHERE code = %s
           AND create_date > (now() AT TIME ZONE 'UTC') - interval '24 hours'
         LIMIT 1
    """, [SCHEMA_BEHIND_CODE])
    return bool(env.cr.fetchone())


def warn_if_schema_behind(env, logger, flow):
    """True, after one warning, when the database is behind the code.

    Paused only on a missing column, which is what would break the read
    that follows. A version that is behind with every column in place runs
    on, but is still the upgrade nobody ran: once a day either one is an
    ERROR in the log (a host's error scan does not read warnings) and a
    `schema.behind` row in the ledger, whose code the heartbeat carries to
    Pantalytics (#479).
    """
    missing = missing_columns(env)
    behind = version_behind(env)
    if (missing or behind) and not _schema_behind_recorded_today(env, missing):
        in_database, on_disk = behind or (
            database_version(env), env['pan.mail.license']._module_version())
        detail = f'database on {in_database}, code on {on_disk}'
        if missing:
            detail += '; missing: %s' % ', '.join(missing[:5])
        logger.error(
            "[%s] The database is behind the code (%s): run -u pan_mail_pro.%s",
            flow, detail, ' Paused until then.' if missing else '')
        env['pan.mail.error']._record(SCHEMA_BEHIND_CODE, detail=detail)
    elif missing:
        logger.warning(
            "[%s] The database is behind the code (%s missing): run -u "
            "pan_mail_pro. Paused until then.", flow, ', '.join(missing[:5])
            + (', ...' if len(missing) > 5 else ''))
    return bool(missing)

# What a request may end in on purpose: a refusal, a validation message, a
# redirect. None of them is a defect, and recording them would bury the ones
# that are under every "not connected" the Inbox answers.
EXPECTED = (UserError, AccessDenied, HTTPException)

# The models whose RPC methods are this module's screens: every `pan.mail.*`
# (the Inbox's `pan.mail.conversation`, drafts, the settings and mailbox
# forms) and the composer the Inbox sends with.
INBOX_MODEL_PREFIX = 'pan.mail.'
INBOX_MODELS = ('mail.compose.message',)
RPC_PATHS = ('/web/dataset/call_kw', '/web/dataset/call_button')
THIS_FILE = __file__


def _is_inbox_rpc(req):
    """Is this request a call to one of this module's RPC methods?"""
    httprequest = getattr(req, 'httprequest', None)
    path = getattr(httprequest, 'path', '') or ''
    if not isinstance(path, str) or not path.startswith(RPC_PATHS):
        return False
    params = getattr(req, 'params', None)
    model = params.get('model') if isinstance(params, dict) else None
    return isinstance(model, str) and (
        model.startswith(INBOX_MODEL_PREFIX) or model in INBOX_MODELS)


def _ours(filename):
    """A frame of this module's code, other than the error handler itself."""
    return 'pan_mail_pro' in filename and filename != THIS_FILE


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    def session_info(self):
        result = super().session_info()
        if self.env.user._is_internal():
            flags = dict.fromkeys((
                'pan_mail_connect_prompt', 'pan_mail_reconnect_prompt',
                'pan_mail_improve', 'pan_mail_connected'), False)
            try:
                with self.env.cr.savepoint():
                    flags.update(self._pan_mail_session_flags())
            except SCHEMA_BEHIND as exc:
                _logger.warning(
                    "Mail Pro: the database is behind the code (%s). "
                    "Run an upgrade of pan_mail_pro (-u pan_mail_pro); until "
                    "then Mail Pro reports itself as not connected.",
                    exc.pgerror.splitlines()[0] if exc.pgerror else exc)
                self.env.invalidate_all()
            result.update(flags)
            # A config parameter Odoo's own neutralization writes, and one
            # column of the link read with SQL that asks for the table first
            # (`neutralization.entitlement_says_staging`), so it can neither
            # be behind the code nor fail; outside the savepoint.
            result['pan_mail_copy'] = database_is_copy(self.env)
            # Whether the Inbox draws its linking buttons: the rule `link_to`
            # enforces, asked once per page load rather than once per button.
            result['pan_mail_can_link'] = self.env['pan.mail.routing.log']._may_link()
            # Good once: the callback leaves it, the first page load after
            # it takes it (connect_banner.js shows it).
            result['pan_mail_notice'] = request.session.pop(SIGN_IN_NOTICE_KEY, False) \
                if request else False
        return result

    @classmethod
    def _handle_error(cls, exception):
        """A call to one of this module's RPC methods that failed leaves a
        row in `pan.mail.error` (code `inbox.rpc_failed`) before Odoo answers
        it.

        The Inbox is RPC methods on `pan.mail.conversation` and the composer;
        an exception there used to reach the reader as a dialog and us never,
        because the request's transaction rolls back and the server log is
        the customer's. Only a call to one of `INBOX_MODELS` whose traceback
        passes through this module, and never the expected ones
        (`EXPECTED`). Any other request is not ours to record: a scanner's
        `..` in a website URL failed inside Odoo's error page, and the only
        frame of ours in it was this handler (23 rows on 15-12-2026).
        """
        cls._pan_mail_record_failure(exception)
        return super()._handle_error(exception)

    @classmethod
    def _pan_mail_record_failure(cls, exception):
        try:
            if isinstance(exception, EXPECTED) or not request:
                return
            if not _is_inbox_rpc(request):
                return
            frames = traceback.extract_tb(exception.__traceback__)
            if not any(_ours(frame.filename) for frame in frames):
                return
            if cls._pan_mail_schema_behind(exception):
                return
            request.env['pan.mail.error']._record('inbox.rpc_failed', exception)
        except Exception:  # noqa: BLE001 - never a second failure on top of the first
            _logger.exception('[Mail Pro] Could not record the failed request')

    @classmethod
    def _pan_mail_schema_behind(cls, exception):
        """True when the database is behind the code: the failure is the
        upgrade nobody ran, which `schema.behind` already says once a day.
        A row per request on top of it would bury every other code.

        On a cursor of its own: the request's is in the failed transaction.
        """
        with request.env.registry.cursor() as cr:
            env = request.env(cr=cr, su=True)
            missing = warn_if_schema_behind(env, _logger, 'Inbox')
            return (missing or isinstance(exception, SCHEMA_BEHIND)
                    or bool(version_behind(env)))

    def _pan_mail_session_flags(self):
        result = {}
        # Two of the three flags are questions about the Pantalytics link,
        # and this runs for every internal user on every page load: the row
        # is looked up once here and handed to each question, rather than
        # searched for once per question. Not cached across requests -- the
        # link changes on Connect and Disconnect, and a page load is the
        # staleness this whole method already accepts.
        License = self.env['pan.mail.license']
        link = License.current()
        # Whether the instance may sync and connect accounts, answered once
        # from the row in hand. On an instance that has never connected the
        # row is empty, and an empty row would look itself up again inside
        # `sync_allowed()` -- so the page load that most wants to be cheap
        # (the one that draws the gate) paid two more searches. `bool(link)`
        # answers that case here; a row that exists is asked the one rule,
        # on itself, so the rule stays in one place.
        allowed = bool(link) and link.sync_allowed()
        result['pan_mail_connect_prompt'] = \
            self.env.user._pan_mail_should_prompt_connect(
                link=link, sync_allowed=allowed)
        # The same banner, for a user still signed in through the customer's
        # own Microsoft app after the move to ours: once more, never a gate.
        result['pan_mail_reconnect_prompt'] = \
            self.env.user._pan_mail_should_prompt_reconnect(link=link)
        # Help improve Mail Pro, for the same reason and with the same
        # staleness: the answer changes once a day at most, and the Inbox
        # reads it before its first paint (pan_mail_license.improve_config).
        result['pan_mail_improve'] = License.improve_config(link=link)
        # Whether the Inbox opens at all: Mail Pro works on a connected
        # Odoo, and a screen full of panes on an instance that is not is
        # a product that looks finished and is not. Stale by a page load
        # like the rest; the Inbox asks once more when this says no, so
        # an admin who has just connected is not shown the gate again.
        result['pan_mail_connected'] = allowed
        return result
