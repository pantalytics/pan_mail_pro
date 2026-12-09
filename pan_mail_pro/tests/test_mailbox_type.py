# -*- coding: utf-8 -*-
"""Two questions about a mailbox, and the one setting beside them.

`mailbox_type` is the sending policy: an owner on their own address makes a
personal mailbox, no owner or an owner on a different address (whose token
reads it, on Microsoft) a shared one, and the notification mailbox is
personal whatever its address. It is never shown.

`provider_type` is the Type on screen: what Microsoft 365 or Google says the
mailbox is, Personal or Shared, with the owner rule standing in until the
first check and the notification flag never counting (#371).

Notification is exactly one mailbox: ticking one moves it, unticking the
last is refused.
"""
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.pan_mail_pro.models.mail_provider_client import (
    ADDRESS_KIND_TYPES,
    ADDRESS_KINDS,
    access_shape,
    get_provider_client,
)

from .common import MailProTestCase


@tagged('post_install', '-at_install', 'pan_mail_pro')
class TestMailboxTypeIsDerived(MailProTestCase):

    def test_fixture_types_follow_from_their_owners(self):
        self.assertEqual(self.personal_mailbox.mailbox_type, 'personal')
        self.assertEqual(self.shared_mailbox.mailbox_type, 'shared')
        self.assertEqual(self.notification_mailbox.mailbox_type, 'personal')

    def test_no_owner_is_shared(self):
        mailbox = self.env['pan.mail.mailbox'].create({'email': 'team@company.test'})
        self.assertEqual(mailbox.mailbox_type, 'shared')

    def test_owner_on_another_address_is_shared(self):
        """The Microsoft shape: a person's token reads the team's address."""
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'support@company.test',
            'owner_user_id': self.salesperson.id,
        })
        self.assertEqual(mailbox.mailbox_type, 'shared')
        self.assertTrue(mailbox._is_sendable_by(self.other_user))

    def test_owner_on_their_own_address_is_personal(self):
        """Their own address is the one their grant carries, or the one on
        their user record, in any case."""
        by_grant = self.env['pan.mail.mailbox'].create({
            'email': 'Other@Test.local',
            'owner_user_id': self.other_user.id,
        })
        self.assertEqual(by_grant.mailbox_type, 'personal')
        self.assertFalse(by_grant._is_sendable_by(self.salesperson))

        unconnected = self._silent('res.users').create({
            'name': 'Not Yet', 'login': 'notyet@test.local', 'email': 'notyet@test.local',
        })
        by_record = self.env['pan.mail.mailbox'].create({
            'email': 'notyet@test.local',
            'owner_user_id': unconnected.id,
        })
        self.assertEqual(by_record.mailbox_type, 'personal')

    def test_type_follows_the_owner_when_it_changes(self):
        """Both legs of the rule are live: the owner's grant and the owner."""
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'support@company.test',
            'owner_user_id': self.other_user.id,
        })
        self.assertEqual(mailbox.mailbox_type, 'shared')
        self.other_user.x_pan_mail_account_ids.write({'email': 'support@company.test'})
        self.assertEqual(mailbox.mailbox_type, 'personal')
        mailbox.owner_user_id = False
        self.assertEqual(mailbox.mailbox_type, 'shared')

    def test_a_value_passed_in_does_not_stick(self):
        """Callers that still say the word are told what it is."""
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'team@company.test', 'mailbox_type': 'personal',
        })
        self.assertEqual(mailbox.mailbox_type, 'shared')

    def test_the_connect_flow_yields_a_personal_mailbox(self):
        """What `_claim_personal_mailbox` creates: the address the provider
        just reported, on the user who authorized it."""
        user = self._silent('res.users').create({
            'name': 'New Hire', 'login': 'hire@test.local', 'email': 'hire@test.local',
        })
        self.connect(user, email='hire@company.test')
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'hire@company.test', 'provider': 'outlook',
            'owner_user_id': user.id,
        })
        self.assertEqual(mailbox.mailbox_type, 'personal')


