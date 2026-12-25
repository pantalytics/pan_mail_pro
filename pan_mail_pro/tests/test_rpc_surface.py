# -*- coding: utf-8 -*-
"""Every public method on a model answers `call_kw` from any logged-in session.

A group on a menu is not an access rule, and a `sudo()` inside a public
`@api.model` method is a way for anybody to do what that method does. The
Inbox learnt this in 19.0.10.0.0 (`pan.mail.conversation._check_caller`); the
domain list, the Pantalytics connection and the two indexes had not. So this
file walks them as a plain user and expects a refusal, walks the Inbox as a
portal user and on an unconnected instance and expects the same, and it pins
the public surface of the models that search as sudo, so a new public method
there is a decision somebody made rather than a door somebody left open.
"""
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.service.model import get_public_method
from odoo.tests import TransactionCase, new_test_user, tagged

# Public methods that may stay public: they read nothing a plain user could
# not compute themselves, or take a recordset no RPC caller can hand over.
ALLOWED_PUBLIC = {
    'pan.mail.matcher': {'describe', 'thread_keys'},
    # Counts only, over a domain the method fixes itself. `_counts(domain)`
    # took the caller's domain and searched as sudo: a count oracle over
    # every message body, one guess at a time. It is private now.
    'pan.mail.coverage': {
        'counts_since',
        # The three buttons on the coverage form; a button target has to be
        # public, and each opens an ACL-bound list the caller sees filtered.
        'action_view_unlinked', 'action_view_contact_only', 'action_view_all',
    },
    # Codes and counts, nothing that names anyone. `_record()` writes as the
    # superuser on a cursor of its own; public, it let any session fill the
    # ledger and push its own strings into the heartbeat.
    # The Issues list's fix and rows: an issue the caller may read, opening
    # the action its fix names, as the caller.
    'pan.mail.error': {'codes_since', 'signature_since', 'action_open_row', 'action_fix'},
    'pan.mail.message.ref': {'record'},
    'pan.mail.thread.link': {'record', 'record_all'},
    # The whole API the Inbox has. Every one of these starts with
    # `_check_caller()` -- directly, or through `_own_mailbox()` for the five
    # live calls -- which is what the two loops below prove. A method added
    # here is a method added to `CONVERSATION_CALLS` too, or the loops fail.
    'pan.mail.conversation': {
        'failure_remedy', 'inbox_search_view_id', 'folder_counts',
        'search_conversations', 'read_conversation', 'conversation_messages',
        'set_read', 'refresh_read_state', 'record_conversations',
        'inbox_mailboxes', 'inbox_has_mailbox', 'live_mailboxes',
        'live_messages', 'read_live_message', 'import_live_message', 'live_mark', 'link_targets',
        'link_scope', 'new_mail_recipients', 'verify_mailbox_password',
        'activity_store',
    },
    # `get_domains` reads through the caller's own ACL and the three that
    # write or derive ask for a mailbox manager. The rest say yes, no or one
    # sentence.
    'pan.mail.domain': {
        'get_domains', 'set_domains', 'suggest_domains', 'action_add_suggested',
        'is_configured', 'is_internal', 'should_skip', 'configuration_error',
    },
    # Whether set-up is done and what holds it up, in words of its own. What
    # changes the database checks for a mailbox manager, or takes a user
    # record. Ending the first run and reading the proposed domains do
    # neither, so they are private.
    'pan.mail.setup': {
        'answers', 'credentials_set', 'provider_is_connected',
        'notification_mailbox_usable', 'fallback_holds_mail',
        'notification_mailbox_verified', 'blocking_step', 'phase', 'is_ready',
        'blocking_step_label', 'propose_internal_domain',
        'add_new_provider_domain', 'propose_notification_mailbox',
        'first_run_done', 'first_run_mailbox', 'propose_internal_domains',
        'toggle_proposed_domain', 'save_proposed_domains',
        'claim_first_mailbox', 'mailbox_alert', 'step_dots', 'up_and_running',
        'not_ready_error',
    },
}


