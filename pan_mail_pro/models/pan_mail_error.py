# -*- coding: utf-8 -*-
"""
What went wrong, where, and how often.

Every failure this module catches used to be one line in the server log. On
Cloudpepper and odoo.sh that log is a file nobody opens, rotated away in days,
and it is the one place a customer cannot look while telling us "mail stopped".
So a failure that is caught is also *recorded*: one row here with a short
code, the flow it happened in, the mailbox or account it concerned, the
exception and its traceback. The log line stays; this is the copy that
survives the week and can be read from a screen (Settings → Technical →
Email → Mail Pro → Errors).

**The code is the only part that leaves the database.** `codes_since()` groups
the last 24 hours by code and the heartbeat carries that list as `errors`
(`pan_mail_license._heartbeat_body`); the server turns each code into a
`heartbeat_error` event in PostHog, so "which release broke sending for whom"
is a chart rather than a support ticket. A code is a fixed string from `CODES`
below: no address, subject, body, exception text or traceback ever rides along.
A code that has not been seen in the last day is reported within the minute
(`pan_mail_license._report_errors_if_new`), because during a beta a new kind of
failure is the thing to hear about today, not tomorrow.

**Written on a cursor of its own.** The failures worth recording are the ones
whose transaction is about to be rolled back: the cron that died, the request
that 500ed. A row written in that transaction dies with it, so `record()` opens
its own cursor and commits, the way Odoo's own `ir.logging` handler does, and
never raises: a failure to record a failure is a log line, not a second
failure. The Many2one columns point at rows the failing transaction may have
*updated* (a mailbox's `error_message`, an account's cleared tokens); that is
fine, a foreign key check waits only on a row the other transaction is
deleting or re-keying, and nothing records an error about a row it is deleting.

**Thirty days, then gone.** Odoo's autovacuum deletes older rows; the value of
a failure row is in the days after it is written, and the heartbeat has long
since carried its code.

**A row is also an Issue** (19.0.53.0.0, the Mail Pro canvas C5 and A6):
Connector Pro's model, where a run holds issues and an issue is a warning or
an error that always says how to fix it. No second table: the ledger already
knew the mailbox, the severity (`level`) and what was said. It gained the
run it happened in (`run_ref`, an integer and not a foreign key: the run row
is written in the transaction `_record` steps out of, and a key to a row the
other cursor cannot see yet would refuse the insert), whether it is still
`open`, and, computed from the code and the message, the problem in plain
words and the one row that fixes it (`open_fix`). A run that goes through
resolves its mailbox's open issues; a mail that did not go out resolves its own
once it is sent or cancelled (`mail_ref`, an integer for the same reason as
`run_ref`), and what is open about sending without naming a mail is resolved by
the next delivered one; a week settles the rest.

In the test suite `tests/ledger.py` routes `record()` into the test's own
transaction (a repeatable-read transaction cannot see a row committed beside
it); `tests/test_errors.py` exercises the real cursor under registry test mode.
"""
import logging
import traceback as traceback_module

import json

from odoo import SUPERUSER_ID, _, api, fields, models

from .mail_provider_client import PROVIDER_SELECTION
from .pan_mail_sync_run import RUN_CTX, failure_kind, short_stamp
from .ir_http import missing_columns, warn_if_schema_behind

_logger = logging.getLogger(__name__)

RETENTION_DAYS = 30
# An issue nothing resolved (no run went through, no mail went out) is
# settled after this many days: it is history by then, not something to do.
OPEN_DAYS = 7
# The flows a delivered mail answers for, where the issue names no mail
# (`_resolve_mails`); a run's are in pan_mail_sync_run.RUN_FLOWS.
SEND_FLOWS = ('outgoing',)
# The same mail failing the same way within this many hours is the same issue,
# and its row is updated. Past it a new row is written, so a mail somebody
# retries days later is in that day's heartbeat count (`codes_since`).
SAME_ISSUE_HOURS = 24

# The server accepts twenty codes of forty characters; the list below is the
# whole vocabulary, so the caps only guard against a typo.
MAX_CODE_LENGTH = 40
MAX_CODES_REPORTED = 20
MAX_MESSAGE_LENGTH = 500

FLOWS = [
    ('incoming', 'Incoming'),
    ('outgoing', 'Outgoing'),
    ('oauth', 'Connecting a mailbox'),
    ('access', 'Mailbox access'),
    ('license', 'Pantalytics'),
    ('inbox', 'Inbox'),
    ('schema', 'Module upgrade'),
]

