import json

from odoo import api, models

from .pan_mail_license import CODE, START_PARAM, STUB_PARAM

# pan_apps' pairing start, the one the Inbox's gate and the account row
# make since pan_apps is the connection to Pantalytics (2026-12-10).
PAN_APPS_START = '/api/v1/apps/link/start'


class PanAppsLink(models.Model):
    _inherit = 'pan.apps.link'

    @api.model
    def _call(self, path, body, key=None, method='POST', **kwargs):
        # `**kwargs`: pan_apps' own keywords (`timeout`, `person` since
        # 19.0.1.9.2) pass through untouched, so a new one on its side does
        # not turn every store call into a TypeError while this is installed.
        page = self.env['ir.config_parameter'].sudo().get_param(STUB_PARAM)
        if not page:
            return super()._call(path, body, key=key, method=method, **kwargs)
        if path == PAN_APPS_START:
            self.env['ir.config_parameter'].sudo().set_param(
                START_PARAM, json.dumps(body, sort_keys=True))
            return 200, {
                'status': 'started', 'user_code': CODE,
                'device_token': 'ui-check-device', 'verify_url': page,
                'verify_url_complete': f'{page}?code={CODE}',
            }
        # The poll, the heartbeat, the store: the check stands their outcome
        # in on the rows, and a real call from CI would only be refused.
        return 503, {}
