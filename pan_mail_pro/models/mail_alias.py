# -*- coding: utf-8 -*-
from odoo import api, models


class MailAlias(models.Model):
    """Extend mail.alias to customize display name."""
    _inherit = 'mail.alias'

    @api.depends('alias_name', 'alias_full_name', 'alias_model_id', 'alias_parent_thread_id')
    @api.depends_context('pan_mail_alias_target')
    def _compute_display_name(self):
        """Show only alias name without domain for cleaner display.

        The mailbox's Routing row asks for where the alias leads too
        (`pan_mail_alias_target`): "facturen" alone does not say whether a
        mail becomes a document, a bill or a lead.
        """
        target = self.env.context.get('pan_mail_alias_target')
        for record in self:
            name = record.alias_name or record.alias_full_name or f"Alias #{record.id}"
            if target and record.alias_model_id:
                name = f"{name} \u2192 {record._pan_mail_target_label()}"
            record.display_name = name

    def _pan_mail_target_label(self):
        """"Lead (Plaatwerk)": the model the alias creates and, when it has
        one, the record it belongs to. Read as the system: the label names a
        team or a folder, which the person picking may not be able to open."""
        self.ensure_one()
        label = self.alias_model_id.sudo().name
        parent_model = self.alias_parent_model_id.sudo().model
        parent_id = self.alias_parent_thread_id
        if parent_model and parent_id and parent_model in self.env:
            parent = self.env[parent_model].sudo().browse(parent_id).exists()
            if parent:
                label = f"{label} ({parent.display_name})"
        return label