# `<flow>.<what>`: the fixed vocabulary. Adding one is adding a line here and
# a call site; the test on this file refuses a code that is not in the list.
CODES = {
    'incoming.mailbox_failed': 'A sync run of a mailbox raised',
    'incoming.message_failed': 'One message could not be processed; the cursor stalls on it',
    'incoming.throttled': 'The provider asked the sync to wait',
    'incoming.sent_folder_failed': 'The Sent folder of a mailbox could not be read; its inbox was',
    'incoming.rule_failed': 'A matching rule raised and was skipped; the mail may have landed lower',
    'incoming.index_failed': 'The Message-ID or thread index could not be written; later replies may not thread',
    'incoming.attachments_failed': 'The attachments of a message could not be fetched; the mail was imported without them',
    'incoming.sync_stale': 'A mailbox has not finished a sync run in 15 minutes; its cron is not getting through',
    'outgoing.no_route': 'No mailbox could send this mail',
    'outgoing.send_failed': 'The provider refused the send or the send raised',
    'outgoing.invalid_recipient': 'A recipient address is not an email address; nothing was sent',
    'outgoing.throttled': 'The provider asked the send to wait',
    'outgoing.provider_unavailable': 'The provider was down before it accepted the mail; the send is tried again later',
    'outgoing.sent_copy_failed': 'The mail went out but its copy could not be filed in the Sent folder',
    'outgoing.after_send_failed': 'The mail went out but recording it afterwards failed; it stays sent',
    'oauth.callback_failed': 'The consent round came back and could not be stored',
    'oauth.token_revoked': 'A refresh token was refused for good; the account must reconnect',
    'oauth.tenant_mismatch': 'A sign-in from a directory the registration cannot serve was refused',
    'access.read_denied': 'A sign-in cannot read a mailbox it is expected to read',
    'access.send_denied': 'The provider refused a send as the address: a right is missing',
    'access.no_mailbox': 'There is no mailbox at a configured address',
    'access.check_failed': 'The access check itself raised, before the provider could answer',
    'license.heartbeat_failed': 'The heartbeat to Pantalytics raised or was refused',
    'inbox.rpc_failed': 'A request from the browser failed inside this module',
    # Fixed by whoever hosts the database: run -u pan_mail_pro (#479).
    'schema.behind': 'The code on the server is newer than the database: run -u pan_mail_pro',
}


# A delivered mail says nothing about its copy in Sent: the next copy that is
# filed settles that one (`ImapSmtpClient._append_to_sent`).
SENT_COPY = 'outgoing.sent_copy_failed'


