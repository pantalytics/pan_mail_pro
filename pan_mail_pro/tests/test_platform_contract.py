# -*- coding: utf-8 -*-
"""Mail Pro against the platform's golden contract (pan_apps_contract.json,
written by odoo-mcp-pro-admin's route tests, tests/test_pan_apps_contract.py,
the same bytes as pan_apps' copy).

The `mail_pro` section of `heartbeat.request` is the body Mail Pro sends,
key for key: the platform validates it with extra="forbid", so a key added
here alone is a refused section there. Each answer is what the real route
answered, signed with `signing_public_key`, carried through pan_apps.
"""
import json
import os
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_apps.models import platform

from . import test_license

HERE = os.path.dirname(__file__)
CONTRACT = os.path.join(HERE, 'pan_apps_contract.json')
REAL = {'pan_mail_pro_real_gate': True}
#: The other two copies, when their checkouts sit beside this repository.
SIBLINGS = (
    ('odoo-mcp-pro-admin', 'tests', 'fixtures', 'pan_apps_contract.json'),
    ('odoo-pantalytics-app-store', 'pan_apps', 'tests', 'pan_apps_contract.json'),
)


def _contract():
    with open(CONTRACT, encoding='utf-8') as handle:
        return json.load(handle)


def _shape(value):
    """Keys all the way down: a dict's keys with their shapes, a list's
    first item's shape. Values are the database's own."""
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return None


class _Golden:
    """pan_apps' one door, answering from the file."""

    def __init__(self, contract):
        self.c = contract
        self.heartbeat = contract['heartbeat']['answer']
        self.calls = []

    def __call__(self, path, body, key=None, method='POST', **kwargs):
        self.calls.append((path, body))
        if path == platform.HEARTBEAT_PATH:
            return self.heartbeat['http'], self.heartbeat['body']
        if path == platform.STATE_PATH:
            answer = self.c['state']['answer_not_hosted']
            return answer['http'], answer['body']
        return 200, {'status': 'ok'}


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestPlatformContract(TransactionCase):

    def setUp(self):
        super().setUp()
        self.c = _contract()
        params = self.env['ir.config_parameter'].sudo()
        params.set_param('database.uuid', self.c['db_uuid'])
        self.golden = _Golden(self.c)
        for target, value in (
                ('odoo.addons.pan_apps.models.platform.call', self.golden),
                ('odoo.addons.pan_apps.models.platform.public_key',
                 lambda: self.c['signing_public_key'])):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Mail Pro's own door must not be used while pan_apps carries it.
        patcher = patch(test_license.POST, side_effect=AssertionError('own heartbeat'))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.License = self.env['pan.mail.license'].with_context(**REAL)
        self.Link = self.env['pan.apps.link']

    def _connect(self):
        key = self.c['link_poll']['answers']['linked']['body']['key']
        self.Link.accept_key(key)
        return self.License.current()

    def test_the_body_has_exactly_the_keys_the_platform_takes(self):
        golden = self.c['heartbeat']['request']['apps']['mail_pro']
        body = self.License.current() or self.License.sudo().create({})
        sent = body._heartbeat_body()
        self.assertNotIn('staging', sent)  # a production leaves it out
        # Every key, nested ones included, is one the platform knows; a
        # count left out (a table behind the code) is allowed to be absent.
        mine, theirs = _shape(sent), _shape(golden)
        self.assertLessEqual(set(mine), set(theirs))
        for key, shape in mine.items():
            if isinstance(shape, dict):
                self.assertLessEqual(set(shape), set(theirs[key]), key)
            elif shape and isinstance(shape[0], dict):
                self.assertLessEqual(set(shape[0]), set(theirs[key][0]), key)
        # And on a database with nothing behind, it is the whole list.
        self.assertEqual(set(mine), set(theirs))

    def test_the_carried_section_is_the_body(self):
        self._connect()
        sent = [b for p, b in self.golden.calls if p == platform.HEARTBEAT_PATH][-1]
        self.assertEqual(set(sent['apps']['mail_pro']), set(
            self.c['heartbeat']['request']['apps']['mail_pro']))

    def test_the_golden_answer_drives_the_license(self):
        link = self._connect()
        self.assertEqual(link.status, 'active')
        signed = self.c['heartbeat']['answer']['body']['apps']['mail_pro']['entitlement']
        self.assertEqual(json.loads(link.entitlement_json)['installation_id'],
                         signed['installation_id'])
        self.assertTrue(self.License.sync_allowed())

    def test_a_revoked_answer_turns_mail_pro_off(self):
        link = self._connect()
        self.golden.heartbeat = self.c['heartbeat']['answer_mail_pro_revoked']
        self.Link.current()._heartbeat()
        self.assertEqual(link.status, 'revoked')
        self.assertFalse(self.License.sync_allowed())

    def test_a_refused_section_keeps_the_last_entitlement(self):
        link = self._connect()
        self.golden.heartbeat = self.c['heartbeat']['answer_mail_pro_unknown_key']
        self.Link.current()._heartbeat()
        self.assertEqual(link.status, 'active')
        self.assertTrue(self.License.sync_allowed())

    def test_the_copies_are_byte_identical(self):
        repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        with open(CONTRACT, 'rb') as handle:
            ours = handle.read()
        found = 0
        for parts in SIBLINGS:
            path = os.path.join(os.path.dirname(repo), *parts)
            if os.path.isfile(path):
                found += 1
                with open(path, 'rb') as handle:
                    self.assertEqual(handle.read(), ours, path)
        if not found:
            self.skipTest('no odoo-mcp-pro-admin or odoo-pantalytics-app-store '
                          'checkout beside this repository')
