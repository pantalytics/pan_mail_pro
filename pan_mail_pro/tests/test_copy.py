# -*- coding: utf-8 -*-
"""
A copy shows mail and sends none (pan_mail_pro#379).

The recommended order is staging first, then production, and staging is a
neutralized copy. There, outgoing mail is routed the way production would
route it and handed to Odoo's own mail server, so the host's catcher (Odoo.sh's
Mails tab, MailHog, Mailpit) shows it with the From, the threading and the
X-Odoo headers it would have carried. No provider client is asked. Incoming
mail is not read at all, and nothing is ever written to a live mailbox: no
mark read, no move, no draft. The settings page and the Inbox say so in one
line.

`tests/test_neutralized.py` holds the older half: the credentials are gone and
nothing can decrypt them. This file holds what a person testing on staging
sees.
"""
import imaplib
import os
import smtplib
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import requests

import odoo

from odoo import tools
from odoo.addons.base.models import ir_mail_server as base_mail_server
from odoo.exceptions import UserError
from odoo.tests import HttpCase, tagged

from ..models.mail_mail import ON_COPY
from ..models.mail_provider_client import PROVIDER_CLIENTS, get_provider_client
from ..models.neutralization import COPY_FROM_HEADER
from .common import MailProTestCase, build_email, let_smtp_send, send_and_capture

# A label, not a sentence (the Mail Pro canvas, V11 and V17).
MARKER = '>Staging<'
MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def neutralize(env):
    """What Odoo does to a staging copy, Mail Pro's half included: the flag,
    then `data/neutralize.sql` (every mailbox archived, every credential
    dropped)."""
    env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
    env.flush_all()
    with open(os.path.join(MODULE, 'data', 'neutralize.sql'), encoding='utf-8') as sql:
        env.cr.execute(sql.read())
    env.invalidate_all()


