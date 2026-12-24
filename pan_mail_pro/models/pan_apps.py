# -*- coding: utf-8 -*-
"""Mail Pro on pan_apps' heartbeat (docs/plans/pan-apps-as-base.md in
pantalytics/odoo-pantalytics-app-store, step 3).

pan_apps is the module that connects an Odoo to Pantalytics. While it is
connected, its daily heartbeat carries Mail Pro's own heartbeat body as the
`mail_pro` section, the platform answers it with Mail Pro's own heartbeat
logic, and the signed answer lands on `pan.mail.license` the way Mail Pro's
own heartbeat lands one. Mail Pro's own key and heartbeat stay as the way
back while pan_apps is not connected or has no answer for it
(`pan.mail.license.carried`). The two hooks below are the whole seam; the
rest lives on the license.
"""
import logging

from odoo import api, models

from .pan_mail_license import CARRIED_CODE

_logger = logging.getLogger(__name__)


class PanAppsCarried(models.AbstractModel):
    _inherit = 'pan.apps.carried'

    @api.model
    def _pan_apps_sections(self):
        sections = super()._pan_apps_sections()
        # A savepoint of its own: a failed query would otherwise break
        # pan_apps' transaction. The failure is ours to keep, in the ledger
        # the next section reports: pan_apps would only log it, and send
        # its heartbeat without us.
        try:
            with self.env.cr.savepoint():
                body = self.env['pan.mail.license']._carried_section()
        except Exception as error:  # noqa: BLE001 - recorded, never raised
            _logger.exception('[License] Mail Pro section of the heartbeat failed')
            self.env['pan.mail.error']._record('license.heartbeat_failed', error)
            return sections
        if body is not None:
            sections[CARRIED_CODE] = body
        return sections


class PanAppsLink(models.Model):
    _inherit = 'pan.apps.link'

    def _heartbeat_answered(self, sent, answer):
        super()._heartbeat_answered(sent, answer)
        if CARRIED_CODE in (sent.get('apps') or {}):
            self.env['pan.mail.license']._take_carried()

    def checking(self):
        # One word for one state: while Mail Pro waits for its answer, the
        # connection in Settings says Checking too. A pan_apps from before
        # 19.0.1.25.0 does not ask.
        parent = getattr(super(), 'checking', None)
        return bool(parent and parent()) or (
            self.is_connected() and self.env['pan.mail.license']._pan_apps_waiting())

    def write(self, vals):
        result = super().write(vals)
        # pan_apps' own key refused or revoked: what it carried for Mail Pro
        # no longer stands either, and the account page says so at once
        # rather than "Active" until the stored answer lapses.
        if vals.get('status') in ('invalid', 'revoked'):
            self.env['pan.mail.license']._pan_apps_refused(vals['status'])
        return result

    def action_disconnect(self):
        result = super().action_disconnect()
        self.env['pan.mail.license']._drop_carried()
        return result
