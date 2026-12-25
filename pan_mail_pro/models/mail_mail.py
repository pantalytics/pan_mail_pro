# -*- coding: utf-8 -*-
import logging
import smtplib
from datetime import timedelta

import requests

from odoo import SUPERUSER_ID, fields, models, modules, api, tools, _
from odoo.addons.base.models.ir_mail_server import MailDeliveryException
from odoo.addons.mail.tools.discuss import Store
from odoo.exceptions import AccessError, UserError

from .mail_provider_client import (
    ERROR_ACCESS_DENIED, ERROR_NO_RECIPIENTS, ERROR_THROTTLED, ERROR_UNAVAILABLE,
    person_sends,
)
from ..compat import notification_status, postprocess_sent_message
from .ir_http import warn_if_schema_behind
from .neutralization import COPY_FROM_HEADER, database_is_copy
from .providers.mime_utils import (
    collect_recipient_pairs, dropped_recipients, is_malformed, odoo_headers,
)

# Set by the composer around its send: this batch is the thing the person did.
INTERACTIVE_SEND = 'pan_mail_interactive_send'
# Set by `_send_on_staging` around Odoo's own send: this batch is a copy's
# mail, routed by us and shown by the host's catcher.
ON_COPY = 'pan_mail_on_copy'
# Set by `send_after_commit`: the mails are committed and this send has a cursor
# to itself, so what it records can be kept before the person is told.
AFTER_COMMIT = 'pan_mail_after_commit'
# Set around Odoo's own send of an Email Marketing batch: the server it picks
# is a real one, never the takeover's placeholder (models/ir_mail_server.py).
MARKETING = 'pan_mail_marketing'

_logger = logging.getLogger(__name__)

# How long an emitted References header may grow. Odoo tends to flatten
# `parent_id` onto the thread root, so real chains are two or three links; a
# longer one is trimmed to the root plus the nearest ancestors (see
# `_build_reply_context`).
REPLY_CHAIN_LIMIT = 10
# A provider outage (ERROR_UNAVAILABLE) is waited out this long, counted from
# the mail's creation, before the mail fails and its author sees the red
# envelope. Mail servers keep trying for days (RFC 5321 says four to five);
# a person who sent a quote from Odoo needs to know the same afternoon.
OUTAGE_GIVE_UP = timedelta(hours=4)
# The wait between tries grows with the mail's age, so it doubles without a
# counter to store: 5 minutes, 10, 20, 40, then every hour.
OUTAGE_FIRST_WAIT = timedelta(minutes=5)
OUTAGE_MAX_WAIT = timedelta(hours=1)
# How far up the parent chain is *walked* before trimming. Only there to stop
# pathological data from looping the walk without limit; the `seen` set already
# guards against cycles.
REPLY_CHAIN_WALK_LIMIT = 100
# Marker written on internal notifications that are waiting for the
# notification mailbox to be configured. Recognisable so the setup checklist
# can count them, and so an admin reading the queue knows it is a setup gap
# rather than a delivery failure.
# The headline Odoo's chatter puts on a failed send's red envelope is the
# notification's `failure_type`, so `_fail()` picks the closest of Odoo's own
# per code rather than `unknown`, which Odoo draws as "(Exception)" (#189).
# The sentence that says what to do is `failure_reason`, which the envelope
# shows after it (`MailNotification._to_store_defaults`, 20: `_store_notification_fields`).
#
# Never `mail_email_invalid` or `mail_email_missing`: Odoo's
# `_postprocess_sent_message` deletes an `auto_delete` mail on those two, and
# with it the retry, which is right for a typo in an address and wrong for a
# refusal that a second try may get past.
FAILURE_TYPES = {
    # No mailbox may send this mail: there is no From to send it with.
    'outgoing.no_route': 'mail_from_missing',
    # The provider refused the sign-in on this address: it may not send as it.
    'access.send_denied': 'mail_from_invalid',
}
# Every other failure is the provider, or the way to it, refusing the mail.
DEFAULT_FAILURE_TYPE = 'mail_smtp'

NOTIFICATION_PENDING_REASON = (
    'Waiting for the Notification mailbox to be configured '
    '(Settings → Mail Pro). This email will be sent automatically once it is.'
)


class RoutingError(Exception):
    """No mailbox can send this mail, and here is the sentence that says why.

    Raised by `_resolve_route`, which is the only place that decides. Routing
    used to answer this question three times — once to route, once to explain a
    failure afterwards, once more per provider — and the explanations could
    drift from what actually happened.
    """


