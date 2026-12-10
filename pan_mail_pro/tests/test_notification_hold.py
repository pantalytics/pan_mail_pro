# -*- coding: utf-8 -*-
"""What waits for the notification mailbox, and what fails on its own (19.0.51.0.0).

A mail is held in the queue under `NOTIFICATION_PENDING_REASON` only while
nothing is ticked: no administrator's mailbox stands in, the one that does
may not send it, or it cannot send yet. A ticked mailbox whose sign-in
expired is configured, so the mail fails with that mailbox's own reason.
The held count is one query on the held reason, and a batch asks which
mailboxes stand in once, not once per mail. Mail that failed for want of a
notification mailbox before 19.0.50.0.0 goes back in the queue by
migration.
"""
import importlib.util
from pathlib import Path
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_mail_pro.models.mail_mail import NOTIFICATION_PENDING_REASON

from .common import MailProTestCase, groups_field

MIGRATION = (Path(__file__).resolve().parent.parent
             / 'migrations' / '19.0.51.0.0' / 'post-migrate.py')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestATickedMailboxFailsOnItsOwn(MailProTestCase):
    """notifications@ is ticked; its owner's sign-in is gone."""

    def invitation(self):
        return self.env['mail.mail'].create({
            'subject': 'Invitation', 'body_html': '<p>Connect your mailbox</p>',
            'email_to': self.other_user.email,
            'recipient_ids': [(6, 0, [self.other_user.partner_id.id])],
        })

    def test_an_expired_ticked_mailbox_is_not_waiting_to_be_configured(self):
        self.disconnect(self.notif_owner)
        mail = self.invitation()
        self.assertFalse(mail._is_awaiting_notification_mailbox())
        mail.send()
        self.assertEqual(mail.state, 'exception')
        self.assertNotEqual(mail.failure_reason, NOTIFICATION_PENDING_REASON)
        self.assertNotIn('Waiting for the Notification mailbox', mail.failure_reason)
        self.assertFalse(self.env['mail.mail']._waiting_for_notification_mailbox_count())


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestHeldMailIsCheap(TransactionCase):
    """Nothing ticked; the administrator's own mailbox stands in (#509)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['pan.mail.domain'].set_domains(['hold.test'])
        Users = cls.env['res.users'].with_context(no_reset_password=True)
        cls.admin = Users.create({
            'name': 'Admin', 'login': 'admin@hold.test', 'email': 'admin@hold.test',
            groups_field(cls.env): [(6, 0, [cls.env.ref('base.group_system').id])],
        })
        cls.colleague = Users.create({
            'name': 'Colleague', 'login': 'colleague@hold.test',
            'email': 'colleague@hold.test', 'notification_type': 'email',
            groups_field(cls.env): [(6, 0, [cls.env.ref('base.group_user').id])],
        })
        cls.env['pan.mail.account'].sudo().create({
            'email': cls.admin.email, 'provider': 'outlook', 'user_id': cls.admin.id,
            'refresh_token': 'fake-refresh', 'access_token': 'fake-access',
        })
        cls.admin_mailbox = cls.env['pan.mail.mailbox'].create({
            'email': 'admin@hold.test', 'provider': 'outlook',
            'owner_user_id': cls.admin.id,
        })
        cls.customer = cls.env['res.partner'].create(
            {'name': 'Customer', 'email': 'customer@elsewhere.test'})
        Mailbox = cls.env['pan.mail.mailbox']
        assert not Mailbox.search_count([('is_notification_mailbox', '=', True)])

    def auto_reply(self):
        return self.env['mail.mail'].create({
            'subject': 'Thank you', 'body_html': '<p>We received it</p>',
            'author_id': False, 'email_from': 'company@hold.test',
            'email_to': 'sender@elsewhere.test',
        })

    def fake_send(self, sends):
        def send_message(client_self, mail_record, mailbox, account, reply_context=None):
            sends.append((mailbox.email, sorted(mail_record.recipient_ids.mapped('email'))))
            return {'success': True, 'message_id': '<m%s@test>' % len(sends), 'thread_id': 'T'}
        return patch.object(type(self.env['microsoft.graph.client']), 'send_message', send_message)

    def test_the_count_is_the_held_reason_and_nothing_else(self):
        """An old failure is the migration's to re-queue, not the count's to
        re-route on every Settings render."""
        Mail = self.env['mail.mail']
        self.auto_reply().send()
        self.auto_reply().write({
            'state': 'exception', 'failure_type': 'mail_from_missing',
            'failure_reason': 'No mailbox to send system email from yet. Connect ...'})
        with patch.object(type(Mail), '_is_awaiting_notification_mailbox',
                          side_effect=AssertionError('routed on a render')):
            self.assertEqual(Mail._waiting_for_notification_mailbox_count(), 1)
            self.assertEqual(self.env['pan.mail.setup'].fallback_holds_mail(), 1)

    def test_a_batch_asks_which_mailbox_stands_in_once(self):
        Mail = self.env['mail.mail']
        mails = self.auto_reply() | self.auto_reply() | self.auto_reply()
        original = type(Mail)._admin_notification_mailbox
        with patch.object(type(Mail), '_admin_notification_mailbox', autospec=True,
                          side_effect=original) as asked:
            mails.send()
        self.assertEqual(asked.call_count, 1)
        self.assertEqual(set(mails.mapped('state')), {'outgoing'})
        self.assertEqual(set(mails.mapped('failure_reason')), {NOTIFICATION_PENDING_REASON})

    def test_a_colleague_addressed_beside_a_customer_waits_with_them(self):
        """People put in To together are one mail (`_one_send_per_recipient`).
        Split apart, the customer's part would stop being system email and
        leave from the author's own mailbox; so the mail waits whole, and
        nothing leaves from the administrator's mailbox."""
        recipients = self.colleague.partner_id | self.customer
        message = self.env['mail.message'].create({
            'model': 'res.partner', 'res_id': self.customer.id,
            'body': '<p>Update</p>', 'message_type': 'comment',
            'author_id': self.admin.partner_id.id,
            'partner_ids': [(6, 0, recipients.ids)],
        })
        mail = self.env['mail.mail'].create({
            'mail_message_id': message.id, 'body_html': '<p>Update</p>',
            'is_notification': True,
            'recipient_ids': [(6, 0, recipients.ids)],
        })
        sends = []
        with self.fake_send(sends):
            mail.send()
        self.assertEqual(sends, [])
        self.assertEqual(mail.state, 'outgoing')
        self.assertEqual(mail.recipient_ids, recipients)
        self.assertEqual(mail.failure_reason, NOTIFICATION_PENDING_REASON)

    def test_an_admin_mailbox_that_cannot_send_yet_holds(self):
        """Nothing ticked is the setup window, whatever stands in."""
        self.env['pan.mail.account'].sudo().search([('user_id', '=', self.admin.id)]).write(
            {'refresh_token_encrypted': False, 'access_token_encrypted': False})
        mail = self.env['mail.mail'].create({
            'subject': 'Invitation', 'body_html': '<p>Welcome</p>',
            'email_to': self.colleague.email,
            'recipient_ids': [(6, 0, [self.colleague.partner_id.id])],
        })
        self.assertTrue(mail._is_awaiting_notification_mailbox())

    # -- the migration ------------------------------------------------------

    def migrate(self):
        spec = importlib.util.spec_from_file_location('pan_mail_pro_mig_19_0_51', MIGRATION)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.env.flush_all()
        module.migrate(self.env.cr, '19.0.50.0.0')
        self.env.invalidate_all()

    def failed(self, reason, **extra):
        mail = self.auto_reply()
        mail.write(dict({'state': 'exception', 'failure_type': 'mail_from_missing',
                         'failure_reason': reason}, **extra))
        return mail

    def test_old_failures_for_want_of_a_mailbox_go_back_in_the_queue(self):
        before_509 = self.failed(
            'No Notification mailbox configured. Go to Settings → Mail Pro and '
            'create the address system emails are sent from.')
        none_yet = self.failed(
            'No mailbox to send system email from yet. Connect your own mailbox '
            'under My Preferences → Mail Pro, or tick Notification Mailbox on one '
            'under Settings → Mail Pro.')
        refused = self.failed(
            'No Notification Mailbox to send this from yet. admin@hold.test sends '
            'system email to colleagues meanwhile, never mail to people outside '
            'the company: tick Notification Mailbox on one under Settings → Mail Pro.')
        # Not for want of a mailbox: a mailbox's own reason, a sender somebody
        # chose, a provider's refusal.
        expired = self.failed('The sign-in of notifications@hold.test has expired.')
        chosen = self.failed('No mailbox to send system email from yet.  ',
                             x_send_from_mailbox_id=self.admin_mailbox.id)
        provider = self.failed('No mailbox to send system email from yet. Connect',
                               failure_type='mail_smtp')
        self.migrate()
        for mail in (before_509, none_yet, refused):
            with self.subTest(reason=mail.failure_reason):
                self.assertEqual(mail.state, 'outgoing')
                self.assertEqual(mail.failure_reason, NOTIFICATION_PENDING_REASON)
                self.assertFalse(mail.failure_type)
        for mail in (expired, chosen, provider):
            with self.subTest(reason=mail.failure_reason):
                self.assertEqual(mail.state, 'exception')
        self.assertEqual(self.env['mail.mail']._waiting_for_notification_mailbox_count(), 3)

    def test_an_old_failure_stays_failed(self):
        """A password reset from weeks ago is not sent right after the upgrade."""
        reason = ('No mailbox to send system email from yet. Connect your own mailbox '
                  'under My Preferences → Mail Pro.')
        recent, old = self.failed(reason), self.failed(reason)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE mail_mail SET create_date = now() - interval '4 days' WHERE id = %s",
            [old.id])
        self.migrate()
        self.assertEqual(recent.state, 'outgoing')
        self.assertEqual(old.state, 'exception')
        self.assertEqual(old.failure_reason, reason)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestTheNotificationTickHidesNoMail(MailProTestCase):
    """sales@ vanished from the Inbox's mailbox list while ticked as the
    notification mailbox, and came back when unticked."""

    def listed(self):
        return {row['email'] for row in self.env['pan.mail.conversation']
                .with_user(self.other_user).inbox_mailboxes()}

    def test_a_ticked_team_mailbox_that_holds_mail_stays_listed(self):
        self.shared_mailbox.write({'owner_user_id': self.notif_owner.id,
                                   'is_notification_mailbox': True})
        self.assertEqual(self.shared_mailbox._owner_rule_type(), 'shared')
        self.assertNotIn(self.shared_mailbox.email, self.listed(), 'nothing in it yet')
        message = self.env['mail.message'].create({
            'model': 'res.partner', 'res_id': self.external_partner.id,
            'body': '<p>Order</p>', 'message_type': 'email',
            'x_mailbox_id': self.shared_mailbox.id,
        })
        self.assertIn(self.shared_mailbox.email, self.listed())
        # And under All mailboxes, which reads the same list.
        reader = self.env['pan.mail.conversation'].with_user(self.other_user)
        everything = self.env['mail.message'].with_user(self.other_user).search(
            reader._base_domain(in_a_mailbox=True))
        self.assertIn(message, everything)
        opened = self.env['mail.message'].with_user(self.other_user).search(
            reader._base_domain(mailbox_id=self.shared_mailbox.id))
        self.assertIn(message, opened, 'and when the mailbox itself is opened')

    def test_the_ticked_team_mailbox_refreshes_its_unread_mirror(self):
        """The list shows it through `_listed_team_notification_mailbox`;
        the read-state refresh asks the same helper, or the team's unread
        counts never move while the mailbox is ticked."""
        self.shared_mailbox.write({'owner_user_id': self.notif_owner.id,
                                   'is_notification_mailbox': True})
        asked = []
        Mailbox = type(self.env['pan.mail.mailbox'])
        with patch.object(Mailbox, 'refresh_read_state',
                          lambda records: asked.extend(records.ids) or 0):
            reader = self.env['pan.mail.conversation'].with_user(self.other_user)
            reader.refresh_read_state(self.shared_mailbox.id)
            self.assertEqual(asked, [self.shared_mailbox.id])
            asked.clear()
            reader.refresh_read_state()
            self.assertIn(self.shared_mailbox.id, asked)
