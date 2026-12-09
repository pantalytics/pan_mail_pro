# -*- coding: utf-8 -*-
"""How much of their own mailbox Odoo reads back is the user's call.

Everything else about a mailbox belongs to the workspace: which address, whose
credentials, which team an alias routes to. The sync level is different — it
decides how much of somebody's correspondence lands in a shared database, and
routing that decision through an administrator makes a privacy choice on behalf
of the person whose mail it is.

The field lives on `res.users`, reads and writes the mailbox's own
`sync_level`, and is aimable at any user id over RPC — which is what
`_check_mailbox_is_mine` is for.
"""
import json

from odoo.exceptions import AccessError
from odoo.tests import tagged

from .common import MailProTestCase, groups_field


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestUserSyncLevel(MailProTestCase):

    def test_the_ladder_is_the_mailbox_s_own(self):
        """One ladder, not a second copy of it on res.users."""
        user_levels = self.env['res.users']._fields[
            'x_pan_mail_sync_level']._description_selection(self.env)
        mailbox_levels = self.env['pan.mail.mailbox']._fields[
            'sync_level']._description_selection(self.env)
        self.assertEqual(dict(user_levels), dict(mailbox_levels))

    def test_a_user_reads_their_own_mailbox_level(self):
        self.personal_mailbox.sudo().sync_level = 'contacts'
        user = self.salesperson.with_user(self.salesperson)
        self.assertEqual(user.x_pan_mail_personal_mailbox_id,
                         self.personal_mailbox)
        self.assertEqual(user.x_pan_mail_sync_level, 'contacts')

    def test_a_user_sets_it_without_a_mailbox_manager(self):
        """The whole point: an ordinary internal user, no manager group, and
        `pan.mail.mailbox` is read-only for them in the ACL."""
        self.assertFalse(self.salesperson.has_group(
            'pan_mail_pro.group_mail_mailbox_manager'))
        self.salesperson.with_user(self.salesperson).write({
            'x_pan_mail_sync_level': 'everyone',
        })
        self.assertEqual(self.personal_mailbox.sudo().sync_level, 'everyone')

    def test_a_colleague_cannot_set_it(self):
        """Reachable over RPC for any id an internal user can browse, which is
        all of them. `sudo()` in the inverse would otherwise write the row."""
        self.personal_mailbox.sudo().sync_level = 'replies'
        with self.assertRaises(AccessError):
            self.salesperson.with_user(self.other_user)._check_mailbox_is_mine()
        with self.assertRaises(AccessError):
            self.salesperson.with_user(self.other_user).write({
                'x_pan_mail_sync_level': 'everyone',
            })
        self.assertEqual(self.personal_mailbox.sudo().sync_level, 'replies')

    def test_an_administrator_may_set_it_for_somebody_else(self):
        """Same exemption as connecting a mailbox on a user's behalf: a real
        support task, and the admin can reach the mailbox form anyway."""
        self.salesperson.with_user(self.env.ref('base.user_admin')).write({
            'x_pan_mail_sync_level': 'both',
        })
        self.assertEqual(self.personal_mailbox.sudo().sync_level, 'both')

    def test_no_personal_mailbox_means_nothing_to_set(self):
        """A connected user whose address has no mailbox of its own, and every
        user before they connect. The field is empty and writing it creates
        nothing — the view hides it on the same condition."""
        user = self.other_user.with_user(self.other_user)
        self.assertFalse(user.x_pan_mail_personal_mailbox_id)
        self.assertFalse(user.x_pan_mail_sync_level)
        before = self.env['pan.mail.mailbox'].sudo().search_count([])
        user.write({'x_pan_mail_sync_level': 'everyone'})
        self.assertEqual(
            self.env['pan.mail.mailbox'].sudo().search_count([]), before)

    def test_the_notification_mailbox_is_not_a_personal_setting(self):
        """A `notifications@` its owner merely owns is not their own address,
        so it is not their personal setting (#387: their own address is)."""
        self.assertFalse(
            self.notif_owner.x_pan_mail_personal_mailbox_id)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestManagerCannotSetSyncLevel(MailProTestCase):
    """#258: the mailbox form is a second way to the same field, open to every
    mailbox manager on every row. A manager who raised a colleague's level
    would have the colleague's inbox imported with the colleague's token."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        manager_group = cls.env.ref('pan_mail_pro.group_mail_mailbox_manager')
        cls.other_user.write({groups_field(cls.env): [(4, manager_group.id)]})
        cls.manager = cls.other_user
        cls.manager_mailbox = cls.env['pan.mail.mailbox'].create({
            'email': cls.manager.email,
            'owner_user_id': cls.manager.id,
        })
        assert not cls.manager.has_group('base.group_system')

    def test_a_manager_cannot_raise_a_colleague_s_level(self):
        mailbox = self.personal_mailbox.with_user(self.manager)
        self.assertEqual(mailbox._owner_rule_type(), 'personal')
        self.assertFalse(mailbox.sync_level_editable)
        with self.assertRaises(AccessError):
            mailbox.write({'sync_level': 'everyone'})
        self.assertEqual(self.personal_mailbox.sync_level, 'replies')

    def test_a_read_only_slider_says_who_sets_it(self):
        """A row, not a sentence: Set By, the owner's name, no chevron."""
        groups = json.loads(self.personal_mailbox.with_user(self.manager).rows_sync_level)['groups']
        row, = [row for group in groups for row in group['rows']]
        self.assertEqual((row['key'], row['label'], row['value'], row['chevron']),
                         ('set_by', 'Set By', self.salesperson.name, False))
        own = json.loads(self.manager_mailbox.with_user(self.manager).rows_sync_level)
        self.assertEqual(own['groups'], [], 'the owner moves it: nothing to say')

    def test_the_owner_sets_their_own(self):
        mailbox = self.manager_mailbox.with_user(self.manager)
        self.assertTrue(mailbox.sync_level_editable)
        mailbox.write({'sync_level': 'everyone'})
        self.assertEqual(self.manager_mailbox.sync_level, 'everyone')

    def test_the_owner_sets_it_on_my_preferences(self):
        self.salesperson.with_user(self.salesperson).write({
            'x_pan_mail_sync_level': 'contacts',
        })
        self.assertEqual(self.personal_mailbox.sync_level, 'contacts')

    def test_a_shared_mailbox_is_the_workspace_s(self):
        # A reading shared mailbox needs an owner, on an address not theirs.
        self.shared_mailbox.owner_user_id = self.salesperson
        self.assertEqual(self.shared_mailbox._owner_rule_type(), 'shared')
        mailbox = self.shared_mailbox.with_user(self.manager)
        self.assertTrue(mailbox.sync_level_editable)
        mailbox.write({'sync_level': 'both'})
        self.assertEqual(self.shared_mailbox.sync_level, 'both')

    def test_other_fields_of_a_colleague_s_mailbox_stay_the_manager_s(self):
        """Only the level is the owner's; the rest of the row is not."""
        self.personal_mailbox.with_user(self.manager).write({
            'sync_level': 'replies', 'sync_enabled': False})
        self.assertFalse(self.personal_mailbox.sync_enabled)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestManagerCannotTakeAMailbox(MailProTestCase):
    """The level check reads the owner and the address off the row, so both
    are guarded the same way: a manager who could move them away and back
    would set the level in between, on a mailbox that is shared for one write.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        manager_group = cls.env.ref('pan_mail_pro.group_mail_mailbox_manager')
        cls.other_user.write({groups_field(cls.env): [(4, manager_group.id)]})
        cls.manager = cls.other_user
        assert not cls.manager.has_group('base.group_system')

    def test_a_manager_cannot_borrow_a_colleague_s_mailbox(self):
        mailbox = self.personal_mailbox.with_user(self.manager)
        owner = self.personal_mailbox.owner_user_id
        with self.assertRaises(AccessError):
            mailbox.write({'owner_user_id': self.manager.id})
        with self.assertRaises(AccessError):
            mailbox.write({'sync_level': 'everyone'})
        self.assertEqual(self.personal_mailbox.owner_user_id, owner)
        self.assertEqual(self.personal_mailbox.sync_level, 'replies')

    def test_owner_and_level_in_one_write(self):
        with self.assertRaises(AccessError):
            self.personal_mailbox.with_user(self.manager).write({
                'owner_user_id': self.manager.id, 'sync_level': 'everyone'})
        self.assertEqual(self.personal_mailbox.sync_level, 'replies')

    def test_a_manager_cannot_move_a_colleague_s_address(self):
        """A different address makes it shared just as well as a different owner."""
        with self.assertRaises(AccessError):
            self.personal_mailbox.with_user(self.manager).write({
                'email': 'elsewhere@company.test'})
        self.assertEqual(self.personal_mailbox.email, 'sales@company.test')

    def test_a_manager_cannot_make_a_mailbox_a_colleague_s(self):
        """The other direction: a shared mailbox, already reading everything,
        turned into somebody's own address under their own sign-in."""
        self.shared_mailbox.write({
            'owner_user_id': self.salesperson.id, 'sync_level': 'everyone'})
        self.assertEqual(self.shared_mailbox._owner_rule_type(), 'shared')
        with self.assertRaises(AccessError):
            self.shared_mailbox.with_user(self.manager).write({
                'email': self.salesperson.email})
        self.assertEqual(self.shared_mailbox.email, 'info@company.test')

    def test_a_manager_cannot_create_a_colleague_s_mailbox(self):
        with self.assertRaises(AccessError):
            self.env['pan.mail.mailbox'].with_user(self.manager).create({
                'email': self.salesperson.email,
                'owner_user_id': self.salesperson.id,
                'sync_level': 'everyone',
            })

    def test_a_manager_still_runs_shared_mailboxes(self):
        """An owner on an address that is not theirs reads a shared mailbox:
        that stays the workspace's to set."""
        mailbox = self.shared_mailbox.with_user(self.manager)
        mailbox.write({'owner_user_id': self.salesperson.id})
        mailbox.write({'owner_user_id': self.manager.id})
        mailbox.write({'email': 'sales-team@company.test'})
        self.assertEqual(self.shared_mailbox.owner_user_id, self.manager)

    def test_an_administrator_may_reassign_it(self):
        admin = self.env.ref('base.user_admin')
        self.personal_mailbox.with_user(admin).write({'owner_user_id': self.manager.id})
        self.assertEqual(self.personal_mailbox.owner_user_id, self.manager)