class MailMail(models.Model):
    """Outgoing mail: route it to a mailbox and hand it to that mailbox's provider.

    One field of its own. The ids a send produces — the Message-ID that went on
    the wire and the provider's thread handle — are not stored here: the
    Message-ID goes into `pan.mail.message.ref` and the thread handle into
    `pan.mail.thread.link`, both keyed on the `mail.message` that outlives this
    row (Odoo deletes a `mail.mail` once it is sent).
    """
    _inherit = 'mail.mail'

    # The sender the author *asked for*. The lens field `mail.message.x_mailbox_id`
    # (reachable here through delegation) is the mailbox that actually carried
    # the mail, stamped only once it went out; the two differ on a mail that
    # could not be sent.
    x_send_from_mailbox_id = fields.Many2one(
        'pan.mail.mailbox',
        string='Send From',
        help='Mailbox this email is sent from. Empty means the default mailbox of whoever sends it.',
    )

    # Written by `_fail`: this mail failed and certainly did not leave, so its
    # author may send it again (`mail.message.pan_mail_retry`). Empty on
    # everything else, a mail that failed before this field existed included:
    # unknown is not harmless. Not prefetched, so a database that is waiting
    # for its upgrade does not fail on it whenever Odoo reads a mail (#255).
    x_retry_safe = fields.Boolean(string='Safe to Retry', prefetch=False, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        """Set mailbox from context if provided by mail.compose.message."""
        mailbox_id = self.env.context.get('send_from_mailbox_id')
        if mailbox_id:
            for vals in vals_list:
                if not vals.get('x_send_from_mailbox_id'):
                    vals['x_send_from_mailbox_id'] = mailbox_id
        for vals in vals_list:
            self._check_mailbox_permission(vals.get('x_send_from_mailbox_id'))
        if 'mail.resend.message' in self.env:
            self._keep_sender_on_resend(vals_list)
        return super().create(vals_list)

    @api.model
    def _keep_sender_on_resend(self, vals_list):
        """Odoo 18's Resend makes a new mail of a failed message and knows
        nothing of Send From: it keeps the sender the first one had. After the
        permission check, which that sender passed; the route asks again."""
        for vals in vals_list:
            if vals.get('mail_message_id') and not vals.get('x_send_from_mailbox_id'):
                failed = self.sudo().search([
                    ('mail_message_id', '=', vals['mail_message_id']),
                    ('state', '=', 'exception')], order='id desc', limit=1)
                if failed.x_send_from_mailbox_id:
                    vals['x_send_from_mailbox_id'] = failed.x_send_from_mailbox_id.id

    def write(self, vals):
        """Guard the sender mailbox on write as well as on create, and settle
        what is open about a mail somebody cancels."""
        if 'x_send_from_mailbox_id' in vals:
            self._check_mailbox_permission(vals['x_send_from_mailbox_id'])
        result = super().write(vals)
        if vals.get('state') == 'cancel' and self.ids:
            self.env['pan.mail.error']._answered(self.ids)
        return result

    def mark_outgoing(self):
        """Odoo's Retry, which left the mail for the hourly queue: the queue
        runs now, and the envelope says queued rather than failed."""
        result = super().mark_outgoing()
        for mail in self:
            mail._sync_notifications()
        cron = self.env.ref('mail.ir_cron_mail_scheduler_action', raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger()
        return result

    def send_after_commit(self):
        return super(MailMail, self.with_context(**{AFTER_COMMIT: True})).send_after_commit()

    @api.model
    def _check_mailbox_permission(self, mailbox_id):
        """Refuse a sender mailbox the requesting user is not entitled to.

        Creation is the right place for this check: here `env.user` is still the
        real user. At send time the queue runs in cron, where `env.user` is the
        cron runner and the question can no longer be answered.

        Superuser is exempt — system mail, templates and the notification
        routing in `_resolve_route()` legitimately pick a mailbox on nobody's
        behalf.
        """
        if not mailbox_id or self.env.su:
            return
        mailbox = self.env['pan.mail.mailbox'].sudo().browse(mailbox_id)
        if not mailbox.exists() or mailbox._is_sendable_by(self.env.user):
            return
        _logger.warning(
            "[Outgoing Mail] User %s (id=%s) tried to send from mailbox %s (type=%s, owner=%s)",
            self.env.user.login, self.env.user.id, mailbox.email,
            mailbox.mailbox_type, mailbox.owner_user_id.login or '-',
        )
        raise AccessError(_(
            "You are not allowed to send email from %(mailbox)s. "
            "Personal mailboxes can only be used by their owner.",
            mailbox=mailbox.email,
        ))

    def _is_awaiting_notification_mailbox(self, on_copy=False, senders=None):
        """Is this mail for the notification mailbox, which cannot send it *yet*?

        Onboarding has an unavoidable window: the first mailbox exists (so
        routing is on and SMTP is off) but no mailbox is ticked to carry the
        system email yet. Every user invitation and password reset lands in
        that window. Cancelling them there is the worst of the options — the
        admin sees nothing, and the mail is gone even after they finish the
        setup — so these are left queued instead and go out on the next
        mail-queue run.

        Two kinds of mail take that route (`_resolve_route`): system email,
        and mail with no internal user behind it (an auto-reply, a mail the
        database writes as OdooBot). The second waits too: it is nobody's to
        send but the notification mailbox's, and failing it for good meant it
        never went out once one was ticked.

        Only while nothing is ticked. A ticked mailbox is the decision, so
        a ticked one whose sign-in expired is not "not configured yet": the
        mail fails with that mailbox's own reason, which names the fix,
        rather than waiting under a sentence that says to configure what is
        configured. While nothing is ticked it waits when no administrator's
        mailbox stands in, when the one that does may not send it
        (`_fits_admin_fallback`), or when that one cannot send yet.

        `senders` is `_notification_senders()`, asked once by a caller that
        asks this of a whole batch: the queue re-reads every held mail each
        minute, and the mailboxes do not change between two mails of it.
        """
        self.ensure_one()
        # Mirrors the order in `_resolve_route`: a mail somebody chose a sender
        # for does not take the notification route, so it is not waiting on the
        # notification mailbox either. It fails, or goes out, on its own merits.
        if self.x_send_from_mailbox_id:
            return False
        if not self._is_system_notification() and self._default_route_user():
            return False
        flagged, admin, admin_sends = (
            senders if senders is not None else self._notification_senders(on_copy=on_copy))
        if flagged:
            return False
        if not admin or not self._fits_admin_fallback():
            return True
        return not admin_sends

    @api.model
    def _notification_senders(self, on_copy=False):
        """(ticked mailbox, administrator's mailbox standing in, whether that
        one can send): what `_is_awaiting_notification_mailbox` reads, the
        same for every mail of a batch. The second is empty when one is
        ticked; on a copy nothing sends, so the third is only whether there
        is one (`_resolve_route(on_copy=True)` asks no credentials either)."""
        flagged = self._flagged_notification_mailbox(archived_ok=on_copy)
        if flagged:
            return flagged, flagged.browse(), False
        admin = self._admin_notification_mailbox(archived_ok=on_copy)
        if not admin:
            return flagged, admin, False
        if on_copy:
            return flagged, admin, True
        return flagged, admin, bool(
            admin._get_client().resolve_sending_account(admin).connected)

    def send(self, auto_commit=False, raise_exception=False, post_send_callback=None):
        """Route this batch through the provider APIs instead of SMTP.

        Three kinds of mail leave here by another door, and all three are
        deliberate rather than defensive:

        - Mass mailings go via SMTP, because Email Marketing has its own
          delivery infrastructure (Brevo and friends). They carry `MARKETING`,
          so Odoo picks a real server for them and never the takeover's
          placeholder (#445).
        - A database with no mailboxes at all has not opted in yet, so Odoo's
          own mail handling stays in charge. That is what keeps demo, QA and a
          fresh install working before anyone has been to Azure.
        - Mail for the notification mailbox during the setup window is left
          queued. See `_is_awaiting_notification_mailbox`.
        - A neutralized database routes every mail as it would here, then
          hands it to Odoo's own SMTP path, so the host's staging catcher
          shows it with the From it would have had. See `_send_on_staging`.

        Everything else is sent by a mailbox or fails saying which one it
        wanted. It is never quietly rerouted.

        **Failures are raised at the end, not in the middle.** Every mail in the
        batch is attempted and carries its own reason before anything is raised,
        so one misconfigured sender no longer stops the mails queued behind it.

        Raising at all deviates from `raise_exception`, which the interactive
        paths (chatter, composer) never set: a send that silently does nothing
        is the exact failure this module exists to prevent.

        Being told and being recorded cannot both happen in one transaction, and
        it is worth being explicit about which you get where:

        - A chatter post sends after its commit, on a cursor of its own
          (`AFTER_COMMIT`), so there both happen: the failure is committed and
          then raised. The person is told, and the red envelope and Retry are
          there at once.
        - Inside somebody's transaction the raise unwinds the request and rolls
          the reason back with it. The user sees the error; the mail stays
          `outgoing`. The next mail-queue run hits the same failure and records
          it for good, because the cron passes `auto_commit` and each mail is
          committed as it goes.
        - In the queue, therefore, the reasons survive and the raise only ends
          up in the cron log.

        Nothing is lost either way: the mail is queued or it is marked.

        **What the raise costs, and why a mixed batch does not pay it.** That
        rollback is not selective. It also unwinds the `state='sent'` of every
        mail in the batch that already left the building — the provider has
        delivered them, but Odoo forgets it did, so the mail queue picks them up
        a minute later and the recipient gets the same email twice. Telling the
        sender is worth a lost failure_reason; it is not worth mailing a
        customer twice. So the raise happens only when there is nothing to lose:
        when the queue is driving (each mail already committed) or when nothing
        in the batch went out. A mixed batch keeps its successes, and its
        failures keep their reason on the mail — durable, because no raise
        unwinds them — under Settings → Technical → Email.
        """
        # Code pulled, `-u` not run (#247): the first read of a mail or a
        # mailbox would raise on a column the upgrade has not added, in the
        # chatter's Send or in the queue every minute. The mail stays queued
        # and goes once the upgrade has run; before any field is read, since
        # `mail.mail` carries columns of this module too.
        if warn_if_schema_behind(self.env, _logger, 'Outgoing Mail'):
            return True
        # `mailing_id` only exists when the mass_mailing module is installed.
        mass_mails = self.filtered(lambda m: hasattr(m, 'mailing_id') and m.mailing_id)
        delivered = 0
        if mass_mails:
            _logger.info(f"[Outgoing Mail] Routing {len(mass_mails)} mass mailing email(s) via standard SMTP")
            super(MailMail, mass_mails.with_context(**{MARKETING: True})).send(
                auto_commit=auto_commit,
                raise_exception=raise_exception,
                post_send_callback=post_send_callback,
            )
            # These went out over SMTP and are just as unrecoverable as a
            # provider send, so they count towards "there is something a
            # rollback would cost" below.
            delivered += len(mass_mails.filtered(lambda m: m.state == 'sent'))

        mails = self - mass_mails
        if not mails:
            return True

        # `active_test=False` is essential: once an admin has created a mailbox,
        # even an archived one, they have opted in and mail must not slip out
        # via SMTP behind their back.
        if not self.env['pan.mail.mailbox'].sudo().with_context(
                active_test=False).search_count([]):
            _logger.info("[Outgoing Mail] No mailboxes configured — using Odoo's standard mail handling")
            return super(MailMail, mails).send(
                auto_commit=auto_commit,
                raise_exception=raise_exception,
                post_send_callback=post_send_callback,
            )

        if database_is_copy(self.env):
            return mails._send_on_staging(
                auto_commit=auto_commit,
                raise_exception=raise_exception,
                post_send_callback=post_send_callback,
            )

        mails = mails._one_mail_for_the_addressees()._one_send_per_recipient()

        # After the split, not before: a colleague and a customer who both
        # *follow* the record are one send each by now, and the administrator's
        # mailbox standing in (#509) sends the colleague's while the
        # customer's waits. Asked before the split, the one outside address
        # held the whole mail. People the author put in To together stay one
        # mail (`_one_send_per_recipient`), so a colleague addressed beside a
        # customer waits with them: split apart, the customer's part would no
        # longer be system email and would leave from the author's own
        # mailbox instead of waiting, a route nobody chose.
        senders = self._notification_senders()
        awaiting = mails.filtered(
            lambda m: m._is_awaiting_notification_mailbox(senders=senders))
        if awaiting:
            _logger.warning(
                f"[Outgoing Mail] Holding {len(awaiting)} mail(s) in the "
                f"queue — no usable notification mailbox for them yet"
            )
            awaiting.write({'failure_reason': NOTIFICATION_PENDING_REASON})
            mails -= awaiting

        # What the sends of one batch may share. A message split into one
        # send per follower is still one message: its reply context is built
        # once per message and mailbox (`_reply_context_for`), and the index
        # rows every copy would write alike are written once
        # (`_index_sent_message`). Per batch, never longer: the next batch
        # starts from the database again.
        # `unreachable` is the answer of an account whose server could not be
        # reached: the next mail through it is kept without knocking again.
        # `waits`: a person is behind this send, not the queue.
        batch = {'reply_contexts': {}, 'indexed': set(), 'unreachable': {},
                 'triggers': set(), 'waits': not auto_commit}
        failures = []
        failed_messages = set()
        for mail in mails:
            reason = mail._send_one(raise_exception=raise_exception,
                                    post_send_callback=post_send_callback,
                                    batch=batch)
            if reason:
                # One reason per message the person wrote, not per send it
                # was split into: "3 more emails" for two mails is a lie.
                key = mail.mail_message_id.id or mail.id
                if key not in failed_messages:
                    failed_messages.add(key)
                    failures.append(reason)
            elif not mail.exists() or mail.state == 'sent':
                # Gone means sent: `_record_sent` deletes an `auto_delete`
                # mail the way Odoo's own path does.
                delivered += 1
            if auto_commit:
                # The mail queue asks for this, and now it matters: the failure
                # below must not roll back the mails that already went out.
                self.env.cr.commit()

        # Telling the sender this way costs a rollback, so it is only
        # affordable while there is nothing to roll back — or when the caller
        # asked for the exception explicitly and owns that trade-off, which is
        # what `raise_exception` means in Odoo's own signature. Either way the
        # chatter already carries the failure; see `_fail`.
        #
        # And only when the mail *is* the action. A notification is a side
        # effect of something else: creating a user, posting a note, a stage
        # change. Raising there unwound the user, the note and the stage
        # change along with the mail, so an expired token on notifications@
        # stopped a beta tester from creating a user at all, with a raw
        # exception as the dialog. Those mails keep their reason and their
        # red envelope in the chatter, as Odoo's own path leaves them.
        mails._raise_batch_failures(failures, delivered, auto_commit, raise_exception)
        return True

    def _raise_batch_failures(self, failures, delivered, auto_commit, raise_exception):
        """Tell the sender, when that costs nothing; see the end of `send()`.

        Shared with `_send_on_staging`, so a copy refuses exactly the mails
        production would, with the same sentence, in the same cases.
        """
        if failures:
            self._keep_failures()
        if failures and raise_exception:
            # The exception Odoo's own SMTP path raises, because that is the
            # one the callers who ask for it know how to catch: auth_signup
            # creates the user anyway and shows its own sentence, where a
            # UserError here killed the user along with the mail.
            raise MailDeliveryException(self._batch_failure_message(failures))
        if failures and (auto_commit or (not delivered and self._is_the_action())):
            raise UserError(self._batch_failure_message(failures))

    def _keep_failures(self):
        """Commit what `_fail` wrote, where that commits nothing else.

        The raise that follows used to roll it back: the mail read as queued,
        without a red envelope, until Odoo's hourly queue sent it again --
        after the person had read "not sent" and written another one.
        """
        if self.env.context.get(AFTER_COMMIT) and not modules.module.current_test:
            self.env.cr.commit()

    def _is_the_action(self):
        """Is sending these mails what the person just did, rather than a side
        effect of it? The composer (the dialog and the Inbox's pane) says so
        with a context key; nothing else does. `message_type` cannot tell:
        every `mail.mail` created directly is `email_outgoing`, a password
        reset included."""
        return bool(self.env.context.get(INTERACTIVE_SEND))

    def _one_mail_for_the_addressees(self):
        """Everyone the sender put in To on one mail, as a mail client sends it.

        Odoo renders a notification once per language and per recipient group
        (internal user, portal, customer) and makes a `mail.mail` for each, so
        a colleague and a customer in one To line were two sends with one
        address each. The addressees (the message's own `partner_ids`) are
        moved onto one of those mails, notifications along, and a mail left
        with nobody to send to is deleted. Followers stay where Odoo put them:
        someone who only follows gets a notification, not a place in To.

        The mail that carries them is one with an external addressee if there
        is one, so a customer never gets the internal layout's backend button;
        a colleague reading the customer's layout loses nothing. Its language
        is that mail's. Named dropped cases: a To line in two languages is one
        mail in one of them; a colleague who set Odoo to notify them in Odoo
        rather than by email has no mail to move and gets none; a mail nobody
        chose a sender for is left as Odoo made it (see the guard); past fifty
        recipients the queue may batch the siblings apart, and they go as
        Odoo made them.
        """
        result = self
        Notification = self.env['mail.notification'].sudo()
        for message in self.filtered('is_notification').mail_message_id:
            addressed = message.partner_ids
            if len(addressed) < 2:
                continue
            # Odoo hands them over as one batch (`send_after_commit` on every
            # mail of the post), so the siblings are in `self`.
            siblings = result.filtered(lambda m: m.is_notification
                                       and m.mail_message_id == message
                                       and m.recipient_ids & addressed)
            senders = siblings.x_send_from_mailbox_id
            if len(siblings) < 2 or len(senders) != 1 or not all(siblings.mapped('x_send_from_mailbox_id')):
                # Only where somebody chose the sender: without that choice a
                # colleague on the mail sends it from notifications@
                # (`_is_internal_user_notification`), and the customer's copy
                # would follow it there.
                continue
            carrier = (siblings.filtered(
                lambda m: (m.recipient_ids & addressed).filtered('partner_share'))
                or siblings)[:1]
            for sibling in siblings - carrier:
                moving = sibling.recipient_ids & addressed
                Notification.search([
                    ('mail_mail_id', '=', sibling.id),
                    ('res_partner_id', 'in', moving.ids),
                ]).write({'mail_mail_id': carrier.id})
                carrier.sudo().write({'recipient_ids': [(4, pid) for pid in moving.ids]})
                sibling.sudo().write({'recipient_ids': [(3, pid) for pid in moving.ids]})
                if not sibling.recipient_ids and not sibling.email_to and not sibling.email_cc:
                    result -= sibling
                    sibling.sudo().unlink()
        return result

    def _one_send_per_recipient(self):
        """One provider send per recipient partner, as Odoo's own path sends.

        Odoo creates one `mail.mail` for a chatter post with every notified
        partner in `recipient_ids`, and `_prepare_outgoing_list` then builds
        one message per partner, so two customers following the same lead never
        see each other's address. The provider clients read `recipient_ids`
        straight into one To header, which put every follower's address in
        every recipient's client (#96). The split is here, before any client
        sees the mail, in the shape core's `_split_by_mail_server` uses: a copy
        per partner with its notification moved along. Addresses typed into
        `email_to` stay together on the original, as core keeps them, and
        `email_cc` goes with them once.

        The people the sender put in To themselves (the message's own
        `partner_ids`) are one mail with all of them in the header, the way a
        mail client sends it: they were addressed together and already know of
        each other. Only the followers notified on top of them go alone.
        """
        result = self.env['mail.mail']
        for mail in self:
            partners = mail.recipient_ids
            if not mail.is_notification or not partners or (
                    len(partners) == 1 and not mail.email_to):
                # Only notifications are split: those are the follower mails
                # the leak is about, and deleting one after the send deletes
                # that one row. A mail that is *not* a notification (a
                # template's) cascades its message and every sibling with it
                # when the first copy is auto-deleted, so it keeps its one To
                # header as before. Named dropped case: a template addressed
                # to several partners still puts them in one header.
                result |= mail
                continue
            addressed = partners & mail.mail_message_id.partner_ids
            keep = addressed or (partners.browse() if mail.email_to else partners[:1])
            singles = partners - keep
            notifications = self.env['mail.notification'].sudo().search([
                ('mail_mail_id', '=', mail.id),
                ('res_partner_id', 'in', singles.ids),
            ])
            for partner in singles:
                copy = mail.with_user(mail.create_uid).sudo().copy({
                    'headers': mail.headers,
                    'mail_message_id': mail.mail_message_id.id,
                    'recipient_ids': [(6, 0, partner.ids)],
                    'email_to': False,
                    'email_cc': False,
                })
                notifications.filtered(
                    lambda n: n.res_partner_id == partner).write({'mail_mail_id': copy.id})
                result |= copy
            mail.write({'recipient_ids': [(6, 0, keep.ids)]})
            result |= mail
        return result

    def _retry_hint(self):
        """Where this mail is sent again. Its author or an administrator
        presses Retry behind the red envelope (`mail.message.pan_mail_retry`);
        a mail with no envelope (an invitation, a template's), and every mail
        on Odoo 18, whose envelope has Odoo's own Resend, has Odoo's Retry on
        the mail itself, which only an administrator can open."""
        if self.is_notification and 'mail.resend.message' not in self.env:
            return _('Its author or an administrator can press Retry behind the red envelope.')
        return _('An administrator can retry it under Settings → Technical → Email → Emails.')

    def _unconfirmed_reason(self, error):
        """The sentence for a mail that was handed over and never answered
        for. It names no Retry: a second send may be a second mail."""
        return _('The provider did not confirm this mail, so it may have arrived. (%s)',
                 (str(error) or error.__class__.__name__).partition('\n')[0][:200])

    def _readable_reason(self, error):
        """What the person sees for an exception on the way to the provider.

        A `requests` failure prints as a connection pool, a host, a port and
        an SSL stack: true, and useless in a dialog. Name what it means and
        keep the first line of the original for the ticket; the server log has
        the whole of it.
        """
        if isinstance(error, str):
            # A client's own summary of a transport failure. The words are
            # `requests`' and `ssl`'s, so the same two sentences apply.
            first_line = error.splitlines()[0][:200] if error.strip() else error
            if 'CERTIFICATE_VERIFY_FAILED' in error or 'SSLError' in error:
                return _('The mail provider could not be reached from this server: a '
                         'certificate check failed. Ask whoever runs this server about '
                         'its outgoing connections. (%s)') % first_line
            if 'HTTPSConnectionPool' in error or 'Max retries exceeded' in error \
                    or 'Connection refused' in error or 'timed out' in error:
                return _('The mail provider could not be reached from this server. '
                         '%(retry)s (%(error)s)', retry=self._retry_hint(), error=first_line)
            return error
        text = str(error) or error.__class__.__name__
        first_line = text.splitlines()[0][:200] if text.strip() else text
        if isinstance(error, requests.exceptions.SSLError) or 'SSL' in error.__class__.__name__:
            return _('The mail provider could not be reached from this server: a '
                     'certificate check failed. Ask whoever runs this server about '
                     'its outgoing connections. (%s)') % first_line
        if isinstance(error, smtplib.SMTPException):
            # Before OSError: SMTPException is one since Python 3.4.
            return _('The mail server refused the message: %s') % first_line
        if isinstance(error, (requests.exceptions.ConnectionError,
                              requests.exceptions.Timeout, OSError)):
            # OSError covers the sockets IMAP/SMTP speak over: refused,
            # unreachable, name not known, timed out.
            return _('The mail provider could not be reached from this server. '
                     '%(retry)s (%(error)s)', retry=self._retry_hint(), error=first_line)
        return first_line

    @staticmethod
    def _batch_failure_message(failures):
        """One message for the whole batch, leading with the first reason.

        Concatenating every reason produces a dialog nobody reads; naming one
        and counting the rest tells the reader what to fix first and that there
        is more behind it.
        """
        if len(failures) == 1:
            return failures[0]
        return _(
            '%(reason)s\n\n(%(others)d more email(s) could not be sent either. '
            'Each carries its own reason under Settings → Technical → Email.)',
            reason=failures[0], others=len(failures) - 1,
        )

    def _send_on_staging(self, auto_commit=False, raise_exception=False, post_send_callback=None):
        """Show a neutralized database's mail: routed as here, sent by Odoo.

        Staging is where the *flow* is tested, and the person testing wants to
        read the email that would have gone out. Every host already has an
        answer for that, and it is SMTP-shaped: neutralizing leaves one active
        `ir_mail_server`, and the host decides where it leads. Odoo.sh shows
        staging mail on the build's Mails tab, Cloudpepper or your own server
        catch it in whatever the copy's SMTP is (MailHog, Mailpit), and a bare
        restore fails at the invalid host Odoo inserted. So the module does not
        send; it inherits each host's answer instead of writing its own.

        What it keeps is the decision. Every mail is routed the way production
        would route it (`_resolve_route(on_copy=True)`: the same rules, minus
        the credentials a copy does not have), so a mail production would
        refuse is refused here with the same sentence, and the one it would
        send reaches the catcher with the From, the threading and the X-Odoo
        headers it would have carried (`_prepare_outgoing_list`). Which headers
        survive the handoff, and which are Odoo's own, is in ARCHITECTURE.md
        §9.9.

        Never a provider: no Graph, no Gmail, not the module's own IMAP/SMTP
        client. This method asks no account or client, and the three layers
        underneath still refuse on their own (`data/neutralize.sql` drops the
        credentials, `decrypt_value` reads none, every client stops before its
        transport). What it does trust is the database's own `ir_mail_server`
        rows, which is Odoo's contract for a neutralized copy.
        """
        mails = self
        senders = self._notification_senders(on_copy=True)
        awaiting = mails.filtered(
            lambda m: m._is_awaiting_notification_mailbox(on_copy=True, senders=senders))
        if awaiting:
            awaiting.write({'failure_reason': NOTIFICATION_PENDING_REASON})
            mails -= awaiting

        failures = []
        shown = self.env['mail.mail']
        # What each mail will say on its message once the catcher took it,
        # worked out before the send: an `auto_delete` mail is gone after.
        lens = {}
        for mail in mails:
            try:
                mailbox, _account = mail._resolve_route(on_copy=True)
            except RoutingError as e:
                failures.append(mail._fail(str(e), code='outgoing.no_route', error=e, safe=True))
                continue
            shown |= mail
            if mail.mail_message_id:
                lens[mail.id] = (mail.mail_message_id, mail._sent_lens(mailbox, None))

        delivered = 0
        if shown:
            _logger.info(
                "[Outgoing Mail] Database is neutralized: handing %s email(s) to "
                "Odoo's own SMTP path, never to a provider", len(shown)
            )
            super(MailMail, shown.with_context(**{ON_COPY: True})).send(
                auto_commit=auto_commit,
                raise_exception=raise_exception,
                post_send_callback=post_send_callback,
            )
            caught = shown.filtered(lambda m: not m.exists() or m.state == 'sent')
            delivered = len(caught)
            self.env['pan.mail.error']._resolve_mails(caught.ids)
            # The Inbox's Sent shows what the catcher got, under the mailbox
            # production would have sent it from (docs/plans/staging.md).
            # No account and no thread index: nothing carried the mail.
            # One message sent as one mail per recipient merges their To.
            for mail_id in caught.ids:
                if mail_id in lens:
                    message, vals = lens[mail_id]
                    for name in ('x_email_to', 'x_email_cc'):
                        vals[name] = self._addresses(
                            ', '.join(filter(None, [message[name], vals[name]])))
                    message.sudo().write(vals)
        mails._raise_batch_failures(failures, delivered, auto_commit, raise_exception)
        return True

    def _prepare_outgoing_list(self, mail_server=False, **kwargs):
        """On a copy, dress Odoo's message the way the mailbox would have.

        Odoo builds one message per recipient here; everything it reads off
        the result except the From is taken from these dicts. The From is read
        off the record, which on a notification is the human's shared
        `mail.message`, so it is not rewritten there: it travels in
        `COPY_FROM_HEADER` and `ir.mail_server._build_email__` puts it in
        place (models/ir_mail_server.py). Outside `_send_on_staging` this is
        Odoo's method untouched.
        """
        # The second argument is `recipients_follower_status` on 18 and
        # `doc_to_followers` on 19 and 20; it is passed through unread.
        results = super()._prepare_outgoing_list(mail_server=mail_server, **kwargs)
        if not self.env.context.get(ON_COPY):
            return results
        try:
            mailbox, _account = self._resolve_route(on_copy=True)
        except RoutingError:
            # `_send_on_staging` already failed every mail that has no route;
            # one that lost it since is shown as Odoo would show it.
            return results
        reply_context = self._build_reply_context(mailbox)
        dressed = self._copy_headers(mailbox, reply_context)
        # Root first, as a provider send carries it. Empty leaves Odoo's own,
        # which is `mime_utils.build_message`'s fallback as well.
        references = ' '.join(reply_context['references'])
        for email in results:
            headers = dict(email.get('headers') or {})
            headers.update(dressed)
            email['headers'] = headers
            # No Reply-To of its own, as on the wire: Odoo then writes the
            # From there, which is where a reply goes from a provider send too.
            email['reply_to'] = False
            if references:
                email['references'] = references
        return results

    def _copy_headers(self, mailbox, reply_context):
        """The headers a copy's mail carries for the mailbox it would have used.

        The X-Odoo-* list every provider send carries (`odoo_headers`, the loop
        guard the incoming sync reads), the In-Reply-To Odoo's own build never
        writes, and the mailbox itself. The last one is what makes the route
        survive a host whose mail server rewrites the From to its own address
        (an `ir_mail_server` with a from filter does), and it is the header
        `ir.mail_server` reads the From back from.
        """
        headers = dict(odoo_headers(self, self.env))
        references = reply_context.get('references') or []
        in_reply_to = reply_context.get('in_reply_to') or (references[-1] if references else None)
        if in_reply_to:
            headers['In-Reply-To'] = in_reply_to
        headers[COPY_FROM_HEADER] = mailbox.email
        return headers

    def _send_one(self, raise_exception=False, post_send_callback=None, batch=None):
        """Send one mail. Returns the failure reason, or None when it went out.

        Never raises on a failure of its own: the reason goes onto the mail and
        back to `send()`, which decides what the batch as a whole does about it.

        `batch` is what `send()` lets the sends of one batch share (see there);
        without it, a send is on its own and asks the database for everything.
        """
        self.ensure_one()
        _logger.info("[Outgoing Mail] Processing email %s", self.id)
        _logger.debug(
            "[Outgoing Mail] Email %s: subject=%r to=%r", self.id, self.subject, self.email_to
        )

        mailbox = None
        try:
            mailbox, account = self._resolve_route()
            invalid = self._invalid_recipients()
            if invalid:
                return self._fail(self._invalid_recipients_reason(invalid),
                                  code='outgoing.invalid_recipient', mailbox=mailbox,
                                  safe=True)
            known = (batch or {}).get('unreachable', {}).get(account.id)
            if known:
                return self._provider_unavailable(known, mailbox, account, batch, repeat=True)
            reply_context = self._reply_context_for(mailbox, batch)
            with person_sends((batch or {}).get('waits')):
                result = mailbox._get_client().send_message(
                    mail_record=self,
                    mailbox=mailbox,
                    account=account,
                    reply_context=reply_context,
                )
        except RoutingError as e:
            return self._fail(str(e), code='outgoing.no_route', error=e, safe=True)
        except Exception as e:
            _logger.exception(f"[Outgoing Mail] Exception sending mail {self.id}")
            # A client refuses with a UserError before it hands a mail over,
            # and a failing certificate ends the talk before it starts;
            # anything else that escapes it says nothing about that.
            safe = isinstance(e, UserError) or 'CERTIFICATE_VERIFY_FAILED' in str(e)
            lost = not safe and isinstance(e, (OSError, smtplib.SMTPException))
            reason = self._fail(
                self._unconfirmed_reason(e) if lost else self._readable_reason(e),
                error=e, mailbox=mailbox, safe=safe)
            if raise_exception:
                raise
            return reason

        if result['success']:
            self._after_acceptance(result, mailbox, account, reply_context,
                                   batch=batch, post_send_callback=post_send_callback)
            return None

        if result.get('error_code') == ERROR_THROTTLED:
            # The provider asked for a pause. The mail stays `outgoing` with a
            # scheduled date, and the queue sends it then: `exception` is the
            # state the queue never picks up again, and a burst of invitations
            # that met a Retry-After used to end there, one Retry click each.
            wait = int(result.get('retry_after') or 60)
            self._keep_for_later(result.get('error'), timedelta(seconds=wait), batch)
            _logger.warning("[Outgoing Mail] Mail %s waits %ss: provider throttled", self.id, wait)
            self.env['pan.mail.error']._record(
                'outgoing.throttled', level='warning', mailbox=mailbox, account=account,
                detail=result.get('error'), mail=self)
            return None

        if result.get('error_code') == ERROR_UNAVAILABLE:
            # Only a server nobody could reach answers for the next mail: a
            # 5xx may be about this one, and first in line it would hold the
            # others back every time.
            if batch is not None and result.get('unreachable'):
                batch['unreachable'][account.id] = result
            return self._provider_unavailable(result, mailbox, account, batch)

        if result.get('error_code') == ERROR_NO_RECIPIENTS:
            # Almost always an internal notification to a partner without an
            # email address (the Administrator account, typically). Standard
            # Odoo drops those silently and so must we — this is not a failure
            # anybody can act on, so it must not surface as one.
            _logger.info(f"[Outgoing Mail] Mail {self.id} has no deliverable recipient — cancelling")
            self.write({'state': 'cancel'})
            self._sync_notifications()
            return None

        if result.get('error_code') == ERROR_ACCESS_DENIED:
            # The provider refused the *sign-in*, not the mail: a right is
            # missing on the address. Written on the access row for the pair,
            # which is where the mailbox form and the setup checklist read it,
            # and under its own code, which is how the heartbeat tells "one
            # mailbox nobody can send from" from a bounce.
            reason = self._readable_reason(result.get('error'))
            self.env['pan.mail.mailbox.access'].note_send(mailbox, account, False, error=reason)
            return self._fail(reason, code='access.send_denied', mailbox=mailbox,
                              account=account, safe=True)

        # The client caught the transport error itself and handed back its
        # text: the same sentence-making applies as to one that escaped.
        error = result.get('error') or _('Failed to send email.')
        if result.get('not_sent') is False:
            return self._fail(self._unconfirmed_reason(error), mailbox=mailbox)
        return self._fail(self._readable_reason(error), mailbox=mailbox,
                          safe=bool(result.get('not_sent')))

    def _provider_unavailable(self, result, mailbox, account, batch=None, repeat=False):
        """The provider was down before it took the mail. Wait it out on the
        queue, like a throttle, until OUTAGE_GIVE_UP; after that the author has
        to know, so it fails the ordinary way. `repeat` for the next mails of
        a batch: one outage, one issue."""
        self.ensure_one()
        age = fields.Datetime.now() - (self.create_date or fields.Datetime.now())
        if age < OUTAGE_GIVE_UP:
            wait = min(max(age, OUTAGE_FIRST_WAIT), OUTAGE_MAX_WAIT)
            self._keep_for_later(result.get('error'), wait, batch)
            _logger.warning("[Outgoing Mail] Mail %s waits %s: provider unavailable",
                            self.id, wait)
            if not repeat:
                self.env['pan.mail.error']._record(
                    'outgoing.provider_unavailable', level='warning', mailbox=mailbox,
                    account=account, detail=result.get('error'), mail=self)
            return None
        hours = int(OUTAGE_GIVE_UP.total_seconds() // 3600)
        return self._fail(
            _('The mail provider was unavailable for %(hours)s hours; the mail was '
              'not sent. %(retry)s (%(error)s)', hours=hours, retry=self._retry_hint(),
              error=(result.get('error') or '').partition('\n')[0][:200]),
            mailbox=mailbox, safe=True)

    def _keep_for_later(self, reason, wait, batch=None):
        """Leave this mail on the queue, and have the queue run when it is due.

        Odoo's queue runs once an hour; without the trigger a wait of five
        minutes was one of up to an hour. One trigger per minute in a batch.
        """
        self.ensure_one()
        due = fields.Datetime.now() + wait
        # The Inbox shows this beside Sending: the sentence, not the socket.
        self.write({'failure_reason': self._readable_reason(reason) if reason else reason,
                    'scheduled_date': due})
        minute = due.replace(second=0, microsecond=0) + timedelta(minutes=1)
        triggers = batch['triggers'] if batch is not None else set()
        cron = self.env.ref('mail.ir_cron_mail_scheduler_action', raise_if_not_found=False)
        if cron and minute not in triggers:
            triggers.add(minute)
            cron.sudo()._trigger(minute)

    def _invalid_recipients(self):
        """`(name, address)` of every recipient that is not an email address.

        The same list every sender builds (`collect_recipient_pairs`), so what
        is checked is what would have gone on the wire. At Juffermans a
        subject line was pasted into a contact's email field; Graph took the
        draft and the attachment and refused the send with "Recipient ... is
        not resolved", four times, in words nobody could act on. Odoo's own
        SMTP path refuses such an address before it connects
        (`mail_email_invalid`), and so does this one now, for every provider.
        Deliberately lenient: what reads as one address passes
        (`is_malformed`), and the provider stays the judge of the rest.
        """
        self.ensure_one()
        pairs = (collect_recipient_pairs(self.email_to, self.recipient_ids)
                 + collect_recipient_pairs(self.email_cc))
        dropped = dropped_recipients(self.email_to) + dropped_recipients(self.email_cc)
        return [(name, address) for name, address in pairs
                if not tools.email_normalize(address) or is_malformed(address)
                ] + [('', address) for address in dropped]

    def _invalid_recipients_reason(self, invalid):
        """The sentence on the mail: who, what is in their email field, and
        where to put it right."""
        who = ', '.join('%s ("%s")' % (name, address) if name else '"%s"' % address
                        for name, address in invalid)
        return _('Not sent: the email address of %(who)s is not an email address. '
                 'Correct it on the contact. %(retry)s',
                 who=who, retry=self._retry_hint())

    def _sync_notifications(self):
        """Bring the `mail.notification` rows in line with the mail's state.

        Writing only the `mail.mail` leaves those rows at `ready`, which
        means "queued, not sent yet". The chatter renders that as pending, and
        it is the row that outlives the mail: `mail.mail` is garbage-collected
        and `mail.notification` is not, so the table still standing is the one
        telling the wrong story. At one customer, seventeen of them still read
        `ready` eleven days after the mails were cancelled.

        Odoo's own state-to-status mapping decides the value, so this cannot
        drift from what the rest of the mail stack believes.
        """
        self.ensure_one()
        notifications = self.env['mail.notification'].sudo().search([
            ('notification_type', '=', 'email'),
            ('mail_mail_id', 'in', self.ids),
            ('notification_status', 'not in', ('sent', 'canceled')),
        ])
        if not notifications:
            return
        # `failure_type` is still on a row that failed and was queued again.
        failed = notifications.filtered(
            lambda n: n.notification_status in ('exception', 'bounce') or n.failure_type)
        notifications.write({'notification_status': notification_status(self)})
        # A retry that got through: the author's red envelope goes, the way
        # Odoo made it appear (`_postprocess_sent_message`).
        messages = failed.mail_message_id.filtered(lambda m: m.model and m.res_id)
        if messages:
            messages._notify_message_notification_update()

    def _fail(self, reason, code='outgoing.send_failed', error=None, mailbox=None,
              account=None, safe=False):
        """Record why this mail did not go out, and hand the reason back.

        The reason goes onto the mail for its author; the `code` goes into
        `pan.mail.error` for whoever asks later why sending fails on this
        database, and from there, as a count, onto the heartbeat.

        The `mail.notification` rows are marked failed too, through Odoo's own
        `_postprocess_sent_message`. That is what puts the red "message not
        sent" marker in the chatter, and it is the reason
        `send()` can afford not to raise on a mixed batch: the author still sees
        that something failed, on the record it failed on, without a rollback
        that would resend the mails which did go out. (Since Odoo 19 the marker
        only shows; Retry is in its popover, `mail.message.pan_mail_retry`.) The marker's headline is
        `FAILURE_TYPES`' pick for the code, and the reason follows it.
        """
        self.ensure_one()
        failure_type = FAILURE_TYPES.get(code, DEFAULT_FAILURE_TYPE)
        self.write({'state': 'exception', 'failure_reason': reason,
                    'failure_type': failure_type, 'x_retry_safe': safe})
        postprocess_sent_message(
            self,
            success_pids=self.env['res.partner'],
            success_emails=[],
            failure_reason=reason,
            failure_type=failure_type,
        )
        _logger.error(f"[Outgoing Mail] Mail {self.id} not sent: {reason}")
        self.env['pan.mail.error']._record(code, error, mailbox=mailbox, account=account,
                                           detail=reason, mail=self)
        return reason

    def _after_acceptance(self, result, mailbox, account, reply_context=None, batch=None,
                          post_send_callback=None):
        """Everything that follows a send the provider accepted (#279).

        The mail is on the wire and no rollback calls it back, so nothing from
        here on may make it look unsent: a mail still `outgoing` is one the
        queue sends again a minute later, and the recipient gets it twice. At
        Emovr the chatter write below raised an AccessError for the user who
        pressed Send, the transaction rolled back, and that is what happened.

        So `sent` is written first, on its own and as the system, and the
        bookkeeping after it runs as the system too (the sender may not write
        the message it posted, nor the notification rows of other partners)
        inside a savepoint. Whatever still raises there is a lost index row or
        a notification left pending: it is rolled back to the savepoint,
        logged and recorded as `outgoing.after_send_failed`, and the mail
        stays sent.
        """
        self.ensure_one()
        self.sudo().write({'state': 'sent'})
        mail_ids = self.ids
        # Asked before the bookkeeping, which may delete this mail.
        starts_sync = self._may_start_sync(mailbox, account)
        try:
            with self.env.cr.savepoint():
                self.sudo()._record_sent(result, mailbox, account, reply_context, batch=batch)
                # A delivered mail is the one proof of Send As on Microsoft and
                # SMTP: the access row for this pair learns it here.
                self.env['pan.mail.mailbox.access'].sudo().note_send(mailbox, account, True)
                # Delivered: what was open about this mail is resolved, and not
                # what is open about another one that is still unsent.
                self.env['pan.mail.error']._resolve_mails(mail_ids, mailbox)
        except Exception as e:  # noqa: BLE001 - the mail went out; this must not undo it
            self._after_send_failed(e, mailbox, account)
        if starts_sync:
            # In a savepoint of its own: not worth the rows written above.
            try:
                with self.env.cr.savepoint():
                    mailbox.sudo()._start_sync_after_send()
            except Exception as e:  # noqa: BLE001 - the next mail tries again
                self._after_send_failed(e, mailbox, account)
        if post_send_callback:
            # Odoo's queue passes one that reports cron progress, which may
            # commit: no savepoint around it, only the same guard.
            try:
                post_send_callback(self)
            except Exception as e:  # noqa: BLE001
                self._after_send_failed(e, mailbox, account)

    def _may_start_sync(self, mailbox, account):
        """Is this a person writing from a mailbox whose sync was never on?

        Not Odoo's own mail, whatever mailbox carries it: during the first run
        the admin's own also sends the notifications. So a comment, written by
        an internal user, that is not a notification to a colleague. Not the
        first run's test mail either: that one waits for its reply and Start
        Sync. Never raises: the mail is out.
        """
        try:
            with self.env.cr.savepoint():
                box = mailbox.sudo()
                if not account or not box.sync_starts_on_send or box.sync_enabled:
                    return False
                mail = self.sudo()
                message = mail.mail_message_id
                if mail.env.context.get('pan_mail_test_mail') \
                        or message == box.test_mail_message_id:
                    return False
                return bool(
                    message.message_type == 'comment'
                    and message.author_id.user_ids.filtered(lambda user: not user.share)
                    and not mail._is_internal_user_notification())
        except Exception as e:  # noqa: BLE001
            self._after_send_failed(e, mailbox, account)
            return False

    def _after_send_failed(self, error, mailbox, account):
        _logger.warning(
            "[Outgoing Mail] Mail %s was sent, but recording it afterwards failed: %s",
            self.id, error, exc_info=error)
        self.env['pan.mail.error']._record(
            'outgoing.after_send_failed', error, level='warning', mailbox=mailbox,
            account=account)

    def _sent_lens(self, mailbox, account):
        """What a sent mail writes on its message: outgoing, from `mailbox`,
        with `account` (none on a copy, where nothing carried it), to these
        addresses. Read by the Inbox's Sent and its To line."""
        self.ensure_one()
        return {
            'x_direction': 'outgoing',
            'x_mailbox_id': mailbox.id,
            'x_account_id': account.id if account else False,
            # Who the mail went to, the way the sync records it for a
            # received one: addresses, as text. A chatter reply carries
            # its recipients as partners and a template mail as
            # `email_to`; either way the Inbox's To line reads one column.
            # Merged, not replaced: a message split into one send per
            # recipient reaches this line once per send.
            'x_email_to': self._addresses(
                ', '.join(filter(None, [self.mail_message_id.x_email_to, self.email_to])),
                self.recipient_ids),
            'x_email_cc': self._addresses(
                ', '.join(filter(None, [self.mail_message_id.x_email_cc, self.email_cc]))),
        }

    def _record_sent(self, result, mailbox, account, reply_context=None, batch=None):
        """Store the provider's ids so replies thread onto this message.

        Runs after `_after_acceptance` wrote `sent`, as the system and inside
        its savepoint: a failure here must never reach the mail's state.
        """
        self.ensure_one()
        message_id = result.get('message_id')
        thread_id = result.get('thread_id')

        if mailbox != self.x_send_from_mailbox_id:
            # The mail left from a mailbox nobody wrote on the record — the
            # notification route, almost always. Say so, or the record keeps
            # claiming a sender that never sent it, which is how issue #39 went
            # unnoticed for a month.
            #
            # `email_from` is delegated to `mail.message`, and a chatter post
            # notified in several batches shares one message with the human who
            # wrote it. Rewriting *that* From to notifications@ would be a worse
            # lie than the one being fixed, so it is only touched when the mail
            # owns its message. `is_notification` is Odoo's own flag for the
            # difference.
            sender_vals = {'x_send_from_mailbox_id': mailbox.id}
            if not self.is_notification and mailbox.email:
                sender_vals['email_from'] = mailbox.email
            # sudo: `_check_mailbox_permission` guards what a *user* may pick.
            # This is the router recording what it did, after the fact.
            self.sudo().write(sender_vals)

        if self.mail_message_id:
            # The lens fields ride along on a write that already happens, so
            # stamping direction and mailbox costs no extra query. They are set
            # here rather than at create() because only a mail that actually
            # went out is outgoing communication.
            self.mail_message_id.write(self._sent_lens(mailbox, account))

        self._index_sent_message(mailbox, message_id, thread_id, reply_context, batch=batch)
        _logger.info(f"[Outgoing Mail] Mail {self.id} sent from {mailbox.email} "
                     f"(message {message_id}, thread {thread_id})")

        # Odoo's own post-send bookkeeping, last, because it may delete the
        # mail: the notification rows turn `sent` (the chatter's envelope
        # stops saying "pending" for good) and an `auto_delete` mail leaves
        # the table with its body and attachments, as it does after SMTP.
        # Both were skipped on this path, so every provider-sent chatter mail
        # showed as pending forever and stayed in mail_mail forever.
        self._sync_notifications()
        postprocess_sent_message(
            self,
            success_pids=self.recipient_ids,
            success_emails=tools.email_split(self.email_to or ''),
        )


    @staticmethod
    def _addresses(value, partners=None):
        """Bare addresses, comma separated, in the order they were given."""
        seen = []
        for address in tools.email_split(value or '') + [
                p.email for p in (partners or []) if p.email]:
            address = address.strip()
            if address and address not in seen:
                seen.append(address)
        return ', '.join(seen)

    def _reply_context_for(self, mailbox, batch=None):
        """`_build_reply_context`, once per message and mailbox in a batch.

        A chatter post to three followers is three `mail.mail` on one
        `mail.message` (`_one_send_per_recipient`), and the context is a
        function of that message, its record and the sending mailbox: the
        same walk up the parent chain three times, one search per ancestor
        up to REPLY_CHAIN_WALK_LIMIT, plus the thread-link lookup. The
        mailbox is in the key because the copies need not route alike (an
        internal follower's copy leaves from notifications@) and a thread
        link is scoped to its mailbox. The copies then leave with one
        context, which is also the only correct one: the context the second
        copy would have built after the first was indexed named the first
        copy's thread, not the conversation's.

        The dict is shared between the sends, and read only: every client
        takes what it can honour and writes nothing back.
        """
        self.ensure_one()
        if batch is None or not self.mail_message_id:
            return self._build_reply_context(mailbox)
        key = (self.mail_message_id.id, mailbox.id)
        contexts = batch['reply_contexts']
        if key not in contexts:
            contexts[key] = self._build_reply_context(mailbox)
        return contexts[key]

    def _build_reply_context(self, mailbox):
        """Everything a provider needs to send this mail *inside* its thread.

        Threading is half a send problem, and it was the half we were not
        doing: outgoing mail carried no `In-Reply-To` and no `References`, so
        the recipient's client had nothing to attach the reply to and started a
        fresh conversation. Their reply then came back with a chain rooted at
        our unthreaded mail, which is why matching leaned so hard on provider
        thread ids in the first place.

        Provider-neutral by construction — it is built from Odoo data only, and
        each provider uses whichever fields it can honour:

            in_reply_to         RFC 5322 Message-ID of the direct parent
            references          the chain, root first, as References wants it
            thread_id           provider thread handle for this record
            provider_message_id parent's provider resource id, mailbox-scoped

        Microsoft cannot be handed headers at all (Graph only accepts custom
        `x-` ones), so it uses `provider_message_id` to reply *to a message*.
        Gmail and IMAP take the headers. Nobody needs all four, and a provider
        that has none of them still sends — just unthreaded, as today.
        """
        self.ensure_one()
        reply_context = {
            'in_reply_to': None,
            'references': [],
            'thread_id': None,
            'provider_message_id': None,
        }

        link = self.env['pan.mail.thread.link']._find_for_record(
            mailbox, self.model, self.res_id)
        if link:
            reply_context['thread_id'] = link.thread_id
            reply_context['provider_message_id'] = link.last_provider_message_id

        chain = []
        node = self._reply_parent_message()
        seen = set()
        while node and len(seen) < REPLY_CHAIN_WALK_LIMIT and node.id not in seen:
            seen.add(node.id)
            wire_id = self._wire_message_id(node)
            if wire_id:
                chain.append(wire_id)
            node = node.parent_id

        if chain:
            # Walked child → root; References is ordered root first.
            chain.reverse()
            if len(chain) > REPLY_CHAIN_LIMIT:
                # Trim the middle, never the root: the IMAP provider derives
                # its thread key from references[0] (`mime_utils.thread_key`),
                # so dropping the root would hand the same conversation a new
                # thread id partway through. Root plus nearest ancestors is
                # what RFC 5322 recommends for a truncated References too.
                chain = chain[:1] + chain[-(REPLY_CHAIN_LIMIT - 1):]
            reply_context['references'] = chain
            reply_context['in_reply_to'] = chain[-1]
        return reply_context

    def _reply_parent_message(self):
        """The message this mail is answering, as a mail client would see it.

        `parent_id` when Odoo set one; otherwise the most recent message on the
        same record. The fallback matters because the chatter composer often
        leaves `parent_id` empty, and "the last thing said on this record" is
        what the recipient is looking at anyway.
        """
        self.ensure_one()
        message = self.mail_message_id
        if message and message.parent_id:
            return message.parent_id
        if not self.model or not self.res_id:
            return self.env['mail.message'].browse()

        domain = [
            ('model', '=', self.model),
            ('res_id', '=', self.res_id),
            ('message_type', 'in', ['email', 'comment']),
        ]
        if message:
            domain.append(('id', '!=', message.id))
        return self.env['mail.message'].sudo().search(domain, order='id desc', limit=1)

    def _wire_message_id(self, message):
        """The Message-ID a recipient's client actually saw for `message`.

        Not always the one Odoo generated: Graph mints its own
        `internetMessageId` on send, and that is the id the recipient will put
        in `In-Reply-To`. Preferring the provider's own id keeps the chain we
        emit identical to the chain that comes back. `_index_sent_message`
        records it, so the ref index is the only place to look.
        """
        ref = self.env['pan.mail.message.ref'].sudo().search([
            ('mail_message_id', '=', message.id),
            ('source', '=', 'provider'),
        ], limit=1)
        return ref.message_id or message.message_id

    def _index_sent_message(self, mailbox, provider_message_id, provider_thread_id,
                            reply_context=None, batch=None):
        """Make this outgoing mail findable when the recipient replies.

        The wire Message-ID is rarely the one Odoo generated. Microsoft Graph
        mints its own `internetMessageId` and offers no way to override it, so
        the address the recipient's client will put in `In-Reply-To` is not the
        one stored in `mail.message.message_id`. Both are indexed, and the
        matcher resolves a References chain against either.

        The thread link is written here too so the *first* reply already has a
        scoped (mailbox, thread) entry to match on, rather than having to wait
        until the incoming sync has seen the conversation once. One row per
        thread key: what the provider called the thread, and the root of the
        References chain this mail went out with. The provider's own handle is
        the one it will accept back on the next send; the RFC root is the one
        that still matches when the provider's has moved, which on Microsoft is
        the normal case rather than the exception — Graph reports the *draft's*
        conversationId, and the reply arrives under another.

        A message sent once per follower is indexed once for what the copies
        share and once per copy for what they do not. The Odoo Message-ID is
        the message's, and the thread keys of a reply are the conversation's:
        those are written on the first copy and remembered in `batch`
        (`send()` keeps it for the batch), because a second `record` of a
        known key is a search that finds it and a write that refreshes it.
        The provider's Message-ID is minted per send, and each recipient's
        reply names the one they received, so that row is one per copy; so
        is the thread link of a copy the provider started a thread for.
        """
        self.ensure_one()
        message = self.mail_message_id
        if not message:
            return

        indexed = batch['indexed'] if batch is not None else set()
        Ref = self.env['pan.mail.message.ref']
        if message.message_id and ('ref', message.id) not in indexed:
            indexed.add(('ref', message.id))
            Ref.record(message, message.message_id, source='odoo')
        if provider_message_id:
            Ref.record(message, provider_message_id, source='provider')

        if self.model and self.res_id:
            keys = self._sent_thread_keys(
                provider_thread_id, provider_message_id, reply_context)
            links = {('link', mailbox.id, key) for key in keys}
            if links - indexed:
                # One key new to the batch is written with the other: the
                # keys are positional for `record_all` (the provider's handle
                # first), and this is the rare copy whose provider started a
                # thread of its own inside a conversation that has a root.
                indexed.update(links)
                self.env['pan.mail.thread.link'].record_all(
                    mailbox=mailbox,
                    thread_ids=keys,
                    model=self.model,
                    res_id=self.res_id,
                    message=message,
                )

    def _sent_thread_keys(self, provider_thread_id, provider_message_id,
                          reply_context=None):
        """The handles this outgoing mail's conversation is keyed under.

        Mirrors `pan.mail.matcher.thread_keys` from the sending side, where
        there is no normalized message to read: the provider's thread handle
        first, then the root of the References chain we actually emitted — or
        this mail's own wire Message-ID when it starts the thread.
        """
        self.ensure_one()
        keys = []
        if provider_thread_id:
            keys.append(provider_thread_id)
        references = (reply_context or {}).get('references') or []
        # `references` is ordered root first, as the header wants it.
        rfc_key = references[0] if references else (
            provider_message_id or self.mail_message_id.message_id)
        if rfc_key and rfc_key not in keys:
            keys.append(rfc_key)
        return keys

    def _is_system_notification(self):
        """Is this the database talking, rather than a person?

        Two shapes, and both belong to the notification mailbox:

        - **Account mail.** A password reset, a user invitation, a portal
          access grant. Odoo marks these `user_notification`, addresses them
          with `email_to` alone and gives them no recipient partner at all, so
          the employee test below sees them only when the address is an
          employee's, and a customer's portal invitation never. They carry an author anyway:
          nobody chose one, so `mail.message` resolves it from `email_from`,
          which on these templates is the *company* address. Whichever partner
          happens to own that address is not an author, and refusing to send
          because they have no mailbox locks people out of their own login —
          including the admin who has not configured Mail Pro yet.
        - **Mail to our own employees**, whoever it names as author. See
          `_is_internal_user_notification`.
        """
        self.ensure_one()
        return (self.message_type == 'user_notification'
                or self._is_internal_user_notification())

    def _is_internal_user_notification(self):
        """Is this mail addressed to one of our own employees?

        Only asked for mail nobody chose a sender for — see `_resolve_route`.
        There it decides between the notification mailbox and the author's own,
        so the question is about *the recipients*: mail to colleagues is system
        mail and comes from notifications@.

        **A user is not the same thing as an employee.** Portal users are
        customers: they have a `res.users` row so they can log in, with
        `share=True`. Counting them here classified quotations and invoices as
        internal notifications, and they went out from notifications@ instead of
        from the salesperson (issue #39). So only `share=False` users count.

        Recipients with `notification_type='inbox'` never reach this method —
        Odoo creates no `mail.mail` for them at all.
        """
        self.ensure_one()
        for partner in self.recipient_ids:
            if partner.user_ids.filtered(lambda u: not u.share):
                _logger.info(f"[Outgoing Mail] Email {self.id} IS internal user notification to {partner.name}")
                return True
        # Mail Odoo addresses by email alone. Its account alerts (a new device
        # signed in, two-factor switched on, the login changed) are
        # `mail.mail` rows created by code: `email_outgoing`, no recipient
        # partner, the employee in `email_to`, and as author whoever was
        # logged in -- the employee themselves, or the admin who edited them.
        # Asked about partners only, they went down the author's route and
        # failed "has not connected" for every employee without a mailbox:
        # 22 of 23 such failures at Juffermans in thirty days. Every address
        # has to be an employee's, so mail to a customer typed into `email_to`
        # is never moved off its author.
        if not self.recipient_ids:
            addresses = self._email_addresses()
            if addresses and self._all_internal(addresses):
                _logger.info("[Outgoing Mail] Email %s IS internal user notification "
                             "by address", self.id)
                return True
        return False

    def _email_addresses(self):
        """The addresses in `email_to` and `email_cc`, normalized."""
        self.ensure_one()
        return {address.lower() for address in tools.email_normalize_all(
            ','.join(filter(None, (self.email_to, self.email_cc))))}

    def _all_internal(self, addresses):
        """Does every one of `addresses` belong to an internal user?"""
        internal = self.env['res.users'].sudo().search([
            ('share', '=', False),
            ('partner_id.email_normalized', 'in', list(addresses)),
        ])
        return not addresses - {email.lower() for email in
                                internal.mapped('partner_id.email_normalized')}

    # -------------------------------------------------------------------------
    # Routing
    #
    # One question, asked once: which mailbox sends this, and with whose
    # credentials? Every unanswerable case raises RoutingError with the sentence
    # the admin needs. Nothing falls through to a different sender — a mail
    # going out from notifications@ because your own mailbox was misconfigured
    # is worse than a mail that did not go out, because nobody finds out.
    # -------------------------------------------------------------------------

    def _resolve_route(self, on_copy=False):
        """Return (mailbox, account) for this mail, or raise RoutingError.

        `on_copy` is the question a neutralized database asks
        (`_send_on_staging`): which mailbox *would* send this. The same rules
        in the same order, with the two things a copy cannot have taken out:
        `data/neutralize.sql` archives every mailbox, so an archived one still
        answers, and it drops every credential, so no account is looked for
        and the account is None.
        """
        self.ensure_one()

        # An explicit "Send From" choice comes first, because it is the only
        # signal here that came from a person, and a person's choice is never
        # overruled silently. It also survives templates whose email_from
        # resolves author_id to the company partner rather than to whoever
        # pressed Send.
        #
        # It used to sit *below* the internal-notification branch, which meant
        # one internal recipient on a quotation was enough to send it from
        # notifications@ while the record still named the salesperson — the
        # sender never found out (issue #39).
        if self.x_send_from_mailbox_id:
            return self._mailbox_route(self.x_send_from_mailbox_id, on_copy)

        # Nobody chose, so the mail itself decides: account mail, and system
        # mail to our own employees, is what the notification mailbox is for.
        if self._is_system_notification():
            return self._notification_route(on_copy=on_copy)

        # Mail generated on behalf of somebody outside Odoo — an auto-reply, an
        # activity notification triggered by an incoming email — has no user to
        # send as. The notification mailbox is the answer by definition here,
        # not a fallback from a failed lookup.
        sender = self._default_route_user()
        if not sender:
            return self._notification_route(on_copy=on_copy)

        # The sender's default, or without one the only mailbox of their own that can
        # send. Never a shared one or a colleague's: that is a choice.
        mailbox = sender._pan_mail_default_sender(archived_ok=on_copy)
        if not mailbox:
            raise RoutingError(sender._pan_mail_no_sender_error(
                archived_ok=on_copy))
        return self._mailbox_route(mailbox, on_copy)

    def _mailbox_route(self, mailbox, on_copy=False):
        """A named mailbox and the credentials it sends with, or RoutingError.

        Shared by the composer's explicit choice and by the sender's default, so
        neither can grow its own idea of what a permitted sender is. Who that
        sender is, `_sending_user` answers: never the author alone.
        """
        self.ensure_one()
        sender = self._sending_user()

        # A customer's session has nobody to send as and picks no mailbox. The
        # notification mailbox is what their mail leaves from anyway, and is on
        # the record already when such a mail is sent again.
        if not sender and self._made_by_a_person() and not mailbox.is_notification_mailbox:
            _logger.warning(
                "[Outgoing Mail] Mail %s selects mailbox %s and was not made by an "
                "internal user", self.id, mailbox.email)
            raise RoutingError(_(
                'Mail Pro will not send from %(mailbox)s: this mail was not made by '
                'an employee. Only an internal user can choose a mailbox to send from.',
                mailbox=mailbox.email,
            ))

        # The boundary for mail created under `sudo()`, which every chatter
        # post's is: `_check_mailbox_permission` stands aside for it. Refused
        # rather than rerouted. Rerouting was the older behaviour, chosen because raising
        # from inside the send loop stalled every mail queued behind it; that
        # constraint is gone now that a failure is recorded per mail, so the
        # security boundary gets to be a boundary.
        if sender and not mailbox._is_sendable_by(sender, archived_ok=on_copy):
            _logger.warning(
                "[Outgoing Mail] Mail %s selects mailbox %s which its sender %s may not use",
                self.id, mailbox.email, sender.login,
            )
            raise RoutingError(_(
                'Mail Pro will not send from %(mailbox)s on behalf of "%(user)s". '
                'A personal mailbox can only be used by its owner.',
                mailbox=mailbox.email, user=sender.name,
            ))

        if on_copy:
            return (mailbox, None)
        account = mailbox._get_client().resolve_sending_account(
            mailbox, author_user=sender)
        if not account.connected:
            raise RoutingError(mailbox._no_credentials_error(sender=sender))

        _logger.info(f"[Outgoing Mail] Sending from {mailbox.email} (credentials: {account.email})")
        return (mailbox, account)

    def _notification_route(self, on_copy=False):
        """The notification mailbox and the credentials it sends with.

        A ticked mailbox sends whatever reaches this route. An administrator's
        own mailbox, standing in while none is ticked (#509), sends only the
        mail it is fit for (`_fits_admin_fallback`): system email to
        colleagues. Anything else waits for a ticked one, the way all of it
        did before #509, rather than leaving from a person's Sent Items.
        """
        mailbox = self._flagged_notification_mailbox(archived_ok=on_copy)
        if not mailbox:
            fallback = self._admin_notification_mailbox(archived_ok=on_copy)
            if fallback and not self._fits_admin_fallback():
                raise RoutingError(_(
                    'No Notification Mailbox to send this from yet. %(address)s '
                    'sends system email to colleagues meanwhile, never mail to '
                    'people outside the company: tick Notification Mailbox on '
                    'one under Settings → Mail Pro.',
                    address=fallback.email,
                ))
            mailbox = fallback
            if mailbox:
                _logger.info(
                    "[Outgoing Mail] Mail %s: no Notification Mailbox ticked, "
                    "sending from administrator mailbox %s", self.id, mailbox.email)
        if not mailbox:
            raise RoutingError(_(
                'No mailbox to send system email from yet. Connect your own '
                'mailbox under My Preferences → Mail Pro, or tick Notification '
                'Mailbox on one under Settings → Mail Pro.'
            ))
        if on_copy:
            return (mailbox, None)

        account = mailbox._get_client().resolve_sending_account(mailbox)
        if not account.connected:
            raise RoutingError(mailbox._no_credentials_error())
        return (mailbox, account)

    def _fits_admin_fallback(self):
        """May an administrator's own mailbox send this mail (#509)?

        Only system email that stays inside the company: a notification to
        colleagues, an invitation or a password reset for an employee. Mail
        to a customer, or anyone without an internal user, would leave from
        a person's mailbox and sit in their Sent Items under their name, so
        it waits for a ticked Notification Mailbox instead. Every address
        counts: one outside recipient is enough to refuse.
        """
        self.ensure_one()
        if not self._is_system_notification():
            return False
        if any(not partner.sudo().user_ids.filtered(lambda user: not user.share)
               for partner in self.recipient_ids):
            return False
        addresses = self._email_addresses()
        if addresses and not self._all_internal(addresses):
            return False
        return bool(self.recipient_ids or addresses)

    @api.model
    def _flagged_notification_mailbox(self, archived_ok=False):
        """The mailbox with `is_notification_mailbox` ticked, if any."""
        Mailbox = self.env['pan.mail.mailbox'].sudo().with_context(active_test=False)
        active = ('active', 'in', (True, False) if archived_ok else (True,))
        return Mailbox.search([('is_notification_mailbox', '=', True), active], limit=1)

    @api.model
    def _notification_mailbox(self, archived_ok=False):
        """The mailbox Odoo's own email goes out from.

        The one with `is_notification_mailbox` ticked, and while none is,
        an administrator's own mailbox (`_admin_notification_mailbox`, #509).
        `archived_ok` for a copy, where `data/neutralize.sql` archived it.
        Which mail the latter may send is the route's question
        (`_fits_admin_fallback`); this one answers setup and the phase.
        """
        return (self._flagged_notification_mailbox(archived_ok=archived_ok)
                or self._admin_notification_mailbox(archived_ok=archived_ok))

    @api.model
    def _admin_notification_mailbox(self, archived_ok=False):
        """An administrator's own mailbox, while no mailbox is ticked (#509).

        A dedicated notifications@ is the step customers could not take
        alone: it has to exist at Microsoft or Google first, and one that did
        not left setup stuck on step 5 and the cron failing every minute
        (Qubic, 09-12). The administrator who connected already has a mailbox
        that sends, so Odoo's own mail goes out from it until one is ticked.
        Ticking one later is the whole switch: the tick wins, nothing else
        changes. Only while *nothing* is ticked: a ticked mailbox that cannot
        send fails saying so, it is never quietly replaced.

        One answer, the same on production and on a copy: the personal
        mailbox of the oldest active, internal administrator. Never "the
        first one whose credentials work": that would move everybody's
        system mail to another person's mailbox the moment a token expired,
        without anyone deciding it, and a copy (which has no credentials)
        would name a different sender than production. A broken one fails
        with its reason, as a ticked one does.
        """
        Mailbox = self.env['pan.mail.mailbox'].sudo().with_context(active_test=False)
        candidates = Mailbox.search([
            ('mailbox_type', '=', 'personal'),
            ('owner_user_id', '!=', False),
            ('owner_user_id.active', '=', True),
            ('owner_user_id.share', '=', False),
            ('active', 'in', (True, False) if archived_ok else (True,)),
        ], order='id').filtered(
            lambda mailbox: mailbox.owner_user_id.has_group('base.group_system'))
        return candidates[:1]

    @api.model
    def _waiting_for_notification_mailbox_count(self):
        """How many mails wait for want of a notification mailbox.

        Held ones carry `NOTIFICATION_PENDING_REASON` (`send`), and that is
        the whole count: one indexed query, on every Settings render. A mail
        that failed on the notification route before 19.0.50.0.0 was put
        back in the queue under that reason by the 19.0.51.0.0 migration,
        so it is counted here and sent once a mailbox can send it. Read by
        the Email Provider level's Notification Mailbox row while an
        administrator's mailbox stands in (#509).
        """
        return self.sudo().search_count([
            ('state', '=', 'outgoing'),
            ('failure_reason', '=', NOTIFICATION_PENDING_REASON)])

    def _author_user(self):
        """The Odoo user who wrote this mail, if there is one.

        Internal users only. A portal customer has a res.users row too, and
        counting it here sent their mail down the "has not connected an email
        account" refusal, naming a customer as the user who should open My
        Preferences. Mail a customer writes has nobody to send as, which is
        the notification route by definition -- the same answer as row 4.
        """
        self.ensure_one()
        return self.author_id.user_ids.filtered(lambda user: not user.share)[:1]

    def _made_by_a_person(self):
        """Was this message made in somebody's session, not by Odoo itself?

        `create_uid` is the real user, through `sudo()` as well, and no caller
        can choose it. The message's and not the mail's: a post scheduled for
        later gets its `mail.mail` from the cron. The superuser is Odoo: a
        cron, the mail gateway, an order confirmed in the shop.
        """
        self.ensure_one()
        creator = self.mail_message_id.sudo().create_uid
        return bool(creator) and creator.id != SUPERUSER_ID

    def _sending_user(self):
        """The internal user whose mailboxes and sign-in this mail may use.

        Whoever made the message. `author_id` cannot answer this: it is an
        argument of `message_post`, so any poster could name a colleague and
        send from that colleague's mailbox. Only on what Odoo made itself is
        the author asked, because nobody else is there to ask. Empty for a
        customer's session, and for Odoo's own mail without an internal author.
        """
        self.ensure_one()
        if not self._made_by_a_person():
            return self._author_user()
        return self.mail_message_id.sudo().create_uid.filtered(lambda user: not user.share)

    def _default_route_user(self):
        """Whose default mailbox sends this when nobody chose one, or nobody.

        The author still says what kind of mail it is: one attributed to a
        customer or to the company is not a person's mail, whoever made it.
        """
        self.ensure_one()
        return self._author_user() and self._sending_user()


class MailNotification(models.Model):
    _inherit = 'mail.notification'

    def write(self, vals):
        """What the author does with a failure settles its issue.

        Dismissing it (Odoo's bell menu) cancels the notification and leaves
        the mail failed, and the Resend of Odoo 18 moves it to a mail of its
        own. Either way the first mail is settled once nobody on it is left
        waiting."""
        answered = self.env['mail.mail']
        if 'mail_mail_id' in vals or vals.get('notification_status') == 'canceled':
            answered = self.sudo().filtered(
                lambda n: n.notification_status in ('exception', 'bounce')).mail_mail_id
        result = super().write(vals)
        if answered:
            waiting = self.sudo().search([
                ('mail_mail_id', 'in', answered.ids),
                ('notification_status', 'in', ('exception', 'bounce'))]).mail_mail_id
            self.env['pan.mail.error']._answered((answered - waiting).ids)
        return result

    def _to_store_defaults(self, target):
        """The failed envelope's own sentence, beside Odoo's headline.

        Odoo sends the chatter a notification's `failure_type` and nothing
        else, so the popover on a red envelope reads "(Connection failed)"
        where `failure_reason` already says what happened and what to do
        (#189). Only on a failed row: a delivered one has nothing to say, and
        `static/src/js/failure_reason.js` draws it after the headline.
        """
        return super()._to_store_defaults(target) + [
            Store.Attr('failure_reason', predicate=self._is_failed_row),
        ]

    def _store_notification_fields(self, res):
        """The same line on Odoo 20, which fills a field list by this name
        and never calls `_to_store_defaults`."""
        super()._store_notification_fields(res)
        res.attr('failure_reason', predicate=self._is_failed_row)

    @staticmethod
    def _is_failed_row(notification):
        return notification.notification_status in ('bounce', 'exception')
