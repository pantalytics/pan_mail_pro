from odoo import models

# The approval page's address, set by the UI check for as long as it needs
# the stand-in. Unset, every call goes where it always goes.
STUB_PARAM = 'pan_mail_pro_ci.platform_stub'
# What the last pairing start said, for the check to read back: on a copy it
# says `staging` (pan_mail_pro#384), which no browser route can see.
START_PARAM = 'pan_mail_pro_ci.platform_stub_start'
CODE = 'UICK-0380'


class PanMailLicense(models.Model):
    _inherit = 'pan.mail.license'

    def _post(self, path, payload, key=None):
        page = self.env['ir.config_parameter'].sudo().get_param(STUB_PARAM)
        if not page:
            return super()._post(path, payload, key=key)
        # The heartbeat: the check stands their outcome in on
        # the row, and a real call from CI would only be refused.
        return 503, {}
