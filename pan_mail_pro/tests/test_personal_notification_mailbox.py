# -*- coding: utf-8 -*-
"""A personal mailbox that carries the system email (#387).

The first mailbox anyone adds is their own, and because one mailbox has to
carry Odoo's own mail it becomes the notification mailbox on its own. Two
things followed from that on 3 Nov. Its owner could no longer set sync on
their own address, because the flag hid the Sync settings page; and nothing
said that password resets now went out from a person's inbox. The flag no
longer hides or skips anything (the mailbox syncs whatever its level says),
and step 5 is amber (step 4 until #415), read off the mailbox's own type,
until a shared mailbox carries the flag.
"""
import json
from datetime import timedelta

from lxml import etree

from odoo import fields
from odoo.tests import tagged

from .common import MailProTestCase


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestPersonalNotificationMailbox(MailProTestCase):

    def setUp(self):
        super().setUp()
        self.personal_mailbox.is_notification_mailbox = True
        self.assertFalse(self.notification_mailbox.is_notification_mailbox, 'one carries it')
        self.assertEqual(self.personal_mailbox.provider_type, 'personal')

    def settings(self):
        return self.env['res.config.settings'].create({})

    def test_its_owner_keeps_their_sync_setting(self):
        user = self.salesperson.with_user(self.salesperson)
        self.assertEqual(user.x_pan_mail_personal_mailbox_id, self.personal_mailbox)
        user.x_pan_mail_sync_level = 'contacts'
        self.assertEqual(self.personal_mailbox.sync_level, 'contacts')

    def test_the_form_shows_its_sync_level(self):
        arch = self.env['pan.mail.mailbox'].get_view(
            self.env.ref('pan_mail_pro.view_pan_mail_mailbox_sync_form').id, 'form')['arch']
        field, = etree.fromstring(arch).xpath("//field[@name='sync_level']")
        self.assertNotIn('is_notification_mailbox', field.get('invisible') or '')

    def test_it_goes_stale_like_any_mailbox_that_syncs(self):
        self.personal_mailbox.last_check_date = fields.Datetime.now() - timedelta(days=2)
        self.assertTrue(self.personal_mailbox._sync_is_stale())

    def test_it_is_in_its_owner_s_inbox(self):
        listed = self.env['pan.mail.conversation'].with_user(self.salesperson).inbox_mailboxes()
        self.assertIn(self.personal_mailbox.id, [row['id'] for row in listed])

    def test_step_4_reads_its_type_and_turns_green_on_a_shared_one(self):
        self.assertEqual(self.settings().x_notification_mailbox_type, 'personal')
        self.notification_mailbox.is_notification_mailbox = True
        self.assertEqual(self.settings().x_notification_mailbox_type, 'shared')

    def test_google_and_imap_get_the_status(self):
        self.env.cr.execute("UPDATE pan_mail_mailbox SET provider = 'gmail' WHERE id = %s",
                            [self.personal_mailbox.id])
        self.personal_mailbox.invalidate_recordset()
        self.assertEqual(self.settings().x_notification_mailbox_type, 'personal')

    def test_the_list_offers_no_way_to_make_a_shared_mailbox(self):
        """#417: the admin center link and its Show me slot are gone, on
        every provider, whatever carries the system email."""
        self.assertFalse(hasattr(self.env['pan.mail.mailbox'], 'shared_mailbox_hint'))

    def test_the_notification_row_names_the_ticked_mailbox(self):
        """#508: a ticked mailbox, personal or not, is the row's value, and
        the footer is for the administrator's fallback only (none ticked)."""
        row = self.env['pan.mail.provider'].create({'provider': 'outlook'})
        notification = row.with_user(self.salesperson).sudo()._signed_in_groups()[1]
        self.assertEqual(notification['rows'][0]['value'], 'sales@company.test')
        self.assertNotIn('tone', notification['rows'][0])
        self.assertNotIn('footer', notification)
        action = row.action_open_row('notification')
        picker = self.env.ref('pan_mail_pro.view_pan_mail_provider_notification_form')
        self.assertEqual((action['res_id'], action['views'][0][0]), (row.id, picker.id))
        picked = [r for g in json.loads(row.notification_rows)['groups'] for r in g['rows']
                  if r.get('check')]
        self.assertEqual([r['key'] for r in picked], ['notify:%s' % self.personal_mailbox.id])

