# -*- coding: utf-8 -*-
"""
Extension of mail.message: provider threading keys, plus the fields the
communication lens is built on.

Two separate concerns share this file because they share a table:

1. Threading, historical. Every Message-ID and every provider thread handle
   now lives in the two indexes in `pan_mail_thread_index.py`. One column from
   before those indexes existed is kept, read-only, so conversations that
   predate them keep threading until they age out (see the matcher's
   `thread_link_legacy` rule).

2. The lens. Odoo links a message to its document through `model` (a char) and
   `res_id` (an int) — a pointer with no foreign key, which cannot be grouped
   or clicked through. `mail.message` is also one table for notes, emails,
   system logs and chats, distinguished only by `message_type`. The result is
   that "where did this email end up?" has no answer in standard Odoo. These
   fields give it one, without introducing a second copy of the mail.

Everything here is written on the largest table in a production database, so
each field below justifies its storage. Partial indexes keep the index off the
rows that are notes and system logs, which are the overwhelming majority.
"""
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError

# Written on a `mail.message` write that copies the provider's read state in
# (the import, the refresh), so it is not pushed straight back out to the
# provider it came from.
READ_MIRROR_CTX = {'pan_mail_read_mirror': True}


class MailMessage(models.Model):
    """Extend mail.message with provider tracking and the communication lens."""
    _inherit = 'mail.message'

    # -------------------------------------------------------------------------
    # Legacy provider thread handle
    #
    # Written on every send and import until 19.0.6.0.0; since then the handle
    # is recorded in `pan.mail.thread.link`, scoped to the mailbox that saw it.
    # Nothing writes this column any more. The matcher still reads it for
    # threads that only exist here, at a lower confidence than the scoped
    # index, and the rows stop mattering once they pass the thread age limit.
    # -------------------------------------------------------------------------
    # Provider thread handle recorded before pan.mail.thread.link existed.
    # Read by the matcher only; no longer written.
    x_provider_thread_id = fields.Char(
        string='Provider Thread ID (legacy)',
        help='Legacy provider thread ID.',
        index='btree_not_null',
    )

    # -------------------------------------------------------------------------
    # Read state, mirrored from the provider
    #
    # The mailbox owns this fact, not Odoo and not the reader: `\Seen` is what
    # Outlook shows the next person to open the same mailbox, and a private
    # per-user flag is how four people end up answering one mail. Odoo keeps a
    # copy because the conversation list has to filter, sort and page on it,
    # which a set held in Python cannot do -- but the provider is the
    # authority, and `pan.mail.mailbox.refresh_read_state()` overwrites this
    # from what the provider says.
    #
    # It is deliberately NOT Odoo's `mail.notification` needaction row. That
    # one is per user and answers "does this Odoo notification still want me",
    # which is a different question with a different screen (Discuss). See
    # ARCHITECTURE.md section 9.18.
    # -------------------------------------------------------------------------
    # The handle the provider knows this message by, inside the mailbox that
    # holds it. Used to mark it read or unread at the provider; not an RFC
    # Message-ID.
    x_provider_message_id = fields.Char(
        string='Provider Message ID',
        index='btree_not_null',
        help='Message ID at the provider.',
    )

    # Whether the mailbox has read this message. Mirrored from the provider;
    # not a per-user flag.
    x_is_read = fields.Boolean(
        # "status" so a Custom Filter search for the word Outlook uses finds it.
        string='Read status',
        default=True,
        # Indexed because the Unread filter is a clause on it. The default is
        # True on purpose: a message nobody ever mirrored is not evidence of
        # unread mail, and a database that lights up entirely on upgrade would
        # be worse than one that lights up on the next refresh.
        index=True,
        help='Whether the mailbox has read this message.',
    )

    def write(self, vals):
        """Every write to `x_is_read` reaches the provider, whoever made it.

        The Inbox, `mark_read()` over the API and a plain `write` from an
        integration are three ways to say the same thing, and a mirror that
        only one of them updates at the provider is a mirror the next refresh
        silently undoes. So the push lives here, the one place all three pass,
        and a write that is itself a copy of the provider says so with
        `READ_MIRROR_CTX`.
        """
        if 'x_is_read' not in vals or self.env.context.get('pan_mail_read_mirror'):
            return super().write(vals)
        self._check_read_state_writer()
        read = bool(vals['x_is_read'])
        # Only what actually moves: saying "read" about a read mail must not
        # cost a provider call.
        moving = self.filtered(lambda m: m.x_is_read != read)
        result = super().write(vals)
        for mailbox in moving.sudo().x_mailbox_id:
            mailbox.push_read_state(
                moving.sudo().filtered(lambda m: m.x_mailbox_id == mailbox),
                read=read)
        return result

    def mark_read(self):
        """Mark these messages read, here and at the provider. Bulk by ids.

        The API's way in, for an agent or an integration: the same fact the
        Inbox writes, on exactly the messages named, and nothing about the
        rest of their conversations. Also clears the caller's own Odoo Inbox
        rows for them, the one bridge described in ARCHITECTURE.md 9.18.

        Returns:
            int: how many messages changed state.
        """
        return self._mark_read_state(True)

    def mark_unread(self):
        """Put these messages back to unread, here and at the provider.

        Returns:
            int: how many messages changed state.
        """
        return self._mark_read_state(False)

    def _mark_read_state(self, read):
        self._check_read_state_writer()
        # Searched or browsed by the caller, so the caller must be able to
        # read them; the write below is sudo because read state is a fact about
        # the mailbox, not about the document the mail hangs on.
        self.check_access('read')
        moving = self.filtered(lambda m: m.x_is_read != read)
        moving.sudo().write({'x_is_read': read})
        if read:
            # As the caller: `set_message_done` clears `env.user`'s rows only.
            self.set_message_done()
        return len(moving)

    def _check_read_state_writer(self):
        """Marking a mailbox's mail is a mailbox manager's act, like reading it."""
        if not self.env.su and not self.env.user.has_group(
                'pan_mail_pro.group_mail_mailbox_manager'):
            raise AccessError(_('Only a mailbox manager may mark mail read or unread.'))

    # -------------------------------------------------------------------------
    # Communication lens
    # -------------------------------------------------------------------------
    # The two values sort with `outgoing` last, and the mailbox list's counts
    # lean on that: `pan.mail.conversation._folder_totals` reads the maximum
    # direction per conversation to count Inbox and Sent in one query. A third
    # value, or a renamed one, has to keep `outgoing` the maximum or move that
    # count back to a query of its own. `tests/test_conversation_api.py` pins it.
    # Set when this message was sent or received through Mail Pro. Empty for
    # notes, system logs and mail that predates the feature.
    x_direction = fields.Selection(
        [('incoming', 'Incoming'), ('outgoing', 'Outgoing')],
        string='Direction',
        index='btree_not_null',
        help='Empty for notes and system logs.',
    )

    x_mailbox_id = fields.Many2one(
        'pan.mail.mailbox',
        string='Mailbox',
        ondelete='set null',
        index='btree_not_null',
        help='The mailbox this message was sent from or received in.',
    )

    x_account_id = fields.Many2one(
        'pan.mail.account',
        string='Mail Account',
        ondelete='set null',
        # Deliberately unindexed: it is shown, never grouped or searched by.
        help='The credentials that carried this message.',
    )

    # Model of the linked document, as a relation rather than a string, so the
    # lens can group and filter on it.
    x_res_model_id = fields.Many2one(
        'ir.model',
        string='Linked Document Model',
        compute='_compute_x_res_model_id',
        store=True,
        index='btree_not_null',
        ondelete='cascade',
        help='Model of the linked document.',
    )

    x_document_name = fields.Char(
        string='Linked To',
        compute='_compute_x_document_name',
        help='Display name of the linked document.',
    )

    x_delivery_state = fields.Selection(
        [('pending', 'Pending'), ('sent', 'Delivered'), ('failed', 'Failed')],
        string='Delivery',
        compute='_compute_x_delivery_state',
        search='_search_x_delivery_state',
        compute_sudo=True,
        help='Aggregated delivery status of the notifications for this message.',
    )

    # -------------------------------------------------------------------------
    # The recipient list, as text
    #
    # `partner_ids` answers "who was notified", which for an imported mail is
    # nobody -- the sync notifies no one by design (see mail_thread.py). So the
    # question the Inbox actually asks, "who else was on this mail", had no
    # source at all and the recipients line rendered empty.
    #
    # Two chars rather than a relation, deliberately. A m2m would demand a
    # `res.partner` per address, which builds a contact database out of other
    # companies' colleagues, and it would need an ACL of its own. These hold
    # what the header held: addresses, comma separated, read by the Inbox and
    # by nothing else. They create no follower and never reach the router.
    #
    # There is no Bcc column and there will not be one: a received mail carries
    # no Bcc, and the sender's copy in Sent Items is stripped of it at the
    # provider boundary (ARCHITECTURE.md section 3).
    # -------------------------------------------------------------------------
    # To addresses as they stood on the mail. Written by the sync; display
    # only.
    x_email_to = fields.Char(
        string='To',
        readonly=True,
        help='To addresses as they stood on the mail.',
    )

    # Cc addresses as they stood on the mail. Written by the sync; display
    # only.
    x_email_cc = fields.Char(
        string='Cc',
        readonly=True,
        help='Cc addresses as they stood on the mail.',
    )

    # -- computes ---------------------------------------------------------- #

    @api.depends('model')
    def _compute_x_res_model_id(self):
        """Resolve the `model` char into a real relation.

        Odoo's own pointer stays the source of truth; this is a stored
        denormalisation whose only job is to make group-by and the search panel
        possible, neither of which can bind to a char that holds a model name.
        """
        models_by_name = {}
        for message in self:
            name = message.model
            if not name:
                message.x_res_model_id = False
                continue
            if name not in models_by_name:
                models_by_name[name] = self.env['ir.model']._get(name)
            message.x_res_model_id = models_by_name[name]

    def _compute_x_document_name(self):
        """Name of the linked record, batched per model.

        Not compute_sudo: a user who cannot read the document must not learn
        its name from the lens. `(no access)` is the honest answer, and the
        list stays readable rather than raising halfway through rendering.
        """
        by_model = {}
        for message in self:
            message.x_document_name = False
            if message.model and message.res_id:
                by_model.setdefault(message.model, []).append(message)

        for model_name, messages in by_model.items():
            if model_name not in self.env:
                # The model was uninstalled; the messages outlived it.
                continue
            records = self.env[model_name].browse(
                [m.res_id for m in messages]
            ).exists()
            names = {}
            try:
                names = {r.id: r.display_name for r in records}
            except Exception:
                # Access error, or a display_name that raises on a broken row.
                for message in messages:
                    message.x_document_name = _('(no access)')
                continue
            for message in messages:
                message.x_document_name = names.get(message.res_id) or False

    @api.depends('notification_ids.notification_status')
    def _compute_x_delivery_state(self):
        """Aggregate mail.notification, rather than storing a fourth copy.

        Delivery truth is already split three ways in Odoo: mail.mail holds it
        until it is deleted on success, mail.message holds the content, and
        mail.notification holds the per-recipient outcome. Storing a column
        here would add a fourth that can drift. One read_group answers it for
        the whole recordset.
        """
        self.x_delivery_state = False
        if not self:
            return
        grouped = self.env['mail.notification']._read_group(
            [('mail_message_id', 'in', self.ids)],
            groupby=['mail_message_id', 'notification_status'],
            aggregates=['__count'],
        )
        statuses = {}
        for message, status, count in grouped:
            statuses.setdefault(message.id, {})[status] = count

        for message in self:
            counts = statuses.get(message.id)
            if not counts:
                message.x_delivery_state = False
            elif counts.get('exception') or counts.get('bounce'):
                message.x_delivery_state = 'failed'
            elif counts.get('ready'):
                message.x_delivery_state = 'pending'
            elif counts.get('sent'):
                message.x_delivery_state = 'sent'
            else:
                message.x_delivery_state = False

    def _search_x_delivery_state(self, operator, value):
        """Make the computed state searchable, and keep it consistent.

        A compute without a search silently drops the filter from any domain,
        which in a lens reads as "no failures" rather than "not filtered".
        """
        if operator not in ('=', '!=', 'in', 'not in'):
            raise UserError(_('Unsupported operator for Delivery: %s') % operator)

        # Odoo 19 normalises the domain before calling this: ('=', 'failed')
        # arrives as ('in', OrderedSet(['failed'])). Testing for list/tuple
        # therefore wraps the set instead of unpacking it, and the next line
        # tries to hash it. Accept any non-string iterable.
        if isinstance(value, str) or not hasattr(value, '__iter__'):
            values = [value]
        else:
            values = list(value)
        negate = operator in ('!=', 'not in')

        status_map = {
            'failed': ['exception', 'bounce'],
            'pending': ['ready'],
            'sent': ['sent'],
        }
        statuses = [s for v in values for s in status_map.get(v, [])]
        if not statuses:
            return [(1, '=', 1)] if negate else [(0, '=', 1)]
        leaf = ('notification_ids.notification_status', 'in', statuses)
        return ['!', leaf] if negate else [leaf]

    # -- navigation -------------------------------------------------------- #

    def action_open_document(self):
        """Open the record this message is filed under.

        A char plus an action rather than a fields.Reference: Reference would
        add a third stored copy of (model, res_id) to the biggest table in the
        database, double the writes, and still group on the raw "crm.lead,42"
        string. This is also how mail.activity and ir.attachment navigate.

        Not sudo'd on purpose — a user without access to the document should
        get the AccessError, not a window onto a record they may not read.
        """
        self.ensure_one()
        if not self.model or not self.res_id:
            raise UserError(_('This message is not linked to a document.'))
        if self.model not in self.env:
            raise UserError(_('The model %s is no longer installed.') % self.model)
        record = self.env[self.model].browse(self.res_id)
        if not record.exists():
            raise UserError(_('The linked document no longer exists.'))
        return {
            'type': 'ir.actions.act_window',
            'res_model': self.model,
            'res_id': self.res_id,
            'view_mode': 'form',
            'views': [(False, 'form')],
            'target': 'current',
        }

    # -------------------------------------------------------------------------
    # Retry, behind the red envelope (static/src/js/failure_reason.js)
    # -------------------------------------------------------------------------

    def _pan_mail_may_retry(self):
        """Whose answer a failed mail of this message is: its author's, or an
        administrator's. Reading the message is not enough, a colleague who
        follows the record does that too."""
        self.ensure_one()
        user = self.env.user
        return bool(user._is_internal() and (
            user.has_group('base.group_system')
            or (self.author_id and self.author_id == user.partner_id)))

    def _pan_mail_retryable(self):
        """The mails of this message that failed, certainly did not leave, and
        whose failure nobody dismissed. Never one that is queued, being sent,
        sent or cancelled (its state), nor one a provider took without
        answering (`x_retry_safe`)."""
        self.ensure_one()
        if 'mail.resend.message' in self.env:
            # Odoo 18 has its own Resend behind the envelope.
            return self.env['mail.mail'].sudo().browse()
        failed = self.env['mail.notification'].sudo().search([
            ('mail_message_id', '=', self.id), ('notification_type', '=', 'email'),
            ('notification_status', '=', 'exception')]).mail_mail_id
        return failed.filtered(lambda mail: mail.state == 'exception' and mail.x_retry_safe)

    def pan_mail_can_retry(self):
        """Does the popover draw Retry for the reader?"""
        self.ensure_one()
        self.check_access('read')
        return self._pan_mail_may_retry() and bool(self._pan_mail_retryable())

    def pan_mail_retry(self):
        """Put this message's failed mails back on the queue, and run it.

        The same rows Odoo's own Retry takes, so the sender and the
        recipients are the first send's, and the route asks again whether the
        author may use that mailbox (`mail.mail._resolve_route`), whoever
        pressed. The rows are locked: of two clicks at once the second finds
        nothing left to do. Returns whether anything was queued.
        """
        self.ensure_one()
        self.check_access('read')
        if not self._pan_mail_may_retry():
            raise AccessError(_('Only the author or an administrator can send this mail again.'))
        mails = self._pan_mail_retryable()
        if not mails:
            return False
        self.env.flush_all()
        self.env.cr.execute(
            "SELECT id FROM mail_mail WHERE id IN %s AND state = 'exception' "
            "FOR UPDATE SKIP LOCKED", [tuple(mails.ids)])
        mails = mails.browse([row[0] for row in self.env.cr.fetchall()])
        mails.mark_outgoing()
        return bool(mails)