class Transports:
    """Every way out of this database a provider client has, watched.

    Graph and Gmail speak HTTP through `requests` (every verb ends in
    `Session.request`), the IMAP/SMTP client opens `imaplib` and `smtplib`.
    Each attempt is recorded and refused with the error a dead network gives,
    so a client that catches its own transport errors cannot hide one.
    """

    def __init__(self):
        self.calls = []

    def _refuse(self, kind):
        def refuse(*args, **kwargs):
            self.calls.append(kind)
            raise OSError('%s from a copy' % kind)
        return refuse

    def watch(self, stack):
        stack.enter_context(patch.object(
            requests.sessions.Session, 'request', side_effect=self._refuse('http')))
        stack.enter_context(patch.object(
            imaplib.IMAP4, '__init__', side_effect=self._refuse('imap')))
        stack.enter_context(patch.object(
            smtplib.SMTP, '__init__', side_effect=self._refuse('smtp')))
        return self


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestCopyOutgoing(MailProTestCase):
    """Outgoing on a copy: routed as here, built and sent by Odoo."""

    def setUp(self):
        super().setUp()
        neutralize(self.env)
        self.parent = self.env['mail.message'].sudo().create({
            'model': 'res.partner',
            'res_id': self.external_partner.id,
            'message_type': 'email',
            'message_id': '<question@customer.example.com>',
            'body': '<p>A question</p>',
            'email_from': 'customer@example.com',
        })

    def _mail(self, **values):
        vals = {
            'subject': 'Re: A question',
            'body_html': '<p>An answer</p>',
            'email_to': 'customer@example.com',
            'author_id': self.salesperson.partner_id.id,
            'model': 'res.partner',
            'res_id': self.external_partner.id,
        }
        vals.update(values)
        return self.env['mail.mail'].sudo().create(vals)

    def _watched(self):
        """Odoo's SMTP send, captured, and every provider door watched.

        `_disable_send` is Odoo's test-mode switch and `_connect__` its SMTP
        session: both stood in for, so the message Odoo built reaches
        `send_email` and is kept for the assertions.
        """
        stack = ExitStack()
        mail_server = let_smtp_send(stack, self.env)
        sent = []

        def send_email(server, message, *args, **kwargs):
            sent.append(message)
            return message['Message-Id']
        stack.enter_context(patch.object(mail_server, 'send_email', autospec=True,
                                         side_effect=send_email))
        provider_sends = []
        for code in PROVIDER_CLIENTS:
            client = type(get_provider_client(self.env, code))
            stack.enter_context(patch.object(
                client, 'send_message', autospec=True,
                side_effect=lambda *a, **k: provider_sends.append(a) or {'success': True}))
        transports = Transports().watch(stack)
        return stack, sent, provider_sends, transports

    def test_a_reply_reaches_the_catcher_as_the_mailbox_would_send_it(self):
        """The From is the mailbox, the reply threads, the loop guard is on.

        The salesperson's default is the shared mailbox: the copy names it.
        """
        mail = self._mail()
        message = mail.mail_message_id
        stack, sent, provider_sends, transports = self._watched()
        with stack:
            error = send_and_capture(mail)

        self.assertIsNone(error)
        self.assertFalse(provider_sends, 'a copy asked a provider client to send')
        self.assertFalse(transports.calls, 'a copy opened a provider transport')
        self.assertEqual(len(sent), 1, "Odoo's own mail server did not get the mail")
        msg = sent[0]
        self.assertEqual(msg['From'], 'info@company.test')
        self.assertEqual(msg['Reply-To'], 'info@company.test')
        self.assertEqual(msg[COPY_FROM_HEADER], 'info@company.test')
        self.assertEqual(msg['In-Reply-To'], '<question@customer.example.com>')
        self.assertIn('<question@customer.example.com>', msg['References'])
        self.assertEqual(msg['Message-Id'], message.message_id,
                         "a copy's Message-ID is Odoo's own; no provider minted one")
        self.assertEqual(msg['X-Odoo-Model'], 'res.partner')
        self.assertEqual(msg['X-Odoo-Record-Id'], str(self.external_partner.id))
        self.assertEqual(msg['X-Odoo-Message-Id'], str(message.id))
        self.assertTrue(msg['X-Odoo-Db'])
        self.assertEqual(msg['To'], 'customer@example.com')

    def test_the_inbox_sent_shows_what_the_catcher_got(self):
        """Stamped as production stamps a sent mail, under the mailbox it
        would have left from, with no account: nothing carried it."""
        mail = self._mail()
        message = mail.mail_message_id
        stack, sent, _provider_sends, _transports = self._watched()
        with stack:
            send_and_capture(mail)

        self.assertEqual(len(sent), 1)
        self.assertEqual(message.x_direction, 'outgoing')
        self.assertEqual(message.x_mailbox_id, self.shared_mailbox)
        self.assertFalse(message.x_account_id)
        self.assertEqual(message.x_email_to, 'customer@example.com')

    def test_a_refused_mail_is_not_in_sent(self):
        mail = self._mail(author_id=self.other_user.partner_id.id)
        message = mail.mail_message_id
        stack, sent, _provider_sends, _transports = self._watched()
        with stack:
            send_and_capture(mail)
        self.assertFalse(sent)
        self.assertFalse(message.x_direction)

    def test_the_mailbox_a_person_chose_is_the_from(self):
        """Send From on the mail wins, archived or not."""
        mail = self._mail(x_send_from_mailbox_id=self.personal_mailbox.id)
        stack, sent, provider_sends, _transports = self._watched()
        with stack:
            send_and_capture(mail)
        self.assertFalse(provider_sends)
        self.assertEqual(sent[0]['From'], 'sales@company.test')

    def test_system_mail_leaves_from_the_notification_mailbox(self):
        """Account mail takes the notification route, archived or not, and
        no account is asked for: a copy has none."""
        mail = self._mail(message_type='user_notification', model=False, res_id=False,
                          subject='Your password', author_id=False)
        stack, sent, provider_sends, _transports = self._watched()
        with stack:
            send_and_capture(mail)
        self.assertFalse(provider_sends)
        self.assertEqual(sent[0]['From'], 'notifications@company.test')
        self.assertIsNone(sent[0]['In-Reply-To'])

    def test_the_chatter_keeps_its_own_from(self):
        """A notification shares its `mail.message` with the person who
        wrote it. The From is put on the built message, not on that row, so
        the chatter says what it said before."""
        message = self.external_partner.with_user(self.salesperson).sudo().with_context(
            mail_notify_force_send=False).message_post(
                body='<p>Testing the flow</p>', subject='Staging',
                partner_ids=[self.external_partner.id],
                message_type='comment', subtype_xmlid='mail.mt_comment')
        before = message.email_from
        mails = self.env['mail.mail'].sudo().search([('mail_message_id', '=', message.id)])
        self.assertTrue(mails, 'the post queued no mail')
        stack, sent, provider_sends, _transports = self._watched()
        with stack:
            mails.send()
        self.assertFalse(provider_sends)
        self.assertEqual(sent[0]['From'], 'info@company.test')
        self.assertEqual(message.email_from, before)

    def test_a_mail_production_would_refuse_is_refused_here_too(self):
        """A copy that sent what production refuses would test nothing. No
        mailbox of their own: the same sentence, and nothing reaches the catcher."""
        mail = self._mail(author_id=self.other_user.partner_id.id)
        stack, sent, provider_sends, _transports = self._watched()
        with stack:
            error = send_and_capture(mail)
        self.assertTrue(error, 'the person was not told')
        self.assertIn('no mailbox to send from', str(error))
        self.assertFalse(sent)
        self.assertFalse(provider_sends)
        self.assertEqual(mail.state, 'exception')

    def test_odoos_own_mail_keeps_its_from(self):
        """The From is only swapped inside `_send_on_staging`, and only for a
        message that names a mailbox."""
        Server = self.env['ir.mail_server']
        build = dict(email_to=['b@example.com'], subject='s', body='b',
                     headers={COPY_FROM_HEADER: 'info@company.test'})
        self.assertEqual(build_email(Server, email_from='odoo@company.test', **build)['From'],
                         'odoo@company.test')
        on_copy = Server.with_context(**{ON_COPY: True})
        self.assertEqual(build_email(on_copy, email_from='odoo@company.test', **build)['From'],
                         'info@company.test')
        self.assertEqual(build_email(
            on_copy, email_from='odoo@company.test', email_to=['b@example.com'], subject='s',
            body='b')['From'], 'odoo@company.test')


