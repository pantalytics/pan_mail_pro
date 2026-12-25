# -*- coding: utf-8 -*-
"""
The internal-domain gate.

These tests exist because of a production incident: a database was never given
a list of internal domains, the filter read that as "nothing is internal", and
internal email — including confidential threads — was synced into Odoo where
anyone with record access could read it. The filter did not fail; it failed
*open*, which is worse, because nothing said so.

So what is under test here is mostly the absence of configuration:
- an empty list must block incoming sync rather than sync everything
- turning the filter off must be a deliberate act, not a default
- the block must be reachable from both directions (saving a mailbox, and a
  list emptied after the fact)
"""
from unittest.mock import patch

from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger
from .common import groups_field


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestInternalDomainParsing(TransactionCase):
    """Whatever an admin types has to end up as clean domains."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Domains = cls.env['pan.mail.domain']

    def test_parses_separators_and_case(self):
        self.assertEqual(
            self.Domains._parse('Company.com, second.NL;third.be\nfourth.de'),
            ['company.com', 'second.nl', 'third.be', 'fourth.de'],
        )

    def test_strips_at_sign_and_full_addresses(self):
        """Admins paste `@company.com` and `info@company.com`. Both mean the domain."""
        self.assertEqual(
            self.Domains._parse('@company.com, info@other.com'),
            ['company.com', 'other.com'],
        )

    def test_drops_duplicates_and_junk(self):
        self.assertEqual(
            self.Domains._parse('company.com, COMPANY.COM, , localhost'),
            ['company.com'],
        )

    def test_roundtrip(self):
        self.Domains.set_domains(['Company.COM', ' second.nl '])
        self.assertEqual(self.Domains.get_domains(), ['company.com', 'second.nl'])


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestInternalDomainGate(TransactionCase):
    """An unconfigured database must not sync."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Domains = cls.env['pan.mail.domain']
        cls.Mailbox = cls.env['pan.mail.mailbox']
        cls.user = cls.env['res.users'].create({
            'name': 'Gate Owner', 'login': 'gate@test.local', 'email': 'gate@test.local',
            groups_field(cls.env): [(6, 0, [cls.env.ref('base.group_user').id])],
        })
        cls.env['pan.mail.account'].sudo().create({
            'email': 'gate@test.local', 'provider': 'outlook', 'user_id': cls.user.id,
            'refresh_token': 'fake-refresh', 'access_token': 'fake-access',
        })
        # A notification mailbox has to exist before any mailbox may sync; that
        # is a separate, already-tested rule and would otherwise mask this one.
        # The gate now guards every mailbox, so the fixture opens it to build
        # its own scaffolding and closes it again below.
        cls.Domains.set_domains(['gate.test'])
        cls.notification_mailbox = cls.Mailbox.create({
            'email': 'notifications@gate.test',
            'is_notification_mailbox': True,
            'owner_user_id': cls.user.id,
        })
        cls.Domains.set_domains([])

    def _sync_mailbox(self, **vals):
        base = {
            'email': 'support@gate.test',
            'owner_user_id': self.user.id,
            'sync_level': 'everyone',
        }
        base.update(vals)
        return self.Mailbox.create(base)

    def test_enabling_sync_without_domains_is_refused(self):
        with self.assertRaises(ValidationError):
            self._sync_mailbox()

    def test_enabling_sync_with_domains_is_allowed(self):
        self.Domains.set_domains(['gate.test'])
        mailbox = self._sync_mailbox()
        self.assertEqual(mailbox.sync_level, 'everyone')

    def test_a_send_only_mailbox_is_blocked_too(self):
        """The gate moved from the sync switch to the mailbox.

        It used to let a send-only mailbox through, on the reasoning that
        sending has no leak to prevent. True of that mailbox on that day, and
        the reason the setting read as an option belonging to sync — right up
        until somebody flipped the switch. A mailbox is where Mail Pro takes
        over the company's mail, so it is where the question gets asked.
        """
        with self.assertRaises(ValidationError):
            self._sync_mailbox(sync_level='replies')

    def test_domains_let_a_send_only_mailbox_through(self):
        self.Domains.set_domains(['gate.test'])
        mailbox = self._sync_mailbox(sync_level='replies')
        self.assertEqual(mailbox.sync_level, 'replies')

    def test_sync_run_refuses_when_domains_removed_later(self):
        """The constraint guards configuration; this guards the list being emptied."""
        self.Domains.set_domains(['gate.test'])
        mailbox = self._sync_mailbox()
        self.Domains.set_domains([])

        with self.assertRaises(UserError):
            self.env['pan.mail.fetcher']._process_mailbox(mailbox)

    def test_cron_records_the_block_on_the_mailbox(self):
        """A blocked sync must be visible, not just logged.

        Emptying the list puts the module back into the setup phase, so the
        cron stops before it fetches anything — but it still says so on the
        mailbox, which is where somebody looks.
        """
        self.Domains.set_domains(['gate.test'])
        mailbox = self._sync_mailbox()
        mailbox.write({'state': 'active'})
        self.Domains.set_domains([])

        self.env['pan.mail.fetcher']._cron_fetch_incoming_mail()

        self.assertEqual(mailbox.state, 'error')
        self.assertIn('still being set up', mailbox.error_message)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestInternalDomainFiltering(TransactionCase):
    """Who gets skipped, and who decides."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Domains = cls.env['pan.mail.domain']
        cls.Domains.set_domains(['company.com'])
        cls.mailbox = cls.env['pan.mail.mailbox'].create({
            'email': 'info@company.com',
        })

    def test_internal_sender_is_skipped(self):
        self.assertTrue(self.Domains.should_skip('colleague@company.com', self.mailbox))

    def test_external_sender_is_kept(self):
        self.assertFalse(self.Domains.should_skip('customer@example.com', self.mailbox))

    def test_there_is_no_opt_out(self):
        """The filter has no off switch, globally or per mailbox.

        The old global parameter is still readable by anything that kept a
        reference to it; setting it must change nothing. See ARCHITECTURE.md
        §9.12 for why the escape hatch was removed rather than defaulted off.
        """
        self.env['ir.config_parameter'].sudo().set_param(
            'pan_mail_pro.sync_internal_email', 'True'
        )
        self.assertTrue(self.Domains.should_skip('colleague@company.com', self.mailbox))
        self.assertNotIn('exclude_internal', self.env['pan.mail.mailbox']._fields)

    def test_empty_list_no_longer_means_nothing_is_internal(self):
        """The original bug, pinned.

        With no domains configured `is_internal` is False for everything — but
        that state is now unreachable for a syncing mailbox, because the gate
        refuses it. This asserts the pairing, not just the filter.
        """
        self.Domains.set_domains([])
        self.assertFalse(self.Domains.is_internal('colleague@company.com'))
        self.assertTrue(self.Domains.configuration_error())

    def test_a_set_the_caller_already_read_is_not_read_again(self):
        """The fetcher reads the list once per run and asks per party.

        What is passed decides, and the list is not consulted: a set naming a
        domain that is not configured says internal, and a set missing the
        configured one says external.
        """
        Domain = type(self.Domains)
        with patch.object(Domain, '_get_domains', autospec=True,
                          side_effect=AssertionError('read the list')):
            self.assertTrue(self.Domains.is_internal(
                'x@other.example', domains=frozenset({'other.example'})))
            self.assertFalse(self.Domains.is_internal(
                'colleague@company.com', domains=frozenset({'other.example'})))
            self.assertTrue(self.Domains.should_skip(
                'x@other.example', self.mailbox, domains=frozenset({'other.example'})))

    def test_an_empty_set_passed_in_answers_like_an_empty_list(self):
        """Fail-closed stays where it is: the run refuses to start on an empty
        list (`configuration_error`), and an empty set is not a wildcard."""
        self.assertFalse(self.Domains.is_internal(
            'colleague@company.com', domains=frozenset()))
        self.assertTrue(self.Domains.is_internal('colleague@company.com'),
                        'None still reads the list')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestInternalDomainSuggestions(TransactionCase):
    """Filling the list in must be easier than skipping it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Domains = cls.env['pan.mail.domain']
        cls.Domains.set_domains(['scaffolding.test'])
        cls.env['pan.mail.mailbox'].create({
            'email': 'info@suggested.test',
        })

    def test_mailbox_domains_are_suggested(self):
        self.assertIn('suggested.test', self.Domains.suggest_domains())

    def test_a_public_mail_domain_is_never_suggested(self):
        """A company running on a gmail.com address does not own gmail.com.
        Three migrations apply the suggestion unattended, so the filter has to
        hold for every source, not only for user addresses."""
        self.env.company.email = 'owner@gmail.com'
        self.assertNotIn('gmail.com', self.Domains.suggest_domains())

    def test_the_odoo_host_is_never_suggested(self):
        """Odoo.sh names the database `<name>.odoo.com` and creates its alias
        domain on that host, so a fresh database offered "Add
        rutgerhofste-mail-pro-test-03.odoo.com" as its company domain (3 Nov,
        #382). Nobody's mail lives on the host Odoo answers on, wherever it
        runs."""
        self.env['ir.config_parameter'].sudo().set_param(
            'web.base.url', 'https://Shop.Example-Host.test:8069')
        self.env['mail.alias.domain'].sudo().create([
            {'name': 'rutgerhofste-mail-pro-test-03.odoo.com'},
            {'name': 'shop.example-host.test'},
        ])
        self.env.company.email = 'admin@odoo.com'
        suggested = self.Domains.suggest_domains()
        for hosting in ('rutgerhofste-mail-pro-test-03.odoo.com', 'odoo.com',
                        'shop.example-host.test'):
            self.assertNotIn(hosting, suggested)
        self.assertIn('suggested.test', suggested, 'a real mail domain is still offered')

    def test_a_domain_that_only_looks_like_odoo_com_is_kept(self):
        self.env['mail.alias.domain'].sudo().create({'name': 'myodoo.com'})
        self.assertIn('myodoo.com', self.Domains.suggest_domains())

    def test_a_mailbox_domain_is_suggested_whatever_is_configured(self):
        """The suggestion describes the database, not the current list: an
        admin who typed one domain still gets offered the rest."""
        self.Domains.set_domains(['elsewhere.test'])
        self.assertIn('suggested.test', self.Domains.suggest_domains())


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestInternalDomainSuggestion(TransactionCase):
    """Where the suggested domains come from, and what they leave out.

    A list built from mailboxes alone misses a company that acquired another
    one: it has colleagues on the second domain long before it has mailboxes
    there. The users are the source that matters. The shape is: every mailbox
    on one domain, a colleague on another.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Domains = cls.env['pan.mail.domain']
        cls.Domains.set_domains(['scaffolding.test'])
        cls.Mailbox = cls.env['pan.mail.mailbox']
        cls.Mailbox.create({
            'email': 'info@first.test',
        })
        # `no_reset_password` because creating a user with an email otherwise
        # sends the signup mail, and by this point the mailbox above has already
        # switched Odoo's outgoing mail onto the provider.
        cls.colleague = cls.env['res.users'].with_context(
            no_reset_password=True
        ).create({
            'name': 'Colleague On Another Domain',
            'login': 'wvb@second.test',
            'email': 'wvb@second.test',
            groups_field(cls.env): [(6, 0, [cls.env.ref('base.group_user').id])],
        })

    def test_a_colleagues_domain_is_suggested(self):
        """The source that catches a second domain. A company that acquired
        another one has colleagues on it long before it has mailboxes on it."""
        self.assertIn('second.test', self.Domains.suggest_domains())

    def test_a_customer_with_a_login_is_not_the_company(self):
        """Portal users have logins too, and folding their domain in would mark
        a customer's mail internal and quietly stop syncing it."""
        portal = self.env['res.users'].with_context(
            no_reset_password=True
        ).create({
            'name': 'Customer With Portal Access',
            'login': 'buyer@customer.test',
            'email': 'buyer@customer.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_portal').id])],
        })
        self.assertTrue(portal.share, "fixture must be a share user to prove this")
        self.assertNotIn('customer.test', self.Domains.suggest_domains())

    def test_odoobot_does_not_put_example_com_in_the_list(self):
        """Every Odoo database ever created ships OdooBot on
        `odoobot@example.com`, so a derivation that read inactive users put
        `example.com` in every suggested list. Pollution rather than a leak --
        no real mail comes from there -- but the list is shown to the admin as
        "your domains", and one visibly wrong entry makes the whole derivation
        look untrustworthy."""
        self.assertNotIn('example.com', self.Domains.suggest_domains())

    def test_an_archived_colleague_is_not_a_source(self):
        """Somebody who left is not evidence of a domain the company sends on
        today, and archived users are where the OdooBot address hid."""
        archived = self.env['res.users'].with_context(
            no_reset_password=True
        ).create({
            'name': 'Colleague Who Left',
            'login': 'gone@third.test',
            'email': 'gone@third.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })
        archived.action_archive()
        self.assertNotIn('third.test', self.Domains.suggest_domains())

    def test_applying_the_suggestion_carries_every_domain_it_named(self):
        """The property the "Add" button promises.

        Hardcoding the expected domains would test this fixture rather than the
        rule: any database carries users the fixture did not create, and the
        real question is whether one click puts all of them on the list.
        """
        suggested = self.Domains.suggest_domains()
        self.Domains.set_domains(suggested)

        self.assertTrue(set(suggested) <= set(self.Domains.get_domains()))

    def test_the_list_s_add_button_adds_what_it_named(self):
        """The Internal domains list's Add button (#382): every suggested
        domain on the list, nothing removed, nothing twice."""
        suggested = self.Domains.suggest_domains()
        before = set(self.Domains.get_domains())
        self.Domains.action_add_suggested()
        self.assertEqual(set(self.Domains.get_domains()), before | set(suggested))
        self.Domains.action_add_suggested()
        self.assertEqual(len(self.Domains.get_domains()),
                         len(before | set(suggested)), 'a second click adds nothing')

    def test_only_a_mailbox_manager_adds_the_suggestion(self):
        clerk = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Clerk', 'login': 'clerk@first.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })
        with self.assertRaises(AccessError):
            self.Domains.with_user(clerk).action_add_suggested()

    def test_a_personal_address_does_not_drag_its_provider_in(self):
        """A colleague whose Odoo login is a personal address must not put a
        mail provider's domain on the internal list. Marking it internal stops
        syncing every customer on that provider, silently."""
        self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Colleague With A Personal Login',
            'login': 'someone@gmail.com',
            'email': 'someone@gmail.com',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })

        self.assertNotIn('gmail.com', self.Domains.suggest_domains())

    def test_an_empty_list_is_the_one_thing_that_is_refused(self):
        """Absent is a gate; anything else about the list is the admin's
        choice. A mailbox on a domain that is not listed is treated as
        external, which is the setting doing its job, not a mistake."""
        self.Domains.set_domains([])

        self.assertIsNotNone(self.Domains.configuration_error())

    def _settings_with(self, domains):
        rows = self.Domains.create([{'name': d} for d in domains])
        return self.env['res.config.settings'].create({
            'x_internal_domain_ids': [(6, 0, rows.ids)],
        })

    def test_saving_settings_never_deletes_a_domain(self):
        """The list is edited in its own table now, so a settings page built
        before a domain was added must not take it away again."""
        settings = self._settings_with(self.Domains.suggest_domains())
        added = self.Domains.create({'name': 'later.test'})

        settings.set_values()

        self.assertIn(added.name, self.Domains.get_domains())

    def test_a_domain_is_cleaned_on_the_way_in(self):
        """An admin pastes an address or a stray @; a domain comes out."""
        self.assertEqual(self.Domains.create({'name': '@Company.COM'}).name, 'company.com')
        self.assertEqual(
            self.Domains.create({'name': 'jan@voorbeeld.test'}).name, 'voorbeeld.test')
        with self.assertRaises(ValidationError):
            self.Domains.create({'name': 'not a domain'})


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestDomainUniqueness(TransactionCase):
    """One domain, one row. Declared with `_sql_constraints` until 19.0.6.5.4,
    which Odoo 19 ignores, so the list happily held the same domain twice."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Domains = cls.env['pan.mail.domain']

    @mute_logger('odoo.sql_db')
    def test_the_same_domain_cannot_be_listed_twice(self):
        self.Domains.create({'name': 'company.com'})

        with self.assertRaises(IntegrityError):
            self.Domains.create({'name': 'company.com'})
            self.env.cr.flush()
