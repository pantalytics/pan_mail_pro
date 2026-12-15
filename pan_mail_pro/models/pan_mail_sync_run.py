# -*- coding: utf-8 -*-
"""One pass of the sync over one mailbox: what it read and where it went.

The mailbox's Sync page lists these as Runs, Connector Pro's word and shape
(docs: the Mail Pro canvas, screens 08 and 09). A run is written by whoever
does the pass -- the fetch cron, Run Now, the hourly access check -- and
says how much it read, how much it linked to a record in Odoo, how much the
gates left out and how many messages failed. The mails themselves are the
routing log rows that carry its `run_id`: a run adds no copy of a subject,
an address or a body of its own.

A run that read nothing is the overwhelming majority (the cron reads every
mailbox every minute) and is worth a day, so the list shows the mailbox is
being read. A run that read something, or failed, is kept thirty days, the
same as the error ledger.
"""
import json
import logging
import re

from babel.dates import format_skeleton, format_time
from psycopg2 import errors as pg_errors

from odoo import api, fields, models, _
from odoo.tools.misc import babel_locale_parse

_logger = logging.getLogger(__name__)

# Another transaction wrote a row this run writes too, after this one's
# snapshot was taken: Odoo's own `PG_CONCURRENCY_EXCEPTIONS_TO_RETRY`, spelled
# out because that name is not the same on every series. Nothing about the
# mail or the mailbox is wrong, and the same transaction cannot get past it
# (its snapshot stays stale), so a run that meets one stops without a trace
# and the next one, on a fresh snapshot, reads the mail again.
CONCURRENCY_ERRORS = (pg_errors.SerializationFailure, pg_errors.DeadlockDetected,
                      pg_errors.LockNotAvailable)


def short_stamp(record, value):
    """A moment as the web client writes one beside it: month, day and
    time in the reader's language and time zone ("Dec 9, 6:16 PM",
    "9 dec, 18:16"), so a row's text matches the date fields around it."""
    if not value:
        return ''
    when = fields.Datetime.context_timestamp(record, value)
    locale = babel_locale_parse(record.env.lang or 'en_US')
    # Day and time apart, joined the locale's way: the combined `MMMdjmm`
    # skeleton is unknown to the CLDR the Odoo images ship (babel 2.10
    # matches it to nothing and raises KeyError: None).
    day = format_skeleton('MMMd', when, locale=locale)
    clock = format_time(when, 'short', tzinfo=when.tzinfo, locale=locale)
    joined = str(locale.datetime_formats.get('short') or '{1} {0}')
    return joined.replace('{1}', day).replace('{0}', clock)

# The flows of the error ledger a run that went through answers for
# (`pan.mail.error._resolve`).
RUN_FLOWS = ('incoming', 'access', 'oauth')

# How long a run that read nothing and failed nothing is kept.
EMPTY_RUN_RETENTION_DAYS = 1
# How long any other run is kept: the error ledger's thirty days.
RUN_RETENTION_DAYS = 30

# The context key the fetch carries its run on, so the routing log and the
# counters find it without every method in the chain taking an argument.
RUN_CTX = 'pan_mail_sync_run_id'

# What a failure that never reached the provider reads like: the network,
# TLS, a name that does not resolve. requests and urllib3 say it in these.
_UNREACHABLE = ('could not reach', 'httpsconnectionpool', 'connectionerror',
                'connection refused', 'connection reset', 'connection aborted',
                'timed out', 'timeout', 'sslerror', 'name or service not known',
                'temporary failure in name resolution', 'max retries exceeded',
                'network is unreachable', 'socket error')