def neutralize_servers(env):
    """Odoo base's half of the neutralization (`base/data/neutralize.sql`):
    every server switched off, and one active row on host `invalid`."""
    env.flush_all()
    env.cr.execute("UPDATE ir_mail_server SET active = false, smtp_user = NULL, smtp_pass = NULL")
    env.cr.execute("""
        INSERT INTO ir_mail_server(name, smtp_port, smtp_host, smtp_encryption, active,
                                   smtp_authentication, sequence)
        VALUES ('neutralization - disable emails', 1025, 'invalid', 'none', true, 'login', 10)
    """)
    env.invalidate_all()


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestCopyCatcher(MailProTestCase):
    """Where a copy's mail lands: the host's catcher, never the world.

    Cloudpepper writes `smtp_port = 1025` and no `smtp_server` into a copy's
    odoo.conf (MailHog on localhost), and Odoo's own neutralization leaves an
    active server on host `invalid`, which wins over odoo.conf. These tests
    stand in for the SMTP socket only: Odoo picks the server, opens the
    session and builds the message for real.
    """

    def setUp(self):
        super().setUp()
        neutralize(self.env)
        neutralize_servers(self.env)

    def _send(self, config=None):
        """Send one reply on the copy with odoo.conf saying `config`; hand
        back (host, port) of every SMTP session opened and the messages."""
        config = config or {}
        real_get = tools.config.get

        def config_get(key, default=None):
            return config[key] if key in config else real_get(key, default)

        opened, sent = [], []

        def smtp(host, port, *args, **kwargs):
            opened.append((host, port))
            session = MagicMock()
            session.send_message.side_effect = lambda msg, *a, **k: sent.append(msg)
            return session

        mail = self.env['mail.mail'].sudo().create({
            'subject': 'Re: A question',
            'body_html': '<p>An answer</p>',
            'email_to': 'customer@example.com',
            'author_id': self.salesperson.partner_id.id,
            'model': 'res.partner',
            'res_id': self.external_partner.id,
        })
        mail_server = type(self.env['ir.mail_server'])
        with ExitStack() as stack:
            if hasattr(mail_server, '_disable_send'):
                stack.enter_context(patch.object(mail_server, '_disable_send', return_value=False))
            else:
                stack.enter_context(patch.object(odoo.modules.module, 'current_test', False))
            stack.enter_context(patch.object(tools.config, 'get', side_effect=config_get))
            stack.enter_context(patch.object(base_mail_server.smtplib, 'SMTP', side_effect=smtp))
            send_and_capture(mail)
        return opened, sent

    def test_a_catcher_in_odoo_conf_gets_the_mail(self):
        """Cloudpepper's copy: the `invalid` row steps aside, MailHog gets
        the mail, and the From is still the mailbox."""
        opened, sent = self._send({'smtp_port': 1025})
        self.assertEqual(opened, [('localhost', 1025)])
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['From'], 'info@company.test')

    def test_no_catcher_keeps_failing_at_invalid(self):
        """A bare restore: odoo.conf names nothing, Odoo's row stays."""
        opened, sent = self._send({'smtp_port': 25})
        self.assertEqual(opened, [('invalid', 1025)])

    def test_a_relay_with_a_login_is_not_a_catcher(self):
        """A server that asks who you are delivers to the world."""
        opened, _sent = self._send({'smtp_port': 587, 'smtp_server': 'smtp.example.com',
                                    'smtp_user': 'odoo@example.com'})
        self.assertEqual(opened, [('invalid', 1025)])

    def test_a_server_the_admin_set_up_on_the_copy_wins(self):
        """A copy whose admin switched a real server on sends through it,
        even behind the `invalid` row in sequence, never through odoo.conf."""
        self.env['ir.mail_server'].sudo().create({
            'name': 'Staging catcher', 'smtp_host': 'mailpit.staging.test',
            'smtp_port': 1025, 'sequence': 20,
        })
        opened, sent = self._send({'smtp_port': 1025})
        self.assertEqual(opened, [('mailpit.staging.test', 1025)])
        self.assertEqual(sent[0]['From'], 'info@company.test')

    def test_outside_a_copy_send_odoos_choice_stands(self):
        """The row only steps aside inside `_send_on_staging`."""
        Server = self.env['ir.mail_server']
        real_get = tools.config.get
        with patch.object(tools.config, 'get', side_effect=lambda k, d=None: (
                1025 if k == 'smtp_port' else real_get(k, d))):
            server, _from = Server._find_mail_server('info@company.test')
            on_copy, _from = Server.with_context(**{ON_COPY: True})._find_mail_server(
                'info@company.test')
        self.assertEqual(server.smtp_host, 'invalid')
        self.assertFalse(on_copy)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestCopyIncoming(MailProTestCase):
    """Incoming on a copy: nothing is read, and nothing is written back.

    A dump that missed `data/neutralize.sql` still carries live credentials,
    so these put them back first: what holds is the flag, not their absence.
    """

    def setUp(self):
        super().setUp()
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
        self.accounts = {
            code: self.env['pan.mail.account'].sudo().create({
                'email': f'{code}-copy@company.test', 'provider': code,
                'refresh_token': 'a-live-refresh-token', 'access_token': 'a-live-token',
                'password': 'a-live-password',
            }) for code in PROVIDER_CLIENTS
        }
        self.mail = self.env['mail.mail'].sudo().create({
            'subject': 'Draft', 'body_html': '<p>x</p>', 'email_to': 'customer@example.com'})

    WRITES = {
        'set_seen': lambda c, a, m, mail: c.set_seen(a, m, ['ID-1'], seen=True),
        'set_flagged': lambda c, a, m, mail: c.set_flagged(a, m, ['ID-1'], flagged=True),
        'move_messages': lambda c, a, m, mail: c.move_messages(a, m, ['ID-1'], 'archive'),
        'delete_messages': lambda c, a, m, mail: c.delete_messages(a, m, ['ID-1']),
        'create_folder': lambda c, a, m, mail: c.create_folder(a, m, 'Copy'),
        'rename_folder': lambda c, a, m, mail: c.rename_folder(a, m, 'Copy', 'Renamed'),
        'delete_folder': lambda c, a, m, mail: c.delete_folder(a, m, 'Copy'),
        'save_draft': lambda c, a, m, mail: c.save_draft(mail, m, a),
        'update_draft': lambda c, a, m, mail: c.update_draft(mail, m, a, 'ID-1'),
        'send_draft': lambda c, a, m, mail: c.send_draft(a, m, 'ID-1'),
    }

    def test_no_client_writes_to_a_live_mailbox(self):
        """Mark read, flag, move, delete, folders, drafts: every write the
        contract has, on every provider, stops before the network."""
        for code in PROVIDER_CLIENTS:
            client = get_provider_client(self.env, code)
            for name, write in self.WRITES.items():
                with self.subTest(provider=code, write=name), ExitStack() as stack:
                    transports = Transports().watch(stack)
                    try:
                        write(client, self.accounts[code], self.shared_mailbox, self.mail)
                    except UserError:
                        pass
                    self.assertFalse(transports.calls, '%s reached %s' % (name, transports.calls))

    def test_the_inbox_does_not_mark_read_at_the_provider(self):
        """Odoo's read mark stays in Odoo: the push to the provider asks for
        working credentials first, and a copy has none it may use."""
        message = self.env['mail.message'].sudo().create({
            'model': 'res.partner', 'res_id': self.external_partner.id,
            'message_type': 'email', 'body': '<p>x</p>',
            'x_provider_message_id': 'ID-1', 'x_mailbox_id': self.shared_mailbox.id,
        })
        with ExitStack() as stack:
            transports = Transports().watch(stack)
            pushed = self.shared_mailbox.push_read_state(message, read=True)
        self.assertEqual(pushed, 0)
        self.assertFalse(transports.calls)

    def test_the_sync_reads_nothing(self):
        """Mailboxes switched back on, credentials back: the cron still
        returns before it opens any of them."""
        self.env['pan.mail.mailbox'].sudo().with_context(active_test=False).search(
            []).write({'active': True})
        Fetcher = type(self.env['pan.mail.fetcher'])
        with ExitStack() as stack:
            transports = Transports().watch(stack)
            process = stack.enter_context(patch.object(Fetcher, '_process_mailbox', autospec=True))
            self.env['pan.mail.fetcher']._cron_fetch_incoming_mail()
        process.assert_not_called()
        self.assertFalse(transports.calls)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestCopyMarker(MailProTestCase):
    """One line, on the settings page and in the Inbox. No switch."""

    def test_the_settings_page_says_it_on_a_copy_only(self):
        Settings = self.env['res.config.settings']
        self.assertFalse(Settings.create({}).x_is_copy)
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
        self.assertTrue(Settings.create({}).x_is_copy)

        # The card says it in its Pantalytics Account row, no line above it.
        arch = self.env.ref('pan_mail_pro.res_config_settings_view_form').arch
        self.assertNotIn('o_mailpro_copy_marker', arch)

    def test_the_first_onchange_fills_the_copy_fields(self):
        """The web client opens a form with one onchange over every field,
        and 18 computes only the fields that depend on something there (19
        and 20 compute the rest as well). The settings page's copy line and
        the composer's fixed Send From are both answered by that call."""
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
        # The call the web client makes: no values, every field of the form
        # in the spec. 18 gives each a default and recomputes what depends
        # on a field that had one, so the dependency has to be in the form.
        for model, field, trigger in (
                ('res.config.settings', 'x_is_copy', 'company_id'),
                ('mail.compose.message', 'x_on_test_instance', 'composition_mode')):
            with self.subTest(model=model):
                answer = self.env[model].onchange({}, [], {field: {}, trigger: {}})
                self.assertTrue(answer.get('value', {}).get(field),
                                f'{model}.{field} is not computed by the first onchange')

    def test_the_inbox_says_it_whatever_state_it_is_in(self):
        """Above the gate and the panes alike, read off the session."""
        with open(os.path.join(MODULE, 'static', 'src', 'xml', 'conversation_view.xml'),
                  encoding='utf-8') as handle:
            template = handle.read()
        marker = template.index(MARKER)
        self.assertIn('t-if="this.isCopy"', template[template.rindex('<div', 0, marker):marker])
        self.assertLess(marker, template.index('o_mailpro_gate'),
                        'the line has to come before the gate, or a copy that is not '
                        'connected never shows it')
        with open(os.path.join(MODULE, 'static', 'src', 'js', 'conversation_view',
                               'conversation_view.js'), encoding='utf-8') as handle:
            self.assertIn('session.pan_mail_copy', handle.read())


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestCopySession(HttpCase):
    """The Inbox reads the copy from the session, before its first paint."""

    def test_the_session_says_whether_this_is_a_copy(self):
        self.authenticate('admin', 'admin')
        info = self.make_jsonrpc_request('/web/session/get_session_info', {})
        self.assertIs(info['pan_mail_copy'], False)

        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', 'True')
        info = self.make_jsonrpc_request('/web/session/get_session_info', {})
        self.assertIs(info['pan_mail_copy'], True)
