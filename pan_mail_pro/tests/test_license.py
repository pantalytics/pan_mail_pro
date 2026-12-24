# -*- coding: utf-8 -*-
"""Connecting to a Pantalytics account, and trusting only what our server signed.

The server is faked at `requests.post`, but the signatures are real Ed25519:
a test that stubbed the verification would prove nothing about the one check
that makes a cached licence worth anything.
"""
import base64
import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import requests
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from odoo.addons.pan_mail_pro.models import encryption_utils, pan_mail_license
from odoo.addons.pan_mail_pro.models.pan_mail_license import canonical_json

POST = 'odoo.addons.pan_mail_pro.models.pan_mail_license.requests.post'

# What the server's Heartbeat model accepts. The module sending anything else
# would be refused there, and would be data that left the customer for nothing.
HEARTBEAT_FIELDS = {
    'db_uuid', 'module_version', 'odoo_version', 'mailboxes_connected',
    'mails_sent_24h', 'mails_received_24h', 'sync_ok', 'errors',
    'coverage', 'rules', 'corrections', 'setup', 'staging', 'hosting',
    'edition', 'mails_by_day',
}


def _response(status_code, body):
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = body
    return response


@tagged('post_install', '-at_install')
class TestLicense(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.signing_key = Ed25519PrivateKey.generate()
        cls.public_key = base64.b64encode(cls.signing_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw)).decode()
        cls.db_uuid = cls.env['ir.config_parameter'].sudo().get_param('database.uuid')
        cls.License = cls.env['pan.mail.license']

    def setUp(self):
        super().setUp()
        self.calls = []
        key_patch = patch.object(pan_mail_license, 'PUBLIC_KEY', self.public_key)
        key_patch.start()
        self.addCleanup(key_patch.stop)

    # --- a fake server ------------------------------------------------------

    def entitlement(self, **overrides):
        payload = {
            'version': 1,
            'installation_id': 7,
            'db_uuid': self.db_uuid,
            'status': 'active',
            'plan': 'standard',
            'daily_send_limit': 25,
            'issued_at': '2026-09-15T12:00:00+00:00',
            'valid_until': (datetime.now(timezone.utc) + timedelta(days=14)).replace(
                microsecond=0).isoformat(),
            'latest_version': '',
            'message': '',
        }
        payload.update(overrides)
        return payload

    def signed(self, payload, key=None):
        signature = (key or self.signing_key).sign(canonical_json(payload))
        return {'entitlement': payload, 'signature': base64.b64encode(signature).decode()}

    def server(self, poll=None, heartbeat=None):
        """A POST handler answering like mail-pro-admin, recording each call."""
        def handler(url, json=None, headers=None, timeout=None):
            self.calls.append({'url': url, 'json': json, 'headers': headers or {}})
            if url.endswith('/api/v1/link/start'):
                return _response(200, {
                    'status': 'started', 'user_code': 'ABCD-EFGH',
                    'device_token': 'device-secret', 'verify_url': 'https://mailpro.test/link',
                    'verify_url_complete': 'https://mailpro.test/link?code=ABCD-EFGH',
                    # Fifteen minutes out, as the platform answers: a fixed
                    # date passes, and the pairing reads as expired (#456).
                    'expires_at': (datetime.now(timezone.utc)
                                   + timedelta(minutes=15)).isoformat(),
                    'interval_seconds': 5,
                })
            if url.endswith('/api/v1/link/poll'):
                return poll or _response(200, {'status': 'linked', 'key': 'mpk_live_key'})
            if url.endswith('/api/v1/license/heartbeat'):
                return heartbeat or _response(200, self.signed(self.entitlement()))
            raise AssertionError(f'unexpected call to {url}')
        return handler

    def connected(self, **server):
        with patch(POST, side_effect=self.server(**server)):
            link = self.License.action_connect()
            link.action_check_approval()
        return link

    def ledger(self):
        """The heartbeat's rows in the error ledger (tests/ledger.py keeps
        them in this transaction)."""
        return self.env['pan.mail.error'].search(
            [('code', '=', 'license.heartbeat_failed')])

    # --- pairing ------------------------------------------------------------

    def test_connect_shows_a_code_and_keeps_the_device_token_secret(self):
        with patch(POST, side_effect=self.server()):
            link = self.License.action_connect()
        self.assertEqual(link.status, 'pending')
        self.assertEqual(link.user_code, 'ABCD-EFGH')
        self.assertEqual(link.verify_url, 'https://mailpro.test/link?code=ABCD-EFGH')
        self.assertTrue(link.device_token_encrypted)
        self.assertNotIn('device-secret', link.device_token_encrypted)
        self.assertEqual(self.calls[0]['json']['db_uuid'], self.db_uuid)

    def test_the_settings_button_opens_pan_apps_connect(self):
        """pan_apps is the one connection (decision 2026-12-10): Settings'
        Connect is its pairing, in the same tab, and Mail Pro's own pairing
        is not started."""
        def apps_start(path, body, key=None, method='POST', **kwargs):
            self.assertEqual(path, '/api/v1/apps/link/start')
            return 200, {'status': 'started', 'user_code': 'WXYZ-1234', 'device_token': 'd',
                         'verify_url': 'https://apps.test/link',
                         'verify_url_complete': 'https://apps.test/link?code=WXYZ-1234'}
        with patch(POST, side_effect=AssertionError('Mail Pro paired itself')), \
                patch('odoo.addons.pan_apps.models.platform.call', side_effect=apps_start):
            action = self.env['res.config.settings'].create({}).action_license_connect()
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertEqual(action['target'], 'self')
        self.assertEqual(action['url'], 'https://apps.test/link?code=WXYZ-1234')
        self.assertEqual(self.env['pan.apps.link'].current().status, 'pending')

    def test_an_older_server_without_the_complete_link_still_works(self):
        def old_server(url, json=None, headers=None, timeout=None):
            return _response(200, {
                'status': 'started', 'user_code': 'ABCD-EFGH', 'device_token': 'x',
                'verify_url': 'https://mailpro.test/link', 'expires_at': '',
            })
        with patch(POST, side_effect=old_server):
            link = self.License.action_connect()
        self.assertEqual(link.verify_url, 'https://mailpro.test/link')

    def test_coming_back_from_the_approval_page_collects_the_key(self):
        with patch(POST, side_effect=self.server()):
            link = self.License.action_connect()
            link.collect_on_return()
        self.assertEqual(link.status, 'active')
        self.assertTrue(link.is_entitled())

    def test_coming_back_before_approving_changes_nothing(self):
        with patch(POST, side_effect=self.server(
                poll=_response(200, {'status': 'pending'}))):
            link = self.License.action_connect()
            link.collect_on_return()
        self.assertEqual(link.status, 'pending')

    def test_an_expired_code_is_back_to_connect_and_says_why(self):
        """#456: the platform drops an unapproved code when it expires and
        tells nobody, so the page said "Waiting for approval" for days."""
        with patch(POST, side_effect=self.server()):
            link = self.License.action_connect()
        link.pairing_expires_at = fields.Datetime.now() - timedelta(minutes=1)
        settings = self.env['res.config.settings'].create({})
        self.assertEqual(settings.x_license_state, 'not_connected')
        self.assertTrue(settings.x_license_pairing_expired)
        self.assertIn('expired', self.License.not_allowed_error())
        Apps = type(self.env['pan.apps.link'])
        with patch.object(Apps, 'action_connect', return_value={'pan_apps': 'connect'}):
            self.assertEqual(settings.action_license_connect(), {'pan_apps': 'connect'},
                             'a new pairing is pan_apps\' now')

    def test_a_code_still_valid_keeps_waiting(self):
        with patch(POST, side_effect=self.server()):
            link = self.License.action_connect()
        link.pairing_expires_at = fields.Datetime.now() + timedelta(minutes=5)
        settings = self.env['res.config.settings'].create({})
        self.assertEqual(settings.x_license_state, 'pending')
        self.assertFalse(settings.x_license_pairing_expired)

    def test_approval_stores_the_key_encrypted_and_reports_in(self):
        link = self.connected()
        self.assertEqual(link.status, 'active')
        self.assertFalse(link.user_code)
        self.assertNotIn('mpk_live_key', link.key_encrypted)
        heartbeat = self.calls[-1]
        self.assertTrue(heartbeat['url'].endswith('/api/v1/license/heartbeat'))
        self.assertEqual(heartbeat['headers']['Authorization'], 'Bearer mpk_live_key')
        self.assertTrue(link.is_entitled())
        self.assertEqual(link.daily_send_limit, 25)

    def test_approval_records_who_connected_and_when(self):
        """The Pantalytics account that approved, as the poll answer names it,
        the Odoo user who collected the key, and the time: a second
        administrator reads whose workspace this Odoo is in off the account
        page a year later."""
        link = self.connected(poll=_response(200, {
            'status': 'linked', 'key': 'mpk_live_key',
            'account_email': 'rutger@pantalytics.com'}))
        self.assertEqual(link.connected_account, 'rutger@pantalytics.com')
        self.assertEqual(link.connected_user_id, self.env.user)
        self.assertTrue(link.connected_on)
        self.assertEqual(link.connected_by(), 'rutger@pantalytics.com')
        self.assertEqual(link.connected_by_name, 'rutger@pantalytics.com')
        settings = self.env['res.config.settings'].create({})
        self.assertTrue(settings.x_setup_account_done)

    def test_the_settings_line_opens_the_account_page(self):
        """Step 1 reads "Connected" and its arrow lands on the row, the way
        the other three steps land on their tables. Who connected it, when,
        the plan and the way out are there, not on the line."""
        link = self.connected()
        settings = self.env['res.config.settings'].create({})
        action = settings.action_license_open()
        self.assertEqual(action['type'], 'ir.actions.act_window')
        self.assertEqual(action['res_model'], 'pan.mail.license')
        self.assertEqual(action['res_id'], link.id)
        self.assertEqual(action['view_mode'], 'form')

    # --- step 1 names the workspace (#418) -----------------------------------

    def connected_to(self, **entitlement):
        return self.connected(heartbeat=_response(
            200, self.signed(self.entitlement(**entitlement))))

    def test_step_1_names_the_workspace_the_answer_names(self):
        link = self.connected_to(workspace_name='Acme')
        self.assertEqual(link.workspace_name(), 'Acme')
        self.assertEqual(
            self.env['res.config.settings'].create({}).x_license_workspace_name, 'Acme')

    def test_an_answer_without_a_name_reads_connected(self):
        """An older platform sends no name: the line says Connected, as before."""
        link = self.connected()
        self.assertEqual(link.workspace_name(), '')
        self.assertFalse(self.env['res.config.settings'].create({}).x_license_workspace_name)

    def test_a_name_that_is_not_a_string_reads_connected(self):
        link = self.connected_to(workspace_name=42)
        self.assertEqual(link.workspace_name(), '', 'a number, as signed')
        self.assertFalse(self.env['res.config.settings'].create({}).x_license_workspace_name)
        for value in (['Acme'], {'name': 'Acme'}, None, '', '   '):
            link.entitlement_json = json.dumps({'workspace_name': value})
            self.assertEqual(link.workspace_name(), '', f'{value!r}')
        link.entitlement_json = '{not json'
        self.assertEqual(link.workspace_name(), '')
        link.entitlement_json = '["Acme"]'
        self.assertEqual(link.workspace_name(), '')

    def test_a_long_name_is_cut_where_it_is_read(self):
        link = self.connected_to(workspace_name='A' * 400)
        self.assertEqual(link.workspace_name(), 'A' * 255)

    def test_disconnect_forgets_the_workspace_name(self):
        link = self.connected_to(workspace_name='Acme')
        link.action_disconnect()
        self.assertEqual(link.workspace_name(), '')
        self.assertFalse(self.env['res.config.settings'].create({}).x_license_workspace_name)

    def test_disconnecting_from_the_account_page_returns_to_settings(self):
        """The row left behind has nothing on it; the Connect button is on
        the settings page, so that is where Disconnect lands."""
        action = self.connected().action_disconnect()
        self.assertEqual(action['res_model'], 'res.config.settings')
        self.assertEqual(action['context']['module'], 'pan_mail_pro')

    def test_an_older_server_that_names_no_account_leaves_the_odoo_user(self):
        link = self.connected()
        self.assertFalse(link.connected_account)
        self.assertEqual(link.connected_by(), self.env.user.name)

    def test_checking_before_approval_changes_nothing(self):
        with patch(POST, side_effect=self.server(
                poll=_response(200, {'status': 'pending'}))):
            link = self.License.action_connect()
            action = link.action_check_approval()
        self.assertEqual(action['tag'], 'display_notification')
        self.assertEqual(link.status, 'pending')
        self.assertFalse(link.key_encrypted)

    def test_an_expired_code_starts_over(self):
        with patch(POST, side_effect=self.server(
                poll=_response(410, {'status': 'expired'}))):
            link = self.License.action_connect()
            link.action_check_approval()
        self.assertEqual(link.status, 'not_connected')
        self.assertFalse(link.user_code)

    def test_a_bad_minute_on_our_side_keeps_the_pairing(self):
        """A 502 from the proxy during a deploy is not a verdict on the code.
        The device token stays, and the admin is told to try again."""
        with patch(POST, side_effect=self.server(poll=_response(502, {}))):
            link = self.License.action_connect()
            action = link.action_check_approval()
        self.assertEqual(link.status, 'pending')
        self.assertEqual(link.user_code, 'ABCD-EFGH')
        self.assertTrue(link.device_token_encrypted)
        self.assertEqual(action['params']['type'], 'warning')
        self.assertIn('Try again in a minute', action['params']['message'])
        self.assertNotIn('502', action['params']['message'], 'a status code is not a sentence')

    def test_a_failed_first_heartbeat_keeps_the_key_and_is_retried(self):
        """The key arrives, the heartbeat behind it hits a 503: the instance
        is connected but not yet entitled, and says so rather than 'connect'.
        The fetch cron asks again after RETRY_MINUTES, not after a day."""
        link = self.connected(heartbeat=_response(503, {}))
        self.assertEqual(link.status, 'active')
        self.assertTrue(link.key_encrypted)
        self.assertFalse(link.is_entitled())
        self.assertTrue(link.last_error)
        # A bad minute on our side: in the ledger, but as a warning.
        row = self.ledger()
        self.assertEqual(len(row), 1)
        self.assertEqual(row.level, 'warning')
        self.assertIn('503', row.message)
        self.assertNotIn('503', link.last_error, 'the page shows words, not a code')
        self.assertIn('failed', self.License.not_allowed_error())
        self.assertNotIn('Not connected to Pantalytics', self.License.not_allowed_error())

        with patch(POST, side_effect=self.server()):
            self.License._retry_if_stuck()  # too soon after the last check
            self.assertFalse(link.is_entitled())
            link.last_check = fields.Datetime.now() - timedelta(
                minutes=pan_mail_license.RETRY_MINUTES + 1)
            self.License._retry_if_stuck()
        self.assertTrue(link.is_entitled())
        self.assertFalse(link.last_error)

    def test_a_heartbeat_that_crashes_never_loses_the_key(self):
        """The server hands the key over exactly once. Whatever the heartbeat
        riding on that response does, the key survives it."""
        broken = _response(200, {'entitlement': 'not a dict', 'signature': 'x'})
        link = self.connected(heartbeat=broken)
        self.assertEqual(link.status, 'active')
        self.assertTrue(link.key_encrypted)
        self.assertTrue(link.last_error)

    def test_a_key_paired_for_another_database_is_refused(self):
        """A copy of the database carries the key and another uuid."""
        link = self.connected(heartbeat=_response(403, {'status': 'wrong_database'}))
        self.assertEqual(link.status, 'invalid')
        self.assertFalse(link.is_entitled())
        self.assertIn('This database is a copy', link.last_error)
        self.assertIn('Key refused', self.License.not_allowed_error())
        row = self.ledger()
        self.assertEqual(row.level, 'error')
        self.assertIn('This database is a copy', row.message)

    def test_a_duplicate_with_a_new_uuid_behaves_as_a_copy_at_once(self):
        """Odoo's Duplicate gives the database a new uuid and nobody ticked
        Neutralize: every credential still decrypted, so the copy read live
        mailboxes until the next heartbeat and sent as production for as long
        as it ran. The stored answer names the database it was for; the
        refusal that clears it must not end that."""
        from odoo.addons.pan_mail_pro.models.neutralization import database_is_copy
        link = self.connected_to()
        ICP = self.env['ir.config_parameter'].sudo()
        self.assertFalse(database_is_copy(self.env))
        ICP.set_param('database.uuid', 'a-duplicate')
        self.assertTrue(database_is_copy(self.env))
        with patch(POST, side_effect=self.server(
                heartbeat=_response(403, {'status': 'wrong_database'}))):
            link._heartbeat()
        self.assertFalse(link.entitlement_json)
        self.assertTrue(database_is_copy(self.env), 'the refusal ended the copy')
        # Connected again for this database: an answer that names it.
        ICP.set_param('database.uuid', self.db_uuid)
        link._store_answer(self.entitlement(), 'signature', fields.Datetime.now())
        self.assertFalse(database_is_copy(self.env))

    def test_the_daily_cron_survives_a_heartbeat_that_raises(self):
        """The cron is a caller like any other. A heartbeat that raises is a
        sentence on the link and a row in the ledger, not a cron whose
        transaction rolls back and forgets what it had set out to report."""
        link = self.connected()
        with patch.object(type(link), '_heartbeat', side_effect=RuntimeError('boom')):
            self.License._cron_heartbeat()
        self.assertIn('boom', link.last_error)
        self.assertTrue(link.last_check)
        row = self.ledger()
        self.assertEqual(len(row), 1)
        self.assertEqual(row.level, 'error')
        self.assertTrue(row.message.startswith('RuntimeError'))

    def test_the_refusal_names_the_state_it_is_in(self):
        License = self.License
        self.assertIn('Not connected to Pantalytics', License.not_allowed_error())
        with patch(POST, side_effect=self.server()):
            link = License.action_connect()
        self.assertIn('Waiting for approval', License.not_allowed_error())
        link.status = 'revoked'
        self.assertIn('Disconnected from Pantalytics', License.not_allowed_error())
        link.status = 'canceled'
        self.assertIn('No Mail Pro subscription', License.not_allowed_error())

    def test_an_entitled_instance_is_not_reconnected_by_accident(self):
        """Connecting again would revoke the live key on the server. Disconnect
        is the deliberate step."""
        link = self.connected()
        with patch(POST, side_effect=self.server()), self.assertRaisesRegex(
                UserError, 'Already connected'):
            self.License.action_connect()
        self.assertTrue(link.is_entitled())

    def test_there_is_one_link_per_database(self):
        with patch(POST, side_effect=self.server()):
            first = self.License.action_connect()
            second = self.License.action_connect()
        self.assertEqual(first, second)

    def test_disconnect_forgets_the_key_and_the_answer(self):
        link = self.connected()
        link.action_disconnect()
        self.assertEqual(link.status, 'not_connected')
        self.assertFalse(link.key_encrypted)
        self.assertFalse(link.is_entitled())
        self.assertFalse(link.connected_user_id)
        self.assertFalse(link.connected_on)
        self.assertFalse(link.connected_by())

    # --- trust --------------------------------------------------------------

    def test_an_answer_signed_by_somebody_else_is_not_stored(self):
        forged = self.signed(self.entitlement(daily_send_limit=999),
                             key=Ed25519PrivateKey.generate())
        link = self.connected(heartbeat=_response(200, forged))
        self.assertNotEqual(link.daily_send_limit, 999)
        self.assertFalse(link.is_entitled())
        self.assertTrue(link.last_error)
        row = self.ledger()
        self.assertEqual(row.level, 'error')
        self.assertIn('not signed', row.message)

    def test_an_edited_answer_is_not_stored(self):
        body = self.signed(self.entitlement())
        body['entitlement']['daily_send_limit'] = 999
        link = self.connected(heartbeat=_response(200, body))
        self.assertNotEqual(link.daily_send_limit, 999)

    def test_an_answer_for_another_database_is_not_stored(self):
        other = self.signed(self.entitlement(db_uuid='someone-else'))
        link = self.connected(heartbeat=_response(200, other))
        self.assertFalse(link.is_entitled())

    def test_without_a_public_key_nothing_is_trusted(self):
        with patch.object(pan_mail_license, 'PUBLIC_KEY', ''):
            link = self.connected()
        self.assertFalse(link.is_entitled())

    def test_a_refused_key_drops_the_cached_answer(self):
        link = self.connected()
        with patch(POST, return_value=_response(401, {'status': 'invalid'})):
            link._heartbeat()
        self.assertEqual(link.status, 'invalid')
        self.assertFalse(link.is_entitled())
        # And is in the ledger: the next heartbeat that does get through
        # carries the code, and the Errors screen groups it.
        row = self.ledger()
        self.assertEqual(len(row), 1)
        self.assertEqual(row.level, 'error')
        self.assertIn('Key refused', row.message)

    def test_connect_again_after_a_refused_or_revoked_key(self):
        """Settings shows one button when the key is dead, and that button is
        the whole fix: no Disconnect first, and a fresh pairing starts."""
        for dead in ('invalid', 'revoked'):
            with self.subTest(status=dead):
                link = self.connected()
                link.status = dead
                with patch(POST, side_effect=self.server()):
                    again = self.License.action_connect()
                self.assertEqual(again, link)
                self.assertEqual(link.status, 'pending')
                self.assertFalse(link.key_encrypted)
                self.assertTrue(link.user_code)
                link.action_disconnect()

    def test_settings_hide_the_rest_until_the_connection_works(self):
        """Step 1 is done only on an entitled link; the view hides steps 2
        to 4 on exactly that flag. Asked through the real gate, which the
        rest of the suite stubs to yes (tests/connected.py)."""
        link = self.connected()
        Settings = self.env(context=dict(
            self.env.context, pan_mail_pro_real_gate=True))['res.config.settings']
        self.assertTrue(Settings.create({}).x_setup_account_done)
        for broken in ('invalid', 'revoked', 'canceled'):
            link.status = broken
            self.assertFalse(Settings.create({}).x_setup_account_done, broken)

    def test_an_unreachable_server_keeps_the_cached_answer(self):
        link = self.connected()
        with patch(POST, side_effect=requests.ConnectionError('offline')):
            link._heartbeat()
        self.assertTrue(link.is_entitled())
        self.assertTrue(link.last_error)

    def test_a_cached_answer_lapses_after_valid_until(self):
        link = self.connected()
        link.valid_until = datetime.now() - timedelta(minutes=1)
        self.assertFalse(link.is_entitled())

    # --- what leaves the database ---------------------------------------------

    def test_the_heartbeat_sends_only_fields_the_server_accepts(self):
        self.connected()
        body = self.calls[-1]['json']
        self.assertLessEqual(set(body), HEARTBEAT_FIELDS)
        self.assertNotIn('@', json.dumps(body))
        # Every heartbeat says where it runs, in one of the platform's words.
        self.assertIn(body['hosting'], ('sh', 'cloudpepper', 'self_hosted'))

    def test_the_heartbeat_carries_the_four_coverage_counts_and_the_rules(self):
        """Counts and rule names, the same four the Link Coverage screen shows."""
        self.env['mail.message'].sudo().create({
            'message_type': 'email', 'subject': 'Offerte', 'x_direction': 'incoming',
            'model': 'res.partner', 'res_id': self.env.user.partner_id.id,
        })
        self.connected()
        body = self.calls[-1]['json']
        self.assertEqual(set(body['coverage']), {'total', 'linked', 'contact_only', 'unlinked'})
        self.assertGreaterEqual(body['coverage']['contact_only'], 1)
        self.assertEqual(
            body['coverage']['total'],
            body['coverage']['linked'] + body['coverage']['contact_only']
            + body['coverage']['unlinked'])
        self.assertIsInstance(body['rules'], list)
        for row in body['rules']:
            self.assertEqual(set(row), {'rule', 'wins', 'corrected'})
        self.assertIsInstance(body['corrections'], int)
        self.assertNotIn('Offerte', json.dumps(body))

    def test_the_heartbeat_carries_the_setup_answers_and_done(self):
        """Four booleans: the phase's three, which older platform builds
        still read, and `done`, the one the platform reads now (#415): the
        five steps of the settings checklist done, so Pantalytics can tell a
        paired Odoo from one that is set up."""
        self.connected()
        setup = self.calls[-1]['json']['setup']
        self.assertEqual(set(setup), {'provider', 'domains', 'mailboxes', 'done'})
        for answer in setup.values():
            self.assertIsInstance(answer, bool)
        self.assertEqual(setup['done'], self.env['pan.mail.setup'].up_and_running())

    def test_setup_done_finishing_pushes_a_heartbeat(self):
        """`done` is in the signature, so the checklist finishing is a change
        the fetch cron reports within the minute, the way a step is."""
        Setup = type(self.env['pan.mail.setup'])
        with patch.object(Setup, 'up_and_running', return_value=False):
            link = self.connected()
            self.assertIs(self.calls[-1]['json']['setup']['done'], False)
        before = len(self.calls)
        link.last_check = fields.Datetime.now() - timedelta(minutes=5)
        with patch(POST, side_effect=self.server()), \
                patch.object(Setup, 'up_and_running', return_value=True):
            self.License._report_setup_if_changed()
        self.assertEqual(len(self.calls), before + 1)
        self.assertIs(self.calls[-1]['json']['setup']['done'], True)
        self.assertIn('done', link.setup_reported.split(','))

    def test_a_setup_step_answered_reports_in_without_waiting_for_a_day(self):
        """The line is read while somebody is still walking it, so the fetch
        cron pushes a heartbeat the minute the answers change -- once per
        change, whatever the server says back."""
        link = self.connected()
        self.assertEqual(
            link.setup_reported,
            pan_mail_license.setup_signature(self.env['pan.mail.setup'].answers()))
        before = len(self.calls)

        with patch(POST, side_effect=self.server()):
            self.License._report_setup_if_changed()  # nothing changed
            self.assertEqual(len(self.calls), before)

            # As if a step had been answered since the last heartbeat.
            link.setup_reported = 'something-else'
            self.License._report_setup_if_changed()  # too soon after the last one
            self.assertEqual(len(self.calls), before)

            link.last_check = fields.Datetime.now() - timedelta(minutes=5)
            self.License._report_setup_if_changed()
            self.assertEqual(len(self.calls), before + 1)

            # And not again on the next minute: one attempt per change.
            link.last_check = fields.Datetime.now() - timedelta(minutes=5)
            self.License._report_setup_if_changed()
            self.assertEqual(len(self.calls), before + 1)

    def test_a_setup_push_that_cannot_reach_the_server_is_not_retried_a_minute_later(self):
        """The heartbeat records what it set out to report, so an unreachable
        server costs the line a day of staleness rather than a heartbeat a
        minute for as long as it is down."""
        link = self.connected()
        link.setup_reported = 'something-else'
        link.last_check = fields.Datetime.now() - timedelta(minutes=5)
        with patch(POST, side_effect=requests.RequestException('no route')) as post:
            self.License._report_setup_if_changed()
            self.assertEqual(post.call_count, 1)
            self.assertTrue(link.last_error)
            link.last_check = fields.Datetime.now() - timedelta(minutes=5)
            self.License._report_setup_if_changed()
            self.assertEqual(post.call_count, 1)

    def test_the_heartbeat_counts_what_this_module_sent_and_received(self):
        """Two numbers off `x_direction`, so a note and a system log are
        invisible to them and nothing but a count leaves."""
        Message = self.env['mail.message'].sudo()
        Message.create({
            'message_type': 'email', 'subject': 'Offerte 1',
            'x_direction': 'outgoing',
            'model': 'res.partner', 'res_id': self.env.user.partner_id.id,
        })
        Message.create({
            'message_type': 'email', 'subject': 'Re: Offerte 1',
            'x_direction': 'incoming',
            'model': 'res.partner', 'res_id': self.env.user.partner_id.id,
        })
        # A note this module never carried: counted by neither number.
        Message.create({
            'message_type': 'comment', 'subject': 'Bellen',
            'model': 'res.partner', 'res_id': self.env.user.partner_id.id,
        })
        self.connected()
        body = self.calls[-1]['json']
        self.assertEqual(body['mails_sent_24h'], 1)
        self.assertEqual(body['mails_received_24h'], 1)

    def test_a_mail_from_last_week_is_not_in_todays_counts(self):
        """Last week is when it reached Odoo (`create_date`), not the date it
        carries: test_mail_limit.py has the mail that arrived late."""
        message = self.env['mail.message'].sudo().create({
            'message_type': 'email', 'x_direction': 'outgoing',
            'model': 'res.partner', 'res_id': self.env.user.partner_id.id,
        })
        message.flush_recordset()
        self.env.cr.execute('UPDATE mail_message SET create_date = %s WHERE id = %s',
                            (datetime.now() - timedelta(days=7), message.id))
        message.invalidate_recordset()
        self.connected()
        self.assertEqual(self.calls[-1]['json']['mails_sent_24h'], 0)

    # --- usage and billing are read at Pantalytics -----------------------------

    def test_the_account_page_links_to_the_dashboard(self):
        """One button out, and no usage screen here: the number that decides
        the invoice is the one the server counted."""
        url = self.env['pan.mail.license'].dashboard_url()
        self.assertTrue(url.startswith('http'))
        self.assertTrue(url.endswith('/admin/mail-pro'))
        action = self.connected().action_open_dashboard()
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertEqual(action['url'], url)

    # --- help improve Mail Pro -------------------------------------------------

    def test_the_improve_switch_is_stored_off_the_signed_answer(self):
        link = self.connected(heartbeat=_response(200, self.signed(self.entitlement(
            improve=True, improve_host='https://mailpro.test/i/7-abc',
            improve_token='phc_test', replay_sample=0.5))))
        self.assertTrue(link.improve)
        self.assertEqual(link.improve_host, 'https://mailpro.test/i/7-abc')
        self.assertEqual(link.improve_token, 'phc_test')
        self.assertEqual(link.replay_sample, 0.5)
        self.assertTrue(self.License.improve_active())

    def test_an_answer_without_the_switch_means_off(self):
        """An older server, or a workspace that never said yes: nothing records."""
        link = self.connected()
        self.assertFalse(link.improve)
        self.assertFalse(link.improve_host)
        self.assertFalse(self.License.improve_active())

    def test_a_yes_without_a_host_is_a_no(self):
        self.connected(heartbeat=_response(200, self.signed(self.entitlement(
            improve=True, improve_host='', improve_token='phc_test', replay_sample=1))))
        self.assertFalse(self.License.improve_active())

    def test_an_unsigned_yes_is_not_stored(self):
        body = self.signed(self.entitlement())
        body['entitlement']['improve'] = True
        body['entitlement']['improve_host'] = 'https://evil.test/i/1-x'
        link = self.connected(heartbeat=_response(200, body))
        self.assertFalse(link.improve)
        self.assertFalse(self.License.improve_active())

    def test_the_odoo_administrator_can_refuse_but_never_enable(self):
        link = self.connected(heartbeat=_response(200, self.signed(self.entitlement(
            improve=True, improve_host='https://mailpro.test/i/7-abc',
            improve_token='phc_test', replay_sample=1))))
        self.env['ir.config_parameter'].sudo().set_param(
            pan_mail_license.IMPROVE_REFUSED_PARAM, True)
        self.assertFalse(self.License.improve_active())
        # The other way round: the refusal lifted, and the workspace now says no.
        self.env['ir.config_parameter'].sudo().set_param(
            pan_mail_license.IMPROVE_REFUSED_PARAM, False)
        with patch(POST, side_effect=self.server()):
            link._heartbeat()
        self.assertFalse(link.improve)
        self.assertFalse(self.License.improve_active())

    def test_a_neutralized_copy_never_records(self):
        self.connected(heartbeat=_response(200, self.signed(self.entitlement(
            improve=True, improve_host='https://mailpro.test/i/7-abc',
            improve_token='phc_test', replay_sample=1))))
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', True)
        self.assertFalse(self.License.improve_active())

    def test_disconnect_forgets_the_switch_too(self):
        link = self.connected(heartbeat=_response(200, self.signed(self.entitlement(
            improve=True, improve_host='https://mailpro.test/i/7-abc',
            improve_token='phc_test', replay_sample=1))))
        link.action_disconnect()
        self.assertFalse(link.improve)
        self.assertFalse(link.improve_host)
        self.assertFalse(link.improve_token)
        self.assertEqual(link.replay_sample, 0.0)