def unreachable(error):
    """Did this failure never get an answer from the provider? Read off the
    whole chain: a client raises its own UserError from inside the except
    that caught the network error, so the cause is one `__context__` down."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        name = type(error).__name__.lower()
        if name in ('connectionerror', 'timeout', 'sslerror', 'connecttimeout',
                    'readtimeout') or any(word in str(error).lower() for word in _UNREACHABLE):
            return True
        error = error.__cause__ or error.__context__
    return False


def error_text(error):
    """What a failure says, to store: its first line, and the first line of
    every exception under it with that exception's type.

    The kind of failure (`failure_words`) is read off this later, so it
    has to keep the words `unreachable` reads off the chain: a client
    raises its own UserError, in the reader's language, from inside the
    except that caught the network error, and only the cause says so in
    the words of `requests` and `ssl`. Never a sentence translated for
    the screen: in Dutch that read every unreachable provider as one that
    refused (#3, improve2).
    """
    parts, seen, first = [], set(), True
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        text = str(error).strip()
        line = text.splitlines()[0][:200] if text else ''
        if first:
            parts.append(line or type(error).__name__)
        else:
            parts.append('%s: %s' % (type(error).__name__, line) if line
                         else type(error).__name__)
        first = False
        error = error.__cause__ or error.__context__
    head, causes = parts[0], parts[1:]
    return '%s (%s)' % (head, '; '.join(causes)) if causes else head


# What a stored failure says, by kind: the words of the red row, the plain
# sentence the mailbox form and the Inbox show, and the one fix row under
# the red row. Read off the raw text the run and the mailbox keep
# (`error_text`), never off a translated sentence. First match wins, so the
# specific kinds come before the broad ones.
# The gate's own words (`pan.mail.setup.not_ready_error`), never the
# provider's: the mailbox itself is fine.
_SYSTEM_SIGNED_OUT = ('sends the system email, is signed out',)
_SETUP_OPEN = ('mail pro is still being set up',)
_SIGN_IN_EXPIRED = ('invalid_grant', 'expired or been revoked', 'token_revoked',
                    'reconnect your', 'refresh token')
_APP_REFUSED = ('invalid_client', 'unauthorized_client', 'application credentials',
                "mail pro's microsoft app", 'aadsts7000')
_NO_SIGN_IN = ('no usable credentials', 'has no connected', 'no connected',
               'nobody is connected', 'has no owner', 'has no credentials', 'sign in to ')
_LOGIN_REFUSED = ('authentication failed', 'authenticationfailed', 'login failed',
                  'invalid credentials', '535', 'auth failed')
# `default folder inbox not found` is Exchange's ErrorItemNotFound on an
# address with no mailbox store behind it (yet): seen 7 times in a row on our
# own instance on 2026-11-25 while a new shared mailbox was provisioned. It
# has to come before `erroritemnotfound` in _ACCESS_DENIED, whose fix (grant
# Full Access) is the wrong one here.
_NO_MAILBOX = ('mailboxnotenabled', 'resourcenotfound', 'no mailbox at',
               'mailbox not found', 'mailboxnotfound', 'default folder inbox not found')
_ACCESS_DENIED = ('erroraccessdenied', 'access denied', 'accessdenied', 'forbidden',
                  'erroritemnotfound', '403', 'may not', 'not allowed', 'insufficient')
# The fetcher's own mark (`_sent_folder_failed`): the inbox was read and the
# Sent folder was not. First, whatever the provider said about the folder.
SENT_FOLDER_MARK = 'SentFolderError'
_BUSY = ('503', '502', '504', '429', 'service unavailable', 'too many requests',
         'throttl', 'server busy', 'bad gateway', 'gateway timeout')


# The keys of a fix row (`pan.mail.mailbox._fix_row`) a run passes on.
FIX_KEYS = ('sign_in', 'pick_owner', 'check_access', 'run_now', 'server_login', 'provider',
            'sent_folder')


def _pattern(words):
    """One regex for a list of words. A status code is a whole token: a
    `403` inside a GUID or a trace id (`Trace ID: 4031a2b3-...-503c`) is
    no answer from the provider, so a digit, letter or dash on either side
    keeps it from matching. The other words match anywhere, as before."""
    parts = []
    for word in words:
        if word.isdigit():
            parts.append(r'(?<![\w-])%s(?![\w-])' % word)
        else:
            parts.append(re.escape(word))
    return re.compile('|'.join(parts))


_KINDS = tuple((kind, _pattern(words)) for kind, words in (
    ('sent_folder', (SENT_FOLDER_MARK.lower(),)),
    ('system_signed_out', _SYSTEM_SIGNED_OUT),
    ('setup_open', _SETUP_OPEN),
    ('sign_in_expired', _SIGN_IN_EXPIRED),
    ('app_refused', _APP_REFUSED),
    ('no_sign_in', _NO_SIGN_IN),
    ('login_refused', _LOGIN_REFUSED),
    ('no_mailbox', _NO_MAILBOX),
    ('access_denied', _ACCESS_DENIED),
    ('unreachable', _UNREACHABLE),
    ('busy', _BUSY)))


def failure_kind(message):
    """The kind of a stored failure, one of the keys of `FAILURE_TEXT`."""
    text = (message or '').lower()
    for kind, pattern in _KINDS:
        if pattern.search(text):
            return kind
    return 'refused'


def failure_text(kind):
    """(words, sentence, fix) of a kind: the red row, the plain sentence,
    and the key of the one row that fixes it (`sign_in`, `check_access`,
    `run_now`, `server_login`, `sent_folder`, `provider`). A function so the
    words are translated in the reader's language, not at import."""
    return {
        'sent_folder': (_('Sent Folder Not Read'),
                        _('New mail comes in, but the Sent folder of this mailbox could not '
                          'be read.'),
                        'sent_folder'),
        'system_signed_out': (_('Notification Mailbox Signed Out'),
                              _('Nothing is synced while the mailbox that sends the system '
                                'email is signed out.'),
                              'provider'),
        'setup_open': (_('Setup Not Finished'),
                       _('Nothing is synced until setup is finished.'),
                       'provider'),
        'sign_in_expired': (_('Sign-In Expired'),
                            _('The sign-in that reads this mailbox expired. Sign in again.'),
                            'sign_in'),
        'app_refused': (_('App Sign-In Refused'),
                        _('The provider refused the app this Odoo signs in with. An '
                          'administrator checks it under Settings, Mail Pro, Email Provider.'),
                        'provider'),
        'no_sign_in': (_('No Sign-In for This Address'),
                       _('Nobody is signed in who can read this mailbox.'),
                       'sign_in'),
        'login_refused': (_('Login Refused'),
                          _('The mail server refused the login of this mailbox.'),
                          'server_login'),
        'no_mailbox': (_('No Mailbox at This Address'),
                       _('There is no mailbox at this address.'),
                       'check_access'),
        'access_denied': (_('Access Denied'),
                          _('The sign-in may not open this mailbox. Give it access in your '
                            'mail admin, then check access again.'),
                          'check_access'),
        'unreachable': (_('Provider Unreachable'),
                        _('The provider could not be reached. The sync tries again every '
                          'minute.'),
                        'run_now'),
        'busy': (_('Provider Busy'),
                 _('The provider asked the sync to wait. It tries again every minute.'),
                 'run_now'),
        'refused': (_('Provider Refused'),
                    _('The provider refused the last sync run.'),
                    'check_access'),
    }[kind]


def failure_words(message):
    """A run's failure in one to three words, for a red row: why the
    provider could not be reached or answered no. The sentence it said is
    in the error ledger, never on the row."""
    return failure_text(failure_kind(message))[0]


class PanMailSyncRun(models.Model):
    _name = 'pan.mail.sync.run'
    _description = 'Mail Pro Sync Run'
    _order = 'started desc, id desc'
    _rec_name = 'started'

    mailbox_id = fields.Many2one(
        'pan.mail.mailbox', string='Mailbox', required=True,
        ondelete='cascade', index=True)
    kind = fields.Selection([
        ('incoming', 'Read Mail'),
        ('access_check', 'Access Check'),
    ], string='Run', required=True, default='incoming')
    started = fields.Datetime(string='Started', required=True,
                              default=fields.Datetime.now, index=True)
    took = fields.Float(string='Took (s)', digits=(10, 1))
    # Empty when the sync started it on its own.
    started_by = fields.Many2one('res.users', string='Started By')
    read_count = fields.Integer(string='Read')
    linked_count = fields.Integer(string='Linked')
    skipped_count = fields.Integer(string='Left Out')
    error_count = fields.Integer(string='Errors')
    state = fields.Selection([
        ('running', 'Running'),
        ('done', 'Done'),
        ('failed', 'Failed'),
    ], string='Status', required=True, default='running')
    message = fields.Char(string='Problem', help='Why the run failed, first line.')
    log_ids = fields.One2many('pan.mail.routing.log', 'run_id', string='Mails')

    @api.model
    def _start(self, mailbox, kind='incoming'):
        """A run of `kind` over `mailbox`, started now."""
        by = self.env.user if not self.env.context.get('ir_cron_progress_id') \
            and not self.env.su else self.env['res.users']
        return self.sudo().create({
            'mailbox_id': mailbox.id,
            'kind': kind,
            'started_by': by.id or False,
        })

    def _note_read(self, count):
        """`count` more messages listed by the provider in this run."""
        if self and count:
            self.sudo().write({'read_count': self.read_count + count})

    def _note_error(self):
        """One message of this run failed to process."""
        if self:
            self.sudo().write({'error_count': self.error_count + 1})

    def _finish(self, error=None):
        """Close the run: how long it took, how much it linked, and whether
        it failed. `error` is the reason, as the mailbox records it."""
        for run in self.sudo():
            linked = len(run.log_ids)
            took = (fields.Datetime.now() - run.started).total_seconds()
            vals = {
                'took': max(took, 0.0),
                'linked_count': linked,
                'skipped_count': max(run.read_count - linked - run.error_count, 0),
                'state': 'failed' if error else 'done',
            }
            if error:
                # Raw, never translated: `failure_words` reads it later.
                vals['message'] = error_text(error)[:256] if not isinstance(error, str) \
                    else (error.splitlines()[0][:256] if error.strip() else error)
            run.write(vals)
            if not error:
                # A run that went through answers for its mailbox: what
                # was open about reading it is resolved (Connector Pro's
                # Issues). A check of access answers for access alone.
                flows = RUN_FLOWS if run.kind == 'incoming' else ('access',)
                self.env['pan.mail.error']._resolve(run.mailbox_id, flows)

    @api.autovacuum
    def _gc_runs(self):
        """A day for a run that read nothing, thirty for every other one."""
        # Here, not at the top: `ir_http` imports `res_users`, which imports
        # this file.
        from .ir_http import warn_if_schema_behind  # noqa: PLC0415
        if warn_if_schema_behind(self.env, _logger, 'Housekeeping'):
            return
        now = fields.Datetime.now()
        empty = fields.Datetime.subtract(now, days=EMPTY_RUN_RETENTION_DAYS)
        old = fields.Datetime.subtract(now, days=RUN_RETENTION_DAYS)
        self.sudo().search([
            '|',
            ('started', '<', old),
            '&', '&', '&', ('started', '<', empty), ('state', '=', 'done'),
            ('read_count', '=', 0), ('error_count', '=', 0),
        ]).unlink()

    def action_open_mails(self):
        """The routing log rows of this run."""
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'pan_mail_pro.action_pan_mail_routing_log')
        action['domain'] = [('run_id', '=', self.id)]
        action['context'] = {}
        return action

    # A run's line in the list, and its rows (15-drill-down.md): grey values,
    # and a red count only on a run that failed.
    run_label = fields.Char(string='Started As', compute='_compute_list_values')
    took_text = fields.Char(string='Took Text', compute='_compute_list_values')
    started_text = fields.Char(string='Started Text', compute='_compute_list_values')
    failed_count = fields.Integer(string='Failed', compute='_compute_list_values')
    rows = fields.Text(compute='_compute_rows')

    @api.depends('kind', 'started_by', 'took', 'started', 'state', 'error_count')
    def _compute_list_values(self):
        kinds = dict(self._fields['kind']._description_selection(self.env))
        for run in self:
            if run.kind == 'incoming':
                run.run_label = _('Run Now') if run.started_by else _('Schedule')
            else:
                run.run_label = kinds.get(run.kind, '')
            run.took_text = _('%s s', round(run.took)) if run.state != 'running' else ''
            run.started_text = short_stamp(run, run.started)
            run.failed_count = (run.error_count or 1) if run.state == 'failed' else 0

    @api.depends_context('uid')
    @api.depends('run_label', 'took_text', 'read_count', 'linked_count', 'state', 'message',
                 'log_ids.needs_review', 'log_ids.landed_on')
    def _compute_rows(self):
        for run in self:
            facts = [
                {'key': 'run', 'label': _('Run'), 'value': run.run_label, 'chevron': False},
                {'key': 'took', 'label': _('Took'), 'value': run.took_text, 'chevron': False},
                {'key': 'read', 'label': _('Read'), 'value': str(run.read_count),
                 'chevron': False},
                {'key': 'linked', 'label': _('Linked'), 'value': str(run.linked_count),
                 'chevron': False},
            ]
            groups = []
            if run.state == 'failed':
                # Why, in one to three red words, and the one row that fixes
                # it under them; the sentence is in the error ledger.
                words, _sentence, fix = failure_text(failure_kind(run.message))
                reason = [{'key': 'reason', 'label': words, 'tone': 'danger',
                           'chevron': False}]
                fix_row = run.mailbox_id._fix_row(fix) if fix and run.mailbox_id else None
                if fix_row:
                    reason.append(fix_row)
                groups.append({'rows': reason})
            groups.append({'rows': facts})
            mails = []
            for log in run.log_ids:
                row = {'key': 'log:%s' % log.id,
                       'label': log.subject or log.email_from or _('(no subject)')}
                if log.review_badge:
                    row['count'] = 1
                else:
                    row['value'] = log.landed_on or ''
                mails.append(row)
            if mails:
                groups.append({'title': _('Mails'), 'rows': mails})
            run.rows = json.dumps({'groups': groups})

    def action_open_row(self, key):
        """A mail of the run opens where it was routed; one that waits for
        review opens its own log line, which carries the suggestion."""
        self.ensure_one()
        if key in FIX_KEYS:
            # The fix under a failed run's reason: the mailbox's own row.
            return self.mailbox_id.action_open_row(key)
        if not key.startswith('log:'):
            return False
        log = self.log_ids.filtered(lambda line: str(line.id) == key[4:])
        if not log:
            return False
        if not log.review_badge:
            target = log.action_open_target()
            if target:
                return target
        return {'type': 'ir.actions.act_window', 'res_model': 'pan.mail.routing.log',
                'res_id': log.id, 'views': [(False, 'form')], 'target': 'current'}

    def _compute_display_name(self):
        kinds = dict(self._fields['kind']._description_selection(self.env))
        for run in self:
            run.display_name = '%s, %s' % (
                kinds.get(run.kind, ''),
                short_stamp(run, run.started) or _('not started'))