class PanMailError(models.Model):
    _name = 'pan.mail.error'
    _description = 'Mail Pro Error'
    _order = 'id desc'
    _rec_name = 'code'

    code = fields.Char(required=True, index=True, size=MAX_CODE_LENGTH)
    flow = fields.Selection(FLOWS, required=True, index=True)
    level = fields.Selection(
        [('warning', 'Warning'), ('error', 'Error')], required=True, default='error',
        help='A warning is a failure the module recovers from on its own, such as a '
             'provider asking it to wait. An error needs a person, or a fix.')
    provider = fields.Selection(PROVIDER_SELECTION)
    mailbox_id = fields.Many2one('pan.mail.mailbox', ondelete='set null', index=True)
    account_id = fields.Many2one('pan.mail.account', ondelete='set null')
    user_id = fields.Many2one('res.users', ondelete='set null',
                              help='Who was acting when it failed; empty for the cron.')
    message = fields.Char(size=MAX_MESSAGE_LENGTH, help='The exception, first line.')
    traceback = fields.Text()
    description = fields.Char(compute='_compute_description')
    # The run it happened in, as an id: see the module docstring for why it
    # is not a Many2one. `run_id` reads it back, and finds nothing for a run
    # whose transaction rolled back.
    run_ref = fields.Integer(string='Run Ref', index='btree_not_null', copy=False)
    run_id = fields.Many2one('pan.mail.sync.run', string='Run', compute='_compute_run')
    run_text = fields.Char(string='Run Started', compute='_compute_run')
    # The mail that did not go out, as an id: the row outlives an `auto_delete`
    # mail, and it is written before the transaction that made the mail may
    # have committed.
    mail_ref = fields.Integer(string='Mail Ref', index='btree_not_null', copy=False)
    state = fields.Selection(
        [('open', 'Open'), ('resolved', 'Resolved')], string='State',
        default='open', required=True, index=True)
    # The issue as the screens say it: the problem in plain words, and the
    # one row that fixes it (`fix_label`, `open_fix`).
    problem = fields.Char(string='Problem', compute='_compute_issue')
    fix_key = fields.Char(compute='_compute_issue')
    fix_label = fields.Char(string='How to Fix', compute='_compute_issue')
    when_text = fields.Char(string='When', compute='_compute_issue')
    rows = fields.Text(compute='_compute_rows')

    @api.depends('code')
    def _compute_description(self):
        for row in self:
            row.description = CODES.get(row.code, '')

    @api.depends('run_ref')
    def _compute_run(self):
        runs = self.env['pan.mail.sync.run'].sudo().browse(
            [ref for ref in set(self.mapped('run_ref')) if ref]).exists()
        by_id = {run.id: run for run in runs}
        for row in self:
            run = by_id.get(row.run_ref)
            row.run_id = run.id if run else False
            row.run_text = short_stamp(run, run.started) if run else ''

    @api.depends('code', 'message', 'mailbox_id', 'account_id', 'create_date')
    def _compute_issue(self):
        for row in self:
            problem, fix = row._problem_and_fix()
            row.problem = problem
            row.fix_key = fix
            row.fix_label = fix_label(row.env, fix, row.mailbox_id)
            row.when_text = short_stamp(row, row.create_date) if row.create_date else ''

    def _problem_and_fix(self):
        """(problem, fix key): the problem in a short sentence, and the key
        of the row that fixes it. Read off the code, and for a failure the
        provider explained, off what it said (`failure_kind`)."""
        self.ensure_one()
        address = self.mailbox_id.email or self.account_id.email or _('this mailbox')
        if self.code in KIND_CODES:
            kind = KIND_CODES[self.code] or failure_kind(self.message)
            return kind_problem(self.env, kind, address)
        if self.code == 'access.send_denied' and self.account_id and self.mailbox_id:
            # Whose sign-in: on Microsoft 365 every sender has their own, and
            # the administrator grants the right to exactly that one.
            return (_('%(who)s may not send as %(address)s', who=self.account_id.email,
                      address=address), 'check_access')
        problem, fix = code_problem(self.env, self.code, address)
        return problem, fix

    @api.depends('problem', 'fix_label', 'level', 'mailbox_id', 'run_ref', 'state')
    def _compute_rows(self):
        levels = dict(self._fields['level']._description_selection(self.env))
        for row in self:
            facts = [
                {'key': 'severity', 'label': _('Severity'),
                 'value': levels.get(row.level, ''), 'chevron': False},
                {'key': 'mailbox', 'label': _('Mailbox'),
                 'value': row.mailbox_id.email or '', 'chevron': bool(row.mailbox_id)},
                {'key': 'when', 'label': _('When'), 'value': row.when_text, 'chevron': False},
                {'key': 'run', 'label': _('Run'), 'value': row.run_text,
                 'chevron': bool(row.run_id)},
            ]
            groups = [{'rows': facts}]
            if row.state == 'open' and row.fix_label:
                groups.append({'rows': [{'key': 'fix', 'label': row.fix_label,
                                         'action': True, 'chevron': False}]})
            row.rows = json.dumps({'groups': groups})

    def action_open_row(self, key):
        self.ensure_one()
        self.check_access('read')
        if key == 'fix':
            return self.action_fix()
        if key == 'mailbox' and self.mailbox_id:
            return {'type': 'ir.actions.act_window', 'res_model': 'pan.mail.mailbox',
                    'res_id': self.mailbox_id.id, 'views': [(False, 'form')],
                    'target': 'current'}
        if key == 'run' and self.run_id:
            return {'type': 'ir.actions.act_window', 'res_model': 'pan.mail.sync.run',
                    'res_id': self.run_id.id, 'views': [(False, 'form')],
                    'target': 'current'}
        return False

    def action_fix(self):
        """What the fix row of this issue opens: the existing action behind
        it, nothing new (`open_fix`)."""
        self.ensure_one()
        self.check_access('read')
        return open_fix(self.env, self.fix_key, self.mailbox_id)

    # ------------------------------------------------------------------ #
    # Open and resolved
    # ------------------------------------------------------------------ #

    @api.model
    def _resolve(self, mailbox, flows):
        """Mark `mailbox`'s open issues of `flows` resolved: a run went
        through. Never one about a mail that is still unsent
        (`_resolve_mails`). One query while there is nothing to resolve,
        which is nearly always."""
        if not mailbox:
            return
        self.sudo().search([
            ('mailbox_id', 'in', mailbox.ids), ('state', '=', 'open'),
            ('flow', 'in', list(flows)),
            ('code', '!=', SENT_COPY)])._without_unsent_mail()._settle()

    @api.model
    def _resolve_mails(self, mail_ids, mailbox=None):
        """These mails were sent or cancelled: what was open about them is
        resolved. `mailbox` is the one that just delivered, which also
        answers for what is open about sending from it and names no mail."""
        domain = [('mail_ref', 'in', list(mail_ids))]
        if mailbox:
            domain = ['|'] + domain + ['&', ('mailbox_id', 'in', mailbox.ids),
                                       ('flow', 'in', list(SEND_FLOWS))]
        rows = self.sudo().search(
            [('state', '=', 'open'), ('code', '!=', SENT_COPY)] + domain)
        own = rows.filtered(lambda row: row.mail_ref in mail_ids)
        (own | (rows - own)._without_unsent_mail())._settle()

    @api.model
    def _answered(self, mail_ids):
        """`_resolve_mails` for somebody cancelling a mail outside a send,
        where nothing asked yet whether `-u` has run (#247): their cancel
        must not fail on a column of this table."""
        if mail_ids and not missing_columns(self.env):
            self._resolve_mails(mail_ids)

    def _without_unsent_mail(self):
        """These issues, minus the ones about a mail that can still be sent.

        A mail that is no longer there cannot: its send was rolled back
        after the issue was written, or somebody deleted it."""
        about = self.filtered('mail_ref')
        if not about:
            return self
        there = set(self.env['mail.mail'].sudo().browse(about.mapped('mail_ref')).exists().ids)
        return self.filtered(lambda row: row.mail_ref not in there)

    def _settle(self):
        if self:
            self.write({'state': 'resolved'})

    # ------------------------------------------------------------------ #
    # Writing
    # ------------------------------------------------------------------ #

    @api.model
    def _record(self, code, error=None, *, level='error', mailbox=None, account=None,
               detail=None, run=None, mail=None):
        """One row for one failure, committed on its own, never raising.

        `mail` is the one that did not go out. Retried and failing the same
        way, it stays one issue: the open row takes the new reason.

        `error` is the exception when there is one; `detail` is the sentence
        when there is not (a provider that answered `success: False` with a
        text). Either lands in `message`, the traceback in `traceback`.
        """
        if code not in CODES:
            _logger.error('[Mail Pro] Unknown error code %r; recorded as is', code)
        try:
            vals = self._values(code, error, level, mailbox, account, detail, run, mail)
            with self.pool.cursor() as cr:
                env = api.Environment(cr, SUPERUSER_ID, {})
                env['pan.mail.error']._write_row(vals)
        except Exception:  # noqa: BLE001 - a failure to record a failure is a log line
            _logger.exception('[Mail Pro] Could not record error %s', code)

    @api.model
    def _write_row(self, vals):
        """A new row, or the open one of the same mail failing the same way."""
        if vals['mail_ref']:
            same = self.search([('mail_ref', '=', vals['mail_ref']),
                                ('code', '=', vals['code']), ('state', '=', 'open')])
            recent = fields.Datetime.subtract(fields.Datetime.now(), hours=SAME_ISSUE_HOURS)
            fresh = same.filtered(lambda row: row.create_date >= recent)[:1]
            (same - fresh)._settle()
            if fresh:
                fresh.write(vals)
                return fresh
        return self.create(vals)

    def _values(self, code, error, level, mailbox, account, detail, run=None, mail=None):
        message = detail or ''
        trace = ''
        if error is not None:
            message = str(error).splitlines()[0] if str(error) else type(error).__name__
            message = f'{type(error).__name__}: {message}'
            if error.__traceback__ is not None:
                trace = ''.join(traceback_module.format_exception(
                    type(error), error, error.__traceback__))
        provider = (mailbox and mailbox.provider) or (account and account.provider) or False
        uid = self.env.uid
        return {
            'code': code[:MAX_CODE_LENGTH],
            'flow': code.split('.', 1)[0] if code.split('.', 1)[0] in dict(FLOWS) else 'inbox',
            'level': level,
            'provider': provider,
            'mailbox_id': mailbox.id if mailbox else False,
            'account_id': account.id if account else False,
            'user_id': uid if uid and uid != SUPERUSER_ID else False,
            'message': message[:MAX_MESSAGE_LENGTH],
            'traceback': trace or False,
            # The run passed in, or the one the fetch carries on its context.
            'run_ref': (run.id if run else self.env.context.get(RUN_CTX)) or False,
            'mail_ref': mail.id if mail else False,
        }

    # ------------------------------------------------------------------ #
    # Reading: what the heartbeat carries
    # ------------------------------------------------------------------ #

    @api.model
    def codes_since(self, since):
        """The last day's failures as `[{'code', 'count'}]`, most frequent
        first, capped at what the server accepts. Codes only."""
        groups = self.sudo()._read_group(
            [('create_date', '>=', since)], groupby=['code'], aggregates=['__count'])
        rows = sorted(groups, key=lambda group: (-group[1], group[0]))
        return [{'code': code, 'count': count} for code, count in rows[:MAX_CODES_REPORTED]]

    @api.model
    def signature_since(self, since):
        """The set of codes seen since `since`, as one string to compare two
        heartbeats by. A code appearing, or ageing out, changes it."""
        return ','.join(sorted(row['code'] for row in self.codes_since(since)))

    # ------------------------------------------------------------------ #
    # Housekeeping
    # ------------------------------------------------------------------ #

    @api.autovacuum
    def _gc_errors(self):
        if warn_if_schema_behind(self.env, _logger, 'Housekeeping'):
            return
        cutoff = fields.Datetime.subtract(fields.Datetime.now(), days=RETENTION_DAYS)
        stale = self.sudo().search([('create_date', '<', cutoff)])
        if stale:
            _logger.info('[Mail Pro] Removing %s error row(s) older than %s days',
                         len(stale), RETENTION_DAYS)
            stale.unlink()

    @api.autovacuum
    def _gc_settle_issues(self):
        """An issue nothing resolved in a week is history, not a task. A mail
        that is still unsent is a task until somebody answers it."""
        if warn_if_schema_behind(self.env, _logger, 'Housekeeping'):
            return
        cutoff = fields.Datetime.subtract(fields.Datetime.now(), days=OPEN_DAYS)
        self.sudo().search([('state', '=', 'open'), ('create_date', '<', cutoff)]
                           )._without_unsent_mail()._settle()


