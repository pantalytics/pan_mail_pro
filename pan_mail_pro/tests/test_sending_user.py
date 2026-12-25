# -*- coding: utf-8 -*-
"""Whose mailbox a mail leaves from is decided by who made it.

`author_id` is an argument of `message_post`, so it says who a message is
attributed to and nothing about who posted it. `mail.message.create_uid` is
the user who really did, through `sudo()` as well. These tests post through
the chatter, as a client does, and ask the route.
"""
from datetime import timedelta

from odoo import fields
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.pan_mail_pro.models.mail_mail import RoutingError

from .common import MailProTestCase, groups_field

MAIL_LOG = 'odoo.addons.pan_mail_pro.models.mail_mail'


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSendingUser(MailProTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Enough to post on a contact.
        cls.other_user.write({groups_field(cls.env): [
            (4, cls.env.ref('base.group_partner_manager').id)]})
        cls.other_mailbox = cls.env['pan.mail.mailbox'].create({
            'email': cls.other_user.login, 'owner_user_id': cls.other_user.id})
        cls.other_user.x_default_mailbox_id = cls.other_mailbox
        cls.salesperson.x_default_mailbox_id = cls.personal_mailbox

    def _post(self, user, sudo=False, context=None, **kwargs):
        """A chatter post to the customer as `user`, left in the queue."""
        record = self.external_partner.with_user(user).with_context(
            mail_notify_force_send=False, **(context or {}))
        if sudo:
            record = record.sudo()
        message = record.message_post(
            body='Hello', message_type='comment', subtype_xmlid='mail.mt_comment',
            partner_ids=self.external_partner.ids, **kwargs)
        return message.sudo().with_user(self.env.user)

    def _mail_of(self, message):
        mail = self.env['mail.mail'].sudo().search([
            ('mail_message_id', '=', message.id),
            ('recipient_ids', 'in', self.external_partner.ids)])
        self.assertEqual(len(mail), 1)
        return mail

    # -- nobody chose a mailbox -------------------------------------------- #

    def test_a_post_in_a_colleagues_name_leaves_from_the_posters_mailbox(self):
        mail = self._mail_of(self._post(
            self.other_user, author_id=self.salesperson.partner_id.id))
        self.assertEqual(mail.author_id, self.salesperson.partner_id)
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.other_mailbox)
        self.assertEqual(account.user_id, self.other_user)

    def test_a_poster_without_a_mailbox_does_not_borrow_one(self):
        self.other_user.x_default_mailbox_id = False
        self.other_mailbox.active = False
        mail = self._mail_of(self._post(
            self.other_user, author_id=self.salesperson.partner_id.id))
        with self.assertRaises(RoutingError) as ctx:
            mail._resolve_route()
        self.assertIn(self.other_user.name, str(ctx.exception))

    def test_a_post_scheduled_for_later_is_still_the_posters(self):
        """The cron makes that `mail.mail`, the poster made the message."""
        message = self._post(
            self.other_user, author_id=self.salesperson.partner_id.id,
            scheduled_date=fields.Datetime.now() + timedelta(days=1))
        schedule = self.env['mail.message.schedule'].sudo().search(
            [('mail_message_id', '=', message.id)])
        self.assertTrue(schedule)
        schedule.with_context(mail_notify_force_send=False)._send_notifications()
        mail = self._mail_of(message)
        self.assertNotEqual(mail.create_uid, self.other_user)
        self.assertEqual(mail._resolve_route()[0], self.other_mailbox)

    def test_a_portal_post_in_an_employees_name_is_system_mail(self):
        mail = self._mail_of(self._post(
            self.portal_user, sudo=True, author_id=self.salesperson.partner_id.id))
        self.assertEqual(mail._resolve_route()[0], self.notification_mailbox)

    def test_your_own_post_leaves_from_your_own_mailbox(self):
        mail = self._mail_of(self._post(self.other_user))
        self.assertEqual(mail._resolve_route()[0], self.other_mailbox)

    def test_what_odoo_posts_itself_leaves_from_its_author(self):
        """A cron, or a flow Odoo runs as the superuser (an order confirmed
        in the shop), names the salesperson as the author on purpose."""
        self.assertEqual(self.env.uid, 1)
        mail = self._mail_of(self._post(
            self.env.user, author_id=self.salesperson.partner_id.id))
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.personal_mailbox)
        self.assertEqual(account.user_id, self.salesperson)

    # -- a mailbox was named ----------------------------------------------- #

    @mute_logger(MAIL_LOG)
    def test_naming_a_colleagues_mailbox_is_refused_whoever_the_author_is(self):
        for user, sudo in ((self.other_user, False), (self.portal_user, True)):
            for author in (self.salesperson.partner_id, self.external_partner,
                           self.portal_partner):
                with self.subTest(user=user.login, author=author.name):
                    mail = self._mail_of(self._post(
                        user, sudo=sudo, author_id=author.id,
                        context={'send_from_mailbox_id': self.personal_mailbox.id}))
                    self.assertEqual(mail.x_send_from_mailbox_id, self.personal_mailbox)
                    with self.assertRaises(RoutingError) as ctx:
                        mail._resolve_route()
                    self.assertIn(self.personal_mailbox.email, str(ctx.exception))

    @mute_logger(MAIL_LOG)
    def test_a_portal_user_does_not_pick_a_team_mailbox(self):
        mail = self._mail_of(self._post(
            self.portal_user, sudo=True,
            context={'send_from_mailbox_id': self.shared_mailbox.id}))
        with self.assertRaises(RoutingError) as ctx:
            mail._resolve_route()
        self.assertIn('Only an internal user', str(ctx.exception))

    def test_a_shared_mailbox_sends_with_the_posters_sign_in(self):
        mail = self._mail_of(self._post(
            self.other_user, author_id=self.salesperson.partner_id.id,
            context={'send_from_mailbox_id': self.shared_mailbox.id}))
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.shared_mailbox)
        self.assertEqual(account.user_id, self.other_user)

    def test_your_own_mailbox_sends_a_template_written_for_a_colleague(self):
        """A quotation template puts the order's salesperson as the author."""
        mail = self._mail_of(self._post(
            self.other_user, author_id=self.salesperson.partner_id.id,
            context={'send_from_mailbox_id': self.other_mailbox.id}))
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.other_mailbox)
        self.assertEqual(account.user_id, self.other_user)
