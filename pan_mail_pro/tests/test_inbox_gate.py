# -*- coding: utf-8 -*-
"""The Inbox's gate connects, and Approve lands back on it (#380).

The gate's button used to open Settings, where a second Connect button and
"Not connected" read as if the first click had failed. It runs the pairing
itself, opens the approval page in the same tab, and the way back from that
page lands on the screen Connect was pressed on, with the key collected. The
Inbox collects too, on load, for whoever reached it by another road.

The pairing is pan_apps' (decision 2026-12-10: pan_apps is the one connection
to Pantalytics), so the way back is `/pan_apps/pantalytics/return` and the
platform is stood in for at pan_apps' one door (`platform.call`), signatures
included: the gate opens on a verified answer or not at all. Mail Pro's own
door (`requests.post`) fails the test: the gate no longer pairs through it.
"""
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from odoo.addons.pan_apps.models import platform
from odoo.addons.pan_mail_pro.models.res_users import INBOX_URL, SETTINGS_URL

# The modules, not their classes: a TestCase imported by name is collected
# here a second time and its whole suite runs twice.
from . import test_license, test_pan_apps_carried

# The real `sync_allowed()`, not the yes `tests/connected.py` gives every
# other test: the gate is the thing under test.
REAL = {'pan_mail_pro_real_gate': True}
START = platform.LINK_PREFIX + '/start'
POLL = platform.LINK_PREFIX + '/poll'
APPROVAL = 'https://pantalytics.test/link?code=ABCD-EFGH'


class _Pairing(test_pan_apps_carried._Platform):
    """The platform as pan_apps meets it, with the pairing routes: a start
    that answers with an approval page, and a poll that answers `poll`
    (approved, with a key, unless the case says otherwise)."""

    def __init__(self, uuid):
        super().__init__(uuid)
        self.poll = (200, {'status': 'linked', 'key': test_pan_apps_carried.KEY})

    def __call__(self, path, body, key=None, method='POST', **kwargs):
        if path == START:
            self.calls.append((path, body))
            return 200, {'status': 'started', 'user_code': 'ABCD-EFGH',
                         'verify_url': 'https://pantalytics.test/link',
                         'verify_url_complete': APPROVAL, 'device_token': 'device-1'}
        if path == POLL:
            self.calls.append((path, body))
            return self.poll
        return super().__call__(path, body, key=key, method=method)

    def sent(self, path):
        return [body for called, body in self.calls if called == path]