@tagged('post_install', '-at_install')
class TestConnectedOnly(TransactionCase):
    """Not connected: incoming sync and new accounts stop, sending does not."""

    def setUp(self):
        super().setUp()
        # The real gate, not the yes every other test gets (tests/connected.py).
        self.env = self.env(context=dict(self.env.context, pan_mail_pro_real_gate=True))
        self.License = self.env['pan.mail.license']
        # A mailbox refuses to exist before the company's domains are known.
        if not self.env['pan.mail.domain'].sudo().search_count([]):
            self.env['pan.mail.domain'].sudo().create({'name': 'example.com'})

    def connect(self, valid_for=timedelta(days=14)):
        return self.License.sudo().create({
            'status': 'active', 'valid_until': fields.Datetime.now() + valid_for})

    def test_an_unconnected_instance_may_not_sync(self):
        self.assertFalse(self.License.sync_allowed())

    def test_a_connected_instance_may_sync(self):
        self.connect()
        self.assertTrue(self.License.sync_allowed())

    def test_a_connection_that_lapsed_offline_counts_as_none(self):
        self.connect(valid_for=timedelta(minutes=-1))
        self.assertFalse(self.License.sync_allowed())

    def test_a_revoked_connection_counts_as_none(self):
        link = self.connect()
        link.status = 'revoked'
        self.assertFalse(self.License.sync_allowed())

    def test_the_sync_cron_stops_and_says_why_on_the_mailboxes(self):
        mailbox = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'gate@example.com', 'mailbox_type': 'shared'})
        mailbox.state = 'active'
        fetcher = self.env['pan.mail.fetcher']
        with patch.object(type(self.env['pan.mail.setup']), 'is_ready', return_value=True), \
                patch.object(type(self.env['pan.mail.mailbox']), '_has_working_credentials',
                             return_value=True), \
                patch.object(type(fetcher), '_process_mailbox') as process:
            fetcher._cron_fetch_incoming_mail()
        self.assertEqual(mailbox.state, 'error')
        self.assertIn('Not connected to Pantalytics', mailbox.error_message)
        process.assert_not_called()

    def test_sync_now_says_why(self):
        mailbox = self.env['pan.mail.mailbox'].sudo().create({
            'email': 'gate-now@example.com', 'mailbox_type': 'shared'})
        with patch.object(type(self.env['pan.mail.setup']), 'is_ready', return_value=True), \
                self.assertRaisesRegex(UserError, 'Not connected to Pantalytics'):
            mailbox.action_sync_now()

    def test_a_new_account_is_refused_and_an_existing_one_can_reconnect(self):
        link = self.connect()
        account = self.env['pan.mail.account'].sudo().create({
            'provider': 'imap', 'email': 'existing@example.com'})
        link.status = 'canceled'
        with self.assertRaises(UserError):
            self.env['pan.mail.account'].sudo().create({
                'provider': 'imap', 'email': 'new@example.com'})
        account.write({'email': 'existing@example.com'})

    def test_settings_say_whether_it_stopped(self):
        self.assertTrue(self.env['res.config.settings'].create({}).x_license_sync_blocked)
        self.connect()
        self.assertFalse(self.env['res.config.settings'].create({}).x_license_sync_blocked)


