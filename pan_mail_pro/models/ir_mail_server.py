# -*- coding: utf-8 -*-
"""The From of a copy's outgoing mail.

On a neutralized database Mail Pro hands outgoing mail to Odoo's own mail
server so the host's catcher shows it (`mail.mail._send_on_staging`). Odoo
builds that message from the dicts `mail.mail._prepare_outgoing_list` returns,
except the From, which it reads off the record. On a notification the record's
From is the shared `mail.message` of the person who wrote it, and rewriting it
there would change what the chatter says for every other recipient of that
message. So the mailbox travels as a header, and the From is put in place here,
where the message is built.

Only inside `_send_on_staging` (the `ON_COPY` context key) and only on a
message that carries the header: every other mail Odoo builds is untouched.

The second thing here is Email Marketing's road (#445). Mass mailings leave
through Odoo's own SMTP on purpose, but the takeover leaves only its
placeholder active, and the placeholder (sequence 0, no from filter) wins
Odoo's server choice over a Brevo server added later. So a campaign went to
`invalid.mail-pro.disabled`. Under `MARKETING` the placeholder is not a
candidate, and Odoo chooses among the real servers exactly as it would
without Mail Pro. The takeover, for its part, leaves the server Email
Marketing names as its Dedicated Server switched on (`_marketing_server`).

The third is where a copy's mail lands (ARCHITECTURE.md §9.9). Odoo's own
`neutralize.sql` inserts an active server on host `invalid`, and an active row
beats the odoo.conf SMTP. Cloudpepper points the copy's odoo.conf at MailHog
(`smtp_port = 1025`, no `smtp_server`), so the catcher the host set up was
never reached. Under `ON_COPY` that one row steps aside when odoo.conf names a
catcher (`_config_catcher`), and Odoo falls back to odoo.conf as it does with
no server at all.
"""
from odoo import api, models, tools

from ..compat import MAIL_SERVER_BUILD

from .mail_mail import MARKETING, ON_COPY
from .neutralization import COPY_FROM_HEADER
from .pan_mail_mailbox import SMTP_PLACEHOLDER_XMLID

# The host Odoo's base `data/neutralize.sql` gives the server it inserts on a
# copy ("neutralization - disable emails"), so that nothing gets out.
NEUTRALIZED_HOST = 'invalid'
# Odoo's own default for `--smtp-port` (odoo/tools/config.py).
ODOO_DEFAULT_SMTP_PORT = 25


class IrMailServer(models.Model):
    _inherit = 'ir.mail_server'

    def _copy_from(self, email_from, kwargs):
        headers = kwargs.get('headers') or {}
        if self.env.context.get(ON_COPY) and headers.get(COPY_FROM_HEADER):
            return headers[COPY_FROM_HEADER]
        return email_from

    # The builder is `_build_email__` on 19 and 20, `build_email` on 18
    # (docs/plans/multi-version.md); the override wears the running name.
    if MAIL_SERVER_BUILD == '_build_email__':
        def _build_email__(self, email_from, *args, **kwargs):  # noqa: PLW3201 - Odoo's own name
            return super()._build_email__(self._copy_from(email_from, kwargs), *args, **kwargs)
    else:
        def build_email(self, email_from, *args, **kwargs):
            return super().build_email(self._copy_from(email_from, kwargs), *args, **kwargs)

    def _keep_copy_from(self, message, smtp_session):
        """Put the mailbox back after Odoo's last word on the From.

        Odoo's `_prepare_email_message__` (`_alter_message__`) rewrites the
        From to the session's `smtp_from`, which `_find_mail_server` picked
        off the record's own From, so the mailbox `_copy_from` built in was
        gone by the time a real session sent it. Kept only where the server
        takes that address (`_match_from_filter`, Odoo's own test); a server
        that filters on another domain keeps Odoo's rewrite, and the header
        still names the mailbox.
        """
        copy_from = self.env.context.get(ON_COPY) and message[COPY_FROM_HEADER]
        if copy_from and self._match_from_filter(
                copy_from, getattr(smtp_session, 'from_filter', False)):
            message.replace_header('From', copy_from)

    # Named as the builder is: `_prepare_email_message__` on 19 and 20,
    # `_prepare_email_message` on 18.
    if MAIL_SERVER_BUILD == '_build_email__':
        def _prepare_email_message__(self, message, smtp_session):  # noqa: PLW3201 - Odoo's own name
            result = super()._prepare_email_message__(message, smtp_session)
            self._keep_copy_from(result[2], smtp_session)
            return result
    else:
        def _prepare_email_message(self, message, smtp_session):
            result = super()._prepare_email_message(message, smtp_session)
            self._keep_copy_from(result[2], smtp_session)
            return result

    def _find_mail_server(self, email_from, mail_servers=None):
        """Odoo's server choice, minus the placeholder for a campaign, and
        minus the neutralization row for a copy whose host set up a catcher.

        On 18, 19 and 20 alike this is where `mail.mail` picks a server for a
        mail that names none (`_split_by_mail_configuration`), and where
        `_connect__` asks again when it is handed none. With no real server
        left, Odoo returns `None` (its step 5, "SMTP config in odoo-bin
        arguments") and `_connect__` opens `tools.config['smtp_server']` and
        `['smtp_port']`, which is what it does without Mail Pro too.
        """
        placeholder = self.env.context.get(MARKETING) and self.env.ref(
            SMTP_PLACEHOLDER_XMLID, raise_if_not_found=False)
        if placeholder:
            if mail_servers is None:
                mail_servers = self.sudo().search([('id', '!=', placeholder.id)], order='sequence')
            else:
                mail_servers -= placeholder
        server, smtp_from = super()._find_mail_server(email_from, mail_servers=mail_servers)
        if (self.env.context.get(ON_COPY) and server
                and server.smtp_host == NEUTRALIZED_HOST and self._config_catcher()):
            if mail_servers is None:
                mail_servers = self.sudo().search([], order='sequence')
            mail_servers = mail_servers.filtered(lambda s: s.smtp_host != NEUTRALIZED_HOST)
            return super()._find_mail_server(email_from, mail_servers=mail_servers)
        return server, smtp_from

    @api.model
    def _config_catcher(self):
        """Does odoo.conf name a mail catcher for this copy?

        A port of its own (Odoo's default is 25; MailHog and Mailpit listen
        on 1025, which is what Cloudpepper writes into a copy's odoo.conf) and
        no login. A catcher takes mail from anyone; a relay that delivers to
        the world asks who you are, so a `smtp_user` keeps the `invalid` row
        in place and the copy's mail fails, as Odoo meant it to.
        """
        port = tools.config.get('smtp_port') or ODOO_DEFAULT_SMTP_PORT
        return int(port) != ODOO_DEFAULT_SMTP_PORT and not tools.config.get('smtp_user')

    @api.model
    def _marketing_server(self):
        """The server Email Marketing names as its Dedicated Server, or none.

        The one server the takeover may not switch off: someone chose it for
        campaigns, and no mail but a campaign is ever sent through it. Read
        off `mass_mailing.mail_server_id` alone, the parameter Odoo's own
        archive guard reads: it refuses to archive that server, so the
        takeover used to fail the first mailbox's create on it.
        """
        server_id = self.env['ir.config_parameter'].sudo().get_param('mass_mailing.mail_server_id')
        if not str(server_id).isdigit():
            return self.browse()
        return self.sudo().with_context(active_test=False).browse(int(server_id)).exists()
