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
    ascii_host, display_host, normalize_address,
)

from .common import MailProTestCase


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