@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestMailboxFormOnePage(MailProTestCase):
    """The mailbox form is one page (#420): no tabs, no setup steps, and
    the owner of a personal mailbox read, not picked (canvas 04)."""

    def arch(self):
        return etree.fromstring(self.env['pan.mail.mailbox'].get_view(
            self.env.ref('pan_mail_pro.view_pan_mail_mailbox_form').id, 'form')['arch'])

    def test_one_page_and_nothing_to_check(self):
        arch = self.arch()
        self.assertFalse(arch.xpath('//notebook'))
        self.assertFalse(arch.xpath("//button[@name='action_check_mailbox']"))
        self.assertFalse(arch.xpath("//*[contains(@class, 'o_mailpro_step')]"))
        self.assertNotIn('Not tested', etree.tostring(arch, encoding='unicode'))

    def test_the_owner_is_one_plain_field_read_only_by_the_owner_rule(self):
        """The owner is Odoo's own picker in its row (the rows widget's
        `control`), read only on a saved mailbox whose owner is its address,
        required on the one that carries the system email."""
        import json

        def owner_row(mailbox, field):
            rows = [row for group in json.loads(mailbox[field])['groups']
                    for row in group['rows']]
            row, = [row for row in rows if row['key'] == 'owner_pick']
            return row

        self.personal_mailbox.is_notification_mailbox = True
        row = owner_row(self.personal_mailbox, 'rows_owner')
        self.assertEqual((row['control'], row['field']), ('many2one', 'owner_user_id'))
        self.assertTrue(row['readonly'], 'a personal mailbox is owned by its address')
        self.assertTrue(row['required'], 'it carries the system email')
        self.assertFalse(owner_row(self.shared_mailbox, 'rows_owner')['readonly'])
        # The mailbox page picks it only while the record is new.
        self.assertNotIn('owner_pick', self.shared_mailbox.rows_main)
        new = self.env['pan.mail.mailbox'].new({'email': 'new@company.test'})
        self.assertEqual(json.loads(new.rows_main)['groups'][0]['rows'][0]['key'],
                         'owner_pick')
        # An onchange on a saved mailbox is not a new one.
        edited = self.env['pan.mail.mailbox'].new(origin=self.shared_mailbox)
        self.assertNotIn('owner_pick', edited.rows_main)
        # The view carries the field the row draws, and no copy of it.
        # Hidden by class, not by `invisible`: an invisible many2one is read
        # without its display name, and the row said "Unnamed".
        for view in ('view_pan_mail_mailbox_form', 'view_pan_mail_mailbox_owner_form'):
            arch = etree.fromstring(self.env['pan.mail.mailbox'].get_view(
                self.env.ref('pan_mail_pro.%s' % view).id, 'form')['arch'])
            owner, = arch.xpath("//field[@name='owner_user_id']")
            self.assertFalse(owner.get('invisible'), view)
            self.assertIn('d-none', owner.get('class', ''), view)
            self.assertFalse(owner.get('groups'), 'no developer-mode copy')
        routing, = self.arch().xpath("//field[@name='alias_id']")
        self.assertFalse(routing.get('invisible'))

    def test_owner_is_address_follows_the_owner_rule(self):
        emovr = self.env['pan.mail.mailbox'].create({
            'email': 'info@emovr.test', 'owner_user_id': self.salesperson.id})
        emovr.sudo().write({'address_kind': 'user'})
        self.assertEqual(emovr.provider_type, 'personal')
        cases = {
            'personal': (self.personal_mailbox, True),
            'shared': (self.shared_mailbox, False),
            'notification on another address': (self.notification_mailbox, False),
            'Emovr': (emovr, False),
        }
        for name, (mailbox, expected) in cases.items():
            with self.subTest(name):
                self.assertIs(mailbox.owner_is_address, expected)
        self.personal_mailbox.is_notification_mailbox = True
        self.assertEqual(self.personal_mailbox.mailbox_type, 'personal')
        self.assertTrue(self.personal_mailbox.owner_is_address,
                        'a personal notification mailbox shows no owner either')

    def test_the_fix_is_told_where_the_error_shows(self):
        """The "what to do" half of the old Check step is on the status
        line now, and never asks anyone to check again."""
        account = self.salesperson.x_pan_mail_account_ids
        self.env['pan.mail.mailbox.access'].note_send(
            self.shared_mailbox, account, False, error='Exchange refused it.')
        self.shared_mailbox.invalidate_recordset(['access_ids', 'status_message'])
        self.assertEqual(
            self.shared_mailbox.status_message,
            'Exchange refused it. Allow that sign-in to send as this address in '
            'your mail admin.')
        self.assertNotIn('check again', self.shared_mailbox.status_message)
