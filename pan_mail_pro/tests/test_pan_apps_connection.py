# -*- coding: utf-8 -*-
"""pan_apps is the one connection to Pantalytics (decision 2026-12-10).

Two things a database connected only through pan_apps needs that used to
want Mail Pro's own key: the Microsoft sign-in through the Pantalytics app,
whose start is sent under pan_apps' key (the platform resolves it to the Mail
Pro installation pan_apps carries on this Odoo), and the Pantalytics Account
row, which reflects pan_apps' connection and opens pan_apps' own Connect or
its settings. A key Mail Pro paired itself keeps running until pan_apps
connects, and is preferred while it lives.

The platform is stood in for at both doors: Mail Pro's `requests.post` and
pan_apps' `platform.call`. Nothing here leaves the test process.
"""
import json
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_mail_pro.models import encryption_utils

MAIL_PRO_POST = 'odoo.addons.pan_mail_pro.models.pan_mail_license.requests.post'
APPS_CALL = 'odoo.addons.pan_apps.models.platform.call'
START = '/api/v1/mail-pro/microsoft/start'
APPS_KEY = 'mp_' + 'B' * 52
OWN_KEY = 'mpk_live_own_key'
APP_ID = 'aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb'
STARTED = {'status': 'ok', 'state': 's-1', 'client_id': APP_ID,
           'redirect_uri': 'https://mcp.pantalytics.com/admin/mail-pro/ms/callback'}