# ---------------------------------------------------------------------- #
# Problem and fix, by code (the Mail Pro canvas, C5 and A6)
# ---------------------------------------------------------------------- #

# The codes whose problem is the provider's answer: read off the message by
# `failure_kind`, or fixed to one kind where the code says it already.
KIND_CODES = {
    'incoming.mailbox_failed': None,
    'outgoing.send_failed': None,
    'incoming.throttled': 'busy',
    'oauth.token_revoked': 'sign_in_expired',
    'access.read_denied': 'access_denied',
    'access.no_mailbox': 'no_mailbox',
}


def kind_problem(env, kind, address):
    """(problem, fix) of a failure kind (`pan_mail_sync_run.failure_text`)."""
    _t = env._
    return {
        'sent_folder': (_t('The Sent folder of %s could not be read', address), 'sent_folder'),
        'system_signed_out': (_t('The notification mailbox is signed out'), 'provider'),
        'setup_open': (_t('Setup is not finished'), 'provider'),
        'sign_in_expired': (_t('The sign-in for %s expired', address), 'sign_in'),
        'app_refused': (_t('The provider refused the app Odoo signs in with'), 'provider'),
        'no_sign_in': (_t('Nobody is signed in who can read %s', address), 'sign_in'),
        'login_refused': (_t('The mail server refused the login for %s', address),
                          'server_login'),
        'no_mailbox': (_t('There is no mailbox at %s', address), 'check_access'),
        'access_denied': (_t('The sign-in may not open %s', address), 'check_access'),
        'unreachable': (_t('The provider could not be reached'), 'run_now'),
        'busy': (_t('The provider asked Mail Pro to wait'), 'run_now'),
        'refused': (_t('The provider refused the request for %s', address), 'check_access'),
    }[kind]


