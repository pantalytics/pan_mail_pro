# -*- coding: utf-8 -*-
"""The heartbeat's `setup.done`: the five answers done (#391, #415).

Done is `ok`, or `attention` on the notification mailbox, a personal
mailbox carrying the system email. Configuration only, so it does not wait
for the first mail on a record; the Pantalytics app walks the person to it.
The settings page drew these as dots until #508; its card of rows is
`test_setup_rows.py`'s.
"""
from odoo.tests import tagged

from .common import MailProTestCase

STEPS = ('account', 'provider', 'domains', 'mailboxes', 'notification')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestUpAndRunning(MailProTestCase):

    def setUp(self):
        super().setUp()
        self.Setup = self.env['pan.mail.setup']
        self.Params = self.env['ir.config_parameter'].sudo()
        # Step 1: an entitled link (the suite's gate says yes, tests/connected.py).
        self.link = self.env['pan.mail.license'].create({'status': 'active'})
        # Step 2: Microsoft 365 through the Pantalytics app, with people
        # signed in (the fixture connects three).
        self.provider = self.env['pan.mail.provider'].create({
            'provider': 'outlook', 'registration': 'pantalytics',
            'pantalytics_client_id': 'app-id'})
        # Steps 4 and 5: the fixture's notification mailbox is shared, it
        # works, and its owner's sign-in has been seen to read and send from it.
        self.owner_account = self.notif_owner.x_pan_mail_account_ids
        self.env['pan.mail.mailbox.access'].note_send(
            self.notification_mailbox, self.owner_account, True)

    # ------------------------------------------------------------- the dots

    def test_five_green_dots(self):
        self.assertEqual(self.Setup.step_dots(), dict.fromkeys(STEPS, 'ok'))

    def test_each_dot_keeps_the_colour_the_page_drew(self):
        """The rules moved out of the view's `invisible` expressions; these
        are the shapes each colour was written for."""
        self.link.status = 'not_connected'
        self.assertEqual(self.Setup.step_dots()['account'], 'todo')
        self.link.status = 'revoked'
        real_gate = self.Setup.with_context(pan_mail_pro_real_gate=True)
        self.assertEqual(real_gate.step_dots()['account'], 'warn', 'connected, then broke')
        self.link.status = 'active'

        self.provider.registration = 'own'
        self.assertEqual(self.Setup.step_dots()['provider'], 'attention', 'an own Azure app')
        self.provider.unlink()
        self.assertEqual(self.Setup.step_dots()['provider'], 'todo')

        self.personal_mailbox.is_notification_mailbox = True
        self.assertEqual(self.Setup.step_dots()['notification'], 'attention',
                         'a personal mailbox carries the system email')
        self.assertEqual(self.Setup.step_dots()['mailboxes'], 'ok', 'step 4 has no opinion')
        self.notification_mailbox.is_notification_mailbox = True
        self.assertEqual(self.Setup.step_dots()['notification'], 'ok')
        self.env['pan.mail.mailbox.access'].note_send(
            self.notification_mailbox, self.owner_account, False, error='refused')
        self.assertEqual(self.Setup.step_dots()['notification'], 'warn')

    def test_a_stopped_mailbox_is_red_on_step_4(self):
        """A stopped mailbox is step 4's: the notification mailbox still
        sends, so step 5 keeps its own colour."""
        self.shared_mailbox.sudo().state = 'error'
        dots = self.Setup.step_dots()
        self.assertEqual(dots['mailboxes'], 'warn')
        self.assertEqual(dots['notification'], 'ok')

    def test_step_4_wants_one_mailbox_that_works(self):
        """Not stopped and signed in: a mailbox nobody can reach is not one
        that works."""
        self.assertEqual(self.Setup._mailboxes_dot(), 'ok')
        for user in (self.notif_owner, self.other_user, self.salesperson):
            self.disconnect(user)
        self.assertEqual(self.Setup._mailboxes_dot(), 'todo')

    # ------------------------------------------------------- the end of the line

    def test_five_done_is_up_and_running_without_a_mail(self):
        """Configuration only (#415): nothing has to have arrived yet."""
        self.assertFalse(self.env['mail.message'].sudo().search_count(
            [('x_direction', '=', 'incoming')]))
        self.assertTrue(self.Setup.up_and_running())

    def test_an_amber_step_5_is_done(self):
        """A personal mailbox carrying the system email works; a shared one
        is the recommendation, said under the headline, not a blocker."""
        self.personal_mailbox.is_notification_mailbox = True
        self.assertEqual(self.Setup.step_dots()['notification'], 'attention')
        self.assertTrue(self.Setup.up_and_running())

    def test_no_working_mailbox_is_not_done(self):
        for user in (self.notif_owner, self.other_user, self.salesperson):
            self.disconnect(user)
        dots = self.Setup.step_dots()
        self.assertEqual(dots['mailboxes'], 'todo')
        self.assertFalse(self.Setup.up_and_running(dots))

    def test_red_or_open_steps_block_and_so_does_another_amber(self):
        """Only step 5's amber is a recommendation; an own Azure app on step
        2 still has its own line to show, so it keeps the checklist open."""
        self.provider.registration = 'own'
        self.assertEqual(self.Setup.step_dots()['provider'], 'attention')
        self.assertFalse(self.Setup.up_and_running())
        self.provider.registration = 'pantalytics'
        self.env['pan.mail.domain'].search([]).unlink()
        self.assertEqual(self.Setup.step_dots()['domains'], 'todo')
        self.assertFalse(self.Setup.up_and_running())

    def test_a_red_step_later_opens_the_checklist_again(self):
        """Not sticky: a mailbox that stopped is not done any more."""
        self.assertTrue(self.Setup.up_and_running())
        self.shared_mailbox.sudo().state = 'error'
        self.assertFalse(self.Setup.up_and_running())
