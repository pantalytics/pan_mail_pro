# -*- coding: utf-8 -*-
"""Odoo's own mail from the administrator's mailbox until one is ticked (#509).

A dedicated notifications@ has to exist at Microsoft or Google before Mail Pro
can send from it, and that is the step customers could not take alone: Qubic
named one their tenant did not have, and setup stood still on step 5. While no
mailbox carries `is_notification_mailbox`, an administrator's own mailbox sends
the system email, the phase can finish, and step 5 is amber with a
recommendation. Ticking a mailbox later is the whole switch.
"""
from odoo.tests import TransactionCase, tagged

from .common import groups_field


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestAdminNotificationMailbox(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['pan.mail.domain'].set_domains(['fallback.test'])
        Users = cls.env['res.users'].with_context(no_reset_password=True)
        cls.admin = Users.create({
            'name': 'Admin', 'login': 'admin@fallback.test', 'email': 'admin@fallback.test',
            groups_field(cls.env): [(6, 0, [cls.env.ref('base.group_system').id])],
        })
        cls.colleague = Users.create({
            'name': 'Colleague', 'login': 'colleague@fallback.test',
            'email': 'colleague@fallback.test', 'notification_type': 'email',
            groups_field(cls.env): [(6, 0, [cls.env.ref('base.group_user').id])],
        })
        for user in (cls.admin, cls.colleague):
            cls.env['pan.mail.account'].sudo().create({
                'email': user.email, 'provider': 'outlook', 'user_id': user.id,
                'refresh_token': 'fake-refresh', 'access_token': 'fake-access',
            })
        Mailbox = cls.env['pan.mail.mailbox']
        cls.colleague_mailbox = Mailbox.create({
            'email': 'colleague@fallback.test', 'provider': 'outlook',
            'owner_user_id': cls.colleague.id,
        })
        cls.admin_mailbox = Mailbox.create({
            'email': 'admin@fallback.test', 'provider': 'outlook',
            'owner_user_id': cls.admin.id,
        })
        cls.dedicated = Mailbox.create({
            'email': 'notifications@fallback.test', 'provider': 'outlook',
            'owner_user_id': cls.admin.id,
        })
        assert not Mailbox.search_count([('is_notification_mailbox', '=', True)])

    def invitation(self):
        return self.env['mail.mail'].create({
            'subject': 'Invitation',
            'body_html': '<p>Please connect your mailbox</p>',
            'email_to': self.colleague.email,
            'recipient_ids': [(6, 0, [self.colleague.partner_id.id])],
        })

    def settings(self):
        return self.env['res.config.settings'].create({})

    # -- nothing ticked ------------------------------------------------------

    def test_the_admin_s_own_mailbox_sends_the_system_email(self):
        self.assertEqual(self.admin_mailbox.mailbox_type, 'personal')
        self.assertEqual(self.env['mail.mail']._notification_mailbox(), self.admin_mailbox)
        mail = self.invitation()
        self.assertFalse(mail._is_awaiting_notification_mailbox(), 'not held')
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.admin_mailbox)
        self.assertEqual(account.user_id, self.admin)

    def test_a_colleague_s_mailbox_is_never_the_one(self):
        """Only an administrator's: a colleague's sign-in must not decide where
        everybody's password resets come from."""
        self.admin_mailbox.active = False
        self.assertFalse(self.env['mail.mail']._notification_mailbox())
        self.assertTrue(self.invitation()._is_awaiting_notification_mailbox())

    def test_setup_finishes_and_sync_may_start(self):
        Setup = self.env['pan.mail.setup']
        self.assertTrue(Setup.answers()['mailboxes'])
        self.assertTrue(self.settings().x_setup_notification_done)
        # Every level above Replies wants system email to have a way out.
        self.colleague_mailbox.sync_level = 'contacts'

    def test_step_5_is_done_with_a_recommendation(self):
        self.assertEqual(self.env['pan.mail.setup'].step_dots()['notification'], 'attention')
        settings = self.settings()
        self.assertEqual(settings.x_notification_mailbox_email, 'admin@fallback.test')
        # The Email Provider level asks for a shared one and says which
        # mailbox sends meanwhile (#508).
        Provider = self.env['pan.mail.provider']
        row = Provider.current() or Provider.create({'provider': 'outlook'})
        # Read by the administrator, whose own mailbox is set up: the
        # notification mailbox is the first row not done, so it says Set Up.
        notification = row.with_user(self.admin).sudo()._signed_in_groups()[1]
        self.assertEqual(notification['rows'][0]['value'], 'Set Up')
        self.assertEqual(notification['footer'],
                         'Notifications go out from admin@fallback.test for now.')

    def test_a_copy_routes_it_the_same_way(self):
        """A copy archives every mailbox and drops every credential, and still
        says which mailbox production would have sent from."""
        self.admin_mailbox.active = False
        mailbox, account = self.invitation()._resolve_route(on_copy=True)
        self.assertEqual(mailbox, self.admin_mailbox)
        self.assertIsNone(account)

    # -- one ticked ----------------------------------------------------------

    def test_ticking_a_dedicated_mailbox_is_the_whole_switch(self):
        self.dedicated.is_notification_mailbox = True
        self.assertEqual(self.env['mail.mail']._notification_mailbox(), self.dedicated)
        mailbox, _account = self.invitation()._resolve_route()
        self.assertEqual(mailbox, self.dedicated)
        self.assertNotEqual(self.env['pan.mail.setup'].step_dots()['notification'], 'attention')

    def test_a_ticked_mailbox_that_cannot_send_is_not_replaced(self):
        """A ticked mailbox fails saying so; the admin's own never stands in
        for it quietly."""
        self.dedicated.is_notification_mailbox = True
        self.dedicated.owner_user_id = self.colleague
        self.env['pan.mail.account'].sudo().search([('user_id', '=', self.colleague.id)]).write(
            {'refresh_token_encrypted': False, 'access_token_encrypted': False})
        self.assertEqual(self.env['mail.mail']._notification_mailbox(), self.dedicated)
        self.assertTrue(self.invitation()._is_awaiting_notification_mailbox())
        self.assertFalse(self.env['pan.mail.setup'].answers()['mailboxes'])