class _Platform:
    """pan_apps' door patched to the stand-in, Mail Pro's own door to fail."""

    def stand_in(self):
        uuid = self.env['ir.config_parameter'].sudo().get_param('database.uuid')
        self.platform = _Pairing(uuid)
        for target, value in (
                ('odoo.addons.pan_apps.models.platform.call', self.platform),
                ('odoo.addons.pan_apps.models.platform.public_key',
                 lambda: self.platform.public),
                (test_license.POST, self._own_door)):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.uuid = uuid
        # Whatever pan_apps carries for Mail Pro: active, unless a case says.
        self.platform.apps = {'mail_pro': self.platform.signed(
            test_pan_apps_carried.TestPanAppsCarried.entitlement(self))}

    @staticmethod
    def _own_door(url, **_kwargs):
        raise AssertionError(f'Mail Pro paired through its own door: {url}')

    def apps(self):
        return self.env['pan.apps.link'].current()


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestInboxGate(_Platform, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.License = cls.env['pan.mail.license'].with_context(**REAL)

    def setUp(self):
        super().setUp()
        self.env['pan.mail.license'].sudo().search([]).unlink()
        self.env['pan.apps.link'].sudo().search([]).unlink()
        self.env['pan.apps.entitlement'].sudo().search([]).unlink()
        self.stand_in()

    def test_connect_starts_pan_apps_pairing_in_this_tab(self):
        """Not a new tab: one opened after the call answers is no longer the
        click, and Brave and Safari block it. And not a pairing of Mail Pro's
        own: there is one connection to Pantalytics."""
        action = self.License.action_connect_open()
        self.assertEqual(action, {'type': 'ir.actions.act_url', 'target': 'self',
                                  'url': APPROVAL})
        self.assertEqual(self.apps().status, 'pending')
        self.assertFalse(self.License.current(), 'no pairing of Mail Pro\'s own')
        # A production says nothing about staging, not `staging: false`.
        self.assertNotIn('staging', self.platform.sent(START)[0])

    def test_an_unconnected_instance_shows_the_gate_and_connect_pairs(self):
        self.assertEqual(self.License.inbox_gate(), {'connected': False, 'pairs': True})

    def test_an_approved_pairing_is_collected_when_the_inbox_loads(self):
        """Whoever approved and reached the Inbox some other way than the
        link back finds it open: no Check again, nothing to press."""
        self.License.action_connect_open()
        gate = self.License.inbox_gate()
        self.assertEqual(gate, {'connected': True, 'pairs': False})
        self.assertEqual(self.apps().status, 'active')
        self.assertTrue(self.License.carried())

    def test_before_approval_the_gate_stays_and_the_pairing_waits(self):
        self.platform.poll = (200, {'status': 'pending'})
        self.License.action_connect_open()
        self.assertEqual(self.License.inbox_gate(), {'connected': False, 'pairs': True})
        self.assertEqual(self.apps().status, 'pending')

    def test_an_expired_pairing_is_dropped_and_connect_starts_a_new_one(self):
        self.platform.poll = (410, {'status': 'expired'})
        self.License.action_connect_open()
        self.assertEqual(self.License.inbox_gate(), {'connected': False, 'pairs': True})
        self.assertEqual(self.apps().status, 'not_connected')

    def test_an_answer_that_said_no_is_not_paired_again(self):
        """No plan on the workspace: a second pairing gets the same answer.
        The gate's button opens Settings, which says what to do."""
        self.platform.apps = {'mail_pro': self.platform.signed(
            test_pan_apps_carried.TestPanAppsCarried.entitlement(self, status='canceled'))}
        self.License.action_connect_open()
        self.assertEqual(self.License.inbox_gate(), {'connected': False, 'pairs': False})
        self.assertEqual(self.License.current().status, 'canceled')

    def test_a_key_of_mail_pros_own_the_answer_said_no_to_is_not_paired_again(self):
        self.License.sudo().create({'status': 'canceled', 'key_encrypted': 'no'})
        self.assertEqual(self.License.inbox_gate(), {'connected': False, 'pairs': False})

    def test_a_dead_key_is_paired_again(self):
        self.License.sudo().create({'status': 'revoked', 'key_encrypted': 'gone'})
        self.assertEqual(self.License.inbox_gate(), {'connected': False, 'pairs': True})

    def test_connected_pan_apps_opens_its_settings_not_a_second_pairing(self):
        self.License.action_connect_open()
        self.License.inbox_gate()
        calls = len(self.platform.calls)
        action = self.License.action_connect_open()
        self.assertEqual(action['res_model'], 'res.config.settings')
        self.assertFalse(self.platform.sent(START)[1:])
        self.assertEqual(len(self.platform.calls), calls)

    def test_a_plain_user_on_the_gate_collects_nothing(self):
        """Connecting is an administrator's; a plain user who opens the
        Inbox while a pairing waits does not poll on their behalf."""
        self.License.action_connect_open()
        plain = new_test_user(self.env, login='gate_plain', groups='base.group_user')
        gate = self.License.with_user(plain).inbox_gate()
        self.assertFalse(gate['connected'])
        self.assertFalse(self.platform.sent(POLL))
        self.assertEqual(self.apps().status, 'pending')

    def test_only_an_administrator_may_press_connect(self):
        plain = new_test_user(self.env, login='gate_plain', groups='base.group_user')
        with self.assertRaises(AccessError):
            self.License.with_user(plain).action_connect_open()
        self.assertFalse(self.platform.calls)

    def test_the_gate_on_a_copy_pairs_as_staging_and_opens_once_approved(self):
        """pan_apps says `staging` on a copy, and only there."""
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', True)
        self.platform.staging = True
        self.assertEqual(self.License.inbox_gate(), {'connected': False, 'pairs': True})
        action = self.License.action_connect_open()
        self.assertEqual(action['url'], APPROVAL)
        self.assertEqual(self.License.inbox_gate(), {'connected': True, 'pairs': False})
        self.assertIs(self.platform.sent(START)[0]['staging'], True)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestBackFromTheApprovalPage(_Platform, HttpCase):
    """Approve sends the browser to pan_apps' one fixed path on this Odoo.
    While setup is not finished it lands on the checklist; after, where this
    session remembered at Connect. Every case but the first is a finished
    setup: a reconnect."""

    def setUp(self):
        super().setUp()
        self.env['pan.mail.license'].sudo().search([]).unlink()
        self.env['pan.apps.link'].sudo().search([]).unlink()
        self.env['pan.apps.entitlement'].sudo().search([]).unlink()
        self.ready = patch.object(type(self.env['pan.mail.setup']), 'is_ready',
                                  return_value=True)
        self.ready.start()
        self.addCleanup(self.ready.stop)
        self.stand_in()
        self.authenticate('admin', 'admin')

    def _connect(self, context=None, headers=None):
        return self.make_jsonrpc_request(
            '/web/dataset/call_kw/pan.mail.license/action_connect_open', {
                'model': 'pan.mail.license', 'method': 'action_connect_open',
                'args': [], 'kwargs': {'context': context or {}},
            }, headers=headers)

    def _back(self):
        response = self.url_open('/pan_apps/pantalytics/return', allow_redirects=False)
        self.assertIn(response.status_code, (302, 303))
        return response.headers['Location']

    def test_while_setup_is_not_done_it_lands_on_the_checklist(self):
        """Connect is step 1; the provider is step 2, on Settings. The Inbox
        would only say "No mailbox yet" (Rutger's test, 6 Nov)."""
        with patch.object(type(self.env['pan.mail.setup']), 'is_ready', return_value=False):
            self._connect({'pan_mail_back': INBOX_URL})
        location = self._back()
        self.assertTrue(location.endswith(SETTINGS_URL), location)
        self.assertEqual(self.apps().status, 'active')

    def test_connect_on_the_gate_lands_back_in_the_inbox_connected(self):
        action = self._connect({'pan_mail_back': INBOX_URL})
        self.assertEqual(action['url'], APPROVAL)
        location = self._back()
        self.assertTrue(location.endswith(INBOX_URL), location)
        self.assertEqual(self.apps().status, 'active')
        link = self.env['pan.mail.license'].current()
        self.assertEqual(link.status, 'active')
        self.assertGreater(link.valid_until, fields.Datetime.now())

    def test_connect_in_settings_lands_back_in_settings(self):
        """Settings' button says nothing; its Referer is Settings."""
        self._connect(headers={'Referer': self.base_url() + '/odoo/settings'})
        self.assertTrue(self._back().endswith(SETTINGS_URL))

    def test_without_a_word_from_the_caller_the_referer_is_where_it_lands(self):
        self._connect(headers={'Referer': self.base_url() + '/odoo/action-123?debug=1'})
        self.assertTrue(self._back().endswith('/odoo/action-123?debug=1'))

    def test_the_way_back_is_taken_once(self):
        self._connect({'pan_mail_back': INBOX_URL})
        self.assertTrue(self._back().endswith(INBOX_URL))
        self.assertFalse(self._back().endswith(INBOX_URL))

    def test_a_way_back_off_this_odoo_is_not_followed(self):
        self._connect({'pan_mail_back': '//evil.test/odoo'})
        self.assertNotIn('evil.test', self._back())