@tagged('post_install', '-at_install', 'pan_mail_pro')
class TestClaimComparesTheWholeAddress(MailProTestCase):
    """The connect flow's mailbox lookup: an `_` in the address is a
    letter, not a wildcard that finds somebody else's mailbox."""

    def test_an_underscore_is_not_a_wildcard(self):
        from types import SimpleNamespace
        from odoo.addons.pan_mail_pro.controllers.main import MailProOAuthController
        user = self._silent('res.users').create({
            'name': 'Ann', 'login': 'a_b@gate-fixture.test', 'email': 'a_b@gate-fixture.test',
        })
        self.connect(user, email='a_b@gate-fixture.test')
        other = self.env['pan.mail.mailbox'].create({
            'email': 'axb@gate-fixture.test', 'provider': 'outlook'})
        with patch('odoo.addons.pan_mail_pro.controllers.main.request',
                   SimpleNamespace(env=self.env)):
            MailProOAuthController()._claim_personal_mailbox(
                user, 'outlook', 'A_B@gate-fixture.test')
        mine = self.env['pan.mail.mailbox'].search(
            [('owner_user_id', '=', user.id), ('id', '!=', other.id)])
        self.assertEqual(mine.email.lower(), 'a_b@gate-fixture.test')
        self.assertFalse(other.owner_user_id, 'the other mailbox is left alone')


@tagged('post_install', '-at_install', 'pan_mail_pro')
class TestAnAliasIsTheOwnersOwn(MailProTestCase):
    """#506, Qubic CNC: Fabio signs in as fabio@qubiccnc.com and his mailbox
    is fabio@qubiccnc.nl, a second domain of the same Exchange mailbox. The
    string match called it shared; the provider's list of the sign-in's
    addresses calls it his."""

    GRAPH = ('odoo.addons.pan_mail_pro.models.providers.microsoft.graph_client.'
             'MicrosoftGraphClient')

    def _fabio(self, own_addresses=None):
        user = self._silent('res.users').create({
            'name': 'Fabio', 'login': 'fabio@qubic.test', 'email': 'fabio@qubic.test',
        })
        account = self.connect(user, email='fabio@qubic.test')
        if own_addresses:
            account.own_addresses = own_addresses
        return user, account

    def test_an_alias_the_provider_listed_is_personal(self):
        user, _account = self._fabio('fabio@qubic.test fabio@qubic.nl')
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'Fabio@Qubic.NL', 'provider': 'outlook', 'owner_user_id': user.id,
        })
        self.assertEqual(mailbox.mailbox_type, 'personal')
        self.assertTrue(mailbox.owner_is_address)
        self.assertFalse(mailbox._is_sendable_by(self.other_user))

    def test_without_the_list_the_string_match_stands(self):
        """A grant that never named its aliases: the address alone, as before."""
        user, account = self._fabio()
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'fabio@qubic.nl', 'provider': 'outlook', 'owner_user_id': user.id,
        })
        self.assertEqual(mailbox.mailbox_type, 'shared')
        account.own_addresses = 'fabio@qubic.test fabio@qubic.nl'
        self.assertEqual(mailbox.mailbox_type, 'personal', 'recomputed on the answer')

    def test_another_persons_alias_is_still_shared(self):
        """Somebody else's list does not make an address yours."""
        _fabio, _account = self._fabio('fabio@qubic.test fabio@qubic.nl')
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'fabio@qubic.nl', 'provider': 'outlook',
            'owner_user_id': self.other_user.id,
        })
        self.assertEqual(mailbox.mailbox_type, 'shared')

    def test_the_access_check_asks_an_older_grant_once(self):
        """A grant stored before consent asked: the hourly check asks the
        provider for the addresses on the shape that needs it, and the
        mailbox turns personal on the answer."""
        user, account = self._fabio()
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'fabio@qubic.nl', 'provider': 'outlook', 'owner_user_id': user.id,
        })
        self.assertEqual(mailbox.mailbox_type, 'shared')
        with patch(f'{self.GRAPH}.account_addresses',
                   return_value=['fabio@qubic.test', 'fabio@qubic.nl']) as asked, \
                patch(f'{self.GRAPH}.inspect_mailbox',
                      return_value=access_shape(kind='mailbox', can_read='yes')):
            mailbox._verify_access()
            mailbox._verify_access()
        self.assertEqual(asked.call_count, 1, 'asked once, not every hour')
        self.assertEqual(account.own_addresses, 'fabio@qubic.test fabio@qubic.nl')
        self.assertEqual(mailbox.mailbox_type, 'personal')

    def test_the_hourly_check_keeps_a_shared_mailbox_colleagues_send_from(self):
        """An alias listed in the background must not make a mailbox people
        send from personal: their next mail would be refused. It stays
        shared, and its chatter says why and what to do."""
        user, account = self._fabio()
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'fabio@qubic.nl', 'provider': 'outlook', 'owner_user_id': user.id,
        })
        self.other_user.x_default_mailbox_id = mailbox
        with patch(f'{self.GRAPH}.account_addresses',
                   return_value=['fabio@qubic.test', 'fabio@qubic.nl']), \
                patch(f'{self.GRAPH}.inspect_mailbox',
                      return_value=access_shape(kind='mailbox', can_read='yes')):
            mailbox._verify_access()
        self.assertEqual(account.own_addresses, 'fabio@qubic.test')
        self.assertEqual(mailbox.mailbox_type, 'shared')
        self.assertTrue(mailbox._is_sendable_by(self.other_user))
        self.assertIn('It stays shared', mailbox.message_ids[:1].body)
        self.assertIn('Other User', mailbox.message_ids[:1].body)

    def test_own_addresses_are_for_mailbox_managers(self):
        """Every alias of every colleague is not every employee's to read."""
        _user, account = self._fabio('fabio@qubic.test fabio@qubic.nl')
        self.assertFalse(self.other_user.has_group('pan_mail_pro.group_mail_mailbox_manager'))
        fields_seen = self.env['pan.mail.account'].with_user(self.other_user).fields_get()
        self.assertNotIn('own_addresses', fields_seen)
        self.assertIn('own_addresses', self.env['pan.mail.account'].fields_get())

    def test_a_provider_that_cannot_say_leaves_it_alone(self):
        user, account = self._fabio()
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'fabio@qubic.nl', 'provider': 'outlook', 'owner_user_id': user.id,
        })
        with patch(f'{self.GRAPH}.account_addresses', return_value=None), \
                patch(f'{self.GRAPH}.inspect_mailbox',
                      return_value=access_shape(kind='mailbox', can_read='yes')):
            mailbox._verify_access()
        self.assertFalse(account.own_addresses)
        self.assertEqual(mailbox.mailbox_type, 'shared')

    def test_gmail_and_imap_know_no_aliases(self):
        for code in ('gmail', 'imap'):
            with self.subTest(provider=code):
                client = get_provider_client(self.env, code)
                self.assertIsNone(client.account_addresses(
                    self.other_user.x_pan_mail_account_ids[:1]))


