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

from .neutralization import database_is_copy
from .res_users import SIGN_IN_NOTICE_KEY

_logger = logging.getLogger(__name__)

SCHEMA_BEHIND = (errors.UndefinedTable, errors.UndefinedColumn)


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


def warn_if_schema_behind(env, logger, flow):
    """True, after one warning, when the database is behind the code."""
    missing = missing_columns(env)
    if missing:
        logger.warning(
            "[%s] The database is behind the code (%s missing): run -u "
            "pan_mail_pro. Paused until then.", flow, ', '.join(missing[:5])
            + (', ...' if len(missing) > 5 else ''))
    return bool(missing)

# What a request may end in on purpose: a refusal, a validation message, a
# redirect. None of them is a defect, and recording them would bury the ones
# that are under every "not connected" the Inbox answers.
EXPECTED = (UserError, AccessDenied, HTTPException)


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
        """A request that failed inside this module leaves a row in
        `pan.mail.error` (code `inbox.rpc_failed`) before Odoo answers it.

        The Inbox is RPC methods on `pan.mail.conversation` and the composer;
        an exception there used to reach the reader as a dialog and us never,
        because the request's transaction rolls back and the server log is
        the customer's. Only exceptions whose traceback passes through this
        module, and never the expected ones (`EXPECTED`).
        """
        cls._pan_mail_record_failure(exception)
        return super()._handle_error(exception)

    @classmethod
    def _pan_mail_record_failure(cls, exception):
        try:
            if isinstance(exception, EXPECTED) or not request:
                return
            frames = traceback.extract_tb(exception.__traceback__)
            if not any('pan_mail_pro' in frame.filename for frame in frames):
                return
            request.env['pan.mail.error']._record('inbox.rpc_failed', exception)
        except Exception:  # noqa: BLE001 - never a second failure on top of the first
            _logger.exception('[Mail Pro] Could not record the failed request')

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