def public_methods(env, model_name):
    """The public, callable names a model adds over the registry's `base`."""
    # `base` is the registry's own abstract model: every method that web,
    # mail and the ORM hang on all models, and nothing of this module's.
    base = set(dir(type(env['base'])))
    Model = type(env[model_name])
    return {
        name for name in dir(Model)
        if not name.startswith('_') and callable(getattr(Model, name, None))
    } - base


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestRpcSurface(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plain = new_test_user(cls.env, login='rpc_plain', groups='base.group_user')
        cls.portal = new_test_user(cls.env, login='rpc_portal', groups='base.group_portal')
        cls.manager = new_test_user(
            cls.env, login='rpc_manager',
            groups='base.group_user,pan_mail_pro.group_mail_mailbox_manager')
        cls.env['pan.mail.domain'].set_domains(['surface.test'])
        # Enough of a database for every Inbox method to be called with
        # arguments that would work: a mailbox, a contact, a lead.
        cls.mailbox = cls.env['pan.mail.mailbox'].create({
            'email': 'inbox@surface.test',
            'provider': 'imap',
            'mailbox_type': 'shared',
        })
        cls.customer = cls.env['res.partner'].create({
            'name': 'Surface Customer', 'email': 'customer@surface-customer.test',
        })
        cls.lead = cls.env['crm.lead'].create({
            'name': 'Surface lead', 'partner_id': cls.customer.id,
        })

    def _conversation_calls(self):
        """Minimal valid arguments for every public method of the Inbox's
        read layer. Keyed by name so the loops below can ask for a method
        the pin above knows and this map does not, and fail on it."""
        return {
            'failure_remedy': (),
            'inbox_search_view_id': (),
            'folder_counts': (),
            'search_conversations': (),
            'read_conversation': ('crm.lead', self.lead.id),
            'conversation_messages': ('crm.lead', self.lead.id),
            'set_read': ('crm.lead', self.lead.id),
            'refresh_read_state': (),
            'record_conversations': ('crm.lead', self.lead.id),
            'inbox_mailboxes': (),
            'inbox_has_mailbox': (),
            'live_mailboxes': (),
            'live_messages': (self.mailbox.id,),
            'read_live_message': (self.mailbox.id, 'provider-id'),
            'import_live_message': (self.mailbox.id, 'provider-id'),
            'live_mark': (self.mailbox.id, 'provider-id', 'read'),
            'verify_mailbox_password': (self.mailbox.id, 'password'),
            'link_targets': (),
            'link_scope': ('crm.lead',),
            'new_mail_recipients': ('crm.lead', self.lead.id),
            'activity_store': ([],),
        }

    def _every_inbox_method_refuses(self, Conversation, who):
        """Call every public method of `pan.mail.conversation` as `who` and
        expect `_check_caller` to refuse each one before it reads anything.

        The list of methods is read off the model, not written out here, so
        a method added without the guard is a method this loop reaches: it
        has to appear in `_conversation_calls()` to be callable at all, and
        it has to raise once it is.
        """
        calls = self._conversation_calls()
        names = public_methods(self.env, 'pan.mail.conversation')
        missing = names - set(calls)
        self.assertFalse(
            missing,
            f'pan.mail.conversation grew {sorted(missing)}; add the minimal '
            f'arguments to _conversation_calls() so the guard is tested')
        for name in sorted(names):
            with self.subTest(method=name, who=who):
                with self.assertRaises(AccessError):
                    getattr(Conversation, name)(*calls[name])

    def test_the_domain_list_is_a_managers_to_change(self):
        Domains = self.env['pan.mail.domain']
        with self.assertRaises(AccessError):
            Domains.with_user(self.plain).set_domains(['evil.test'])
        self.assertEqual(Domains.get_domains(), ['surface.test'])

        Domains.with_user(self.manager).set_domains(['surface.test', 'second.test'])
        self.assertEqual(sorted(Domains.get_domains()), ['second.test', 'surface.test'])

    def test_the_domain_list_is_not_a_customers_to_read(self):
        """An employee may read the list (`ir.model.access`), a portal user
        may not; what could be on it is a mailbox manager's to ask."""
        Domains = self.env['pan.mail.domain']
        with self.assertRaises(AccessError):
            Domains.with_user(self.portal).get_domains()
        self.assertEqual(Domains.with_user(self.plain).get_domains(), ['surface.test'])
        self.env.company.email = 'info@suggested.test'
        for user in (self.portal, self.plain):
            with self.subTest(user=user.login), self.assertRaises(AccessError):
                Domains.with_user(user).suggest_domains()
        self.assertIn('suggested.test', Domains.with_user(self.manager).suggest_domains())

    def test_the_domain_rules_still_work_for_everybody(self):
        """A send asks them as whoever sends, a customer included."""
        Domains = self.env['pan.mail.domain'].with_user(self.portal)
        self.assertTrue(Domains.is_configured())
        self.assertFalse(Domains.configuration_error())
        self.assertTrue(Domains.is_internal('colleague@surface.test'))
        self.assertFalse(Domains.is_internal('customer@surface-customer.test'))

    def test_the_first_run_is_a_managers_to_end(self):
        Setup = self.env['pan.mail.setup']
        self.env['ir.config_parameter'].sudo().set_param('pan_mail_pro.first_run_done', False)
        self.env['pan.mail.mailbox'].with_context(active_test=False).search([]).write(
            {'sync_enabled': False})
        self.assertNotIn('finish_first_run', public_methods(self.env, 'pan.mail.setup'))
        with self.assertRaises(AccessError):
            self.mailbox.with_user(self.plain).action_start_sync()
        self.assertFalse(Setup.first_run_done())
        self.mailbox.with_user(self.manager).action_start_sync()
        self.assertTrue(Setup.first_run_done())

    def test_the_pantalytics_connection_is_an_administrators(self):
        License = self.env['pan.mail.license']
        link = License.sudo().create({'status': 'canceled'})
        with self.assertRaises(AccessError):
            link.with_user(self.plain).action_check_again()
        with self.assertRaises(AccessError):
            link.with_user(self.plain).action_disconnect()
        self.assertEqual(link.status, 'canceled')

    def test_the_account_page_rows_are_an_administrators(self):
        """The row works on pan_apps' link, which `current()` answers as the
        superuser: its own check would pass for anybody."""
        link = self.env['pan.mail.license'].sudo().create({'status': 'not_connected'})
        apps = self.env['pan.apps.link'].sudo()
        (apps.current() or apps.create({})).write(
            {'status': 'pending', 'device_token': 'surface'})
        with patch.object(type(apps), '_call', return_value=(200, {'status': 'pending'})) as call:
            for who in (self.plain, self.portal, self.manager):
                with self.subTest(who=who.login), self.assertRaises(AccessError):
                    link.with_user(who).action_open_row('check_again')
        call.assert_not_called()

    def test_what_only_our_own_code_calls_is_not_open_to_rpc(self):
        """Ending the first run turns on the sync of every mailbox it held,
        and a Microsoft sign-in is started under the installation's key."""
        for model, name in (('pan.mail.setup', '_finish_first_run'),
                            ('pan.mail.license', 'microsoft_start')):
            with self.subTest(method=name), self.assertRaises(AccessError):
                get_public_method(self.env[model].with_user(self.plain), name)

    def test_the_sudo_lookups_are_not_public(self):
        """`match`, `lookup` and `find_for_record` searched as sudo across every
        document model and answered which record a reference belongs to.
        They are private now; this is what keeps them so."""
        for model_name, allowed in ALLOWED_PUBLIC.items():
            public = public_methods(self.env, model_name)
            self.assertEqual(
                public, allowed,
                f'{model_name} grew a public method; decide whether RPC may call it '
                f'and add it to ALLOWED_PUBLIC, or make it private')

    def test_the_inbox_is_for_internal_users_on_every_method(self):
        """`pan.mail.conversation` answers `call_kw` from any session, and
        the group on its menu protects nothing on its own. Every public
        method is walked as a portal user, `inbox_search_view_id` included:
        a view id is harmless, but the method still asks `_check_caller`, so
        it is not deliberately open and the loop treats it like the rest.

        A plain internal user is the other half: the Inbox is theirs since
        19.0.27.0.0, so the caller check lets them through and what they
        then see is the ORM's business (`tests/test_conversation_api.py`).
        """
        self._every_inbox_method_refuses(
            self.env['pan.mail.conversation'].with_user(self.portal), 'portal user')
        as_plain = self.env['pan.mail.conversation'].with_user(self.plain)
        self.assertEqual(as_plain.search_conversations(in_a_mailbox=True), [])
        self.assertTrue(as_plain.inbox_search_view_id())

    def test_the_inbox_is_closed_on_an_unconnected_instance_on_every_method(self):
        """The second half of `_check_caller`: a mailbox manager on an Odoo
        that is not linked to a Pantalytics account is refused by every
        read, not by the three `tests/test_conversation_api.py` names.
        `pan_mail_pro_real_gate` is what turns the test switch in
        `tests/connected.py` off and asks the real `sync_allowed()`."""
        self.assertFalse(
            self.env['pan.mail.license'].with_context(
                pan_mail_pro_real_gate=True).sync_allowed(),
            'the fixture is not connected, or the gate would not be tested')
        self._every_inbox_method_refuses(
            self.env['pan.mail.conversation'].with_user(self.manager).with_context(
                pan_mail_pro_real_gate=True),
            'manager on an unconnected instance')
