# -*- coding: utf-8 -*-
"""Decision table for mail.mail._resolve_route.

There are exactly four answers to "which mailbox sends this mail", in this
order:

  1. The composer said which mailbox                -> that one
  2. It is a notification to one of our employees   -> the notification mailbox
  3. Whoever sent it has a default mailbox          -> that one
  4. There is no author at all (system mail)        -> the notification mailbox

Row 1 comes first because it is the only one a person chose. Row 2 only ever
sees mail nobody chose a sender for, and it counts employees, not portal users
-- a customer with a login is still a customer (issue #39).

Anything else raises RoutingError with the sentence that says what to fix.
Rows 1 and 3 in particular do NOT fall back to the notification mailbox when
the credentials are missing: a mail leaving from notifications@ because your
own mailbox was misconfigured is worse than one that did not leave, because
nobody ever finds out.

No HTTP, no composer - pure logic.
"""
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.pan_mail_pro.models.mail_mail import MARKETING, RoutingError

from .common import MailProTestCase, send_and_capture


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestMailboxRouting(MailProTestCase):

    def _make_mail(self, user=None, **overrides):
        """Create mail.mail as the salesperson (or `user`) but with admin rights.

        env.user must be the salesperson (resolve_sending_account reads it for
        a shared mailbox) without hitting mail.mail's admin-only ACL.
        """
        vals = {
            'subject': 'Quotation 0001',
            'body_html': '<p>Body</p>',
            'email_to': 'customer@example.com',
            'recipient_ids': [(6, 0, [self.external_partner.id])],
            'author_id': self.salesperson.partner_id.id,
        }
        vals.update(overrides)
        return self.env['mail.mail'].with_user(user or self.salesperson).sudo().create(vals)

    # ------------------------------------------------------------------ #
    # 1. Notifications to internal users
    # ------------------------------------------------------------------ #

    def test_internal_user_notification_uses_notification_mailbox(self):
        mail = self._make_mail(
            recipient_ids=[(6, 0, [self.other_user.partner_id.id])],
            email_to=False,
        )
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.notification_mailbox)
        self.assertEqual(account.user_id, self.notif_owner)

    def test_dropdown_outranks_the_internal_notification(self):
        """A person picked a sender, so that is who it comes from.

        This assertion used to read the other way round. The notification
        branch sat above the dropdown, so one colleague in copy was enough to
        send a customer's quotation from notifications@ -- and the record still
        named the salesperson, so nobody found out (issue #39).
        """
        mail = self._make_mail(
            recipient_ids=[(6, 0, [self.other_user.partner_id.id])],
            email_to=False,
            x_send_from_mailbox_id=self.shared_mailbox.id,
        )
        mailbox, _account = mail._resolve_route()
        self.assertEqual(mailbox, self.shared_mailbox)

    def test_portal_user_recipient_is_not_an_internal_notification(self):
        """A customer who can log in is still a customer.

        Portal users have a res.users row with share=True. Counting them as
        internal sent quotations and invoices from notifications@.
        """
        mail = self._make_mail(
            recipient_ids=[(6, 0, [self.portal_partner.id])],
            email_to=self.portal_partner.email,
        )
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.salesperson.x_default_mailbox_id)
        self.assertEqual(account.user_id, self.salesperson)

    def test_dropdown_wins_for_a_portal_recipient(self):
        """The reported case: Send From set, recipient is a portal customer."""
        mail = self._make_mail(
            recipient_ids=[(6, 0, [self.portal_partner.id])],
            email_to=self.portal_partner.email,
            x_send_from_mailbox_id=self.personal_mailbox.id,
        )
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.personal_mailbox)
        self.assertEqual(account.user_id, self.salesperson)

    # ------------------------------------------------------------------ #
    # 2. The composer said which mailbox
    # ------------------------------------------------------------------ #

    def test_dropdown_shared_sends_with_the_author_token(self):
        mail = self._make_mail(x_send_from_mailbox_id=self.shared_mailbox.id)
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.shared_mailbox)
        self.assertEqual(account.user_id, self.salesperson)

    def test_dropdown_survives_a_company_partner_author(self):
        """A quotation template sets email_from to the company, so author_id
        resolves to a partner with no user. The dropdown is a human's choice
        and must still win, sending with whoever pressed Send."""
        mail = self._make_mail(
            author_id=self.company_partner.id,
            x_send_from_mailbox_id=self.shared_mailbox.id,
        )
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.shared_mailbox)
        self.assertEqual(account.user_id, self.salesperson)

    def test_dropdown_personal_sends_with_the_owner_token(self):
        mail = self._make_mail(x_send_from_mailbox_id=self.personal_mailbox.id)
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.personal_mailbox)
        self.assertEqual(account.user_id, self.salesperson)

    def test_dropdown_notification_sends_with_its_owner(self):
        mail = self._make_mail(x_send_from_mailbox_id=self.notification_mailbox.id)
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.notification_mailbox)
        self.assertEqual(account.user_id, self.notif_owner)

    def test_dropdown_with_disconnected_owner_refuses(self):
        """No silent reroute: the mail names the mailbox it could not use."""
        self.disconnect(self.salesperson)
        mail = self._make_mail(
            x_send_from_mailbox_id=self.personal_mailbox.id,
            author_id=self.company_partner.id,
        )
        with self.assertRaises(RoutingError) as ctx:
            mail._resolve_route()
        self.assertIn(self.salesperson.name, str(ctx.exception))

    # ------------------------------------------------------------------ #
    # 3. The author's default mailbox
    # ------------------------------------------------------------------ #

    def test_author_default_mailbox_is_used(self):
        mail = self._make_mail()
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.salesperson.x_default_mailbox_id)
        self.assertEqual(account.user_id, self.salesperson)

    def _no_sender(self):
        """The salesperson without a default and without a mailbox of their own."""
        self.salesperson.x_default_mailbox_id = False
        self.personal_mailbox.active = False

    def test_author_without_any_mailbox_refuses(self):
        self._no_sender()
        mail = self._make_mail()
        with self.assertRaises(RoutingError) as ctx:
            mail._resolve_route()
        self.assertIn('has no mailbox to send from', str(ctx.exception))
        self.assertNotIn('My Preferences', str(ctx.exception),
                         'there is no such setting in My Preferences')

    def test_without_a_default_the_only_own_mailbox_sends(self):
        """Every plain chatter mail failed on IMAP, where nothing sets a
        default (explored 15 Dec). One mailbox of their own is no question."""
        self.salesperson.x_default_mailbox_id = False
        mailbox, account = self._make_mail()._resolve_route()
        self.assertEqual(mailbox, self.personal_mailbox)
        self.assertEqual(account.user_id, self.salesperson)

    def test_without_a_default_a_shared_mailbox_is_never_picked(self):
        """Also not one they are the Owner of, nor a notifications@ they own."""
        self._no_sender()
        self.env['pan.mail.mailbox'].create({
            'email': 'team@company.test', 'owner_user_id': self.salesperson.id})
        self.notification_mailbox.owner_user_id = self.salesperson
        self.assertEqual(self.notification_mailbox.mailbox_type, 'personal')
        with self.assertRaises(RoutingError):
            self._make_mail()._resolve_route()

    def test_two_own_mailboxes_are_a_question(self):
        self.salesperson.x_default_mailbox_id = False
        self.env['pan.mail.mailbox'].create({
            'email': self.salesperson.login, 'owner_user_id': self.salesperson.id})
        with self.assertRaises(RoutingError) as ctx:
            self._make_mail()._resolve_route()
        self.assertIn('Send From', str(ctx.exception))

    def test_a_copy_picks_the_same_own_mailbox(self):
        """A copy has every mailbox archived and no credentials."""
        self.salesperson.x_default_mailbox_id = False
        self.personal_mailbox.active = False
        mailbox, account = self._make_mail()._resolve_route(on_copy=True)
        self.assertEqual(mailbox, self.personal_mailbox)
        self.assertIsNone(account)

    def test_disconnected_author_refuses(self):
        self.disconnect(self.salesperson)
        mail = self._make_mail()
        with self.assertRaises(RoutingError) as ctx:
            mail._resolve_route()
        self.assertIn(self.salesperson.name, str(ctx.exception))

    @mute_logger('odoo.addons.pan_mail_pro.models.mail_mail')
    def test_a_default_mailbox_you_may_not_use_is_refused_at_the_route(self):
        """`x_default_mailbox_id` is self-writeable (My Preferences), and the
        preference's domain is a convenience: over RPC a plain user can name
        a colleague's personal mailbox as their own default, and nothing on
        `res.users` refuses the write. Row 3 goes through `_mailbox_route`
        exactly as the dropdown does, so the mail is refused and names the
        mailbox, rather than leaving with the colleague's token."""
        self.other_user.with_user(self.other_user).write({
            'x_default_mailbox_id': self.personal_mailbox.id})
        self.assertEqual(self.other_user.x_default_mailbox_id, self.personal_mailbox,
                         'the preference itself is not where the refusal lives')

        mail = self._make_mail(user=self.other_user, author_id=self.other_user.partner_id.id)
        with self.assertRaises(RoutingError) as ctx:
            mail._resolve_route()
        self.assertIn(self.personal_mailbox.email, str(ctx.exception))
        self.assertIn(self.other_user.name, str(ctx.exception))
        self.assertIn('A personal mailbox can only be used by its owner',
                      str(ctx.exception))

    # ------------------------------------------------------------------ #
    # 4. System mail with nobody behind it
    # ------------------------------------------------------------------ #

    def test_external_author_uses_notification_mailbox(self):
        """An auto-reply triggered by incoming mail has no user to send as."""
        mail = self._make_mail(author_id=self.company_partner.id)
        mailbox, account = mail._resolve_route()
        self.assertEqual(mailbox, self.notification_mailbox)
        self.assertEqual(account.user_id, self.notif_owner)

    def test_no_author_uses_notification_mailbox(self):
        mail = self._make_mail(author_id=False)
        mailbox, _account = mail._resolve_route()
        self.assertEqual(mailbox, self.notification_mailbox)

    def test_portal_author_uses_notification_mailbox(self):
        """A customer with a portal login has a res.users row, and used to be
        taken for the author user: their mail then raised "has not connected
        an email account yet" naming the customer. Nobody can send as a
        customer, so it is row 4."""
        mail = self._make_mail(author_id=self.portal_partner.id)
        mailbox, _account = mail._resolve_route()
        self.assertEqual(mailbox, self.notification_mailbox)

    def test_no_notification_mailbox_refuses(self):
        # The screens refuse this state (test_mailbox_type), so it is made
        # the way an older database could have it: underneath the ORM.
        self.env.cr.execute('UPDATE pan_mail_mailbox SET active = false WHERE id = %s',
                            [self.notification_mailbox.id])
        self.notification_mailbox.invalidate_recordset(['active'])
        mail = self._make_mail(author_id=self.company_partner.id)
        with self.assertRaises(RoutingError) as ctx:
            mail._resolve_route()
        self.assertIn('No mailbox to send system email from', str(ctx.exception))

    # ------------------------------------------------------------------ #
    # The record names the mailbox that actually sent it
    # ------------------------------------------------------------------ #

    def test_the_notification_route_records_where_it_sent_from(self):
        """Otherwise the record claims a sender that never sent it."""
        mail = self._make_mail(author_id=self.company_partner.id)

        with self.mock_graph():
            mail.send()

        self.assertEqual(mail.state, 'sent')
        self.assertEqual(mail.x_send_from_mailbox_id, self.notification_mailbox)
        self.assertEqual(mail.email_from, self.notification_mailbox.email)

    def test_a_colleagues_chatter_post_keeps_its_author(self):
        """`email_from` is delegated to mail.message, which a chatter post
        shares with the human who wrote it. Rewriting that From to
        notifications@ would be a worse lie than the one being fixed, so a
        notification only records the mailbox, not the address."""
        message = self.env['mail.message'].sudo().create({
            'model': 'res.partner',
            'res_id': self.external_partner.id,
            'message_type': 'comment',
            'subtype_id': self.env.ref('mail.mt_comment').id,
            'body': '<p>Body</p>',
            'author_id': self.salesperson.partner_id.id,
            'email_from': '"Sales Person" <sales@test.local>',
        })
        mail = self.env['mail.mail'].sudo().create({
            'mail_message_id': message.id,
            'body_html': '<p>Body</p>',
            'recipient_ids': [(6, 0, [self.other_user.partner_id.id])],
        })
        self.assertTrue(mail.is_notification, 'fixture must be a notification')

        with self.mock_graph():
            mail.send()

        self.assertEqual(mail.x_send_from_mailbox_id, self.notification_mailbox)
        self.assertEqual(message.email_from, '"Sales Person" <sales@test.local>')

    # ------------------------------------------------------------------ #
    # A failure lands on the mail, not on the batch
    # ------------------------------------------------------------------ #

    @mute_logger('odoo.addons.pan_mail_pro.models.mail_mail')
    def test_unroutable_mail_does_not_stop_the_ones_behind_it(self):
        """The batch runs to the end, and the failure lands on its own mail."""
        self._no_sender()
        broken = self._make_mail()
        fine = self._make_mail(x_send_from_mailbox_id=self.shared_mailbox.id)

        with self.mock_graph():
            send_and_capture(broken | fine)

        self.assertEqual(broken.state, 'exception')
        self.assertIn('no mailbox to send from', broken.failure_reason)
        self.assertEqual(fine.state, 'sent',
                         'One unroutable mail must not stop the ones behind it')

    @mute_logger('odoo.addons.pan_mail_pro.models.mail_mail')
    def test_a_mixed_batch_does_not_raise_over_a_mail_that_already_went_out(self):
        """The raise is a rollback, and a rollback here is a double delivery.

        Interactively there is no commit until the request ends, so raising
        unwinds `state='sent'` on mails the provider has *already* delivered.
        Odoo then forgets it sent them, the mail queue picks them up a minute
        later, and the customer reads the same email twice. So a batch that
        delivered anything keeps its successes and reports the failures on the
        mails themselves rather than in a dialog.
        """
        self._no_sender()
        broken = self._make_mail()
        fine = self._make_mail(x_send_from_mailbox_id=self.shared_mailbox.id)

        with self.mock_graph():
            error = send_and_capture(broken | fine)

        self.assertIsNone(
            error, 'Raising would roll the delivered mail back to outgoing')
        self.assertEqual(fine.state, 'sent')
        self.assertIn('no mailbox to send from', broken.failure_reason,
                      'The reason still has to be findable on the mail')

    @mute_logger('odoo.addons.pan_mail_pro.models.mail_mail')
    def test_several_failures_report_one_reason_and_a_count(self):
        """Nothing went out, so there is nothing a rollback can cost."""
        self._no_sender()
        first = self._make_mail()
        second = self._make_mail()

        with self.mock_graph():
            error = send_and_capture(first | second)

        self.assertIn('no mailbox to send from', str(error))
        self.assertIn('1 more', str(error))
        self.assertEqual(first.state, 'exception')
        self.assertEqual(second.state, 'exception')

    @mute_logger('odoo.addons.pan_mail_pro.models.mail_mail')
    def test_the_queue_still_reports_a_mixed_batch(self):
        """`auto_commit` is the mail queue, where every send is already safe.

        There the successes are committed as they go, so the raise costs
        nothing and the reason belongs in the cron log. The commit is patched
        out — Odoo forbids a real one inside a test transaction — so this
        asserts the decision to report, not the commit itself.
        """
        self._no_sender()
        broken = self._make_mail()
        fine = self._make_mail(x_send_from_mailbox_id=self.shared_mailbox.id)

        with self.mock_graph(), \
                patch.object(self.env.cr, 'commit', lambda: None), \
                self.assertRaises(UserError):
            (broken | fine).send(auto_commit=True)

    # ------------------------------------------------------------------ #
    # Mass mailing keeps its own delivery path
    # ------------------------------------------------------------------ #

    def test_mass_mailing_skips_the_provider_path(self):
        if 'mailing_id' not in self.env['mail.mail']._fields:
            self.skipTest('mass_mailing module not installed')

        from unittest.mock import patch
        mailing = self.env['mailing.mailing'].create({
            'subject': 'Campaign',
            'body_html': '<p>Hello</p>',
            'mailing_model_id': self.env['ir.model']._get('res.partner').id,
        })
        mail = self._make_mail()
        mail.mailing_id = mailing.id

        Mail = type(self.env['mail.mail'])
        with patch.object(Mail, '_send_one') as provider_path, \
             patch('odoo.addons.mail.models.mail_mail.MailMail.send',
                   autospec=True, return_value=True):
            mail.send()
        provider_path.assert_not_called()

    def test_a_campaign_reaches_odoo_with_the_marketing_flag(self):
        """The flag is what keeps the takeover's placeholder out of Odoo's
        server choice (#445); a campaign sent without it fails at the SMTP
        connect, far from here."""
        if 'mailing_id' not in self.env['mail.mail']._fields:
            self.skipTest('mass_mailing module not installed')
        mailing = self.env['mailing.mailing'].create({
            'subject': 'Campaign',
            'body_html': '<p>Hello</p>',
            'mailing_model_id': self.env['ir.model']._get('res.partner').id,
        })
        mail = self._make_mail()
        mail.mailing_id = mailing.id

        flags = []

        def odoo_send(records, *args, **kwargs):
            flags.append(records.env.context.get(MARKETING))
            return True

        with patch('odoo.addons.mail.models.mail_mail.MailMail.send',
                   autospec=True, side_effect=odoo_send):
            mail.send()
        self.assertEqual(flags, [True])


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestInvalidRecipient(MailProTestCase):
    """A recipient whose email field holds no email address is refused here,
    before any provider sees the mail, in words that name the contact."""

    def test_a_contact_with_no_email_address_is_named_and_nothing_is_sent(self):
        # The Juffermans case: a subject line pasted into the email field.
        partner = self.env['res.partner'].create({
            'name': 'Laurens Example',
            'email': 'levering plaatwerk in RAL9016 fijnstructuur',
        })
        mail = self.env['mail.mail'].sudo().create({
            'subject': 'Offerte',
            'body_html': '<p>hi</p>',
            'author_id': self.salesperson.partner_id.id,
            'recipient_ids': [(6, 0, [partner.id])],
        })
        with self.mock_graph() as calls:
            mail.send()
        self.assertEqual(mail.state, 'exception')
        self.assertIn('Laurens Example', mail.failure_reason)
        self.assertIn('levering plaatwerk in ral9016 fijnstructuur', mail.failure_reason)
        self.assertIn('Correct it on the contact', mail.failure_reason)
        self.assertIsNone(calls['draft'], 'no draft for a mail that cannot go out')

    def test_an_address_with_an_at_sign_is_left_to_the_provider(self):
        mail = self.env['mail.mail'].sudo().create({
            'subject': 'Offerte',
            'body_html': '<p>hi</p>',
            'author_id': self.salesperson.partner_id.id,
            'email_to': 'Jan <jan@client.example>',
        })
        with self.mock_graph() as calls:
            mail.send()
        self.assertEqual(mail.state, 'sent', mail.failure_reason)
        self.assertTrue(calls['draft'])
