# -*- coding: utf-8 -*-
"""Odoo's own mail from the administrator's mailbox until one is ticked (#509).

A dedicated notifications@ has to exist at Microsoft or Google before Mail Pro
can send from it, and that is the step customers could not take alone: Qubic
named one their tenant did not have, and setup stood still on step 5. While no
mailbox carries `is_notification_mailbox`, an administrator's own mailbox sends
the system email, the phase can finish, and step 5 is amber with a
recommendation. Ticking a mailbox later is the whole switch.
"""
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_mail_pro.models.mail_mail import NOTIFICATION_PENDING_REASON, RoutingError
from odoo.addons.pan_mail_pro.models.pan_mail_setup import FIRST_RUN_DONE_PARAM
from odoo.addons.pan_mail_pro.models.pan_mail_sync_run import failure_kind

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
        # Nothing waits on the fallback yet, so nothing is red.
        self.assertFalse(settings.x_mailboxes_broken)

    def test_a_copy_routes_it_the_same_way(self):
        """A copy archives every mailbox and drops every credential, and still
        says which mailbox production would have sent from."""
        self.admin_mailbox.active = False
        mailbox, account = self.invitation()._resolve_route(on_copy=True)
        self.assertEqual(mailbox, self.admin_mailbox)
        self.assertIsNone(account)

    # -- its sign-in expires -------------------------------------------------

    def _sign_out_admin(self):
        """A provider set up, both mailboxes syncing, the admin signed out."""
        Provider = self.env['pan.mail.provider']
        if not Provider.current():
            Provider.create({'provider': 'outlook'})
        (self.admin_mailbox | self.colleague_mailbox).write(
            {'state': 'active', 'sync_enabled': True})
        self.env['pan.mail.account'].sudo().search(
            [('user_id', '=', self.admin.id)]).write(
            {'refresh_token': False, 'access_token': False})

    def _cron(self):
        """The mailboxes one run of the fetch cron read."""
        read = self.env['pan.mail.mailbox']

        def process(fetcher, mailbox):
            nonlocal read
            read |= mailbox
        with patch.object(type(self.env['pan.mail.setup']), 'credentials_set',
                          return_value=True), \
                patch.object(type(self.env['pan.mail.fetcher']), '_process_mailbox', process), \
                patch.object(type(self.env['pan.mail.mailbox']), '_verify_access'):
            self.env['pan.mail.fetcher']._cron_fetch_incoming_mail()
        return read

    def test_an_expired_sender_does_not_stop_a_healthy_mailbox(self):
        self._sign_out_admin()
        # What the stop left on it before this version goes with the next run.
        self.colleague_mailbox.write({'state': 'error', 'error_message': 'stopped'})
        read = self._cron()
        self.assertIn(self.colleague_mailbox, read)
        self.assertNotIn(self.admin_mailbox, read, 'its own sign-in is gone')
        self.assertEqual(self.colleague_mailbox.state, 'active')
        self.assertFalse(self.colleague_mailbox.error_message)

    def test_the_expired_sender_stays_red_and_its_mail_fails(self):
        self._sign_out_admin()
        self._cron()
        self.assertFalse(self.env['pan.mail.setup'].answers()['mailboxes'],
                         'the heartbeat still hears it')
        self.assertTrue(self.admin_mailbox.sign_in_problem)
        self.assertTrue(self.settings().x_mailboxes_broken)
        with self.assertRaises(RoutingError) as raised:
            self.invitation()._resolve_route()
        self.assertIn('Admin', str(raised.exception))

    def test_a_ticked_sender_is_the_same(self):
        self.admin_mailbox.is_notification_mailbox = True
        self._sign_out_admin()
        self.assertTrue(self.settings().x_mailboxes_broken)
        self.assertIn(self.colleague_mailbox, self._cron())

    def test_run_now_and_the_way_back_follow_the_same_gate(self):
        self._sign_out_admin()
        Setup = self.env['pan.mail.setup']
        with patch.object(type(Setup), 'credentials_set', return_value=True):
            self.assertTrue(Setup.is_ready())
            self.assertEqual(Setup.phase(), 'syncing')

    def test_the_other_gates_have_no_exception(self):
        self._sign_out_admin()
        self.assertFalse(self.env['pan.mail.setup'].answers(provider='gmail')['provider'])
        with patch.object(type(self.env['pan.mail.setup']), 'credentials_set',
                          return_value=False):
            self.assertFalse(self.env['pan.mail.setup'].is_ready())
        self.env['pan.mail.domain'].set_domains([])
        self.assertFalse(self._cron())
        self.assertIn('still being set up', self.colleague_mailbox.error_message)

    def test_no_sender_at_all_still_stops(self):
        self._sign_out_admin()
        (self.admin_mailbox | self.dedicated).active = False
        self.assertFalse(self._cron())
        self.assertEqual(self.colleague_mailbox.state, 'error')

    def test_before_the_first_run_is_done_it_still_stops(self):
        self._sign_out_admin()
        (self.admin_mailbox | self.colleague_mailbox | self.dedicated).write(
            {'sync_enabled': False})
        params = self.env['ir.config_parameter'].sudo()
        params.set_param(FIRST_RUN_DONE_PARAM, False)
        Setup = self.env['pan.mail.setup']
        with patch.object(type(Setup), 'credentials_set', return_value=True):
            self.assertFalse(Setup.is_ready())
            self.assertIn('admin@fallback.test', Setup.not_ready_error())
            # A database from before the mark: a mailbox that syncs is past it.
            self.env.cr.execute('UPDATE pan_mail_mailbox SET sync_enabled = true WHERE id = %s',
                                (self.colleague_mailbox.id,))
            self.colleague_mailbox.invalidate_recordset()
            self.assertFalse(params.get_param(FIRST_RUN_DONE_PARAM))
            self.assertTrue(Setup.is_ready())

    def test_setup_that_is_open_says_so(self):
        self.env['pan.mail.domain'].set_domains([])
        reason = self.env['pan.mail.setup'].not_ready_error()
        self.assertIn('still being set up', reason)
        self.assertEqual(failure_kind(reason), 'setup_open')

    # -- which mail it may send ---------------------------------------------

    def test_mail_to_somebody_outside_waits(self):
        """A notification that also reaches a customer would leave from the
        administrator's mailbox and sit in their Sent Items: it waits for a
        ticked one instead."""
        customer = self.env['res.partner'].create(
            {'name': 'Customer', 'email': 'customer@elsewhere.test'})
        mail = self.invitation()
        mail.recipient_ids = [(4, customer.id)]
        self.assertTrue(mail._is_awaiting_notification_mailbox())
        with self.assertRaises(RoutingError) as raised:
            mail._resolve_route()
        self.assertIn('never mail to people outside the company', str(raised.exception))

    def test_a_customer_s_password_reset_waits(self):
        portal = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Portal', 'login': 'portal@elsewhere.test',
            'email': 'portal@elsewhere.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_portal').id])],
        })
        mail = self.env['mail.mail'].create({
            'subject': 'Password reset', 'body_html': '<p>Reset</p>',
            'message_type': 'user_notification', 'email_to': portal.email,
        })
        self.assertTrue(mail._is_awaiting_notification_mailbox())

    def test_an_employee_s_invitation_by_address_goes(self):
        """Odoo's own invitation: `user_notification`, an address and no
        recipient partner. To a colleague, so the fallback sends it."""
        mail = self.env['mail.mail'].create({
            'subject': 'Invitation', 'body_html': '<p>Welcome</p>',
            'message_type': 'user_notification',
            'email_to': '"Colleague" <Colleague@Fallback.test>',
        })
        mailbox, _account = mail._resolve_route()
        self.assertEqual(mailbox, self.admin_mailbox)

    def test_mail_with_no_author_to_outside_is_not_sent_from_it(self):
        """An auto-reply to an external sender has nobody to send as; it is
        not the administrator's mail to send."""
        mail = self.env['mail.mail'].create({
            'subject': 'Thank you', 'body_html': '<p>We received it</p>',
            'author_id': False, 'email_from': 'company@fallback.test',
            'email_to': 'sender@elsewhere.test',
        })
        with self.assertRaises(RoutingError):
            mail._resolve_route()

    def test_mail_with_no_author_waits_rather_than_failing(self):
        """Held with a sentence, like a held invitation, so it goes out once
        a notification mailbox is ticked instead of failing for good."""
        mail = self.env['mail.mail'].create({
            'subject': 'Thank you', 'body_html': '<p>We received it</p>',
            'author_id': False, 'email_from': 'company@fallback.test',
            'email_to': 'sender@elsewhere.test',
        })
        self.assertTrue(mail._is_awaiting_notification_mailbox())
        mail.send()
        self.assertEqual(mail.state, 'outgoing')
        self.assertEqual(mail.failure_reason, NOTIFICATION_PENDING_REASON)

    def fake_send(self, sends):
        def send_message(client_self, mail_record, mailbox, account, reply_context=None):
            sends.append((mailbox.email, sorted(mail_record.recipient_ids.mapped('email'))))
            return {'success': True, 'message_id': '<m%s@test>' % len(sends), 'thread_id': 'T'}
        return patch.object(type(self.env['microsoft.graph.client']), 'send_message', send_message)

    def test_a_colleague_s_copy_goes_and_the_customer_s_waits(self):
        """One notification to a colleague and a customer who both follow:
        the fallback sends the colleague's copy and only the customer's
        waits, rather than the one outside address holding both."""
        customer = self.env['res.partner'].create(
            {'name': 'Customer', 'email': 'customer@elsewhere.test'})
        mail = self.env['mail.mail'].create({
            'subject': 'New message', 'body_html': '<p>An update</p>',
            'author_id': False, 'email_from': 'company@fallback.test',
            'is_notification': True,
            'recipient_ids': [(6, 0, [self.colleague.partner_id.id, customer.id])],
        })
        message = mail.mail_message_id
        sends = []
        with self.fake_send(sends):
            mail.send()
        self.assertEqual(sends, [('admin@fallback.test', ['colleague@fallback.test'])])
        held = self.env['mail.mail'].search([('mail_message_id', '=', message.id),
                                             ('state', '=', 'outgoing')])
        self.assertEqual(held.recipient_ids, customer)
        self.assertEqual(held.failure_reason, NOTIFICATION_PENDING_REASON)

    def test_mail_waiting_on_the_fallback_is_red_up_to_settings(self):
        """The administrator's mailbox stands in and mail waits that it may
        not send: a red count on Settings' Mailboxes row, where the
        notification mailbox is ticked. The Email Provider level stays the
        company's sign-in and counts nothing for it."""
        Provider = self.env['pan.mail.provider']
        row = Provider.current() or Provider.create({'provider': 'outlook'})
        row.write({'provider': 'outlook', 'registration': 'pantalytics',
                   'pantalytics_client_id': 'fallback-test'})
        level = row.with_user(self.admin)
        self.assertEqual(level.status, 'connected')
        self.assertFalse(level.level_count())
        self.env['mail.mail'].create({
            'subject': 'Thank you', 'body_html': '<p>We received it</p>',
            'author_id': False, 'email_to': 'sender@elsewhere.test',
        }).send()
        self.assertEqual(self.env['pan.mail.setup'].fallback_holds_mail(), 1)
        level.invalidate_recordset(['level_rows'])
        self.assertEqual(level.level_count(), 0)
        mailboxes_row = next(r for r in self.settings().with_user(self.admin)._setup_rows()
                             if r['key'] == 'mailboxes')
        self.assertEqual(mailboxes_row.get('count'), 1)
        self.assertEqual(self.env['pan.mail.setup'].step_dots()['notification'], 'warn')
        # A ticked mailbox is the whole switch: nothing waits on the fallback.
        self.dedicated.is_notification_mailbox = True
        self.assertFalse(self.env['pan.mail.setup'].fallback_holds_mail())

    # -- which administrator ------------------------------------------------

    def second_admin(self):
        user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Second Admin', 'login': 'second@fallback.test',
            'email': 'second@fallback.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_system').id])],
        })
        self.env['pan.mail.account'].sudo().create({
            'email': user.email, 'provider': 'outlook', 'user_id': user.id,
            'refresh_token': 'fake-refresh', 'access_token': 'fake-access',
        })
        return self.env['pan.mail.mailbox'].create({
            'email': user.email, 'provider': 'outlook', 'owner_user_id': user.id,
        })

    def test_an_archived_administrator_is_not_the_one(self):
        second = self.second_admin()
        self.admin.active = False
        self.assertEqual(self.env['mail.mail']._notification_mailbox(), second)

    def test_a_broken_one_fails_rather_than_moving_to_another_admin(self):
        """Everybody's system mail does not move to another person's mailbox
        because a token expired; it fails saying which one."""
        self.second_admin()
        self.env['pan.mail.account'].sudo().search([('user_id', '=', self.admin.id)]).write(
            {'refresh_token_encrypted': False, 'access_token_encrypted': False})
        self.assertEqual(self.env['mail.mail']._notification_mailbox(), self.admin_mailbox)
        mail = self.invitation()
        self.assertTrue(mail._is_awaiting_notification_mailbox())
        with self.assertRaises(RoutingError):
            mail._resolve_route()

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
        # Configured, so not waiting to be: it fails with its own reason.
        mail = self.invitation()
        self.assertFalse(mail._is_awaiting_notification_mailbox())
        mail.send()
        self.assertEqual(mail.state, 'exception')
        self.assertNotEqual(mail.failure_reason, NOTIFICATION_PENDING_REASON)
        self.assertFalse(self.env['pan.mail.setup'].answers()['mailboxes'])
