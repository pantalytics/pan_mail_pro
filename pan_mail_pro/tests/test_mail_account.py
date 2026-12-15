# -*- coding: utf-8 -*-
from psycopg2 import IntegrityError

from odoo.exceptions import UserError
from odoo.tests import Form, TransactionCase, tagged
from odoo.tools import mute_logger


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestMailAccount(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Account = cls.env['pan.mail.account']
        cls.user = cls.env['res.users'].create({
            'name': 'Account Owner',
            'login': 'account_owner@test.local',
            'email': 'account_owner@test.local',
        })

    def test_tokens_round_trip_through_encryption(self):
        account = self.Account.create({
            'email': 'user@test.local',
            'provider': 'outlook',
            'user_id': self.user.id,
            'refresh_token': 'secret-refresh',
            'access_token': 'secret-access',
        })
        account.invalidate_recordset()

        self.assertEqual(account._get_refresh_token(), 'secret-refresh')
        self.assertEqual(account._get_access_token(), 'secret-access')

    def test_an_administrator_reads_no_token(self):
        """No read an RPC client can make returns a decrypted token (#352).

        An administrator over XML-RPC, JSON-RPC or an MCP server with an admin
        key gets what `read`, `search_read`, `web_read` and an export give, so
        those are what is asked here, as the administrator and not as the
        superuser. A write through the same field still lands encrypted, and
        the private accessor the provider clients use still decrypts it.
        """
        account = self.Account.create({
            'email': 'leak@test.local', 'provider': 'outlook', 'user_id': self.user.id,
            'refresh_token': 'secret-refresh', 'access_token': 'secret-access',
        })
        account.invalidate_recordset()
        admin = self.env.ref('base.user_admin')
        self.assertTrue(admin.has_group('base.group_system'))
        as_admin = account.with_user(admin)
        Accounts = self.Account.with_user(admin)

        names = list(Accounts.fields_get())
        rows = (as_admin.read(names)
                + Accounts.search_read([('id', '=', account.id)])
                + as_admin.web_read({name: {} for name in names
                                     if Accounts._fields[name].type not in
                                     ('one2many', 'many2many')}))
        exported = as_admin.export_data(['access_token', 'refresh_token'])['datas']
        everything = repr(rows) + repr(exported)
        self.assertNotIn('secret-refresh', everything)
        self.assertNotIn('secret-access', everything)

        # The IMAP/SMTP password is the same kind of key, and the same rule.
        imap = self.Account.create({
            'email': 'imap-leak@test.local', 'provider': 'imap',
            'imap_host': 'imap.test.local', 'smtp_host': 'smtp.test.local',
            'password': 'secret-password',
        })
        imap.invalidate_recordset()
        as_admin_imap = imap.with_user(admin)
        leaked = (repr(as_admin_imap.read(names))
                  + repr(Accounts.search_read([('id', '=', imap.id)]))
                  + repr(as_admin_imap.web_read({'password': {}}))
                  + repr(as_admin_imap.export_data(['password'])['datas']))
        self.assertNotIn('secret-password', leaked)
        self.assertEqual(imap._get_password(), 'secret-password')

        # Writing through the field is still how a token is stored, and the
        # server side reads it back through the method RPC cannot call.
        as_admin.write({'refresh_token': 'rotated-refresh'})
        self.assertNotIn('rotated-refresh', repr(as_admin.read(['refresh_token'])))
        self.assertEqual(account._get_refresh_token(), 'rotated-refresh')
        self.assertEqual(account._get_access_token(), 'secret-access')

    def test_a_write_does_not_echo_any_of_the_three(self):
        """Write and read back in one transaction, the way `web_save` does,
        for each write-only field: the value is stored and not handed back."""
        admin = self.env.ref('base.user_admin')
        account = self.Account.create({
            'email': 'echo@test.local', 'provider': 'imap',
            'imap_host': 'imap.test.local', 'smtp_host': 'smtp.test.local',
        })
        as_admin = account.with_user(admin)
        for name in ('access_token', 'refresh_token', 'password'):
            with self.subTest(field=name):
                value = f'written-{name}'
                as_admin.write({name: value})
                self.assertFalse(as_admin[name])
                self.assertFalse(as_admin.read([name])[0][name])
                self.assertFalse(as_admin.search_read(
                    [('id', '=', account.id)], [name])[0][name])
                saved = as_admin.web_save({name: value + '-2'}, {name: {}})
                self.assertFalse(saved[0][name])
                self.assertEqual(getattr(account, f'_get_{name}')(), value + '-2')

    def test_an_imap_account_is_edited_without_retyping_its_password(self):
        """The password reads as empty, so the form may ask for it only while
        none is stored; a save of another field leaves the stored one."""
        admin = self.env.ref('base.user_admin')
        account = self.Account.create({
            'email': 'edit@test.local', 'provider': 'imap',
            'imap_host': 'imap.test.local', 'smtp_host': 'smtp.test.local',
            'password': 'kept-password',
        })
        account.invalidate_recordset()
        view = 'pan_mail_pro.view_pan_mail_account_form'
        with Form(account.with_user(admin), view=view) as form:
            self.assertFalse(form.password)
            form.smtp_host = 'smtp2.test.local'
        self.assertEqual(account.smtp_host, 'smtp2.test.local')
        self.assertEqual(account._get_password(), 'kept-password')

        account.password = False
        with self.assertRaises(AssertionError):
            with Form(account.with_user(admin), view=view) as form:
                form.smtp_host = 'smtp3.test.local'

    def test_the_send_path_still_gets_the_token(self):
        """The provider client is the reader the fields used to serve."""
        account = self.Account.create({
            'email': 'send@test.local', 'provider': 'outlook', 'user_id': self.user.id,
            'refresh_token': 'secret-refresh', 'access_token': 'secret-access',
        })
        account.invalidate_recordset()
        client = self.env['microsoft.graph.client']
        self.assertEqual(client.get_valid_token(account), 'secret-access')

    def test_tokens_are_not_stored_in_plain_text(self):
        account = self.Account.create({
            'email': 'user@test.local',
            'provider': 'outlook',
            'user_id': self.user.id,
            'refresh_token': 'secret-refresh',
        })
        account.invalidate_recordset()

        self.assertNotEqual(account.refresh_token_encrypted, 'secret-refresh')
        self.assertNotIn('secret-refresh', account.refresh_token_encrypted or '')

    def test_connected_follows_the_refresh_token(self):
        """A refresh token is what makes an account outlive the next hour."""
        account = self.Account.create({
            'email': 'user@test.local', 'provider': 'outlook', 'user_id': self.user.id,
        })
        self.assertFalse(account.connected)

        account.refresh_token = 'secret-refresh'
        self.assertTrue(account.connected)

    def test_service_account_needs_no_user(self):
        """A Gmail shared mailbox has credentials but no Odoo user behind it."""
        account = self.Account.create({'email': 'sales@company.test', 'provider': 'outlook'})

        self.assertTrue(account)
        self.assertFalse(account.user_id)

    def test_many_service_accounts_can_coexist(self):
        """UNIQUE(user_id, provider) must not collapse service accounts together.

        Postgres treats NULLs as distinct in a unique index, which is exactly
        what makes this work. Anyone "fixing" the constraint with COALESCE would
        silently limit the whole database to one service account per provider.
        """
        self.Account.create({'email': 'sales@company.test', 'provider': 'outlook'})
        self.Account.create({'email': 'support@company.test', 'provider': 'outlook'})
        self.env.cr.flush()

        service_accounts = self.Account.search([
            ('user_id', '=', False), ('provider', '=', 'outlook'),
        ])
        self.assertEqual(len(service_accounts), 2)

    def test_the_oauth_callback_lands_on_an_account(self):
        """_store_tokens is the one write path a consent screen comes back to."""
        user = self.env['res.users'].create({
            'name': 'Fresh Connection', 'login': 'fresh@test.local', 'email': 'fresh@test.local',
        })

        self.Account._store_tokens(
            'outlook', user, 'fresh@test.local', 'new-access', 'new-refresh', False)

        account = self.Account.search([('user_id', '=', user.id), ('provider', '=', 'outlook')])
        self.assertEqual(len(account), 1)
        self.assertEqual(account.email, 'fresh@test.local')
        self.assertEqual(account._get_refresh_token(), 'new-refresh')

    def test_a_reauthorization_keeps_a_refresh_token_it_was_not_given(self):
        """Google issues a refresh token once and never again.

        Overwriting the stored one with the empty value of a later consent is
        how an account silently stops working an hour after re-authorizing.
        """
        account = self.Account.create({
            'email': 'again@test.local', 'provider': 'gmail', 'user_id': self.user.id,
            'refresh_token': 'the-only-one', 'access_token': 'old-access',
        })

        self.Account._store_tokens(
            'gmail', self.user, 'again@test.local', 'fresh-access', None, False)
        account.invalidate_recordset()

        self.assertEqual(account._get_refresh_token(), 'the-only-one')
        self.assertEqual(account._get_access_token(), 'fresh-access')

    def test_consenting_as_another_address_is_refused_not_merged(self):
        """Tokens for B on a row that says A would send from A with B's token
        and grow a second personal mailbox. Disconnect first is the way."""
        account = self.Account.create({
            'email': 'first@test.local', 'provider': 'outlook', 'user_id': self.user.id,
            'refresh_token': 'first-refresh', 'access_token': 'first-access',
        })
        with self.assertRaisesRegex(UserError, 'connected as first@test.local'):
            self.Account._store_tokens(
                'outlook', self.user, 'second@test.local', 'second-access', 'second-refresh', False)
        account.invalidate_recordset()
        self.assertEqual(account.email, 'first@test.local')
        self.assertEqual(account._get_refresh_token(), 'first-refresh')
        # The same address in another case is the same address.
        self.Account._store_tokens(
            'outlook', self.user, 'First@Test.local', 'again', None, False)
        account.invalidate_recordset()
        self.assertEqual(account._get_access_token(), 'again')

    def test_after_disconnect_another_address_is_accepted_and_the_old_mailbox_retires(self):
        """The remedy the refusal names must work: Disconnect, then consent as
        the other address. The row follows the person, the old personal
        mailbox is archived and is no longer their default."""
        self.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        account = self.Account.create({
            'email': 'first@test.local', 'provider': 'outlook', 'user_id': self.user.id,
            'refresh_token': 'first-refresh', 'access_token': 'first-access',
        })
        old_mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'first@test.local', 'owner_user_id': self.user.id})
        self.assertEqual(old_mailbox.mailbox_type, 'personal')
        self.user.x_default_mailbox_id = old_mailbox

        self.user.action_disconnect_mailbox('outlook')
        account.invalidate_recordset()
        self.assertFalse(account.connected)

        self.Account._store_tokens(
            'outlook', self.user, 'second@test.local', 'second-access', 'second-refresh', False)
        account.invalidate_recordset()
        self.assertEqual(account.email, 'second@test.local')
        self.assertEqual(account._get_refresh_token(), 'second-refresh')
        self.assertFalse(old_mailbox.active)
        self.assertFalse(self.user.x_default_mailbox_id)

    def test_stored_connection_flag_follows_the_account(self):
        """x_pan_mail_connected is stored and drives the mailbox owner domains.

        If the depends chain to the account breaks, this field stops updating
        and the dropdown quietly empties out.
        """
        self.assertFalse(self.user.x_pan_mail_connected)

        account = self.Account.create({
            'email': 'toggle@test.local', 'provider': 'outlook', 'user_id': self.user.id,
            'refresh_token': 'some-refresh',
        })
        self.assertTrue(self.user.x_pan_mail_connected)

        account.refresh_token = False
        self.assertFalse(self.user.x_pan_mail_connected)

    def test_disconnect_clears_the_account(self):
        self.Account.create({
            'email': 'bye@test.local', 'provider': 'outlook', 'user_id': self.user.id,
            'access_token': 'a', 'refresh_token': 'r',
        })

        self.user.action_disconnect_mailbox('outlook')

        account = self.Account.search([('user_id', '=', self.user.id)])
        self.assertFalse(account.refresh_token_encrypted)
        self.assertFalse(account.access_token_encrypted)
        self.assertFalse(self.user.x_pan_mail_connected)

    def test_disconnect_clears_an_imap_password_too(self):
        """IMAP has no token; its credential is the password, and a button
        that says "disconnected" while the password stays is lying."""
        self.Account.create({
            'email': 'imap@test.local', 'provider': 'imap', 'user_id': self.user.id,
            'password': 'secret',
        })

        self.user.action_disconnect_mailbox('imap')

        account = self.Account.search([('user_id', '=', self.user.id)])
        self.assertFalse(account.password_encrypted)
        self.assertFalse(self.user.x_pan_mail_connected)

    def test_disconnecting_one_provider_keeps_the_other(self):
        """Two providers, one user: revoking one is not revoking both."""
        self.Account.create({
            'email': 'both@test.local', 'provider': 'outlook', 'user_id': self.user.id,
            'refresh_token': 'ms',
        })
        self.Account.create({
            'email': 'both@gmail.test', 'provider': 'gmail', 'user_id': self.user.id,
            'refresh_token': 'goog',
        })

        self.user.action_disconnect_mailbox('outlook')

        self.assertTrue(self.user.x_pan_mail_connected)
        self.assertTrue(self.Account._for_user(self.user, 'gmail').connected)

    def test_archived_user_keeps_readable_credentials(self):
        """Archived accounts stay reachable from the user.

        The One2many carries active_test=False for exactly this: otherwise a
        stored recompute would report an archived user as disconnected and the
        difference would only show up in a mailbox that stopped sending.
        """
        account = self.Account.create({
            'email': 'archived@test.local', 'provider': 'outlook', 'user_id': self.user.id,
            'refresh_token': 'still-valid',
        })
        account.active = False
        self.user.invalidate_recordset()

        self.assertIn(account, self.user.x_pan_mail_account_ids)
        self.assertTrue(self.user.x_pan_mail_connected)

    @mute_logger('odoo.sql_db')
    def test_user_cannot_have_two_accounts_on_one_provider(self):
        self.Account.create({
            'email': 'user@test.local', 'provider': 'outlook', 'user_id': self.user.id,
        })
        with self.assertRaises(IntegrityError):
            self.Account.create({
                'email': 'other@test.local', 'provider': 'outlook', 'user_id': self.user.id,
            })
            self.env.cr.flush()