@tagged('post_install', '-at_install', 'pan_mail_pro')
class TestTypeIsTheProviders(MailProTestCase):

    def test_the_mapping(self):
        """Two values on screen, in one place, and every kind accounted for."""
        self.assertEqual(ADDRESS_KIND_TYPES, {
            'user': 'personal', 'alias': 'personal',
            'shared': 'shared', 'resource': 'shared',
        })
        self.assertLessEqual(set(ADDRESS_KIND_TYPES), {k for k, _label in ADDRESS_KINDS})

    def test_each_kind_once_checked(self):
        mailbox = self.personal_mailbox
        for kind, _label in ADDRESS_KINDS:
            mailbox.write({'address_kind': kind,
                           'access_checked_date': fields.Datetime.now()})
            expected = ADDRESS_KIND_TYPES.get(kind) or (
                'personal' if kind in ('unknown', 'mailbox') else False)
            self.assertEqual(mailbox.provider_type, expected, 'address_kind %s' % kind)

    def test_the_owner_rule_stands_in_before_the_first_check(self):
        self.assertEqual(self.personal_mailbox.provider_type, 'personal')
        self.assertEqual(self.shared_mailbox.provider_type, 'shared')

    def test_the_notification_flag_never_counts(self):
        """The case seen on 2026-11-02: notifications@ read Personal."""
        mailbox = self.notification_mailbox
        self.assertEqual(mailbox.mailbox_type, 'personal')
        self.assertEqual(mailbox.provider_type, 'shared')
        mailbox.write({'address_kind': 'shared',
                       'access_checked_date': fields.Datetime.now()})
        self.assertEqual(mailbox.provider_type, 'shared')

    def test_the_provider_wins_over_the_owner_rule(self):
        """A person's mailbox owned in Odoo by somebody else is still Personal."""
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'support@company.test',
            'owner_user_id': self.salesperson.id,
        })
        self.assertEqual(mailbox.provider_type, 'shared')
        mailbox.write({'address_kind': 'user',
                       'access_checked_date': fields.Datetime.now()})
        self.assertEqual(mailbox.provider_type, 'personal')
        self.assertEqual(mailbox.mailbox_type, 'shared')

    def test_checked_without_the_scope_keeps_the_owner_rule(self):
        """A grant without MailboxSettings.Read leaves the kind `mailbox`
        after the check (unknown before it); the Type must not go blank for
        an own-app customer."""
        for kind in ('unknown', 'mailbox'):
            with self.subTest(kind=kind):
                for mailbox in (self.personal_mailbox, self.shared_mailbox):
                    mailbox.write({'address_kind': kind,
                                   'access_checked_date': fields.Datetime.now()})
                self.assertEqual(self.personal_mailbox.provider_type, 'personal')
                self.assertEqual(self.shared_mailbox.provider_type, 'shared')

    def test_an_imap_login_or_no_mailbox_is_empty(self):
        mailbox = self.personal_mailbox
        for kind in ('account', 'none'):
            mailbox.address_kind = kind
            self.assertFalse(mailbox.provider_type, kind)


