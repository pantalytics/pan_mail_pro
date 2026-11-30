# -*- coding: utf-8 -*-
"""One mail for the To line, one send per follower (#96), and what happens after a send.

Odoo's own SMTP path sends one message per notified partner, so two customers
following the same lead never see each other's address. The provider clients
read `recipient_ids` straight into one To header, so every follower saw every
other follower. The split happens in `mail.mail.send()` before any client sees
the mail, and this file is what keeps it there.

The second half is the bookkeeping Odoo does after a send and this path did
not: the notification rows turn `sent`, an `auto_delete` mail leaves the
table, and a failure only raises at the person when the send *is* what they
did (the composer), never out of the action it rode along with.
"""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import MailProTestCase


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestOneSendPerRecipient(MailProTestCase):

    def setUp(self):
        super().setUp()
        self.second_partner = self.env['res.partner'].create({
            'name': 'Other Customer', 'email': 'other@elsewhere.example',
        })
        self.sends = []

    def _fake_send(self, success=True):
        sends = self.sends

        def send_message(client_self, mail_record, mailbox, account, reply_context=None):
            sends.append({
                'to': sorted(mail_record.recipient_ids.mapped('email')),
                'email_to': mail_record.email_to or False,
                'email_cc': mail_record.email_cc or False,
                'mail': mail_record,
            })
            if not success:
                return {'success': False, 'error': 'provider said no'}
            return {'success': True, 'message_id': f'<m{len(sends)}@test>',
                    'thread_id': 'T'}
        return patch.object(
            type(self.env['microsoft.graph.client']), 'send_message', send_message)

    def _mail(self, **vals):
        base = {
            'subject': 'Quotation',
            'body_html': '<p>Hello</p>',
            'author_id': self.salesperson.partner_id.id,
            'x_send_from_mailbox_id': self.shared_mailbox.id,
            # The follower mails Odoo creates for a chatter post: the case the
            # split exists for.
            'is_notification': True,
        }
        base.update(vals)
        return self.env['mail.mail'].create(base)

    def test_two_partners_are_two_sends_with_one_address_each(self):
        mail = self._mail(recipient_ids=[(6, 0, [
            self.external_partner.id, self.second_partner.id])])
        with self._fake_send():
            mail.send()
        self.assertEqual(len(self.sends), 2)
        self.assertEqual(
            sorted(send['to'] for send in self.sends),
            [['customer@example.com'], ['other@elsewhere.example']])
        for send in self.sends:
            self.assertEqual(len(send['to']), 1)
            self.assertFalse(send['email_to'])

    def test_the_people_put_in_to_are_one_send_together(self):
        """Two people typed into the composer's To are one mail with both in
        the header, as a mail client sends it. A follower notified on top of
        them still gets a copy of their own."""
        follower = self.env['res.partner'].create({
            'name': 'Follower', 'email': 'follower@elsewhere.example'})
        mail = self._mail(recipient_ids=[(6, 0, [
            self.external_partner.id, self.second_partner.id, follower.id])])
        mail.mail_message_id.partner_ids = self.external_partner | self.second_partner
        with self._fake_send():
            mail.send()
        self.assertEqual(
            sorted(send['to'] for send in self.sends),
            [['customer@example.com', 'other@elsewhere.example'],
             ['follower@elsewhere.example']])

    def _two_groups(self, first, second):
        """The two `mail.mail` rows Odoo makes for one post when its
        recipients fall in two groups (internal user and customer) or two
        languages, with a notification per partner as Odoo writes them."""
        mail = self._mail(recipient_ids=[(6, 0, first.ids)])
        other = self._mail(mail_message_id=mail.mail_message_id.id,
                           recipient_ids=[(6, 0, second.ids)])
        for row, partners in ((mail, first), (other, second)):
            for partner in partners:
                self.env['mail.notification'].sudo().create({
                    'mail_message_id': mail.mail_message_id.id,
                    'res_partner_id': partner.id,
                    'notification_type': 'email',
                    'notification_status': 'ready',
                    'mail_mail_id': row.id,
                })
        return mail, other

    def test_a_colleague_and_a_customer_in_to_are_one_send(self):
        """Odoo makes one mail per recipient group; the person wrote one.
        The customer's row carries it, and the emptied row is gone."""
        colleague = self.other_user.partner_id
        internal, customer = self._two_groups(colleague, self.external_partner)
        message = internal.mail_message_id
        message.partner_ids = colleague | self.external_partner
        with self._fake_send():
            (internal | customer).send()
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.sends[0]['to'], ['customer@example.com', 'other@test.local'])
        self.assertEqual(self.sends[0]['mail'], customer)
        self.assertFalse(internal.exists())
        notifications = self.env['mail.notification'].sudo().search([
            ('mail_message_id', '=', message.id)])
        self.assertEqual(len(notifications), 2)
        self.assertEqual(set(notifications.mapped('notification_status')), {'sent'})

    def test_followers_in_either_group_still_go_alone(self):
        """The addressees of both rows meet on one mail; a follower on
        either row keeps a copy of their own and sees nobody else."""
        colleague = self.other_user.partner_id
        follower = self.env['res.partner'].create({
            'name': 'Follower', 'email': 'follower@elsewhere.example'})
        internal, customer = self._two_groups(
            colleague | self.inbox_user.partner_id, self.external_partner | follower)
        internal.mail_message_id.partner_ids = colleague | self.external_partner
        with self._fake_send():
            (internal | customer).send()
        self.assertEqual(
            sorted(send['to'] for send in self.sends),
            [['customer@example.com', 'other@test.local'],
             ['follower@elsewhere.example'],
             ['inbox@test.local']])

    def test_without_a_chosen_sender_the_groups_are_left_alone(self):
        """A colleague on a mail nobody chose a sender for sends it from
        notifications@; merging would take the customer's copy there too."""
        colleague = self.other_user.partner_id
        internal, customer = self._two_groups(colleague, self.external_partner)
        (internal | customer).write({'x_send_from_mailbox_id': False})
        internal.mail_message_id.partner_ids = colleague | self.external_partner
        merged = (internal | customer)._one_mail_for_the_addressees()
        self.assertEqual(merged, internal | customer)
        self.assertEqual(customer.recipient_ids, self.external_partner)

    def test_typed_addresses_stay_together_and_partners_go_alone(self):
        """As core: `email_to` is one message, with the Cc once; every
        partner is a message of its own."""
        mail = self._mail(email_to='a@typed.example, b@typed.example',
                          email_cc='cc@typed.example',
                          recipient_ids=[(6, 0, [self.external_partner.id])])
        with self._fake_send():
            mail.send()
        self.assertEqual(len(self.sends), 2)
        typed = [s for s in self.sends if s['email_to']][0]
        partner = [s for s in self.sends if not s['email_to']][0]
        self.assertEqual(typed['to'], [])
        self.assertEqual(typed['email_cc'], 'cc@typed.example')
        self.assertEqual(partner['to'], ['customer@example.com'])
        self.assertFalse(partner['email_cc'])

    def test_a_mail_that_is_not_a_notification_is_not_split(self):
        """A template's mail owns its message: deleting one copy after the
        send would cascade the message and every sibling with it. It keeps
        its one To header, as before, and is deleted whole."""
        mail = self._mail(is_notification=False, auto_delete=True, recipient_ids=[(6, 0, [
            self.external_partner.id, self.second_partner.id])])
        with self._fake_send():
            mail.send()
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.sends[0]['to'], ['customer@example.com', 'other@elsewhere.example'])
        self.assertFalse(mail.exists())

    def test_one_partner_is_one_send_untouched(self):
        mail = self._mail(recipient_ids=[(6, 0, [self.external_partner.id])])
        with self._fake_send():
            mail.send()
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.sends[0]['mail'], mail)

    def test_the_inbox_to_line_still_names_everybody(self):
        mail = self._mail(recipient_ids=[(6, 0, [
            self.external_partner.id, self.second_partner.id])])
        message = mail.mail_message_id
        with self._fake_send():
            mail.send()
        self.assertEqual(
            sorted(message.x_email_to.split(', ')),
            ['customer@example.com', 'other@elsewhere.example'])

    def test_the_notification_moves_with_its_partner(self):
        mail = self._mail(is_notification=True, recipient_ids=[(6, 0, [
            self.external_partner.id, self.second_partner.id])])
        Notification = self.env['mail.notification'].sudo()
        for partner in (self.external_partner, self.second_partner):
            Notification.create({
                'mail_message_id': mail.mail_message_id.id,
                'res_partner_id': partner.id,
                'notification_type': 'email',
                'notification_status': 'ready',
                'mail_mail_id': mail.id,
            })
        with self._fake_send():
            mail.send()
        notifications = Notification.search([
            ('mail_message_id', '=', mail.mail_message_id.id)])
        self.assertEqual(len(notifications), 2)
        self.assertEqual(set(notifications.mapped('notification_status')), {'sent'})


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestAfterTheSend(MailProTestCase):

    def _mail(self, **vals):
        base = {
            'subject': 'Note',
            'body_html': '<p>Hello</p>',
            'author_id': self.salesperson.partner_id.id,
            'x_send_from_mailbox_id': self.shared_mailbox.id,
            'recipient_ids': [(6, 0, [self.external_partner.id])],
        }
        base.update(vals)
        return self.env['mail.mail'].create(base)

    @staticmethod
    def _send_ok(client_self, mail_record, mailbox, account, reply_context=None):
        return {'success': True, 'message_id': '<sent@test>', 'thread_id': 'T'}

    @staticmethod
    def _send_fail(client_self, mail_record, mailbox, account, reply_context=None):
        return {'success': False, 'error': 'provider said no'}

    def test_an_auto_delete_mail_leaves_the_table_like_after_smtp(self):
        mail = self._mail(auto_delete=True)
        kept = self._mail(auto_delete=False)
        with patch.object(type(self.env['microsoft.graph.client']), 'send_message', self._send_ok):
            (mail | kept).send()
        self.assertFalse(mail.exists())
        self.assertEqual(kept.state, 'sent')

    def test_the_notification_row_says_sent(self):
        """The row that outlives the mail must not keep saying pending."""
        mail = self._mail(is_notification=True)
        notification = self.env['mail.notification'].sudo().create({
            'mail_message_id': mail.mail_message_id.id,
            'res_partner_id': self.external_partner.id,
            'notification_type': 'email',
            'notification_status': 'ready',
            'mail_mail_id': mail.id,
        })
        with patch.object(type(self.env['microsoft.graph.client']), 'send_message', self._send_ok):
            mail.send()
        self.assertEqual(notification.notification_status, 'sent')

    def test_a_failure_riding_along_with_another_action_does_not_raise(self):
        """Creating a user, posting a note, changing a stage: the mail is a side
        effect. Its failure stays on the mail and in the chatter and never
        unwinds the thing the person actually did."""
        mail = self._mail()
        with patch.object(type(self.env['microsoft.graph.client']), 'send_message', self._send_fail):
            mail.send()  # no raise
        self.assertEqual(mail.state, 'exception')
        self.assertIn('provider said no', mail.failure_reason)

    def test_the_composers_own_send_raises_at_the_person(self):
        mail = self._mail()
        with patch.object(type(self.env['microsoft.graph.client']), 'send_message', self._send_fail), \
                self.assertRaisesRegex(UserError, 'provider said no'):
            mail.with_context(pan_mail_interactive_send=True).send()

    def test_a_throttled_send_waits_instead_of_failing(self):
        """A Retry-After too long to sleep is a pause, not a failure: the mail
        stays outgoing with a scheduled date the queue honours."""
        from odoo.addons.pan_mail_pro.models.mail_provider_client import ERROR_THROTTLED

        def throttled(client_self, mail_record, mailbox, account, reply_context=None):
            return {'success': False, 'error': 'Microsoft asked to wait 120 seconds',
                    'error_code': ERROR_THROTTLED, 'retry_after': 120}
        mail = self._mail()
        before = fields.Datetime.now()
        with patch.object(type(self.env['microsoft.graph.client']), 'send_message', throttled):
            mail.with_context(pan_mail_interactive_send=True).send()  # no raise either
        self.assertEqual(mail.state, 'outgoing')
        self.assertIn('asked to wait', mail.failure_reason)
        self.assertGreater(mail.scheduled_date, before + timedelta(seconds=60))

    @staticmethod
    def _send_unavailable(client_self, mail_record, mailbox, account, reply_context=None):
        from odoo.addons.pan_mail_pro.models.mail_provider_client import ERROR_UNAVAILABLE
        return {'success': False, 'error': '502 Server Error: Bad Gateway',
                'error_code': ERROR_UNAVAILABLE}

    def test_a_provider_outage_waits_on_the_queue(self):
        """A fresh mail that met an outage stays outgoing, five minutes out,
        and its author sees no failure yet."""
        mail = self._mail()
        before = fields.Datetime.now()
        with patch.object(type(self.env['microsoft.graph.client']), 'send_message',
                          self._send_unavailable):
            mail.with_context(pan_mail_interactive_send=True).send()  # no raise
        self.assertEqual(mail.state, 'outgoing')
        self.assertIn('Bad Gateway', mail.failure_reason)
        self.assertGreaterEqual(mail.scheduled_date, before + timedelta(minutes=5))
        self.assertLessEqual(mail.scheduled_date, fields.Datetime.now() + timedelta(minutes=5))

    def test_the_wait_grows_with_the_mails_age(self):
        mail = self._mail()
        self.env.cr.execute("UPDATE mail_mail SET create_date = now() at time zone 'UTC' "
                            "- interval '30 minutes' WHERE id = %s", (mail.id,))
        mail.invalidate_recordset(['create_date'])
        before = fields.Datetime.now()
        with patch.object(type(self.env['microsoft.graph.client']), 'send_message',
                          self._send_unavailable):
            mail.send()
        self.assertEqual(mail.state, 'outgoing')
        self.assertGreaterEqual(mail.scheduled_date, before + timedelta(minutes=29))

    def test_an_outage_longer_than_the_limit_fails_the_mail(self):
        """After four hours the author has to know: red envelope, Retry."""
        mail = self._mail()
        self.env.cr.execute("UPDATE mail_mail SET create_date = now() at time zone 'UTC' "
                            "- interval '5 hours' WHERE id = %s", (mail.id,))
        mail.invalidate_recordset(['create_date'])
        with patch.object(type(self.env['microsoft.graph.client']), 'send_message',
                          self._send_unavailable):
            mail.send()
        self.assertEqual(mail.state, 'exception')
        self.assertIn('unavailable for 4 hours', mail.failure_reason)

    def test_a_caller_who_asks_for_the_exception_gets_odoos_own(self):
        """auth_signup sends the invitation with raise_exception=True and
        catches MailDeliveryException, creating the user anyway. A UserError
        here killed the user along with the mail."""
        from odoo.addons.base.models.ir_mail_server import MailDeliveryException
        mail = self._mail()
        with patch.object(type(self.env['microsoft.graph.client']), 'send_message', self._send_fail), \
                self.assertRaises(MailDeliveryException):
            mail.send(raise_exception=True)

    def test_a_transport_error_the_client_caught_reads_as_a_sentence_too(self):
        """The Graph client catches requests' exceptions itself and hands back
        their text; the dialog and the failure reason must not show the pool
        dump either way."""
        def caught(client_self, mail_record, mailbox, account, reply_context=None):
            return {'success': False, 'error': (
                "HTTPSConnectionPool(host='graph.microsoft.com', port=443): Max retries "
                "exceeded with url: /v1.0/users/x/messages (Caused by SSLError("
                "SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] ...')))")}
        mail = self._mail()
        with patch.object(type(self.env['microsoft.graph.client']), 'send_message', caught):
            mail.send()
        self.assertIn('certificate check failed', mail.failure_reason)
        self.assertNotIn('SSLCertVerificationError', mail.failure_reason.split('(')[0])

    def test_a_transport_error_reads_as_a_sentence(self):
        import requests

        def boom(client_self, mail_record, mailbox, account, reply_context=None):
            raise requests.exceptions.SSLError(
                "HTTPSConnectionPool(host='graph.microsoft.com', port=443): Max retries "
                "exceeded\n[SSL: CERTIFICATE_VERIFY_FAILED]")
        mail = self._mail()
        with patch.object(type(self.env['microsoft.graph.client']), 'send_message', boom):
            mail.send()
        self.assertIn('certificate check failed', mail.failure_reason)
        self.assertNotIn('CERTIFICATE_VERIFY_FAILED', mail.failure_reason)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestAcceptedStaysSent(MailProTestCase):
    """Once the provider accepted a mail, nothing after it may make it look
    unsent (#279). At Emovr the chatter write after the send raised an
    AccessError, the transaction rolled back, the mail was `outgoing` again
    and the next queue run mailed the customer a second copy."""

    def setUp(self):
        super().setUp()
        self.calls = 0

        def send_message(client_self, mail_record, mailbox, account, reply_context=None):
            self.calls += 1
            return {'success': True, 'message_id': '<accepted@test>', 'thread_id': 'T'}
        self.startPatcher(patch.object(
            type(self.env['microsoft.graph.client']), 'send_message', send_message))

    def _mail(self):
        message = self.env['mail.message'].create({
            'model': 'res.partner',
            'res_id': self.external_partner.id,
            'message_type': 'email',
            'subject': 'Quotation',
            'author_id': self.salesperson.partner_id.id,
        })
        return self.env['mail.mail'].create({
            'mail_message_id': message.id,
            'body_html': '<p>Hello</p>',
            'x_send_from_mailbox_id': self.shared_mailbox.id,
            'recipient_ids': [(6, 0, [self.external_partner.id])],
            'auto_delete': False,
        })

    def _send_then_queue_twice(self, mail):
        mail.send()
        self.env['mail.mail'].process_email_queue(email_ids=mail.ids)
        self.env['mail.mail'].process_email_queue(email_ids=mail.ids)

    def _assert_sent_once(self, mail):
        self.assertEqual(mail.state, 'sent')
        self.assertEqual(self.calls, 1)
        self.assertTrue(self.env['pan.mail.error'].search_count(
            [('code', '=', 'outgoing.after_send_failed')]))

    def test_an_access_error_after_the_send_leaves_it_sent(self):
        Message = type(self.env['mail.message'])
        original = Message.write

        def write(records, vals):
            if 'x_direction' in vals:
                raise AccessError("You are not allowed to modify 'Message' records.")
            return original(records, vals)
        mail = self._mail()
        with patch.object(Message, 'write', write):
            self._send_then_queue_twice(mail)
        self._assert_sent_once(mail)

    def test_any_error_after_the_send_leaves_it_sent(self):
        mail = self._mail()
        with patch.object(type(mail), '_index_sent_message',
                          side_effect=RuntimeError('index went away')):
            self._send_then_queue_twice(mail)
        self._assert_sent_once(mail)

    def test_the_lens_is_written_as_the_system(self):
        """A sender who may not write the message they posted still gets the
        outgoing stamp on it: the bookkeeping runs as the system."""
        mail = self._mail()
        mail.with_user(self.salesperson).sudo(False).send()
        self.assertEqual(mail.state, 'sent')
        self.assertEqual(mail.mail_message_id.x_direction, 'outgoing')
        self.assertFalse(self.env['pan.mail.error'].search_count(
            [('code', '=', 'outgoing.after_send_failed')]))
