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
import logging

from odoo import api, fields, models, _

_logger = logging.getLogger(__name__)

# How long a run that read nothing and failed nothing is kept.
EMPTY_RUN_RETENTION_DAYS = 1
# How long any other run is kept: the error ledger's thirty days.
RUN_RETENTION_DAYS = 30

# The context key the fetch carries its run on, so the routing log and the
# counters find it without every method in the chain taking an argument.
RUN_CTX = 'pan_mail_sync_run_id'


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
        ('test', 'Test Run'),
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
    # A test run's mails: where each would have landed. A test run writes no
    # routing log (that is what a real run leaves), so its answers are rows
    # of their own, kept as long as the run.
    test_line_ids = fields.One2many('pan.mail.sync.run.line', 'run_id', string='Would Land')
    would_link_count = fields.Integer(string='Would Link', compute='_compute_test_counts')
    would_create_count = fields.Integer(string='Would Create', compute='_compute_test_counts')
    would_leave_count = fields.Integer(string='Would Leave Out', compute='_compute_test_counts',
                                       help='Refused by a gate, or failed to process.')

    @api.depends('test_line_ids.result')
    def _compute_test_counts(self):
        for run in self:
            results = run.test_line_ids.mapped('result')
            run.would_link_count = results.count('link') + results.count('contact')
            run.would_create_count = results.count('create')
            run.would_leave_count = results.count('out') + results.count('error')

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
            linked = len(run.log_ids) if run.kind != 'test' else \
                run.would_link_count + run.would_create_count
            took = (fields.Datetime.now() - run.started).total_seconds()
            vals = {
                'took': max(took, 0.0),
                'linked_count': linked,
                'skipped_count': max(run.read_count - linked - run.error_count, 0),
                'state': 'failed' if error else 'done',
            }
            if error:
                vals['message'] = str(error).splitlines()[0][:256] if str(error) else \
                    type(error).__name__
            run.write(vals)

    @api.autovacuum
    def _gc_runs(self):
        """A day for a run that read nothing, thirty for every other one."""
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

    def _compute_display_name(self):
        kinds = dict(self._fields['kind']._description_selection(self.env))
        for run in self:
            when = fields.Datetime.context_timestamp(run, run.started) if run.started else None
            run.display_name = '%s, %s' % (
                kinds.get(run.kind, ''),
                when.strftime('%d %b %H:%M') if when else _('not started'))


class PanMailSyncRunLine(models.Model):
    """One mail of a test run, and where it would have landed.

    A test run takes each mail through the real gates and matcher inside a
    savepoint it then rolls back (`pan.mail.fetcher._test_mailbox`), so the
    only thing it keeps is this row: the subject and sender to recognise the
    mail by, and what the run would have done with it.
    """
    _name = 'pan.mail.sync.run.line'
    _description = 'Mail Pro Test Run Mail'
    _order = 'date desc, id desc'

    run_id = fields.Many2one('pan.mail.sync.run', string='Run', required=True,
                             ondelete='cascade', index=True)
    date = fields.Datetime(string='Date')
    subject = fields.Char(string='Mail')
    email_from = fields.Char(string='From')
    result = fields.Selection([
        ('link', 'Would Link'),
        ('create', 'Would Create'),
        ('contact', 'Would Go to Contact'),
        ('out', 'Left Out'),
        ('error', 'Would Fail'),
    ], string='Result', required=True)
    target = fields.Char(string='Would Land On')
    reason = fields.Char(string='Why')
