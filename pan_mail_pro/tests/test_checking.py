# -*- coding: utf-8 -*-
"""Linked to Pantalytics, not confirmed yet: "Checking" on every screen.

pan_apps was connected and its first heartbeat met a 500. Settings said
"Waiting for Pantalytics", the account page "Not Connected" above "Connected",
and the Inbox "Not connected to Pantalytics" with a Connect button that opened
the settings it came from. One state now, with Check Again where it is read.
"""
import json
from types import SimpleNamespace
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged

from odoo.addons.pan_mail_pro.models import encryption_utils, pan_mail_license

from . import test_inbox_gate, test_pan_apps_carried
from .test_inbox_gate import REAL


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestChecking(test_inbox_gate._Platform, TransactionCase):

    def setUp(self):
        super().setUp()
        self.License = self.env['pan.mail.license'].with_context(**REAL)
        self.License.sudo().search([]).unlink()
        self.env['pan.apps.link'].sudo().search([]).unlink()
        self.env['pan.apps.entitlement'].sudo().search([]).unlink()
        self.stand_in()

    def connect_unconfirmed(self):
        """Approved, and the heartbeat that would confirm it answers 500."""
        self.platform.refuse = (500, {})
        self.env['pan.apps.link'].accept_key(test_pan_apps_carried.KEY)
        self.assertEqual(self.apps().status, 'active')

    def account_row(self):
        settings = self.env['res.config.settings'].with_context(**REAL).create({})
        rows = json.loads(settings.x_setup_rows)['groups'][0]['rows']
        return {row['key']: row for row in rows}['account']

    def page_rows(self):
        action = self.env['res.config.settings'].with_context(**REAL).action_open_row('account')
        self.assertEqual(action['res_model'], 'pan.mail.license', 'the account page')
        link = self.License.browse(action['res_id'])
        link.invalidate_recordset(['rows'])
        return link, {row['key']: row for group in json.loads(link.rows)['groups']
                      for row in group['rows']}

    def test_every_screen_says_checking(self):
        self.connect_unconfirmed()
        self.assertEqual(self.account_row()['value'], 'Checking')
        _link, rows = self.page_rows()
        self.assertEqual(rows['status']['value'], 'Checking')
        self.assertIn('check_again', rows)
        self.assertEqual(rows['connection']['value'], '', 'no second status beside Checking')
        gate = self.License.inbox_gate()
        self.assertEqual((gate['connected'], gate['action'], gate['title']),
                         (False, 'check', 'Checking'))
        for text in (json.dumps(rows), json.dumps(gate), self.License.not_allowed_error()):
            self.assertNotIn('Not Connected', text)
            self.assertNotIn('Not connected', text)

    def test_without_a_row_of_its_own_the_card_opens_the_account_page(self):
        """The heartbeat can fail before it leaves a row here: the card
        opened pan_apps' settings, which only say Connected."""
        self.connect_unconfirmed()
        self.License.sudo().search([]).unlink()
        self.assertEqual(self.account_row()['value'], 'Checking')
        _link, rows = self.page_rows()
        self.assertEqual(rows['status']['value'], 'Checking')
        self.assertIn('check_again', rows)

    def test_check_again_in_the_inbox_asks_now_and_opens_it(self):
        self.connect_unconfirmed()
        beats = len(self.platform.heartbeats())
        self.assertEqual(self.License.action_check_again()['action'], 'check')
        self.assertEqual(len(self.platform.heartbeats()), beats + 1, 'asked at once')
        self.platform.refuse = None
        gate = self.License.action_check_again()
        self.assertTrue(gate['connected'])
        self.assertEqual(self.account_row()['value'], 'Carried')
        _link, rows = self.page_rows()
        self.assertEqual(rows['status']['value'], 'Active')
        self.assertNotIn('check_again', rows)

    def test_check_again_on_the_account_page(self):
        self.connect_unconfirmed()
        link, _rows = self.page_rows()
        said = link.action_open_row('check_again')
        self.assertEqual(said['tag'], 'display_notification', 'still checking: says so')
        self.platform.refuse = None
        self.assertFalse(link.action_open_row('check_again'))
        self.assertTrue(self.License.sync_allowed())

    def test_an_own_key_without_an_answer_is_checking_too(self):
        self.License.sudo().create({
            'status': 'active',
            'key_encrypted': encryption_utils.encrypt_value(self.env, 'mpk_live_key')})
        self.assertEqual(self.account_row()['value'], 'Checking')
        _link, rows = self.page_rows()
        self.assertEqual(rows['status']['value'], 'Checking')
        self.assertIn('check_again', rows)
        self.assertEqual(self.License.inbox_gate()['action'], 'check')

    def test_an_answer_that_lapsed_is_red_and_still_checking(self):
        self.License.sudo().create({
            'status': 'active', 'valid_until': fields.Datetime.subtract(
                fields.Datetime.now(), days=1),
            'key_encrypted': encryption_utils.encrypt_value(self.env, 'mpk_live_key')})
        self.assertEqual(self.account_row().get('count'), 1)
        _link, rows = self.page_rows()
        self.assertEqual(rows['status']['value'], 'Checking')
        self.assertEqual(self.License.inbox_gate()['action'], 'check')
        # What happened comes first, with the one row that fixes it, once.
        groups = json.loads(_link.rows)['groups']
        self.assertEqual([row['key'] for row in groups[0]['rows']],
                         ['lapsed', 'check_again'])
        self.assertEqual(groups[0]['rows'][0]['tone'], 'danger')
        self.assertIn('Incoming mail is paused', groups[0]['rows'][0]['label'])
        self.assertEqual(sum(row['key'] == 'check_again'
                             for group in groups for row in group['rows']), 1)
        self.assertNotIn('Active', _link.rows)
        self.assertIn('Pantalytics did not answer', self.License.not_allowed_error())

    def test_a_carried_answer_that_lapsed_says_so_on_every_screen(self):
        self.env['pan.apps.link'].accept_key(test_pan_apps_carried.KEY)
        self.assertTrue(self.License.sync_allowed())
        past = fields.Datetime.subtract(fields.Datetime.now(), days=1)
        self.apps().sudo().valid_until = past
        self.env['pan.apps.entitlement'].sudo().search([]).write({'valid_until': past})
        self.License.current().write({'valid_until': past})
        self.assertFalse(self.License.sync_allowed())
        link, rows = self.page_rows()
        self.assertEqual(rows['status']['value'], 'Checking')
        self.assertIn('lapsed', rows)
        settings = self.env['res.config.settings'].create({})
        self.assertEqual(settings.pan_apps_workspace, 'Checking')

    def test_settings_apps_says_checking_while_mail_pro_does(self):
        self.connect_unconfirmed()
        settings = self.env['res.config.settings'].create({})
        self.assertEqual(settings.pan_apps_workspace, 'Checking')

    def test_a_restored_database_says_where_it_runs(self):
        seen = []

        def post(url, json=None, headers=None, timeout=None):
            seen.append(headers)
            return SimpleNamespace(status_code=200, json=dict)

        params = self.env['ir.config_parameter'].sudo()
        params.set_param('web.base.url', 'https://copy.example.com')
        with patch.object(pan_mail_license.requests, 'post', post):
            self.License._post('/x', {}, key='mpk_live_key')
            params.set_param('pan_apps.database_id', '1:1')
            self.License._post('/x', {}, key='mpk_live_key')
            self.License._post('/x', {})
        name = pan_mail_license.ADDRESS_HEADER
        self.assertEqual([h.get(name) for h in seen],
                         [None, 'https://copy.example.com', None])

    def test_a_plain_user_may_not_check_again(self):
        self.connect_unconfirmed()
        plain = new_test_user(self.env, login='checking_plain', groups='base.group_user')
        self.assertEqual(self.License.with_user(plain).inbox_gate()['title'], 'Checking')
        beats = len(self.platform.heartbeats())
        with self.assertRaises(AccessError):
            self.License.with_user(plain).action_check_again()
        self.assertEqual(len(self.platform.heartbeats()), beats)

    def test_connected_for_another_database_is_not_checking(self):
        """A restore with a new database id: pan_apps offers Connect, so
        Mail Pro does too, and its Connect starts a pairing."""
        self.connect_unconfirmed()
        self.apps().sudo().entitlement_json = json.dumps({'db_uuid': 'another-database'})
        self.assertEqual(self.account_row()['value'], 'Set Up')
        gate = self.License.inbox_gate()
        self.assertEqual((gate['action'], gate['title']),
                         ('connect', 'Not Connected'))
        self.assertEqual(self.License.action_connect_open()['url'], test_inbox_gate.APPROVAL)

    def test_a_refusal_opens_the_page_with_the_reason(self):
        """Not Connect: a new pairing gets the same answer."""
        self.platform.apps = {'mail_pro': self.platform.signed(
            test_pan_apps_carried.TestPanAppsCarried.entitlement(self, status='canceled'))}
        self.env['pan.apps.link'].accept_key(test_pan_apps_carried.KEY)
        gate = self.License.inbox_gate()
        self.assertEqual((gate['action'], gate['title']), ('account', 'No Subscription'))
        action = self.License.action_open_account()
        self.assertEqual(action['res_model'], 'pan.mail.license')
        self.assertEqual(action['views'], [(False, 'form')],
                         'the web client opens no action without its views')
