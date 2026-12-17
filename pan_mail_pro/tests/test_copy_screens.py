# -*- coding: utf-8 -*-
"""
What a copy shows (docs/plans/staging.md).

A customer tests on staging and has to trust the screens: they show what
production configured, nothing on them is red because it is a copy, no row
offers an action a copy refuses, and one line says where the mail goes.
`tests/test_copy.py` holds what a copy does with mail; this file holds what
it looks like.
"""
import json
from datetime import timedelta

from lxml import etree

from odoo import fields
from odoo.tests import tagged

from .common import MailProTestCase
from .test_copy import MARKER, neutralize

# The rows a copy refuses, by key: they would end in "This Odoo instance is
# neutralized" or ask a provider that a copy never asks.
REFUSED = {'run_now', 'catch_up', 'skip_missed', 'check_access', 'admin_center',
           'sign_in', 'server_login', 'pick_owner', 'disconnect'}


def rows_of(text):
    return [row for group in json.loads(text or '{}').get('groups', [])
            for row in group.get('rows', [])]


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestCopyScreens(MailProTestCase):

    def setUp(self):
        super().setUp()
        provider = self.env['pan.mail.provider'].current()
        if not provider:
            self.env['pan.mail.provider'].sudo().create({'provider': 'outlook'})
        # Production's own wear: one mailbox stopped, one long not read, one
        # whose access the provider refused. None of it is the copy's.
        self.personal_mailbox.sudo().write({
            'state': 'error', 'sync_enabled': True, 'sync_failure_count': 5,
            'error_message': 'Graph 503'})
        self.shared_mailbox.sudo().write({
            'sync_enabled': True,
            'last_check_date': fields.Datetime.now() - timedelta(days=3)})
        neutralize(self.env)
        self.mailboxes = self.env['pan.mail.mailbox'].sudo().search([])

    def test_the_neutralization_keeps_what_production_configured(self):
        """Every mailbox and account is still there, its credentials gone."""
        self.assertIn(self.shared_mailbox, self.mailboxes)
        self.assertEqual(len(self.mailboxes), 3)
        accounts = self.env['pan.mail.account'].sudo().search([])
        self.assertTrue(accounts, 'the neutralization archived the accounts')
        self.assertFalse(any(accounts.mapped('refresh_token_encrypted')))

    def test_the_settings_card_is_production_without_red(self):
        rows = {row['key']: row for row in self.env['res.config.settings'].create({})._setup_rows()}
        self.assertEqual(rows['mailboxes'].get('value'), '3 mailboxes')
        self.assertEqual(rows['provider'].get('value'), 'Microsoft 365')
        for key in ('provider', 'mailboxes'):
            self.assertFalse(rows[key].get('count'), f'{key} is red on a copy: {rows[key]}')
            self.assertNotEqual(rows[key].get('value'), 'Set Up')

    def test_a_mailbox_page_has_no_red_and_no_refused_row(self):
        for mailbox in self.mailboxes:
            mailbox.invalidate_recordset()
            with self.subTest(mailbox=mailbox.email):
                self.assertTrue(mailbox.is_copy)
                self.assertEqual(mailbox.attention_count, 0)
                self.assertFalse(mailbox.status_message)
                self.assertIn(mailbox.sync_onoff, ('On', 'Off'))
                for name in ('rows_main', 'rows_owner', 'rows_access', 'rows_sync'):
                    rows = rows_of(mailbox[name])
                    self.assertFalse([r for r in rows if r.get('count')],
                                     f'{name} counts something on a copy')
                    self.assertFalse(REFUSED & {r['key'] for r in rows},
                                     f'{name} offers what a copy refuses')
                    self.assertFalse([r for r in rows if r.get('tone') == 'danger'],
                                     f'{name} has a red reason on a copy')

    def test_the_provider_level_shows_who_production_signed_in_as(self):
        provider = self.env['pan.mail.provider'].current()
        provider.invalidate_recordset()
        rows = {row['key']: row for row in rows_of(provider.level_rows)}
        self.assertEqual(provider.level_count(), 0)
        self.assertIn('provider_name', rows, f'the level offers {list(rows)} on a copy')
        self.assertTrue(rows['provider_name']['value'])
        self.assertNotIn('disconnect', rows, 'a copy drops no sign-in')
        self.assertFalse(REFUSED & set(rows))
        self.assertFalse([r for r in rows.values() if r.get('tone') == 'link'],
                         'a copy offers Set Up, which would start a sign-in')

    def test_every_screen_carries_the_copy_line(self):
        # Settings says it in the Pantalytics Account row (TestCopyMarker).
        for xmlid in ('pan_mail_pro.view_pan_mail_mailbox_form',
                      'pan_mail_pro.view_pan_mail_provider_form'):
            with self.subTest(view=xmlid):
                self.assertIn(MARKER, self.env.ref(xmlid).arch)

    def test_no_mail_pro_tab_without_a_sign_in(self):
        """A copy starts no sign-in, so the tab would hold the word Staging
        and nothing else."""
        user = self.inbox_user.with_user(self.inbox_user)
        self.assertTrue(user.x_pan_mail_connect_blocker, 'a copy offers Connect')
        self.assertFalse(user.x_pan_mail_connected, 'fixture: not signed in')
        self.assertTrue(user.x_pan_mail_tab_hidden)
        for xmlid in ('base.view_users_form_simple_modif', 'base.view_users_form'):
            with self.subTest(view=xmlid):
                arch = etree.fromstring(
                    self.env['res.users'].get_view(self.env.ref(xmlid).id, 'form')['arch'])
                page, = arch.xpath("//page[@name='mail_pro']")
                self.assertEqual(page.get('invisible'), 'x_pan_mail_tab_hidden')

        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', False)
        user.invalidate_recordset()
        self.assertFalse(user.x_pan_mail_tab_hidden, 'the tab is gone outside a copy')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestCopyLiveRead(MailProTestCase):
    """A copy the platform calls staging keeps its credentials, and the live
    folder would ask for a sign-in a copy refuses."""

    def test_no_live_folder_on_a_copy(self):
        Conversation = self.env['pan.mail.conversation'].with_user(self.salesperson)
        self.assertTrue(Conversation.live_mailboxes(), 'fixture: a live folder outside a copy')
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
        self.assertEqual(Conversation.live_mailboxes(), [])
