# -*- coding: utf-8 -*-
"""One address, two spellings (19.0.51.0.0).

An internationalised domain travels as punycode and is typed in Unicode. The
list stores the ASCII form under IDNA2008 (`straße.de` is not `strasse.de`),
the ideographic full stops are dots (so an address typed with one is not read
as "not ours"), a stored host reads back in Unicode, and the connect flow
finds a mailbox stored in one spelling from a sign-in reported in the other.
"""
from types import SimpleNamespace
from unittest.mock import patch

from odoo.tests import tagged

from odoo.addons.pan_mail_pro.models.pan_mail_domain import (
    address_domain, address_key, ascii_host, display_host, normalize_address,
)

from .common import MailProTestCase, groups_field


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestAddressForms(MailProTestCase):

    def test_idna2008_not_2003(self):
        self.assertEqual(ascii_host('straße.de'), 'xn--strae-oqa.de')
        self.assertNotEqual(ascii_host('straße.de'), 'strasse.de')
        self.assertEqual(ascii_host('Bücher.DE'), 'xn--bcher-kva.de')
        self.assertEqual(ascii_host('😀.de'), '')

    def test_ideographic_dots_are_dots(self):
        for dot in ('。', '．', '｡'):
            with self.subTest(dot=dot):
                self.assertEqual(ascii_host(f'company{dot}test'), 'company.test')
        self.env['pan.mail.domain'].set_domains(['company.test'])
        self.assertTrue(self.env['pan.mail.domain'].is_internal('jan@company。test'),
                        'an ideographic dot must not read as an outside domain')

    def test_a_stored_host_reads_in_unicode(self):
        self.assertEqual(display_host('xn--bcher-kva.de'), 'bücher.de')
        self.assertEqual(display_host('company.test'), 'company.test')
        self.assertEqual(display_host(''), '')
        domain = self.env['pan.mail.domain'].create({'name': 'bücher.test'})
        self.assertEqual(domain.name, 'xn--bcher-kva.test')
        self.assertEqual(domain.display_name, 'bücher.test')

    def test_normalize_address(self):
        self.assertEqual(normalize_address(''), '')
        self.assertEqual(normalize_address(None), '')
        self.assertEqual(normalize_address(' Jan@Bücher.DE '), 'Jan@xn--bcher-kva.de')
        self.assertEqual(normalize_address('jan@xn--bcher-kva.de'), 'jan@xn--bcher-kva.de')
        self.assertEqual(normalize_address('no-at-sign'), 'no-at-sign')

    def test_the_connect_flow_finds_a_unicode_row_from_a_punycode_sign_in(self):
        from odoo.addons.pan_mail_pro.controllers.main import MailProOAuthController
        user = self._silent('res.users').create({
            'name': 'Jan', 'login': 'jan@idn.test', 'email': 'jan@idn.test',
        })
        self.connect(user, email='jan@bücher.test')
        Mailbox = self.env['pan.mail.mailbox'].with_context(active_test=False)
        mine = Mailbox.create({'email': 'jan@bücher.test', 'provider': 'outlook',
                               'owner_user_id': user.id})
        with patch('odoo.addons.pan_mail_pro.controllers.main.request',
                   SimpleNamespace(env=self.env)):
            MailProOAuthController()._claim_personal_mailbox(
                user, 'outlook', 'jan@xn--bcher-kva.test')
        rows = Mailbox.search([('email', 'ilike', 'jan@')]).filtered(
            lambda m: normalize_address(m.email) == 'jan@xn--bcher-kva.test')
        self.assertEqual(rows, mine, 'one mailbox, not a second in the other spelling')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestOneAddressAcrossModels(MailProTestCase):
    """The mailbox stores the ASCII form; an account, a login and a user's
    email may carry the Unicode one. Every comparison between them is on
    `address_key`, so `jan@bücher.de` is one person wherever it is written."""

    IMAP = {
        'provider': 'imap',
        'imap_host': 'imap.example.test', 'imap_port': 993, 'imap_security': 'ssl',
        'smtp_host': 'smtp.example.test', 'smtp_port': 465, 'smtp_security': 'ssl',
        'password': 'hunter2',
    }

    def jan(self):
        return self._silent('res.users').create({
            'name': 'Jan', 'login': 'jan@bücher.de', 'email': 'jan@bücher.de',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })

    def test_address_key(self):
        self.assertEqual(address_key('JAN@Bücher.de'), address_key('jan@xn--bcher-kva.de'))
        self.assertEqual(address_key(None), '')

    def test_an_underscore_is_an_underscore(self):
        """`=ilike` reads `_` as any character, so jan_smit@ matched
        jan.smit@: his mail landed on somebody else's contact."""
        Partner, fetcher = self.env['res.partner'], self.env['pan.mail.fetcher']
        other = Partner.create({'name': 'Aad', 'email': 'jan.smit@client.test'})
        self.assertFalse(fetcher._find_partner('jan_smit@client.test'))
        self.assertFalse(fetcher._find_partner('%@client.test'))
        jan = Partner.create({'name': 'Jan', 'email': 'Jan Smit <jan_smit@client.test>'})
        self.assertEqual(fetcher._find_partner('JAN_SMIT@client.test'), jan)
        self.assertEqual(fetcher._find_partner('jan.smit@client.test'), other)

        for email in ('a.b@company.test', 'a_b@company.test'):
            self.env['pan.mail.account'].sudo().create(
                dict(self.IMAP, email=email, user_id=False))
        found = self.env['pan.mail.account'].sudo().search(
            address_domain('email', 'A_B@company.test'))
        self.assertEqual(found.mapped('email'), ['a_b@company.test'])

    def test_a_candidate_is_written_by_exactly_this_address(self):
        """The picker's head start on a model that has only `email_from`."""
        Message = self.env['mail.message']
        mine, theirs = [Message.create({
            'message_type': 'email', 'email_from': sender}) for sender in (
                '"Jan" <jan_smit@client.test>', 'marjan.smit@client.test')]
        bare = Message.create({'message_type': 'email', 'email_from': 'jan_smit@client.test'})
        jan = self.env['res.partner'].create({'name': 'Jan', 'email': 'jan_smit@client.test'})
        domain = self.env['pan.mail.conversation']._candidate_domain(Message, jan)
        self.assertEqual(Message.search(domain + [('id', 'in', (mine | theirs | bare).ids)]),
                         mine | bare)

    def test_a_personal_imap_mailbox_on_a_unicode_login_stays_personal(self):
        jan = self.jan()
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'jan@bücher.de', 'provider': 'imap', 'owner_user_id': jan.id})
        self.assertEqual(mailbox.email, 'jan@xn--bcher-kva.de')
        self.assertEqual(mailbox.mailbox_type, 'personal',
                         'the owner is jan@bücher.de: his own mailbox, not a shared one')

    def test_an_account_is_stored_in_the_mailbox_spelling(self):
        account = self.env['pan.mail.account'].sudo().create(
            dict(self.IMAP, email='info@bücher.de', user_id=False))
        self.assertEqual(account.email, 'info@xn--bcher-kva.de')
        mailbox = self.env['pan.mail.mailbox'].create(
            {'email': 'info@bücher.de', 'provider': 'imap'})
        self.assertEqual(mailbox._get_client().resolve_receiving_account(mailbox), account)

    def test_the_imap_client_finds_an_account_stored_in_unicode(self):
        """A row written before the account normalised its address."""
        account = self.env['pan.mail.account'].sudo().create(
            dict(self.IMAP, email='info@bücher.de', user_id=False))
        self.env.flush_all()
        self.env.cr.execute("UPDATE pan_mail_account SET email = %s WHERE id = %s",
                            ['info@bücher.de', account.id])
        self.env.invalidate_all()
        mailbox = self.env['pan.mail.mailbox'].create(
            {'email': 'info@xn--bcher-kva.de', 'provider': 'imap'})
        self.assertEqual(mailbox._get_client().resolve_receiving_account(mailbox), account)
