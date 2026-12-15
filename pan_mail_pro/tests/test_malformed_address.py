# -*- coding: utf-8 -*-
"""An address that cannot be one is refused before anything is sent."""
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import MailProTestCase

MAIL_LOG = 'odoo.addons.pan_mail_pro.models.mail_mail'


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestMalformedAddress(MailProTestCase):
    """`klant@@customer` was accepted and marked sent."""

    def _send(self, **vals):
        mail = self.env['mail.mail'].create(dict({
            'subject': 'x', 'body_html': '<p>x</p>', 'auto_delete': False,
            'author_id': self.salesperson.partner_id.id,
            'x_send_from_mailbox_id': self.shared_mailbox.id}, **vals))
        with self.mock_graph() as calls, mute_logger(MAIL_LOG):
            mail.send()
        return mail, calls

    def test_a_contact_with_a_malformed_address(self):
        for address in ('klant@@customer', 'klant@customer..test', 'a b@customer.test'):
            self.external_partner.email = address
            mail, calls = self._send(recipient_ids=[(6, 0, [self.external_partner.id])])
            self.assertEqual(mail.state, 'exception', address)
            self.assertIn(address, mail.failure_reason)
            self.assertFalse(calls.get('draft'))

    def test_one_malformed_address_among_good_ones(self):
        """It was left out, and the mail read as sent."""
        mail, calls = self._send(email_to='goed@customer.test, klant@@customer.test')
        self.assertEqual(mail.state, 'exception')
        self.assertIn('klant@@customer.test', mail.failure_reason)
        self.assertFalse(calls.get('draft'))

    def test_an_ordinary_address_passes(self):
        mail, _calls = self._send(
            email_to='"Jansen, Jan" <jan.o\'neil+x@customer.test>, info@münchen.test')
        self.assertEqual(mail.state, 'sent', mail.failure_reason)
