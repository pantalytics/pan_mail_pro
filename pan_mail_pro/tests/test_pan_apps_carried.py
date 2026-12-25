# -*- coding: utf-8 -*-
"""Mail Pro on pan_apps' heartbeat (models/pan_apps.py, docs/plans/
pan-apps-as-base.md step 3).

pan_apps connected: its heartbeat carries Mail Pro's own body as `mail_pro`,
and the signed answer drives the license, the gate and the copy check, with no
heartbeat of Mail Pro's own beside it. pan_apps not connected, or without an
answer for Mail Pro: the own key and the own heartbeat, exactly as before.

The platform is stood in for at pan_apps' one door (`platform.call`), with a
key made here; Mail Pro's own door (`requests.post`) is patched to fail the
test, or to answer, per case. Signatures are real Ed25519.
"""
import base64
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_apps.models import platform
from odoo.addons.pan_mail_pro.models import encryption_utils
from odoo.addons.pan_mail_pro.models.neutralization import database_is_copy

from . import test_license

KEY = 'mp_' + 'A' * 52
REAL = {'pan_mail_pro_real_gate': True}
OWN_HEARTBEAT = '/api/v1/license/heartbeat'


class _Platform:
    """The platform as pan_apps meets it: its own signed answer, and per
    carried app whatever `apps` the case sets."""

    def __init__(self, uuid):
        self.private = Ed25519PrivateKey.generate()
        self.public = base64.b64encode(self.private.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw)).decode()
        self.uuid = uuid
        self.calls = []
        self.apps = None
        self.staging = False
        self.status = 'active'
        # `(code, body)` for pan_apps' own heartbeat, or an exception to
        # raise: the platform refusing it, or out of reach.
        self.refuse = None
        self.down = None

    def signed(self, payload):
        signature = self.private.sign(platform.canonical_json(payload))
        return {'entitlement': payload, 'signature': base64.b64encode(signature).decode()}

    def __call__(self, path, body, key=None, method='POST', **kwargs):
        self.calls.append((path, body))
        if path == platform.HEARTBEAT_PATH and self.down is not None:
            raise self.down
        if path == platform.HEARTBEAT_PATH and self.refuse is not None:
            return self.refuse
        if path == platform.HEARTBEAT_PATH:
            answer = self.signed({
                'app': 'pan_apps', 'db_uuid': self.uuid, 'status': self.status,
                'staging': self.staging, 'valid_until': '2099-01-01T00:00:00+00:00'})
            if self.apps is not None:
                answer['apps'] = self.apps
            return 200, answer
        if path == platform.STATE_PATH:
            return 200, {'apps': [], 'auto_update': None}
        return 200, {'status': 'ok'}

    def heartbeats(self):
        return [body for path, body in self.calls if path == platform.HEARTBEAT_PATH]


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestPanAppsCarried(TransactionCase):

    def setUp(self):
        super().setUp()
        self.uuid = self.env['ir.config_parameter'].sudo().get_param('database.uuid')
        self.platform = _Platform(self.uuid)
        for target, value in (
                ('odoo.addons.pan_apps.models.platform.call', self.platform),
                ('odoo.addons.pan_apps.models.platform.public_key',
                 lambda: self.platform.public)):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.own_calls = []
        patcher = patch(test_license.POST, side_effect=self._own_door)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.own_answer = None
        self.License = self.env['pan.mail.license'].with_context(**REAL)
        self.Link = self.env['pan.apps.link']

    # --- helpers ------------------------------------------------------------

    def _own_door(self, url, json=None, headers=None, timeout=None):
        """Mail Pro's own heartbeat. Refused unless the case answers it."""
        self.own_calls.append(url)
        if self.own_answer is None:
            raise AssertionError(f'Mail Pro called {url} itself')
        return test_license._response(200, self.own_answer)

    def entitlement(self, **over):
        payload = {
            'db_uuid': self.uuid, 'status': 'active', 'plan': 'standard',
            'valid_until': (datetime.now(timezone.utc) + timedelta(days=14)).replace(
                microsecond=0).isoformat(),
            'workspace_name': 'Carried',
        }
        payload.update(over)
        return payload

    def carry(self, **over):
        self.platform.apps = {'mail_pro': self.platform.signed(self.entitlement(**over))}

    def connect_pan_apps(self):
        self.Link.accept_key(KEY)
        return self.Link.current()

    def paired_through_mail_pro(self, **over):
        """A database paired through Mail Pro's own key, before this release."""
        link = self.License.current() or self.License.sudo().create({})
        link.write({
            'key_encrypted': encryption_utils.encrypt_value(self.env, 'mpk_live_key'),
            'status': 'active', 'plan': 'own', 'signature': 'own-signature',
            'entitlement_json': '{"plan": "own"}',
            'valid_until': datetime.now() + timedelta(days=14),
            **over,
        })
        return link

    # --- not connected: the own path, as before ------------------------------

    def test_without_pan_apps_nothing_is_carried(self):
        self.assertNotIn('mail_pro', self.env['pan.apps.carried']._pan_apps_sections())
        self.assertFalse(self.License.carried())

    def test_without_pan_apps_the_own_heartbeat_runs(self):
        link = self.paired_through_mail_pro()
        with patch.object(type(link), '_heartbeat_guarded') as own:
            self.License._cron_heartbeat()
        own.assert_called_once()

    # --- connected: pan_apps carries it ---------------------------------------

    def test_the_section_is_mail_pros_own_heartbeat_body(self):
        self.carry()
        self.connect_pan_apps()
        sent = self.platform.heartbeats()[-1]['apps']['mail_pro']
        self.assertEqual(sent['db_uuid'], self.uuid)
        self.assertLessEqual(set(sent), test_license.HEARTBEAT_FIELDS)
        self.assertEqual(set(sent), set(self.License.current()._heartbeat_body()))
        self.assertNotIn('staging', sent)

    def test_a_carried_answer_drives_the_license(self):
        """A database paired only through pan_apps: the row is made, and the
        gate opens on pan_apps' answer."""
        self.assertFalse(self.License.current())
        self.assertFalse(self.License.sync_allowed())
        self.carry()
        self.connect_pan_apps()
        link = self.License.current()
        self.assertEqual(link.status, 'active')
        self.assertEqual(link.plan, 'standard')
        self.assertEqual(link.workspace_name(), 'Carried')
        self.assertFalse(link.key_encrypted)
        self.assertTrue(self.License.carried())
        self.assertTrue(self.License.sync_allowed())
        self.assertEqual(self.own_calls, [])
        settings = self.env['res.config.settings'].with_context(**REAL).create({})
        self.assertEqual(settings.x_license_state, 'connected')

    def test_a_carried_answer_replaces_the_own_one(self):
        link = self.paired_through_mail_pro()
        self.carry(plan='carried', mails_included=500, mails_used_month=500)
        self.connect_pan_apps()
        self.assertEqual(link.plan, 'carried')
        self.assertTrue(link.incoming_paused())
        # The own key stays: it is the way back if pan_apps stops carrying.
        self.assertTrue(link.key_encrypted)

    def test_no_second_heartbeat_while_carried(self):
        link = self.paired_through_mail_pro()
        self.carry()
        self.connect_pan_apps()
        beats = len(self.platform.heartbeats())
        self.License._cron_heartbeat()
        self.assertEqual(self.own_calls, [])
        self.assertEqual(len(self.platform.heartbeats()), beats)
        # A setup step answered pushes within the minute, through pan_apps.
        link.write({'setup_reported': 'stale', 'last_check': datetime.now() - timedelta(minutes=5)})
        self.License._report_setup_if_changed()
        self.assertEqual(self.own_calls, [])
        self.assertEqual(len(self.platform.heartbeats()), beats + 1)
        self.assertIn('mail_pro', self.platform.heartbeats()[-1]['apps'])
        self.assertNotEqual(link.setup_reported, 'stale')

    def test_no_answer_for_mail_pro_keeps_the_own_heartbeat(self):
        """A platform that does not carry apps yet answers pan_apps alone:
        Mail Pro keeps reporting itself."""
        link = self.paired_through_mail_pro()
        self.connect_pan_apps()
        self.assertIn('mail_pro', self.platform.heartbeats()[-1]['apps'])
        self.assertFalse(self.License.carried())
        self.assertEqual(link.plan, 'own')
        with patch.object(type(link), '_heartbeat_guarded') as own:
            self.License._cron_heartbeat()
        own.assert_called_once()

    def test_mail_pro_installed_after_the_connect_reports_within_the_minute(self):
        """pan_apps connected first, Mail Pro installed later (Apps, then
        Activate): pan_apps' connect heartbeat carried no `mail_pro`, and
        its next one is a day away. The fetch cron asks pan_apps for one at
        once, so the account row and the gate do not wait a day."""
        License = type(self.License)
        with patch.object(License, '_carried_section', return_value=None):
            self.connect_pan_apps()
        self.assertNotIn('apps', self.platform.heartbeats()[-1])
        self.assertFalse(self.License.sync_allowed())
        self.carry()
        self.env['pan.mail.fetcher']._cron_fetch_incoming_mail()
        self.assertIn('mail_pro', self.platform.heartbeats()[-1]['apps'])
        self.assertTrue(self.License.carried())
        self.assertTrue(self.License.sync_allowed())
        self.assertEqual(self.own_calls, [])
        # Answered: the next run asks nothing more of pan_apps.
        beats = len(self.platform.heartbeats())
        self.env['pan.mail.fetcher']._cron_fetch_incoming_mail()
        self.assertEqual(len(self.platform.heartbeats()), beats)

    def account_row(self):
        settings = self.env['res.config.settings'].with_context(**REAL).create({})
        rows = json.loads(settings.x_setup_rows)['groups'][0]['rows']
        return {row['key']: row for row in rows}['account']

    def level_rows(self, link):
        link.invalidate_recordset(['rows'])
        return {row['key']: row for group in json.loads(link.rows)['groups']
                for row in group['rows']}

    def test_a_transient_answer_is_asked_again_in_minutes_and_says_so(self):
        """The platform answered Mail Pro's first section with too_soon
        inside a 200 (an installation it adopted had just reported itself).
        pan_apps keeps the row, so nothing used to ask again before its
        daily heartbeat: the sign-in refused for a day, a red count with no
        reason under it. Now one line says when it is asked, and the fetch
        cron asks on that clock."""
        self.platform.apps = {'mail_pro': {'status': 'too_soon'}}
        self.connect_pan_apps()
        link = self.License.current()
        self.assertFalse(self.License.sync_allowed())
        self.assertTrue(self.License._pan_apps_waiting())
        self.assertIn('Next check:', self.License.not_allowed_error())
        self.assertNotIn('Connect this Odoo', self.License.not_allowed_error())
        row = self.account_row()
        self.assertEqual(row.get('value'), 'Checking')
        self.assertNotIn('count', row)
        rows = self.level_rows(link)
        self.assertEqual(rows['status']['value'], 'Checking')
        self.assertTrue(rows['next_check']['value'])
        # Within the clock: nothing more is asked of the platform.
        beats = len(self.platform.heartbeats())
        self.env['pan.mail.fetcher']._cron_fetch_incoming_mail()
        self.assertEqual(len(self.platform.heartbeats()), beats)
        # Past it: pan_apps asks again, and the answer lands.
        link.write({'last_check': datetime.now() - timedelta(minutes=11)})
        self.carry()
        self.env['pan.mail.fetcher']._cron_fetch_incoming_mail()
        self.assertEqual(len(self.platform.heartbeats()), beats + 1)
        self.assertTrue(self.License.sync_allowed())
        self.assertFalse(self.License._pan_apps_waiting())
        self.assertFalse(self.level_rows(link)['next_check']['value'])
        self.assertEqual(self.own_calls, [])

    def test_a_refusal_shows_only_without_a_key_of_its_own(self):
        """Refused through pan_apps: the reason in words on the account
        level and in the sign-in refusal, not a key that was never there."""
        self.platform.apps = {'mail_pro': {'status': 'owned_elsewhere'}}
        self.connect_pan_apps()
        link = self.License.current()
        self.assertEqual(link.status, 'invalid')
        self.assertIn('another Pantalytics workspace', link.last_error)
        self.assertFalse(self.License.sync_allowed())
        self.assertFalse(self.License._pan_apps_waiting())
        self.assertEqual(self.level_rows(link)['last_error']['label'], link.last_error)
        self.assertEqual(self.account_row().get('count'), 1)
        error = self.License.not_allowed_error()
        self.assertIn('another Pantalytics workspace', error)
        self.assertNotIn('no longer recognises', error)

    def test_a_refusal_never_shows_a_status_code(self):
        self.platform.apps = {'mail_pro': {'status': 'unknown_app'}}
        pan_apps = self.connect_pan_apps()
        for status in ('unknown_app', 'bad_answer', 'wrong_database'):
            with self.subTest(status=status):
                self.platform.apps = {'mail_pro': {'status': status}}
                pan_apps._heartbeat_guarded()
                error = self.License.current().last_error
                self.assertTrue(error)
                self.assertNotIn(status, error, 'a platform code on screen')

    def test_pan_apps_refused_takes_mail_pro_with_it(self):
        """pan_apps' own heartbeat refused at the door (a restored copy,
        a revoked key): the answer it carried stood for two weeks, the page
        said Active and sync went on. It stops at once and says where to
        fix it."""
        self.carry()
        pan_apps = self.connect_pan_apps()
        self.assertTrue(self.License.sync_allowed())
        self.platform.refuse = (403, {'status': 'wrong_database'})
        pan_apps._heartbeat_guarded()
        self.assertEqual(pan_apps.status, 'invalid')
        link = self.License.current()
        self.assertEqual(link.status, 'invalid')
        self.assertFalse(self.License.sync_allowed())
        self.assertFalse(link.valid_until)
        error = self.License.not_allowed_error()
        self.assertIn('Connect again', error)
        self.assertNotIn('asked again automatically', error)
        self.assertNotEqual(self.account_row().get('value'), 'Connected')

    def test_pan_apps_refused_hands_a_mail_pro_key_back(self):
        link = self.paired_through_mail_pro()
        self.carry(plan='carried')
        pan_apps = self.connect_pan_apps()
        self.own_answer = {}
        self.platform.refuse = (401, {'status': 'invalid'})
        pan_apps._heartbeat_guarded()
        self.assertTrue(self.own_calls[-1].endswith(OWN_HEARTBEAT))
        self.assertTrue(link.key_encrypted)

    def test_a_platform_that_is_down_is_asked_once_per_window(self):
        """Mail Pro installed after pan_apps' connect owes a section, and a
        platform out of reach used to get one pan_apps heartbeat a minute
        from the fetch cron. Once per RETRY_MINUTES now."""
        License = type(self.License)
        with patch.object(License, '_carried_section', return_value=None):
            self.connect_pan_apps()
        self.platform.down = platform.PlatformError('no route')
        beats = len(self.platform.heartbeats())
        for _minute in range(3):
            self.License._retry_if_stuck()
        self.assertEqual(len(self.platform.heartbeats()), beats + 1)
        self.past_the_window()
        self.License._retry_if_stuck()
        self.assertEqual(len(self.platform.heartbeats()), beats + 2)

    def past_the_window(self):
        from odoo.addons.pan_mail_pro.models.pan_mail_license import ASKED_PARAM
        self.env['ir.config_parameter'].sudo().set_param(
            ASKED_PARAM, (datetime.now() - timedelta(minutes=11)).strftime('%Y-%m-%d %H:%M:%S'))

    def test_a_section_that_raises_is_asked_once_per_window_and_recorded(self):
        """Mail Pro's section raised: pan_apps sent its heartbeat without
        it and cleared its error, so nothing waited and the fetch cron asked
        the platform every minute, forever, with nothing in the ledger."""
        License = type(self.License)
        with patch.object(License, '_carried_section', return_value=None):
            self.connect_pan_apps()
        Error = self.env['pan.mail.error'].sudo()
        before = Error.search_count([('code', '=', 'license.heartbeat_failed')])
        beats = len(self.platform.heartbeats())
        with patch.object(License, '_heartbeat_body', side_effect=RuntimeError('boom')):
            self.License._retry_if_stuck()
            self.License._retry_if_stuck()
        self.assertEqual(len(self.platform.heartbeats()), beats + 1)
        self.assertNotIn('mail_pro', self.platform.heartbeats()[-1].get('apps') or {})
        self.assertGreater(Error.search_count([('code', '=', 'license.heartbeat_failed')]), before)

    def test_a_platform_that_says_too_soon_to_the_first_section_waits(self):
        """The first section answered with too_soon at pan_apps' door (HTTP
        429): no entitlement row, so the section stays owed. Asked again
        after the window, not every minute."""
        License = type(self.License)
        with patch.object(License, '_carried_section', return_value=None):
            self.connect_pan_apps()
        self.platform.refuse = (429, {'status': 'too_soon'})
        beats = len(self.platform.heartbeats())
        for _minute in range(3):
            self.License._retry_if_stuck()
        self.assertEqual(len(self.platform.heartbeats()), beats + 1)

    def test_a_store_error_after_a_good_heartbeat_does_not_stop_check_now(self):
        """pan_apps writes what its store sync met into `last_error` after a
        heartbeat that went fine. That is not a failed heartbeat: Check now
        and the setup push still report in."""
        self.carry()
        apps = self.connect_pan_apps()
        apps.sudo().write({'last_error': 'Pantalytics could not do this right now',
                           'last_check': datetime.now()})
        beats = len(self.platform.heartbeats())
        self.License.current()._report_in()
        self.assertEqual(len(self.platform.heartbeats()), beats + 1)
        self.License.current()._report_in()
        self.assertEqual(len(self.platform.heartbeats()), beats + 2)

    def test_mail_pro_turned_off_in_the_workspace_says_so_and_checks_again(self):
        """Mail Pro removed on the panel, pan_apps still connected: the
        platform answers its section with revoked. The panel's Connect turns
        it back on and pan_apps' next heartbeat brings it here, so the row
        is Check Again, one ask: no new pairing that pauses every app on
        this Odoo, and no wait for pan_apps' daily heartbeat."""
        self.carry()
        apps = self.connect_pan_apps()
        self.platform.apps = {'mail_pro': {'status': 'revoked'}}
        apps._heartbeat_guarded()
        link = self.License.current()
        self.assertEqual(link.status, 'revoked')
        self.assertIn('Turned off', link.last_error)
        self.assertIn('Check Again', link.last_error)
        rows = self.level_rows(link)
        self.assertNotIn('connect_again', rows)
        self.assertIn('check_again', rows)
        # Turned on again on the panel: the next ask answers active.
        self.carry()
        Apps = type(self.Link)
        with patch.object(Apps, 'action_disconnect') as disconnect:
            self.assertFalse(link.action_open_row('check_again'))
        disconnect.assert_not_called()
        self.assertEqual(self.Link.current().status, 'active')
        self.assertEqual(link.status, 'active')
        self.assertNotIn('check_again', self.level_rows(link))

    def test_another_carried_refusal_connects_again_and_says_apps_pause(self):
        """A refusal a new pairing does fix: Connect Again pairs pan_apps
        again, and its confirm says the apps on this Odoo pause meanwhile."""
        self.carry()
        apps = self.connect_pan_apps()
        self.platform.apps = {'mail_pro': {'status': 'owned_elsewhere'}}
        apps._heartbeat_guarded()
        link = self.License.current()
        again = self.level_rows(link)['connect_again']
        self.assertIn('pause', again['confirm'])
        Apps = type(self.Link)
        with patch.object(Apps, 'action_connect', return_value={'pan_apps': 'connect'}) as connect:
            self.assertEqual(link.action_open_row('connect_again'), {'pan_apps': 'connect'})
        connect.assert_called_once()
        self.assertEqual(self.Link.current().status, 'not_connected')

    def test_waiting_for_the_approval_offers_check_again(self):
        """Connect Again pressed, approval not in: the page says it waits
        and Check Again collects pan_apps' key, instead of the old red
        reason and a second Connect Again that opened Settings."""
        self.carry()
        apps = self.connect_pan_apps()
        self.platform.apps = {'mail_pro': {'status': 'owned_elsewhere'}}
        apps._heartbeat_guarded()
        link = self.License.current()
        apps.sudo().write({'status': 'pending'})
        rows = self.level_rows(link)
        self.assertNotIn('connect_again', rows)
        self.assertNotIn('last_error', rows)
        self.assertIn('Approve the connection', rows['waiting']['label'])
        Apps = type(self.Link)
        with patch.object(Apps, 'action_check_approval', return_value=True) as check:
            self.assertFalse(link.action_open_row('check_again'))
        check.assert_called_once()

    def test_pan_apps_revoked_keeps_its_own_reason(self):
        """pan_apps' own answer revoked inside a 200: its reason names the
        fix, and the carried refusal after it must not hide it behind
        "try again later"."""
        self.carry()
        apps = self.connect_pan_apps()
        self.platform.status = 'revoked'
        self.platform.apps = {'mail_pro': {'status': 'revoked'}}
        apps._heartbeat_guarded()
        self.assertEqual(apps.status, 'revoked')
        link = self.License.current()
        self.assertIn('Connect again', link.last_error)
        self.assertNotIn('Try again later', link.last_error)

    def test_a_refusal_leaves_a_mail_pro_key_to_its_own_heartbeat(self):
        link = self.paired_through_mail_pro()
        self.platform.apps = {'mail_pro': {'status': 'owned_elsewhere'}}
        self.connect_pan_apps()
        self.assertEqual((link.status, link.plan), ('active', 'own'))
        self.assertFalse(self.License.carried())

    def test_disconnecting_pan_apps_drops_its_answer(self):
        self.carry()
        pan_apps = self.connect_pan_apps()
        pan_apps.action_disconnect()
        link = self.License.current()
        self.assertEqual(link.status, 'not_connected')
        self.assertFalse(link.entitlement_json)
        self.assertFalse(self.License.sync_allowed())

    def test_disconnecting_pan_apps_hands_back_to_the_own_key(self):
        link = self.paired_through_mail_pro()
        self.carry(plan='carried')
        pan_apps = self.connect_pan_apps()
        self.own_answer = {}  # a bad minute on the own door: answered, unsigned
        pan_apps.action_disconnect()
        self.assertTrue(self.own_calls[-1].endswith(OWN_HEARTBEAT))
        self.assertFalse(link.entitlement_json)
        self.assertTrue(link.key_encrypted)

    def test_disconnecting_pan_apps_keeps_an_own_answer(self):
        """pan_apps never carried Mail Pro here: its answer is the own one."""
        link = self.paired_through_mail_pro()
        pan_apps = self.connect_pan_apps()
        pan_apps.action_disconnect()
        self.assertEqual((link.plan, link.entitlement_json), ('own', '{"plan": "own"}'))
        self.assertEqual(self.own_calls, [])

    # --- copies, on either source ---------------------------------------------

    def test_a_carried_staging_answer_makes_a_copy(self):
        self.carry()
        self.connect_pan_apps()
        self.assertFalse(database_is_copy(self.env))
        self.carry(staging=True, mails_included=0)
        self.Link.current()._heartbeat()
        self.assertTrue(database_is_copy(self.env))

    def test_pan_apps_own_staging_answer_makes_a_copy(self):
        self.platform.staging = True
        self.connect_pan_apps()
        self.assertTrue(database_is_copy(self.env))

    def test_a_neutralized_copy_says_staging_in_its_section(self):
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
        self.carry()
        self.connect_pan_apps()
        self.assertIs(self.platform.heartbeats()[-1]['apps']['mail_pro']['staging'], True)
        # pan_apps reads its answer back as staging on a copy, and so does the row.
        self.assertIn('"staging": true', self.License.current().entitlement_json)
        self.assertTrue(database_is_copy(self.env))

    def test_an_own_staging_answer_still_makes_a_copy(self):
        self.paired_through_mail_pro(entitlement_json='{"staging": true}')
        self.connect_pan_apps()
        self.assertTrue(database_is_copy(self.env))

    def test_pan_apps_answer_for_another_database_is_a_copy_and_not_connected(self):
        """pan_apps keeps its answer after a refusal and reads a restore
        with a new uuid as Not Connected; Mail Pro said Connected beside it
        and sent as production."""
        self.carry()
        self.connect_pan_apps()
        self.assertFalse(database_is_copy(self.env))
        self.env['ir.config_parameter'].sudo().set_param('database.uuid', 'a-duplicate')
        self.assertTrue(database_is_copy(self.env))
        self.assertEqual(self.License._pan_apps_status(), 'Not Connected')
        self.assertFalse(self.License._pan_apps_connected())

