# -*- coding: utf-8 -*-
"""Adding a team mailbox, and the life of its sync.

The mailbox is checked with the provider when its form saves it: a check
when it exists and its owner may read it, the fix and where to make it when
not. The sync says where it stands (catching up, or live and how often it
looks), a stop reaches the people who can fix it, and the way back is
Catch Up or Skip Missed Mail. docs/plans/onboarding-flow.md, "A mailbox per
team".
"""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import Form, tagged

from odoo.addons.pan_mail_pro.models.pan_mail_fetcher import FETCH_BATCH_SIZE
from odoo.addons.pan_mail_pro.models.pan_mail_mailbox import SYNC_FAILURE_LIMIT

from .common import MailProTestCase


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestTeamMailbox(MailProTestCase):

    def setUp(self):
        super().setUp()
        # The team addresses below are the company's own: a team mailbox
        # outside the internal domains is refused on the form.
        self.env['pan.mail.domain'].set_domains(['gate-fixture.test', 'company.test'])
        self.Mailbox = self.env['pan.mail.mailbox']
        self.Graph = type(self.env['microsoft.graph.client'])

    def _answer(self, kind='shared', can_read='yes', error=None):
        return {'kind': kind, 'can_read': can_read, 'can_send': 'unknown', 'error': error}

    def _add(self, answer, email='facturen@company.test'):
        """A team mailbox saved on its form, the provider answering `answer`."""
        with patch.object(self.Graph, 'inspect_mailbox', autospec=True,
                          return_value=answer) as probe:
            mailbox = self.Mailbox.with_context(pan_mail_verify_on_save=True).create({
                'email': email, 'owner_user_id': self.salesperson.id})
        mailbox.invalidate_recordset()
        return mailbox, probe

    # ------------------------------------------------------------ the check

    def test_a_found_mailbox_gets_a_check_and_nothing_else(self):
        mailbox, probe = self._add(self._answer())
        probe.assert_called_once()
        self.assertTrue(mailbox.access_verified)
        self.assertEqual(mailbox.access_state, 'verified')
        self.assertFalse(mailbox.access_message)

    def test_a_mailbox_without_the_kind_is_still_verified(self):
        """The usual Microsoft answer: no inspection scope, so `mailbox`.
        It exists and the owner reads it, which is what the badge says; the
        Type is the owner rule's, not a guess at user or shared."""
        mailbox, _probe = self._add(self._answer(kind='mailbox'))
        self.assertEqual(mailbox.address_kind, 'mailbox')
        self.assertEqual(mailbox.access_state, 'verified')
        self.assertFalse(mailbox.access_message)
        self.assertEqual(mailbox.provider_type, 'shared')

    def test_a_missing_mailbox_says_where_to_create_it(self):
        mailbox, _probe = self._add(self._answer(kind='none', can_read='no'))
        self.assertFalse(mailbox.access_verified)
        self.assertEqual(mailbox.access_message_level, 'error')
        self.assertIn('no mailbox at facturen@company.test', mailbox.access_message)
        self.assertIn('Create it in your mail admin, then Check Now.',
                      mailbox.access_message)
        self.assertEqual(mailbox.admin_console_url,
                         'https://admin.exchange.microsoft.com/#/mailboxes')

    def test_an_owner_without_rights_is_named(self):
        mailbox, _probe = self._add(self._answer(
            can_read='no', error='sales@company.test cannot read facturen@company.test.'))
        self.assertFalse(mailbox.access_verified)
        self.assertTrue(mailbox.access_message_level)
        self.assertIn('sales@company.test cannot read facturen@company.test.',
                      mailbox.access_message)
        self.assertIn('Give that sign-in access', mailbox.access_message)

    def test_check_again_after_the_fix_turns_it_green(self):
        mailbox, _probe = self._add(self._answer(kind='none', can_read='no'))
        with patch.object(self.Graph, 'inspect_mailbox', autospec=True,
                          return_value=self._answer()):
            mailbox.action_check_access()
        mailbox.invalidate_recordset()
        self.assertTrue(mailbox.access_verified)
        self.assertFalse(mailbox.access_message)

    def test_only_the_form_asks_at_save(self):
        """The cron, the consent callback and every other create decide for
        themselves when to ask: a save outside the form asks nothing."""
        with patch.object(self.Graph, 'inspect_mailbox', autospec=True) as probe:
            self.Mailbox.create({'email': 'quiet@company.test',
                                 'owner_user_id': self.salesperson.id})
        probe.assert_not_called()

    def test_a_new_owner_is_checked_again(self):
        mailbox, _probe = self._add(self._answer())
        with patch.object(self.Graph, 'inspect_mailbox', autospec=True,
                          return_value=self._answer()) as probe:
            mailbox.with_context(pan_mail_verify_on_save=True).write(
                {'owner_user_id': self.notif_owner.id})
        probe.assert_called_once()

    # --------------------------------------------------------- the level

    # The owner is picked in its row (the widget draws the field), so the
    # form here gets it the way the Mailboxes action gives it: as a default.

    def test_a_new_team_mailbox_starts_at_everyone(self):
        form = Form(self.Mailbox.with_context(default_owner_user_id=self.salesperson.id),
                    view='pan_mail_pro.view_pan_mail_mailbox_form')
        form.email = 'team@company.test'
        self.assertEqual(form.sync_level, 'everyone')

    def test_a_new_personal_mailbox_starts_at_replies(self):
        user = self.salesperson
        form = Form(self.Mailbox.with_context(default_owner_user_id=user.id),
                    view='pan_mail_pro.view_pan_mail_mailbox_form')
        form.email = user.email
        self.assertEqual(form.sync_level, 'replies')

    def test_a_saved_level_is_never_moved(self):
        mailbox, _probe = self._add(self._answer())
        mailbox.sync_level = 'contacts'
        # A saved mailbox changes owner on its Owner level.
        edited = mailbox.new(origin=mailbox)
        edited.owner_user_id = self.notif_owner
        edited._onchange_default_sync_level()
        self.assertEqual(edited.sync_level, 'contacts')

    # ---------------------------------------------------------- the phase

    def _run(self, read, state='done'):
        run = self.env['pan.mail.sync.run']._start(self.shared_mailbox)
        run._note_read(read)
        run._finish(error='boom' if state == 'failed' else None)
        self.shared_mailbox.invalidate_recordset()
        return run

    def _healthy(self):
        mailbox = self.shared_mailbox
        mailbox.write({'sync_enabled': True, 'state': 'active',
                       'sync_start_date': fields.Datetime.now() - timedelta(days=60)})
        mailbox.last_check_date = fields.Datetime.now()
        mailbox.last_sync_date = fields.Datetime.now() - timedelta(days=40)
        return mailbox

    def _status(self, mailbox):
        with patch.object(type(mailbox), '_has_working_credentials', return_value=True), \
                patch.object(type(mailbox), '_access_problem', return_value=None):
            mailbox.invalidate_recordset()
            return mailbox.sync_status, mailbox.sync_onoff

    def test_a_full_batch_means_catching_up(self):
        mailbox = self._healthy()
        self._run(FETCH_BATCH_SIZE)
        status, value = self._status(mailbox)
        self.assertEqual(status, 'catching_up')
        self.assertEqual(value, 'Catching Up')

    def test_a_short_batch_is_live(self):
        mailbox = self._healthy()
        self._run(3)
        status, value = self._status(mailbox)
        self.assertEqual(status, 'syncing')
        self.assertEqual(value, 'On')

    def test_the_status_reads_the_last_run_of_every_mailbox_at_once(self):
        """A list of mailboxes asks for their last runs in one query, not
        one per line."""
        mailbox = self._healthy()
        self._run(FETCH_BATCH_SIZE)
        both = mailbox | self.personal_mailbox
        both.invalidate_recordset()
        runs = both._last_incoming_runs()
        self.assertEqual(set(runs), {mailbox.id})
        self.assertEqual(runs[mailbox.id].read_count, FETCH_BATCH_SIZE)

    # ------------------------------------------------- the stop, the way back

    def test_a_stop_reaches_the_mailbox_managers(self):
        manager = self.notif_owner
        manager.write({'group_ids' if 'group_ids' in manager._fields else 'groups_id':
                       [(4, self.env.ref('pan_mail_pro.group_mail_mailbox_manager').id)]})
        mailbox = self.shared_mailbox
        mailbox.sync_enabled = True
        for _i in range(SYNC_FAILURE_LIMIT):
            mailbox._record_sync_failure('Microsoft refused the sign-in')
        post = mailbox.message_ids.filtered(lambda m: 'could not read this mailbox' in (m.body or ''))[:1]
        self.assertTrue(post)
        self.assertIn(manager.partner_id, post.partner_ids)
        self.assertEqual(mailbox.sync_status, 'failing')
        self.assertTrue(mailbox.sync_enabled)

    def _stopped(self):
        mailbox = self.shared_mailbox
        mailbox.last_sync_date = fields.Datetime.now() - timedelta(days=3)
        mailbox.write({'sync_enabled': False, 'sync_failure_count': SYNC_FAILURE_LIMIT})
        mailbox.invalidate_recordset()
        self.assertTrue(mailbox.can_resume)
        return mailbox

    def test_catch_up_resumes_where_it_stopped(self):
        mailbox = self._stopped()
        cursor = mailbox.last_sync_date
        mailbox.action_resume_catch_up()
        self.assertTrue(mailbox.sync_enabled)
        self.assertEqual(mailbox.last_sync_date, cursor)
        self.assertFalse(mailbox.sync_failure_count)

    def test_only_new_mail_moves_the_cursor_to_now(self):
        mailbox = self._stopped()
        before = fields.Datetime.now()
        mailbox.action_resume_from_now()
        mailbox.invalidate_recordset()
        self.assertTrue(mailbox.sync_enabled)
        self.assertGreaterEqual(mailbox.last_sync_date, before.replace(microsecond=0))
