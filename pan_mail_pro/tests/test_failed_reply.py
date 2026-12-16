# -*- coding: utf-8 -*-
"""A reply that did not go out, where the person who wrote it looks (#189).

Two halves. The Inbox's Mail tab lists the failed reply, as a mail and as
not sent (and a queued one as sending): a failed send never gets `x_direction`, which is what the tab
used to ask for, so the person who pressed Send saw the error once and then
nothing. And the red envelope in the chatter says something a person can
act on: `_fail()` gives the notification the closest of Odoo's own failure
types instead of `unknown` ("(Exception)"), and the store carries the
sentence in `failure_reason` to the popover.
"""
from datetime import timedelta

from odoo.addons.mail.models.mail_notification import MailNotification as OdooNotification
from odoo.addons.mail.tools.discuss import Store
from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_mail_pro.models.mail_mail import FAILURE_TYPES


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestFailedReply(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['pan.mail.domain'].set_domains(['company.test'])
        cls.Conversation = cls.env['pan.mail.conversation']
        cls.customer = cls.env['res.partner'].create({
            'name': 'Vandermolen Techniek', 'email': 'bart@vandermolen.test',
        })
        cls.mailbox = cls.env['pan.mail.mailbox'].create({
            'email': 'sales@company.test', 'provider': 'imap', 'mailbox_type': 'shared',
        })
        cls.lead = cls.env['crm.lead'].create({
            'name': 'Asafdichtingen', 'partner_id': cls.customer.id,
        })
        # The customer's mail the reply answers.
        cls.env['mail.message'].create({
            'model': 'crm.lead', 'res_id': cls.lead.id, 'message_type': 'email',
            'subject': 'Offerte', 'body': '<p>Kunnen jullie de levertijd bevestigen?</p>',
            'author_id': cls.customer.id, 'email_from': cls.customer.email,
            'x_direction': 'incoming', 'x_mailbox_id': cls.mailbox.id,
        })

    def _reply(self, is_internal=False):
        """A chatter post with the `mail.mail` and notification behind it,
        the way `message_post` leaves them before the send."""
        message = self.env['mail.message'].create({
            'model': 'crm.lead', 'res_id': self.lead.id, 'message_type': 'comment',
            'is_internal': is_internal, 'reply_to': False,
            'subject': 'Re: Offerte', 'body': '<p>De levertijd is drie weken.</p>',
            'x_mailbox_id': self.mailbox.id,
        })
        mail = self.env['mail.mail'].create({
            'mail_message_id': message.id, 'is_notification': True,
            'auto_delete': True, 'body_html': message.body,
            'recipient_ids': [(4, self.customer.id)],
        })
        notification = self.env['mail.notification'].create({
            'mail_message_id': message.id, 'mail_mail_id': mail.id,
            'res_partner_id': self.customer.id, 'notification_type': 'email',
            'notification_status': 'ready',
        })
        return message, mail, notification

    REASON = ('The mail provider could not be reached from this server. The mail '
              'was not sent.')

    # ------------------------------------------------------------- the Mail tab

    def test_a_failed_reply_is_in_the_mail_tab_and_says_so(self):
        message, mail, _notification = self._reply()
        mail._fail(self.REASON)
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        rows = {row['id']: row for row in thread['messages']}
        self.assertIn(message.id, rows, 'the failed reply is not in the Mail tab')
        self.assertEqual(rows[message.id]['kind'], 'mail')
        self.assertEqual(rows[message.id]['failure'], self.REASON)
        others = [row['failure'] for row in thread['messages'] if row['id'] != message.id]
        self.assertEqual(others, [''], 'a mail that went out says nothing')

    def test_a_reply_waiting_to_go_out_is_in_the_tab_as_sending(self):
        """Not failed, not sent: queued, or retried while the provider is
        out of reach. It is the mail its author looks for right after Send;
        left out (and labelled an internal note on the other tab) it got
        sent a second time."""
        message, _mail, _notification = self._reply()
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        rows = {row['id']: row for row in thread['messages']}
        self.assertIn(message.id, rows, 'the queued reply is not in the Mail tab')
        self.assertEqual(rows[message.id]['kind'], 'mail')
        self.assertTrue(rows[message.id]['sending'])
        self.assertEqual(rows[message.id]['failure'], '')
        everything = self.Conversation.read_conversation(
            'crm.lead', self.lead.id, scope='all')
        kinds = {row['id']: row['kind'] for row in everything['messages']}
        self.assertEqual(kinds[message.id], 'mail', 'a queued reply is not a note')

    def test_a_reply_held_for_another_try_says_why_in_plain_words(self):
        """The provider out of reach: the mail waits up to hours. The row
        carries why, readable, so the badge is not a Sending that never
        moves; the raw connection pool text is not what it leads with."""
        message, mail, _notification = self._reply()
        raw = ("HTTPSConnectionPool(host='graph.microsoft.com', port=443): Max retries "
               "exceeded with url: /v1.0/me (Caused by SSLError(SSLCertVerificationError()))")
        mail._keep_for_later(raw, timedelta(minutes=5))
        self.assertTrue(mail.failure_reason.startswith('The mail provider could not be reached'))
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        row = {row['id']: row for row in thread['messages']}[message.id]
        self.assertTrue(row['sending'])
        self.assertEqual(row['waiting'], mail.failure_reason)
        self.assertEqual(row['failure'], '')

    def test_a_queued_reply_is_not_in_sent_until_it_left(self):
        _message, _mail, _notification = self._reply()
        rows = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, folder='sent')
        self.assertEqual(rows, [])

    def test_a_reply_that_went_out_is_no_longer_sending(self):
        message, _mail, notification = self._reply()
        notification.notification_status = 'sent'
        message.x_direction = 'outgoing'
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        rows = {row['id']: row for row in thread['messages']}
        self.assertFalse(rows[message.id]['sending'])

    def test_a_queued_note_is_still_not_correspondence(self):
        message, _mail, _notification = self._reply(is_internal=True)
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        self.assertNotIn(message.id, [row['id'] for row in thread['messages']])

    def test_a_failed_reply_is_not_in_sent(self):
        """Sent is what left; a failed reply did not."""
        _message, mail, _notification = self._reply()
        mail._fail(self.REASON)
        rows = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, folder='sent')
        self.assertEqual(rows, [])

    def test_a_note_whose_notification_failed_is_still_not_correspondence(self):
        message, mail, _notification = self._reply(is_internal=True)
        mail._fail(self.REASON)
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        self.assertNotIn(message.id, [row['id'] for row in thread['messages']])

    # ------------------------------------------------------------ the envelope

    def test_the_envelope_gets_a_type_odoo_can_name(self):
        expected = {
            'outgoing.send_failed': 'mail_smtp',
            'outgoing.no_route': 'mail_from_missing',
            'access.send_denied': 'mail_from_invalid',
        }
        for code, failure_type in expected.items():
            with self.subTest(code=code):
                _message, mail, notification = self._reply()
                mail._fail(self.REASON, code=code)
                self.assertEqual(notification.notification_status, 'exception')
                self.assertEqual(notification.failure_type, failure_type)
                self.assertEqual(notification.failure_reason, self.REASON)
                self.assertEqual(mail.failure_type, failure_type)
                self.assertTrue(mail.exists(), 'the mail and its retry are kept')

    def test_no_failure_type_deletes_the_mail(self):
        """Odoo unlinks an auto_delete mail on the two address types, and
        the retry with it."""
        self.assertFalse(set(FAILURE_TYPES.values())
                         & {'mail_email_invalid', 'mail_email_missing', 'unknown'})

    def test_the_store_carries_the_reason_on_a_failed_row_only(self):
        message, mail, notification = self._reply()
        other, _other_mail, delivered = self._reply()
        delivered.notification_status = 'sent'
        mail._fail(self.REASON)
        if hasattr(OdooNotification, '_store_notification_fields'):  # 20
            store = Store()
            store.add(message | other, '_store_notification_fields')
            rows = {row['id']: row for row in store.as_dict()['mail.notification']}
            self.assertEqual(rows[notification.id]['failure_reason'], self.REASON)
            self.assertNotIn('failure_reason', rows[delivered.id])
            return
        if not hasattr(OdooNotification, '_to_store_defaults'):
            self.skipTest("18 opens its own Resend behind the envelope")
        fields = notification._to_store_defaults(None)
        attrs = [field for field in fields
                 if getattr(field, 'field_name', None) == 'failure_reason']
        self.assertEqual(len(attrs), 1)
        self.assertTrue(attrs[0].predicate(notification))
        self.assertFalse(attrs[0].predicate(delivered))