def code_problem(env, code, address):
    """(problem, fix) of a code whose problem is Mail Pro's own words."""
    _t = env._
    table = {
        'incoming.message_failed': (_t('A mail could not be imported'), 'run_now'),
        'incoming.sent_folder_failed': (_t('The Sent folder of %s could not be read', address),
                                        'sent_folder'),
        'incoming.rule_failed': (_t('A mail may have landed on the wrong record'),
                                 'mail_log'),
        'incoming.index_failed': (_t('A reply may not land on its record'), 'mail_log'),
        'incoming.attachments_failed': (_t('A mail was imported without its attachments'),
                                        'mail_log'),
        'incoming.sync_stale': (_t('The sync of %s is not running', address), 'run_now'),
        'outgoing.no_route': (_t('No mailbox could send a mail'), 'notification'),
        'outgoing.invalid_recipient': (_t('A mail was addressed to something that is not '
                                          'an email address'), 'outgoing'),
        'outgoing.throttled': (_t('The provider asked a send to wait'), 'outgoing'),
        'outgoing.provider_unavailable': (_t('The provider was down for a send'), 'outgoing'),
        'outgoing.sent_copy_failed': (_t('A sent mail is missing from Sent'), 'sent_folder'),
        'outgoing.after_send_failed': (_t('A sent mail was not recorded in Odoo'),
                                       'outgoing'),
        'oauth.callback_failed': (_t('A sign-in could not be saved'), 'sign_in'),
        'oauth.tenant_mismatch': (_t('A sign-in from another organization was refused'),
                                  'provider'),
        'access.send_denied': (_t('The sign-in may not send as %s', address), 'check_access'),
        'access.check_failed': (_t('The access check of %s failed', address), 'check_access'),
        'license.heartbeat_failed': (_t('Pantalytics could not be reached'), 'license'),
        'inbox.rpc_failed': (_t('A screen of the Inbox failed'), 'inbox'),
        'schema.behind': (_t('Mail Pro is waiting for its upgrade'), 'upgrade'),
    }
    return table.get(code) or (CODES.get(code) or code, 'issues')