@tagged('post_install', '-at_install', 'pan_mail_pro')
class TestExactlyOneNotificationMailbox(MailProTestCase):

    def test_ticking_one_unticks_the_other(self):
        self.shared_mailbox.write({
            'is_notification_mailbox': True, 'owner_user_id': self.notif_owner.id})
        self.assertTrue(self.shared_mailbox.is_notification_mailbox)
        self.assertFalse(self.notification_mailbox.is_notification_mailbox)
        self.assertEqual(self.env['pan.mail.mailbox'].search_count(
            [('is_notification_mailbox', '=', True)]), 1)

    def test_creating_one_unticks_the_other(self):
        created = self.env['pan.mail.mailbox'].create({
            'email': 'system@company.test',
            'is_notification_mailbox': True,
            'owner_user_id': self.notif_owner.id,
        })
        self.assertFalse(self.notification_mailbox.is_notification_mailbox)
        self.assertTrue(created.is_notification_mailbox)

    def test_unticking_the_last_one_is_refused(self):
        with self.assertRaisesRegex(UserError, 'Pick another mailbox for notifications first.'):
            self.notification_mailbox.is_notification_mailbox = False
        self.assertTrue(self.notification_mailbox.is_notification_mailbox)

    def test_unticking_an_unticked_one_is_fine(self):
        self.shared_mailbox.is_notification_mailbox = False
        self.assertTrue(self.notification_mailbox.is_notification_mailbox)

    def test_archiving_the_last_one_is_refused(self):
        with self.assertRaisesRegex(UserError, 'Pick another mailbox for notifications first.'):
            self.notification_mailbox.action_archive()
        self.assertTrue(self.notification_mailbox.active)

    def test_deleting_the_last_one_is_refused(self):
        with self.assertRaisesRegex(UserError, 'Pick another mailbox for notifications first.'):
            self.notification_mailbox.unlink()
        self.assertTrue(self.notification_mailbox.exists())

    def test_once_moved_the_old_one_may_go(self):
        self.shared_mailbox.write({
            'is_notification_mailbox': True, 'owner_user_id': self.notif_owner.id})
        self.notification_mailbox.action_archive()
        self.assertFalse(self.notification_mailbox.active)

    def test_every_mailbox_may_go_together(self):
        """Back to before setup: nothing left to pick."""
        self.env['pan.mail.mailbox'].with_context(active_test=False).search([]).unlink()
        self.assertFalse(self.env['pan.mail.mailbox'].with_context(
            active_test=False).search_count([]))
