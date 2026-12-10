# -*- coding: utf-8 -*-
"""Guards `pan.mail.provider`: which credentials count as complete per
provider, that switching keeps what you switch away from, and that a secret
is never handed back once it is saved.
"""
from psycopg2 import IntegrityError

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestProviderCredentials(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Provider = cls.env['pan.mail.provider']

    def test_microsoft_needs_a_tenant(self):
        """Azure needs a tenant; a client id and secret alone are not setup."""
        row = self.Provider.create({
            'provider': 'outlook', 'client_id': 'id', 'client_secret': 'secret',
        })
        self.assertFalse(row.credentials_set)

        row.tenant_id = '11111111-2222-3333-4444-555555555555'
        self.assertTrue(row.credentials_set)

    def test_a_client_secret_pasted_into_the_tenant_field_is_refused(self):
        """Azure shows the tenant id, the client id and the secret on one
        screen. A secret in the Tenant ID box used to get as far as Microsoft,
        which answered AADSTS900023 naming none of our fields -- and the secret
        travelled there as a path segment of the login URL, so it had to be
        rotated afterwards. This is the last point at which it is still inside
        the database."""
        with self.assertRaises(ValidationError):
            self.Provider.create({
                'provider': 'outlook', 'client_id': 'id',
                'tenant_id': 'Abc8Q~xY1234567890abcdefghijklmnopqrstuv',
            })

    def test_a_guid_a_domain_and_the_three_literals_are_accepted(self):
        row = self.Provider.create({
            'provider': 'outlook', 'client_id': 'id',
            'tenant_id': '11111111-2222-3333-4444-555555555555',
        })
        for value in ('contoso.onmicrosoft.com', 'common', 'organizations',
                      'consumers'):
            row.tenant_id = value
        self.assertEqual(row.tenant_id, 'consumers')

    def test_the_tenant_check_is_microsofts_alone(self):
        """Google and IMAP have no tenant. A row that never fills the field in
        must not be argued with about its shape."""
        self.Provider.create({
            'provider': 'gmail', 'client_id': 'id', 'client_secret': 'secret',
            'tenant_id': 'not-a-tenant',
        })

    def test_google_needs_no_tenant(self):
        """Google has no tenant, so the same flag must not demand one."""
        row = self.Provider.create({
            'provider': 'gmail', 'client_id': 'id', 'client_secret': 'secret',
        })
        self.assertTrue(row.credentials_set)

    def test_imap_is_measured_by_its_accounts(self):
        """IMAP has no application registration, so "configured" and
        "connected" both read the accounts instead of a credential field.

        `credentials_set`/`connected` read a different model, which Odoo has
        no way to know changed — `invalidate_recordset()` between an account
        edit and the next read is the same thing a fresh page load would do.
        """
        row = self.Provider.create({'provider': 'imap'})
        self.assertFalse(row.credentials_set)

        account = self.env['pan.mail.account'].create({
            'email': 'setup@company.test', 'provider': 'imap',
            'imap_host': 'imap.soverin.net', 'smtp_host': 'smtp.soverin.net',
        })
        row.invalidate_recordset()
        self.assertTrue(row.credentials_set)
        # An account without a password is configured but not usable.
        self.assertFalse(row.connected)

        account.password = 'hunter2'
        row.invalidate_recordset()
        self.assertTrue(row.connected)

    def test_a_second_provider_is_refused(self):
        """Mail Pro runs on one provider. A second row would sit there
        looking configured while `current()` reads the first."""
        self.Provider.create({'provider': 'outlook'})
        with self.assertRaises(ValidationError):
            self.Provider.create({'provider': 'gmail'})

    def test_current_is_the_row(self):
        """The one question the table answers, asked in one place."""
        self.assertFalse(self.Provider.current())
        row = self.Provider.create({'provider': 'gmail'})
        self.assertEqual(self.Provider.current(), row)

    def test_switching_provider_is_editing_the_row(self):
        row = self.Provider.create({
            'provider': 'outlook',
            'client_id': 'id', 'client_secret': 'secret', 'tenant_id': '11111111-2222-3333-4444-555555555555',
        })
        row.provider = 'gmail'
        self.assertEqual(self.Provider.current().provider, 'gmail')

    def test_the_secret_is_never_handed_back(self):
        row = self.Provider.create({
            'provider': 'gmail', 'client_id': 'id', 'client_secret': 'secret',
        })
        self.assertEqual(row.client_secret, '********')

    def test_the_placeholder_does_not_overwrite_the_stored_secret(self):
        """Re-saving the placeholder is a no-op — the mechanism that lets the
        form round-trip without the admin retyping an unrelated field."""
        row = self.Provider.create({
            'provider': 'gmail', 'client_id': 'id', 'client_secret': 'secret',
        })
        stored = row.client_secret_encrypted

        row.client_secret = '********'

        self.assertEqual(row.client_secret_encrypted, stored)

    def test_no_credential_fields_for_imap(self):
        """IMAP has no application registration to speak of."""
        row = self.Provider.create({'provider': 'imap'})
        self.assertFalse(row.uses_oauth)
        self.assertFalse(row.redirect_uri)

    def test_the_fields_are_labelled_the_way_the_console_labels_them(self):
        """Google's console calls them Client ID and Client Secret; a form
        that renames them makes the admin translate while copying. Only the
        Google Workspace level asks for them since #508: Microsoft 365 signs
        in through the Pantalytics app, with nothing to type."""
        arch = self.env['pan.mail.provider'].get_view(
            self.env.ref('pan_mail_pro.view_pan_mail_provider_google_form').id, 'form')['arch']
        for label in ('Client ID', 'Client Secret'):
            with self.subTest(label=label):
                self.assertIn(label, arch)
        self.assertNotIn('tenant', arch)

    def test_the_google_level_links_its_guide_from_a_help_icon(self):
        """How to make the client is the guide's, one (?) beside Client ID
        away; the console link that sat in its own row is gone."""
        arch = self.env['pan.mail.provider'].get_view(
            self.env.ref('pan_mail_pro.view_pan_mail_provider_google_form').id, 'form')['arch']
        self.assertNotIn('Create in Google Cloud', arch)
        self.assertIn('href="https://pantalytics.odoo.com/knowledge/article/116"', arch)
        self.assertIn('aria-label="How to create a Google app"', arch)

    def test_the_name_is_the_label_not_the_code(self):
        """`_rec_name = 'provider'` showed the raw selection value everywhere a
        record shows its name — the setup checklist read "outlook"."""
        row = self.Provider.create({'provider': 'outlook'})
        self.assertEqual(row.display_name, 'Microsoft 365')
        row.provider = 'imap'
        self.assertEqual(row.display_name, 'IMAP / SMTP')

    def test_oauth_providers_get_a_redirect_uri(self):
        # An own app registration: the Pantalytics app has the platform's
        # redirect URI and nothing to paste (tests/test_pantalytics_app.py).
        row = self.Provider.create({'provider': 'outlook', 'registration': 'own'})
        self.assertTrue(row.uses_oauth)
        self.assertTrue(row.redirect_uri)
        self.assertIn('/microsoft_oauth/callback', row.redirect_uri)

    @mute_logger('odoo.sql_db')
    def test_the_database_refuses_a_duplicate_too(self):
        """The uniqueness was declared with `_sql_constraints`, which Odoo 19
        ignores with nothing but a warning — so the table accepted two rows for
        one provider. The Python check above refuses a second row of any kind;
        this asserts the database would too, since that is the one an import
        or a raw INSERT still meets."""
        self.Provider.create({'provider': 'outlook', 'client_id': 'first'})

        with self.assertRaises(IntegrityError):
            self.env.cr.execute("""
                INSERT INTO pan_mail_provider (provider, client_id)
                VALUES ('outlook', 'second')
            """)
