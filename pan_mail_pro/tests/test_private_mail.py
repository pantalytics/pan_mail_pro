# -*- coding: utf-8 -*-
"""Unplaced mail from a personal mailbox is its owner's, on the contact too (#292).

The Inbox hid a colleague's contact-only mail (`_whose_domain`), and the
contact form showed it to everyone: an unplaced mail lands on the sender's
contact, and a contact is readable by every internal user. The sync now marks
such a message with a `pan.mail.message.private` row, and
`rule_message_private_owner` keeps it for the mailbox's owner and the people
it reached.
"""
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests import tagged

from ..models.mail_provider_client import FOLDER_INBOX
from .common import MailProTestCase, groups_field

CUSTOMER = 'private.customer@example.com'


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestPrivateMail(MailProTestCase):

    def setUp(self):
        super().setUp()
        self.processor = self.env['pan.mail.fetcher']
        self.personal_mailbox.write({'sync_level': 'everyone'})
        # A shared mailbox syncs with somebody's sign-in; the type stays
        # shared because the address is not theirs.
        self.shared_mailbox.write({'owner_user_id': self.notif_owner.id,
                                   'sync_level': 'everyone'})
        self.assertEqual(self.shared_mailbox.mailbox_type, 'shared')
        self.lead = self.env['crm.lead'].create({'name': 'Private lead'})

    def _import(self, mailbox, message_id):
        message = {
            'provider_message_id': message_id,
            'message_id': message_id,
            'subject': 'Persoonlijk',
            'from': {'email': CUSTOMER, 'name': 'Private Customer'},
            'to': [{'email': mailbox.email, 'name': 'Me'}],
            'cc': [],
            'date': '2026-11-30 10:30:00',
            'body_html': '<p>Alleen voor jou</p>',
            'body_is_html': True,
            'has_attachments': False,
            'headers': {'message-id': message_id},
        }
        client = type(self.env['microsoft.graph.client'])
        with patch.object(client, 'get_message', autospec=True, return_value=message), \
                patch.object(client, 'get_message_attachments', autospec=True,
                             return_value=[]):
            self.processor._process_message(mailbox, message, FOLDER_INBOX)
        imported = self.env['mail.message'].search(
            [('message_id', '=', message_id)], limit=1)
        self.assertTrue(imported, 'the mail should have been imported')
        return imported

    def _readable_by(self, user, message):
        self.env.flush_all()
        found = self.env['mail.message'].with_user(user).search(
            [('id', '=', message.id)])
        if not found:
            return False
        found.read(['body'])
        return True

    def test_a_colleague_cannot_read_it_on_the_contact(self):
        message = self._import(self.personal_mailbox, '<private-001@example.com>')
        self.assertEqual(message.model, 'res.partner', 'unplaced: on the contact')
        self.assertTrue(message.x_is_private)

        self.assertFalse(self._readable_by(self.other_user, message))
        with self.assertRaises(AccessError):
            message.with_user(self.other_user).read(['body'])
        partner = self.env['res.partner'].browse(message.res_id)
        # What the chatter calls for a record's messages, on every series.
        shown = self.env['mail.message'].with_user(self.other_user)._message_fetch(
            [('model', '=', 'res.partner'), ('res_id', '=', partner.id)])['messages']
        self.assertNotIn(message, shown, "the contact's chatter leaves it out")
        # 20 declares `message_ids` with `bypass_search_access`: the field
        # lists every message of the record for anyone and the chatter no
        # longer reads it, so it says nothing about access there.
        if not getattr(partner._fields['message_ids'], 'bypass_search_access', False):
            self.assertNotIn(
                message, partner.with_user(self.other_user).message_ids,
                "the contact's message list leaves it out")

    def test_the_owner_reads_it(self):
        message = self._import(self.personal_mailbox, '<private-002@example.com>')
        self.assertTrue(self._readable_by(self.salesperson, message))

    def test_a_recipient_reads_it(self):
        """#435: the dedup puts a colleague who received it on the recipients."""
        message = self._import(self.personal_mailbox, '<private-003@example.com>')
        message.write({'partner_ids': [(4, self.other_user.partner_id.id)]})
        self.assertTrue(self._readable_by(self.other_user, message))

    def test_a_shared_mailbox_s_unplaced_mail_is_the_team_s(self):
        message = self._import(self.shared_mailbox, '<private-004@example.com>')
        self.assertEqual(message.model, 'res.partner')
        self.assertFalse(message.x_is_private)
        self.assertTrue(self._readable_by(self.other_user, message))

    def test_linking_it_hands_it_to_the_record_and_unlinking_takes_it_back(self):
        message = self._import(self.personal_mailbox, '<private-005@example.com>')
        contact = message.res_id
        # The owner links it: an administrator cannot read it to link it.
        self.salesperson.write({groups_field(self.env): [
            (4, self.env.ref('pan_mail_pro.group_mail_mailbox_manager').id),
            (4, self.env.ref('sales_team.group_sale_salesman_all_leads').id)]})
        with self.assertRaises(AccessError):
            self.env['pan.mail.routing.log'].with_user(
                self.env.ref('base.user_admin')).link_to(
                    message.ids, 'crm.lead', self.lead.id)
        Log = self.env['pan.mail.routing.log'].with_user(self.salesperson)

        Log.link_to(message.ids, 'crm.lead', self.lead.id)
        self.assertFalse(message.x_is_private, "the lead's own access decides now")

        Log.link_to(message.ids, 'res.partner', contact)
        self.assertTrue(message.x_is_private, 'unplaced again, private again')

    def test_mail_message_gains_no_column(self):
        """#255: Odoo reads `mail_message` on every request, and a host that
        pulls the code before `-u` must not fail on a column it lacks."""
        message = self._import(self.personal_mailbox, '<private-006@example.com>')
        self.env.cr.execute(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'mail_message' AND column_name = 'x_is_private'")
        self.assertFalse(self.env.cr.fetchall())
        self.assertFalse(self.env['mail.message']._fields['x_is_private'].store)
        self.assertEqual(
            self.env['pan.mail.message.private'].search([]).message_id, message,
            'the mark is a row of its own')