# The fix rows that are a mailbox's own (`pan.mail.mailbox._fix_row`).
MAILBOX_FIXES = ('sign_in', 'check_access', 'run_now', 'server_login', 'provider', 'mail_log',
                 'sent_folder')


def fix_label(env, fix, mailbox):
    """The words of the fix row, in the link colour: the mailbox's own row
    where it has one, so a fix reads the same here as on its page."""
    if not fix:
        return ''
    if mailbox and fix in MAILBOX_FIXES:
        row = mailbox.sudo()._fix_row(fix)
        if row:
            return row['label']
        if fix != 'mail_log':
            return ''
    _t = env._
    return {
        'sign_in': _t('Sign In'),
        'check_access': _t('Check Access'),
        'run_now': _t('Run Now'),
        'server_login': _t('Edit Server Login'),
        'sent_folder': _t('Set Sent Folder'),
        'provider': _t('Open Email Provider'),
        'mail_log': _t('Open Mail Log'),
        'notification': _t('Pick Notifications From'),
        'outgoing': _t('Open Outgoing Mail'),
        'license': _t('Open Pantalytics Account'),
        'inbox': _t('Open Inbox'),
        'upgrade': _t('Upgrade Mail Pro'),
        'issues': _t('Open Issues'),
    }.get(fix, '')


def open_fix(env, fix, mailbox):
    """The action a fix row opens."""
    if mailbox and fix == 'mail_log':
        return mailbox.action_open_routing_log()
    if mailbox and fix in MAILBOX_FIXES:
        return mailbox.action_open_row(fix)
    if fix == 'provider':
        return env['pan.mail.provider'].action_open_current()
    if fix == 'notification':
        return env['ir.actions.act_window']._for_xml_id('pan_mail_pro.action_pan_mail_mailbox')
    if fix == 'outgoing':
        action = env['ir.actions.act_window']._for_xml_id('mail.action_view_mail_mail')
        action['domain'] = [('state', '=', 'exception')]
        return action
    if fix == 'license':
        return env['pan.mail.license'].current().action_open()
    if fix == 'inbox':
        return env['ir.actions.actions']._for_xml_id('pan_mail_pro.action_pan_mail_conversation')
    if fix == 'upgrade':
        module = env['ir.module.module'].sudo().search([('name', '=', 'pan_mail_pro')], limit=1)
        return {'type': 'ir.actions.act_window', 'res_model': 'ir.module.module',
                'res_id': module.id, 'views': [(False, 'form')], 'target': 'current'}
    return env['ir.actions.act_window']._for_xml_id('pan_mail_pro.action_pan_mail_error')