def _response(status_code, body):
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = body
    return response


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestPanAppsConnection(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env['pan.mail.mailbox'].sudo().with_context(active_test=False).search([]).unlink()
        self.env['pan.mail.license'].sudo().search([]).unlink()
        self.env['pan.apps.entitlement'].sudo().search([]).unlink()
        self.env['pan.apps.link'].sudo().search([]).unlink()
        self.License = self.env['pan.mail.license']
        self.own_calls, self.apps_calls = [], []

    # --- the two doors ---------------------------------------------------------

    def doors(self, own=None, apps=None):
        def own_post(url, json=None, headers=None, timeout=None):
            self.own_calls.append((url, headers or {}))
            return own or _response(200, STARTED)

        def apps_call(path, body, key=None, method='POST', **kwargs):
            self.apps_calls.append((path, key, body))
            return apps or (200, STARTED)
        return patch(MAIL_PRO_POST, side_effect=own_post), patch(APPS_CALL, side_effect=apps_call)

    def start(self, **doors):
        own, apps = self.doors(**doors)
        with own, apps:
            return self.License.microsoft_start('https://odoo.test/mail_pro/microsoft/return')

    def pan_apps(self, status='active'):
        return self.env['pan.apps.link'].sudo().create({'status': status, 'key': APPS_KEY})

    def own_key(self, status='active'):
        return self.License.sudo().create({
            'status': status,
            'key_encrypted': encryption_utils.encrypt_value(self.env, OWN_KEY),
            'valid_until': fields.Datetime.add(fields.Datetime.now(), days=14),
        })

    def account_row(self):
        settings = self.env['res.config.settings'].create({})
        return {row['key']: row for row in json.loads(settings.x_setup_rows)['groups'][0]['rows']
                }['account']

    # --- gap 1: the Microsoft sign-in ------------------------------------------

    def test_a_database_on_pan_apps_alone_starts_with_pan_apps_key(self):
        self.pan_apps()
        answer = self.start()
        self.assertEqual(answer['state'], 's-1')
        self.assertEqual(self.apps_calls, [
            (START, APPS_KEY, {'return_url': 'https://odoo.test/mail_pro/microsoft/return'})])
        self.assertFalse(self.own_calls, 'no key of its own to send')
        self.assertTrue(self.env['pan.mail.provider']._pantalytics_connected())

    def test_mail_pro_s_own_live_key_is_still_the_one_sent(self):
        self.pan_apps()
        self.own_key()
        self.start()
        (url, headers), = self.own_calls
        self.assertTrue(url.endswith(START))
        self.assertEqual(headers, {'Authorization': f'Bearer {OWN_KEY}'})
        self.assertFalse(self.apps_calls)

    def test_a_refused_own_key_gives_way_to_pan_apps(self):
        self.pan_apps()
        self.own_key(status='invalid')
        self.start()
        self.assertFalse(self.own_calls)
        self.assertEqual([path for path, _key, _body in self.apps_calls], [START])

    def test_a_refused_own_key_without_pan_apps_says_so_as_before(self):
        self.own_key(status='invalid')
        with self.assertRaisesRegex(Exception, 'no longer recognises'):
            self.start(own=_response(401, {'status': 'invalid'}))

    def test_pan_apps_not_connected_starts_nothing(self):
        self.pan_apps(status='pending')
        with self.assertRaisesRegex(Exception, 'Pantalytics Account'):
            self.start()
        self.assertFalse(self.own_calls or self.apps_calls)
        self.assertFalse(self.env['pan.mail.provider']._pantalytics_connected())

    def test_mail_pro_refused_through_pan_apps_is_not_connected(self):
        """pan_apps connected, but the platform said owned_elsewhere for Mail
        Pro: the Microsoft start would be refused, so it is not offered."""
        self.pan_apps()
        self.env['pan.apps.entitlement'].sudo().create(
            {'code': 'mail_pro', 'status': 'owned_elsewhere'})
        self.assertFalse(self.env['pan.mail.provider']._pantalytics_connected())

    # --- gap 2: the Pantalytics Account row ------------------------------------

    def test_pan_apps_connected_reads_connected_and_opens_its_settings(self):
        """Before Mail Pro's first answer through it there is no row of Mail
        Pro's own: the row opens pan_apps' settings, not a pairing."""
        self.pan_apps()
        settings = self.env['res.config.settings'].create({})
        self.assertEqual(settings.x_license_state, 'connected')
        Apps = type(self.env['pan.apps.link'])
        with patch.object(Apps, 'action_connect', side_effect=AssertionError('paired again')):
            action = settings.action_open_row('account')
        self.assertEqual((action['res_model'], action['context']['module']),
                         ('res.config.settings', 'general_settings'))

    def test_the_row_names_the_workspace_pan_apps_answered_for(self):
        self.pan_apps()
        self.License.sudo().create({
            'status': 'active', 'entitlement_json': json.dumps({'workspace_name': 'Acme'}),
            'valid_until': fields.Datetime.add(fields.Datetime.now(), days=14)})
        self.assertEqual(self.account_row()['value'], 'Acme')
        action = self.env['res.config.settings'].action_open_row('account')
        self.assertEqual(action['res_model'], 'pan.mail.license', 'the account page')
        link = self.License.current()
        rows = json.loads(link.rows)['groups'][-1]['rows']
        self.assertEqual([(r['key'], r['value']) for r in rows], [('connection', 'Connected')])
        self.assertEqual(link.action_open_row('connection')['context']['module'],
                         'general_settings')

    def test_nothing_connected_opens_pan_apps_connect_not_mail_pro_s(self):
        self.assertEqual(self.account_row()['value'], 'Set Up')
        Apps = type(self.env['pan.apps.link'])
        own, apps = self.doors()
        with own, apps, patch.object(Apps, 'action_connect',
                                     return_value={'pan_apps': 'connect'}) as connect:
            action = self.env['res.config.settings'].action_open_row('account')
        self.assertEqual(action, {'pan_apps': 'connect'})
        connect.assert_called_once()
        self.assertFalse(self.own_calls, 'Mail Pro\'s own pairing is not started')
        self.assertFalse(self.License.current(), 'and leaves no row of its own')

    def test_pan_apps_waiting_collects_or_reopens_its_approval_page(self):
        apps = self.pan_apps(status='pending')
        apps.verify_url = 'https://apps.test/link?code=WXYZ'
        self.assertEqual(self.env['res.config.settings'].create({}).x_license_state, 'pending')
        Apps = type(apps)
        with patch.object(Apps, 'action_check_approval', return_value=False) as check:
            action = self.env['res.config.settings'].action_open_row('account')
        check.assert_called_once()
        self.assertEqual((action['type'], action['url']),
                         ('ir.actions.act_url', 'https://apps.test/link?code=WXYZ'))

    def test_a_key_mail_pro_paired_itself_keeps_running(self):
        """Until pan_apps connects, a database paired through Mail Pro reads
        connected and opens its account page, whose connection row is the
        way over to pan_apps."""
        link = self.own_key()
        self.assertEqual(self.account_row()['value'], 'Connected')
        action = self.env['res.config.settings'].action_open_row('account')
        self.assertEqual((action['res_model'], action['res_id']), ('pan.mail.license', link.id))
        rows = json.loads(link.rows)['groups'][-1]['rows']
        self.assertEqual([(r['key'], r['value']) for r in rows],
                         [('connection', 'Optional')])
        # Never "Not Connected" under an Active status: the key is a connection.
        self.assertNotIn('Not Connected', link.rows)
