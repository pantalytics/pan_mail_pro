# -*- coding: utf-8 -*-
"""The mailbox page and its Sync page (the Mail Pro canvas, 04 to 09).

A run per pass, its counts, the backoff after a failed run and the one
message at SYNC_FAILURE_LIMIT, the way back, the one status word, and the Sync page as a second form of the
same record.
"""
import json
from datetime import timedelta
from unittest.mock import patch

from lxml import etree

from odoo import fields
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger

from odoo.addons.pan_mail_pro.models.pan_mail_mailbox import (
    SYNC_FAILURE_LIMIT, SYNC_RETRY_MAX_MINUTES, sync_retry_delay)
from odoo.addons.pan_mail_pro.models.pan_mail_sync_run import RUN_CTX


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSyncRun(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        cls.processor = cls.env['pan.mail.fetcher']
        cls.Run = cls.env['pan.mail.sync.run']
        cls.mailbox = cls.env['pan.mail.mailbox'].create({
            'email': 'runs@company.test',
            'state': 'active',
        })

    def _cron(self, process, waited=True):
        """One cron pass. `waited`: the backoff a failed run set has run
        out, as it would have by the cron's next turn at it."""
        Mailbox = type(self.mailbox)
        if waited and self.mailbox.sync_retry_at:
            self.mailbox.sync_retry_at = fields.Datetime.now() - timedelta(seconds=1)
        with patch.object(type(self.processor), '_process_mailbox', process), \
             patch.object(Mailbox, '_has_working_credentials',
                          return_value=True, autospec=True), \
             patch.object(Mailbox, '_access_check_due',
                          return_value=False, autospec=True), \
             patch.object(type(self.env['pan.mail.setup']), 'is_ready',
                          return_value=True, autospec=True), \
             patch.object(type(self.env['pan.mail.license']), 'sync_allowed',
                          return_value=True, autospec=True):
            self.processor._cron_fetch_incoming_mail()

    def _runs(self):
        return self.Run.search([('mailbox_id', '=', self.mailbox.id)])

    def test_a_pass_writes_one_run_with_its_counts(self):
        def process(self_, mailbox):
            run = self_._current_run()
            self.assertEqual(run.id, self_.env.context.get(RUN_CTX))
            run._note_read(4)
            run._note_error()
            self_.env['pan.mail.routing.log'].log_decision(
                mailbox=mailbox, match={}, outcome='fallback',
                subject='Hello', email_from='a@b.test')
            return None

        self._cron(process)
        run = self._runs()
        self.assertEqual(len(run), 1)
        self.assertEqual(run.kind, 'incoming')
        self.assertEqual(run.state, 'done')
        self.assertEqual((run.read_count, run.linked_count, run.error_count,
                          run.skipped_count), (4, 1, 1, 2))
        self.assertEqual(run.log_ids.subject, 'Hello')
        self.assertFalse(run.started_by, 'the cron starts its own runs')

    def test_a_pass_that_raises_still_leaves_its_run_failed(self):
        def process(self_, mailbox):
            raise ValueError('503 Service Unavailable')

        with mute_logger('odoo.addons.pan_mail_pro.models.pan_mail_fetcher'):
            self._cron(process)
        run = self._runs()
        self.assertEqual(run.state, 'failed')
        self.assertIn('503', run.message)

    def _said(self, words):
        return self.mailbox.message_ids.filtered(lambda m: words in (m.body or ''))

    def test_the_limit_says_so_once_and_the_sync_stays_on(self):
        """14 Dec 2026: an hour of 503s from Microsoft switched four
        mailboxes off until somebody pressed a button. A failing sync now
        stays on, keeps trying, and says so twice: once when it is failing,
        once when it works again."""
        def process(self_, mailbox):
            raise ValueError('503 Service Unavailable')

        with mute_logger('odoo.addons.pan_mail_pro.models.pan_mail_fetcher'):
            for _ in range(SYNC_FAILURE_LIMIT + 2):
                self._cron(process)
        self.assertTrue(self.mailbox.sync_enabled)
        self.assertEqual(self.mailbox.sync_status, 'failing')
        self.assertEqual(self.mailbox.state, 'error')
        self.assertEqual(len(self._said('could not read this mailbox')), 1)
        self.assertEqual(len(self._runs()), SYNC_FAILURE_LIMIT + 2,
                         'every pass after the limit is still a try')

        self._cron(lambda self_, mailbox: None)
        self.assertEqual(self.mailbox.sync_status, 'syncing')
        self.assertEqual(self.mailbox.state, 'active')
        self.assertFalse(self.mailbox.sync_retry_at)
        self.assertEqual(len(self._said('can read this mailbox again')), 1)

    def test_a_failed_run_waits_longer_each_time_up_to_an_hour(self):
        self.assertEqual([sync_retry_delay(n) for n in range(1, 10)],
                         [1, 2, 4, 8, 16, 32, 60, 60, 60])
        self.assertEqual(sync_retry_delay(50), SYNC_RETRY_MAX_MINUTES)

        def process(self_, mailbox):
            raise ValueError('503 Service Unavailable')

        with mute_logger('odoo.addons.pan_mail_pro.models.pan_mail_fetcher'):
            self._cron(process)
            self._cron(process)
        wait = self.mailbox.sync_retry_at - fields.Datetime.now()
        self.assertGreater(wait, timedelta(minutes=1))
        self.assertLessEqual(wait, timedelta(minutes=2))
        # Inside the wait the cron leaves it alone.
        with mute_logger('odoo.addons.pan_mail_pro.models.pan_mail_fetcher'):
            self._cron(process, waited=False)
        self.assertEqual(len(self._runs()), 2)

    def test_a_good_run_after_a_bad_one_says_nothing(self):
        with mute_logger('odoo.addons.pan_mail_pro.models.pan_mail_fetcher'):
            self._cron(lambda self_, mailbox: (_ for _ in ()).throw(ValueError('503')))
        self._cron(lambda self_, mailbox: None)
        self.assertFalse(self._said('can read this mailbox again'))
        self.assertFalse(self.mailbox.sync_retry_at)

    def test_turning_it_on_starts_the_count_afresh(self):
        self.mailbox.write({'sync_enabled': False,
                            'sync_failure_count': SYNC_FAILURE_LIMIT})
        self.assertEqual(self.mailbox.sync_status, 'stopped')
        self.mailbox.sync_retry_at = fields.Datetime.now() + timedelta(hours=1)
        self.mailbox.sync_enabled = True
        self.assertEqual(self.mailbox.sync_failure_count, 0)
        self.assertFalse(self.mailbox.sync_retry_at)

    def test_off_is_a_persons_and_says_off(self):
        self.mailbox.sync_enabled = False
        self.assertEqual(self.mailbox.sync_status, 'off')

    def test_never_syncing_before_anything_was_checked(self):
        with patch.object(type(self.mailbox), '_has_working_credentials',
                          return_value=True, autospec=True):
            self.mailbox.invalidate_recordset(['sync_status', 'health_status'])
            self.assertFalse(self.mailbox.last_check_date)
            self.assertEqual(self.mailbox.sync_status, 'not_checked')
            self.mailbox.last_check_date = fields.Datetime.now()
            self.assertEqual(self.mailbox.sync_status, 'syncing')

    def test_routing_follows_the_team_picked(self):
        alias = self.env['mail.alias'].search([('alias_name', '!=', False)], limit=1)
        if not alias:
            self.skipTest('no alias with a name on this database')
        self.mailbox.alias_id = alias
        self.assertTrue(self.mailbox.route_to_team)
        self.mailbox.alias_id = False
        self.assertFalse(self.mailbox.route_to_team)

    def test_routing_is_a_row_of_the_mailbox_page(self):
        """Connecting a shared mailbox to a team is done on the mailbox
        itself, not a page down, and the Sync page no longer carries it."""
        main = self.env.ref('pan_mail_pro.view_pan_mail_mailbox_form')
        arch = etree.fromstring(self.mailbox.get_view(main.id)['arch'])
        field = arch.xpath('//field[@name="alias_id"]')
        self.assertTrue(field)
        self.assertNotIn('sync_level', field[0].get('invisible') or '')
        self.assertIn('pan_mail_alias_target', field[0].get('context') or '')
        sync = self.env.ref('pan_mail_pro.view_pan_mail_mailbox_sync_form')
        arch = etree.fromstring(self.mailbox.get_view(sync.id)['arch'])
        self.assertFalse(arch.xpath('//field[@name="alias_id"]'))

    def test_routing_below_known_contacts_says_it_routes_nothing(self):
        alias = self._alias()
        Mailbox = self.env['pan.mail.mailbox']
        for level in ('replies', 'both'):
            self.assertTrue(Mailbox.new({'alias_id': alias.id, 'sync_level': level})
                            .routing_problem, level)
        for level in ('contacts', 'everyone'):
            self.assertFalse(Mailbox.new({'alias_id': alias.id, 'sync_level': level})
                             .routing_problem, level)
        self.assertFalse(Mailbox.new({'sync_level': 'replies'}).routing_problem)

    def test_the_routing_row_names_where_the_alias_leads(self):
        alias = self._alias()
        self.assertEqual(alias.display_name, 'mailpro-route-test')
        shown = alias.with_context(pan_mail_alias_target=True).display_name
        self.assertTrue(shown.startswith('mailpro-route-test \u2192 '), shown)
        self.assertIn(alias.alias_model_id.name, shown)

    def _alias(self):
        return self.env['mail.alias'].create({
            'alias_name': 'mailpro-route-test',
            'alias_model_id': self.env['ir.model']._get_id('res.partner'),
        })

    def test_the_chatter_keeps_the_settings_history(self):
        """The settings a person changes are tracked in the chatter."""
        tracked = self.mailbox._track_get_fields()
        for name in ('sync_level', 'route_to_team', 'alias_id', 'is_notification_mailbox',
                     'owner_user_id', 'sync_start_date', 'sync_enabled'):
            self.assertIn(name, tracked, name)

    def test_the_sync_page_is_the_same_record_and_reads_sync(self):
        action = self.mailbox.action_open_sync()
        self.assertEqual(action['res_id'], self.mailbox.id)
        view = self.env.ref('pan_mail_pro.view_pan_mail_mailbox_sync_form')
        self.assertEqual(action['views'], [(view.id, 'form')])
        page = self.mailbox.with_context(**action['context'])
        self.assertEqual(page.display_name, 'Sync')
        self.assertEqual(self.mailbox.display_name, 'runs@company.test')
        arch = etree.fromstring(self.mailbox.get_view(view.id)['arch'])
        for name in ('sync_level', 'sync_start_date', 'sync_enabled', 'rows_sync'):
            self.assertTrue(arch.xpath(f'//field[@name="{name}"]'), name)
        # No sentence under the rows: the Sync Level row says the level.
        self.assertFalse(arch.xpath('//p') or arch.xpath('//div[contains(@class, "text-muted")]'))
        self.assertTrue(arch.xpath('//chatter'))

    def test_the_mailbox_page_has_no_primary_button(self):
        """No primary header button, failing or not: the fix is said on its
        row. And the term "Sign In as This Address" is on no screen."""
        view = self.env.ref('pan_mail_pro.view_pan_mail_mailbox_form')
        arch = etree.fromstring(self.mailbox.get_view(view.id)['arch'])
        self.assertFalse(arch.xpath('//header//button'))
        self.assertFalse(arch.xpath('//button[contains(@class, "btn-primary")]'))
        self.assertNotIn('as This Address', etree.tostring(arch).decode())
        self.assertTrue(arch.xpath('//chatter'))
        # The only run button is the Sync page's Run Now.
        self.assertFalse(arch.xpath('//button[@name="action_sync_now"]'))
        sync = etree.fromstring(self.mailbox.get_view(
            self.env.ref('pan_mail_pro.view_pan_mail_mailbox_sync_form').id)['arch'])
        self.assertTrue(sync.xpath('//field[@name="rows_sync"][@widget="mailpro_rows"]'))
        self.assertFalse(sync.xpath('//header//button'))
        groups = json.loads(self.mailbox.rows_sync)['groups']
        self.assertEqual([r['key'] for r in groups[-2]['rows']],
                         ['sync_switch', 'sync_level', 'import_from'])
        self.assertEqual([r.get('control') for r in groups[-2]['rows']],
                         ['toggle', None, 'date'])
        rows = groups[-1]['rows']
        self.assertEqual([r['key'] for r in rows], ['last_run', 'runs', 'run_now'])
        self.assertTrue(rows[-1]['action'])
        self.assertFalse(any('line' in r or 'footer' in g for g in groups for r in g['rows']))

    # ------------------------------------------------ the rows (A2, A3, A7)

    def _rows(self, field, record=None):
        record = record or self.mailbox
        record.invalidate_recordset()
        return [row for group in json.loads(record[field])['groups'] for row in group['rows']]

    def test_a_working_mailbox_says_on_and_counts_nothing(self):
        self.mailbox.write({'sync_enabled': True, 'sync_failure_count': 0})
        rows = {r['key']: r for r in self._rows('rows_main')}
        self.assertEqual(rows['sync']['value'], 'On')
        self.assertNotIn('count', rows['sync'])
        self.assertFalse(self.mailbox.attention_count)

    def test_a_stopped_sync_counts_on_its_row_and_offers_the_way_back(self):
        self.mailbox.write({'sync_enabled': False, 'sync_failure_count': SYNC_FAILURE_LIMIT,
                            'last_sync_date': fields.Datetime.now()})
        rows = {r['key']: r for r in self._rows('rows_main')}
        self.assertEqual(rows['sync'].get('count'), 1)
        self.assertTrue(self.mailbox.attention_count)
        # One way to say broken: the count on the row that opens the level,
        # and on the level a red reason of one to three words, then the fix.
        self.assertNotIn('line', rows['sync'])
        stop = json.loads(self.mailbox.rows_sync)['groups'][0]['rows']
        self.assertEqual(stop[0]['tone'], 'danger')
        self.assertLessEqual(len(stop[0]['label'].split()), 3)
        self.assertEqual([r['key'] for r in stop[1:]], ['catch_up', 'skip_missed'])
        self.assertTrue(all(r['action'] for r in stop[1:]))
        self.mailbox.action_open_row('catch_up')
        self.assertTrue(self.mailbox.sync_enabled)

    def test_every_row_opens_an_existing_action(self):
        for key, view in (('owner', 'view_pan_mail_mailbox_owner_form'),
                          ('sync', 'view_pan_mail_mailbox_sync_form'),
                          ('access', 'view_pan_mail_mailbox_access_form'),
                          ('sync_level', 'view_pan_mail_mailbox_sync_level_form')):
            action = self.mailbox.action_open_row(key)
            self.assertEqual(action['views'][0][0],
                             self.env.ref('pan_mail_pro.%s' % view).id, key)
            self.assertEqual(action['target'], 'current', key)
        self.assertEqual(self.mailbox.action_open_row('runs')['res_model'], 'pan.mail.sync.run')
        self.assertEqual(self.mailbox.action_open_row('mail_log')['res_model'],
                         'pan.mail.routing.log')
        self.assertFalse(self.mailbox.action_open_row('nonsense'))
        named = self.mailbox.with_context(**self.mailbox.action_open_owner()['context'])
        self.assertEqual(named.display_name, 'Owner')

    def test_a_run_reads_as_rows_with_its_mails(self):
        run = self.Run.create({'mailbox_id': self.mailbox.id, 'state': 'done',
                               'read_count': 2, 'linked_count': 1, 'took': 3.6})
        Log = self.env['pan.mail.routing.log']
        Log.create({'mailbox_id': self.mailbox.id, 'run_id': run.id, 'subject': 'Linked one',
                    'outcome': 'threaded', 'target_name': 'S00412'})
        Log.create({'mailbox_id': self.mailbox.id, 'run_id': run.id, 'subject': 'Unsure one',
                    'outcome': 'fallback', 'reason': 'Two quotations match this thread.'})
        self.assertEqual(run.run_label, 'Schedule')
        self.assertEqual(run.took_text, '4 s')
        self.assertFalse(run.failed_count)
        groups = json.loads(run.rows)['groups']
        self.assertEqual([r['key'] for r in groups[0]['rows']], ['run', 'took', 'read', 'linked'])
        mails = {r['label']: r for r in groups[1]['rows']}
        self.assertEqual(mails['Linked one']['value'], 'S00412')
        self.assertEqual(mails['Unsure one']['count'], 1)
        self.assertEqual(groups[1]['title'], 'Mails')
        self.assertNotIn('footer', groups[1])
        failed = self.Run.create({'mailbox_id': self.mailbox.id, 'state': 'failed',
                                  'error_count': 2, 'message': 'Refused'})
        self.assertEqual(failed.failed_count, 2)
        reason, fix = json.loads(failed.rows)['groups'][0]['rows']
        self.assertEqual((reason['tone'], reason['label']), ('danger', 'Provider Refused'))
        self.assertEqual((fix['key'], fix['label'], fix['action']),
                         ('check_access', 'Check Access', True))
        unreachable = self.Run.create({'mailbox_id': self.mailbox.id, 'state': 'failed',
                                       'message': 'Could not reach the server: timed out'})
        self.assertEqual(json.loads(unreachable.rows)['groups'][0]['rows'][0]['label'],
                         'Provider Unreachable')

    def test_runs_are_vacuumed(self):
        now = fields.Datetime.now()
        empty_old = self.Run.create({'mailbox_id': self.mailbox.id, 'state': 'done',
                                     'started': now - timedelta(days=2)})
        busy_recent = self.Run.create({'mailbox_id': self.mailbox.id, 'state': 'done',
                                       'read_count': 3, 'started': now - timedelta(days=2)})
        busy_old = self.Run.create({'mailbox_id': self.mailbox.id, 'state': 'done',
                                    'read_count': 3, 'started': now - timedelta(days=31)})
        fresh = self.Run.create({'mailbox_id': self.mailbox.id, 'state': 'done'})
        self.Run._gc_runs()
        self.assertFalse(empty_old.exists())
        self.assertFalse(busy_old.exists())
        self.assertTrue(busy_recent.exists())
        self.assertTrue(fresh.exists())
