# -*- coding: utf-8 -*-
"""One platform for Mail Pro and pan_apps.

A stack that named only pan_apps' stand-in (`PAN_APPS_SERVER_URL`) sent
Mail Pro's own calls (the own heartbeat, the Microsoft start, the Usage and
Billing link) to production without a word. Mail Pro now takes pan_apps'
address and key when it has none of its own, and refuses two different ones.
"""
import os
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_apps.models import platform
from odoo.addons.pan_mail_pro.models import pan_mail_license as license_module

OWN_URL, OWN_KEY = license_module.ENV_URL, license_module.ENV_PUBLIC_KEY
APPS_URL, APPS_KEY = platform.ENV_URL, platform.ENV_PUBLIC_KEY


def env(**values):
    clean = {k: v for k, v in os.environ.items()
             if k not in (OWN_URL, OWN_KEY, APPS_URL, APPS_KEY)}
    clean.update(values)
    return patch.dict(os.environ, clean, clear=True)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestPlatformAddress(TransactionCase):

    def test_nothing_set_is_production(self):
        with env():
            self.assertEqual(license_module._server_url(), license_module.LICENSE_URL)
            self.assertEqual(license_module._public_key(), license_module.PUBLIC_KEY)

    def test_pan_apps_stand_in_is_mail_pros_too(self):
        with env(**{APPS_URL: 'http://localhost:8000/', APPS_KEY: 'stand-in-key'}):
            self.assertEqual(license_module._server_url(), 'http://localhost:8000')
            self.assertEqual(license_module._public_key(), 'stand-in-key')
            self.assertEqual(self.env['pan.mail.license'].dashboard_url(),
                             'http://localhost:8000' + license_module.DASHBOARD_PATH)

    def test_mail_pros_own_wins_when_it_is_the_same(self):
        with env(**{OWN_URL: 'http://localhost:8000', APPS_URL: 'http://localhost:8000/'}):
            self.assertEqual(license_module._server_url(), 'http://localhost:8000')

    def test_two_platforms_are_refused(self):
        with env(**{OWN_URL: 'http://localhost:8000', APPS_URL: 'http://localhost:9000'}), \
                self.assertRaises(UserError):
            license_module._server_url()