@tagged('post_install', '-at_install')
class TestLicenseReturnRoute(HttpCase):
    """The link on the approval page lands here, in the admin's own session."""

    def setUp(self):
        super().setUp()
        self.link = self.env['pan.mail.license'].sudo().create({'status': 'pending'})

    def test_an_administrator_lands_on_the_settings_page_and_the_key_is_collected(self):
        self.authenticate('admin', 'admin')
        with patch.object(type(self.link), 'collect_on_return', autospec=True) as collect:
            response = self.url_open('/mail_pro/pantalytics/return', allow_redirects=False)
        self.assertIn(response.status_code, (302, 303))
        self.assertIn('/odoo/settings#pan_mail_pro', response.headers['Location'])
        self.assertEqual(collect.call_count, 1)

    def test_somebody_who_is_not_an_administrator_collects_nothing(self):
        new_test_user(self.env, login='plain', password='plain-password-123', groups='base.group_user')
        self.authenticate('plain', 'plain-password-123')
        with patch.object(type(self.link), 'collect_on_return', autospec=True) as collect:
            self.url_open('/mail_pro/pantalytics/return', allow_redirects=False)
        self.assertEqual(collect.call_count, 0)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestEncryptionKey(TransactionCase):
    """Reading a credential never mints the key it is read with.

    Encrypting on a database with no key generates one: that is the
    zero-configuration promise. Decrypting on one is a different event. There
    is ciphertext, so a key existed and is gone, and a fresh key reads none of
    it while making the next encrypt look fine -- every stored credential
    orphaned by the one function meant to read them. The three refusals are
    three repairs (set the key back, fix its format, reconnect), and each
    sentence names its own.
    """

    def setUp(self):
        super().setUp()
        self.Param = self.env['ir.config_parameter'].sudo()
        env_patch = patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop(encryption_utils.ENV_KEY_VAR, None)
        # Whatever this database holds; the transaction rolls it back.
        self.Param.set_param(encryption_utils.AUTO_KEY_PARAM, False)
        self.Param.set_param(encryption_utils.LEGACY_KEY_PARAM, False)

    def stored_key(self):
        return self.Param.get_param(encryption_utils.AUTO_KEY_PARAM)

    def ciphertext(self, key=None):
        """Something encrypted under `key`, or under a key nobody kept."""
        return Fernet(key or Fernet.generate_key()).encrypt(b'a-refresh-token').decode()

    def test_decrypting_without_a_key_refuses_and_mints_nothing(self):
        with self.assertRaisesRegex(UserError, encryption_utils.ENV_KEY_VAR) as caught:
            encryption_utils.decrypt_value(self.env, self.ciphertext())
        self.assertIn(encryption_utils.AUTO_KEY_PARAM, str(caught.exception))
        self.assertFalse(self.stored_key(), 'a key was minted to decrypt with')

    def test_encrypting_still_mints_the_key_on_first_use(self):
        ciphertext = encryption_utils.encrypt_value(self.env, 'a-refresh-token')
        self.assertTrue(self.stored_key())
        self.assertEqual(encryption_utils.decrypt_value(self.env, ciphertext), 'a-refresh-token')

    def test_the_old_parameter_name_is_adopted_before_refusing(self):
        """Code that runs ahead of the 19.0.6.0.0 migration finds the key
        under its old name, and the credentials under it stay readable."""
        key = Fernet.generate_key()
        self.Param.set_param(encryption_utils.LEGACY_KEY_PARAM, key.decode())
        self.assertEqual(
            encryption_utils.decrypt_value(self.env, self.ciphertext(key)), 'a-refresh-token')
        self.assertEqual(self.stored_key(), key.decode())
        self.assertFalse(self.Param.get_param(encryption_utils.LEGACY_KEY_PARAM))

    def test_a_malformed_key_names_the_format_and_not_the_data(self):
        """Fernet refuses the key before it looks at the data. The repair is
        the key's spelling, so "reconnect the account" would be the wrong
        advice."""
        os.environ[encryption_utils.ENV_KEY_VAR] = 'not-a-fernet-key'
        with self.assertRaisesRegex(UserError, 'not a valid Fernet key') as caught:
            encryption_utils.decrypt_value(self.env, self.ciphertext())
        self.assertIn(encryption_utils.ENV_KEY_VAR, str(caught.exception))
        self.assertNotIn('reconnect', str(caught.exception))

    def test_the_wrong_key_says_so_and_not_that_there_is_none(self):
        self.Param.set_param(encryption_utils.AUTO_KEY_PARAM, Fernet.generate_key().decode())
        with self.assertRaisesRegex(UserError, 'may have changed') as caught:
            encryption_utils.decrypt_value(self.env, self.ciphertext())
        self.assertNotIn(encryption_utils.ENV_KEY_VAR, str(caught.exception))
