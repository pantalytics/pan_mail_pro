# -*- coding: utf-8 -*-
"""A mail that did not go out: where it shows, how it is sent again, and when
its issue is over.

Its issue closed when any other mail left the same mailbox, while it was
still unsent; every retry added a row; and the texts pointed at a resend the
chatter does not have (explored 15 Dec). The issue belongs to the mail now.
"""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields, modules
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from ..models.mail_mail import AFTER_COMMIT, INTERACTIVE_SEND, retry_hint
from ..models.mail_provider_client import ERROR_ACCESS_DENIED
from .common import MailProTestCase

MAIL_LOG = 'odoo.addons.pan_mail_pro.models.mail_mail'


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestFailedMail(MailProTestCase):

    def setUp(self):
        super().setUp()
        self.Error = self.env['pan.mail.error'].sudo()
        self.client = type(self.env['microsoft.graph.client'])

    def _mail(self, **vals):
        message = self.env['mail.message'].create({
            'model': 'res.partner', 'res_id': self.external_partner.id,
            'message_type': 'comment', 'subject': 'Offerte', 'body': '<p>x</p>',
            'author_id': self.salesperson.partner_id.id})
        mail = self.env['mail.mail'].create(dict({
            'mail_message_id': message.id, 'body_html': '<p>x</p>', 'is_notification': True,
            'x_send_from_mailbox_id': self.shared_mailbox.id, 'auto_delete': False,
            'recipient_ids': [(6, 0, [self.external_partner.id])]}, **vals))
        self.env['mail.notification'].sudo().create({
            'mail_message_id': message.id, 'mail_mail_id': mail.id,
            'author_id': message.author_id.id,
            'res_partner_id': self.external_partner.id, 'notification_type': 'email',
            'notification_status': 'ready'})
        return mail

    def _send(self, mails, error=None, code=None):
        def answer(client, mail_record, mailbox, account, reply_context=None):
            if error:
                return {'success': False, 'error': error, 'error_code': code}
            return {'success': True, 'message_id': '<sent@test>', 'thread_id': 'T'}
        with patch.object(self.client, 'send_message', answer), mute_logger(MAIL_LOG):
            mails.send()

    def _issues(self, mail):
        return self.Error.search([('mail_ref', '=', mail.id)])

    # ------------------------------------------------------- until it is sent

    def test_another_mail_going_out_does_not_close_it(self):
        failed = self._mail()
        self._send(failed, error='mailbox is full')
        self._send(self._mail())
        self.assertEqual(self._issues(failed).state, 'open')
        self.assertEqual(failed.state, 'exception')

    def test_a_retry_that_gets_through_closes_it_and_the_envelope(self):
        mail = self._mail()
        notification = mail.mail_message_id.notification_ids
        self._send(mail, error='mailbox is full')
        self.assertEqual(notification.notification_status, 'exception')
        self.assertEqual(notification.failure_reason, 'mailbox is full')
        Trigger = self.env['ir.cron.trigger'].sudo()
        queue = [('cron_id', '=', self.env.ref('mail.ir_cron_mail_scheduler_action').id)]
        before = Trigger.search_count(queue)
        mail.action_retry()
        self.assertEqual(mail.state, 'outgoing')
        self.assertEqual(Trigger.search_count(queue), before + 1, 'the queue runs now')
        self.assertEqual(self._issues(mail).state, 'open', 'a retry is not a send')
        with patch.object(type(self.env['mail.message']), '_notify_message_notification_update',
                          autospec=True) as told:
            self._send(mail)
        self.assertEqual(mail.state, 'sent')
        self.assertEqual(notification.notification_status, 'sent')
        self.assertEqual(told.call_args.args[0], mail.mail_message_id)
        self.assertEqual(self._issues(mail).state, 'resolved')

    def test_a_cancelled_mail_closes_it(self):
        mail = self._mail()
        self._send(mail, error='mailbox is full')
        mail.cancel()
        self.assertEqual(self._issues(mail).state, 'resolved')

    def test_the_author_dismissing_it_closes_it(self):
        """The bell menu's own cancel: the mail stays failed, on purpose."""
        mail = self._mail()
        self._send(mail, error='mailbox is full')
        self.env.flush_all()  # Odoo reads the rows with SQL
        self.env['res.partner'].with_user(self.salesperson).notify_cancel_by_type('email')
        self.assertEqual(mail.mail_message_id.notification_ids.notification_status, 'canceled')
        self.assertEqual(self._issues(mail).state, 'resolved')

    def test_a_mail_that_is_no_longer_there_does_not_stay_open(self):
        """The issue commits on its own, so a rolled-back send leaves one
        about a mail that never existed."""
        mail = self._mail()
        self.Error._record('outgoing.send_failed', mailbox=self.shared_mailbox, detail='x',
                           mail=mail)
        row = self._issues(mail)
        row.mail_ref = 2 ** 31 - 1
        self._send(self._mail())
        self.assertEqual(row.state, 'resolved')

    def test_a_week_does_not_settle_a_mail_that_is_still_unsent(self):
        mail = self._mail()
        self._send(mail, error='mailbox is full')
        row = self._issues(mail)
        self.env.cr.execute("UPDATE pan_mail_error SET create_date = create_date "
                            "- interval '8 days' WHERE id = %s", (row.id,))
        row.invalidate_recordset()
        self.Error._gc_settle_issues()
        self.assertEqual(row.state, 'open')
        mail.unlink()
        self.Error._gc_settle_issues()
        self.assertEqual(row.state, 'resolved')

    # ---------------------------------------------------- one issue, not many

    def test_the_same_failure_again_is_the_same_issue(self):
        mail = self._mail()
        self._send(mail, error='mailbox is full (request 1)')
        since = fields.Datetime.now() - timedelta(hours=1)
        counted = {c['code']: c['count'] for c in self.Error.codes_since(since)}
        self._send(mail, error='mailbox is full (request 2)')
        self._send(mail, error='mailbox is full (request 3)')
        row = self._issues(mail)
        self.assertEqual(len(row), 1)
        self.assertIn('request 3', row.message)
        self.assertEqual({c['code']: c['count'] for c in self.Error.codes_since(since)}, counted)

    def test_a_retry_days_later_is_counted_that_day(self):
        mail = self._mail()
        self._send(mail, error='mailbox is full')
        old = self._issues(mail)
        self.env.cr.execute("UPDATE pan_mail_error SET create_date = create_date "
                            "- interval '2 days' WHERE id = %s", (old.id,))
        old.invalidate_recordset()
        self._send(mail, error='mailbox is full')
        self.assertEqual(old.state, 'resolved')
        self.assertEqual((self._issues(mail) - old).state, 'open')

    # ---------------------------------------------------------- what it says

    def test_a_refused_sender_is_named(self):
        mail = self._mail()
        self._send(mail, error='no Send As', code=ERROR_ACCESS_DENIED)
        row = self._issues(mail)
        self.assertEqual(row.code, 'access.send_denied')
        self.assertIn('sales@company.test', row.problem)
        self.assertIn(self.shared_mailbox.email, row.problem)
        # The hourly check reading the mailbox fine says nothing about it.
        self.env['pan.mail.sync.run']._start(self.shared_mailbox, kind='access_check')._finish()
        self.assertEqual(row.state, 'open')

    def test_the_texts_name_the_retry_that_exists(self):
        menu = self.env.ref('mail.menu_mail_mail')
        path = menu.complete_name.replace('/', ' → ')
        self.assertIn(path, retry_hint(self.env))
        with mute_logger(MAIL_LOG):
            reason = self.env['mail.mail']._readable_reason(TimeoutError('timed out'))
        self.assertIn(retry_hint(self.env), reason)

    # ------------------------------------------------------- told and recorded

    def test_the_failure_is_kept_before_the_person_is_told(self):
        """A chatter post sends on a cursor of its own after the commit. The
        raise used to roll the failure back there: no envelope, and the queue
        sent the mail again up to an hour after "not sent"."""
        mail = self._mail()
        order = []
        with patch.object(type(mail), '_keep_failures', lambda self: order.append(self.state)), \
                self.assertRaises(UserError):
            self._send(mail.with_context(**{INTERACTIVE_SEND: True}), error='no')
        self.assertEqual(order, ['exception'])
        with patch.object(self.env.cr, 'commit') as commit, \
                patch.object(modules.module, 'current_test', None):
            mail._keep_failures()
            commit.assert_not_called()
            mail.with_context(**{AFTER_COMMIT: True})._keep_failures()
            commit.assert_called_once()

    def test_a_chatter_post_sends_after_the_commit(self):
        seen = []
        with patch.object(type(self.env['mail.mail']), 'send',
                          lambda self, **kw: seen.append(self.env.context.get(AFTER_COMMIT))):
            self._mail().send_after_commit()
        self.assertEqual(seen, [True])

    def test_resend_on_18_keeps_the_sender(self):
        if 'mail.resend.message' not in self.env:
            self.skipTest('Odoo 19 has no resend wizard')
        mail = self._mail()
        self._send(mail, error='mailbox is full')
        wizard = self.env['mail.resend.message'].with_context(
            mail_message_to_resend=mail.mail_message_id.id).create({})
        with patch.object(self.client, 'send_message',
                          lambda *a, **k: {'success': True, 'message_id': '<s@t>'}):
            wizard.resend_mail_action()
        self.assertEqual(mail.mail_message_id.x_mailbox_id, self.shared_mailbox)
        self.assertEqual(self._issues(mail).state, 'resolved')
