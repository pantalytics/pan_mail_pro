# -*- coding: utf-8 -*-
"""Which messages are private: unplaced mail from a personal mailbox (#292).

A mail the matcher could not place lands on the sender's contact, and a
contact is readable by every internal user, so the same mail the Inbox hides
(`pan.mail.conversation._whose_domain`) was one click away on the contact
form. A row here marks such a message; the rule `rule_message_private_owner`
on `mail.message` keeps it for the owner of its mailbox (`x_mailbox_id`, the
one fact about where it came from, so not copied here) and its recipients.

A table of its own rather than a column on `mail_message`: Odoo reads that
table on every request, and a host that pulls the code before it runs `-u`
(Cloudpepper does) would fail every one of them on a missing column (#255).
Before `-u` this table and the rule do not exist, and nothing reads either:
`mark()` checks for the table before it writes.

Written by the fetcher on import and by `link_to` when a person moves the
conversation. A message posted on the contact's chatter from Odoo never gets
a row: it is not the sync's fallback and stays as readable as Odoo made it.
Rows imported before 19.0.45.0.0 have none and read as they did.
"""
from odoo import api, fields, models
from odoo.tools.sql import table_exists

from ..compat import Constraint


class PanMailMessagePrivate(models.Model):
    _name = 'pan.mail.message.private'
    _description = 'Private Message'
    _rec_name = 'message_id'

    message_id = fields.Many2one(
        'mail.message', required=True, ondelete='cascade', index=True,
        help='The message only its mailbox owner and its recipients may read.')

    _unique_message = Constraint(
        'UNIQUE(message_id)',
        'A message is marked private once.',
    )

    @api.model
    def _is_private_landing(self, model, mailbox):
        """Whether mail of `mailbox` that sits on a `model` record is private.

        Only a personal mailbox has an owner to keep it for, and only the
        contact is where mail goes when nothing placed it. A shared mailbox's
        contact-only mail is the team's pile to work through.
        """
        return bool(model == 'res.partner' and mailbox
                    and mailbox.sudo().mailbox_type == 'personal')

    @api.model
    def mark(self, messages, model=None):
        """Mark or unmark `messages` for where they now sit.

        `model` is where they are going (`link_to` moves them before the
        write lands in the cache it reads); by default where they are.
        """
        if not messages or not table_exists(self.env.cr, self._table):
            return
        Private = self.sudo()
        messages = messages.sudo()
        existing = Private.search([('message_id', 'in', messages.ids)])
        marked = existing.message_id
        private = messages.filtered(lambda m: self._is_private_landing(
            model or m.model, m.x_mailbox_id))
        existing.filtered(lambda row: row.message_id not in private).unlink()
        Private.create([{'message_id': m.id} for m in private - marked])
        messages.invalidate_recordset(['x_is_private'])
