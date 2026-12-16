# -*- coding: utf-8 -*-
"""A mail server that is away: the mail is kept and goes out once, later.

Microsoft's client did this and the SMTP one did not (explored 15 Dec): an
outage of five minutes failed the mail for good, and a server that accepted
the connection and then said nothing held the sender's screen for half a
minute per recipient. What may be tried again is only what cannot have been
delivered: a server never reached, or one that answered "not now" (4xx). A
connection lost after the mail was handed over stays a failure.
"""
import smtplib
import ssl
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger

from odoo.addons.pan_mail_pro.models.mail_provider_client import (
    ERROR_ACCESS_DENIED, ERROR_UNAVAILABLE, INTERACTIVE_TIMEOUT_SECONDS,
    get_provider_client, person_sends,
)
from odoo.addons.pan_mail_pro.models.providers.imap_smtp.imap_client import SMTP_TIMEOUT

from .test_imap_provider import IMAP_MODULE, FakeImap, FakeSmtp

LOGGERS = ('odoo.addons.pan_mail_pro.models.mail_mail', IMAP_MODULE)


class LosingSmtp(FakeSmtp):
    """Logs in, then answers the mail itself with `error`."""

    def __init__(self, error):
        super().__init__()
        self.error = error

    def send_message(self, msg, from_addr=None, to_addrs=None):
        raise self.error


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSmtpOutage(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        cls.client = get_provider_client(cls.env, 'imap')
        cls.user = cls.env['res.users'].create({
            'name': 'Anna', 'login': 'anna@test.local', 'email': 'anna@test.local'})
        cls.account = cls.env['pan.mail.account'].create({
            'email': 'anna@company.test', 'provider': 'imap', 'user_id': cls.user.id,
            'imap_host': 'imap.test', 'smtp_host': 'smtp.test', 'password': 'hunter2'})
        cls.mailbox = cls.env['pan.mail.mailbox'].create({
            'email': 'anna@company.test', 'provider': 'imap', 'owner_user_id': cls.user.id})

    def _mail(self, subject='Offerte'):
        return self.env['mail.mail'].create({
            'subject': subject, 'body_html': '<p>x</p>', 'email_to': 'klant@customer.test',
            'author_id': self.user.partner_id.id, 'auto_delete': False})

    def _smtp(self, **kwargs):
        return patch(f'{IMAP_MODULE}.smtplib.SMTP_SSL', **kwargs)

    def _imap(self):
        return patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', side_effect=lambda *a, **k: FakeImap())

    def _result(self, **kwargs):
        with self._smtp(**kwargs), self._imap(), mute_logger(*LOGGERS):
            return self.client.send_message(self._mail(), self.mailbox, self.account)

    # ------------------------------------------------------------ the client

    def test_a_server_that_cannot_be_reached_is_unavailable(self):
        for error in (ConnectionRefusedError(61, 'Connection refused'), TimeoutError('timed out'),
                      smtplib.SMTPServerDisconnected('Connection unexpectedly closed'),
                      smtplib.SMTPConnectError(421, b'Service not available'),
                      smtplib.SMTPAuthenticationError(454, b'Temporary authentication failure')):
            with self.subTest(error=error):
                result = self._result(side_effect=error)
                self.assertEqual(result['error_code'], ERROR_UNAVAILABLE)
                self.assertTrue(result['unreachable'])

    def test_what_a_person_has_to_fix_fails_at_once(self):
        for error in (smtplib.SMTPAuthenticationError(535, b'Bad login'),
                      ssl.SSLCertVerificationError('certificate has expired')):
            with self.subTest(error=error):
                result = self._result(side_effect=error)
                self.assertFalse(result['success'])
                self.assertNotEqual(result['error_code'], ERROR_UNAVAILABLE)

    def test_a_connection_lost_after_the_handover_is_never_unavailable(self):
        """The server may have taken the mail: a second try is a second mail."""
        for error in (smtplib.SMTPServerDisconnected('Connection unexpectedly closed: timed out'),
                      TimeoutError('timed out'), ConnectionResetError(54, 'reset by peer')):
            with self.subTest(error=error):
                result = self._result(return_value=LosingSmtp(error))
                self.assertFalse(result['success'])
                self.assertIs(result['not_sent'], False)
                self.assertNotEqual(result['error_code'], ERROR_UNAVAILABLE)

    def test_the_servers_own_answer_decides(self):
        """4xx is SMTP's "try again later", 5xx its no."""
        to = 'klant@customer.test'
        for error, expected in (
                (smtplib.SMTPSenderRefused(451, b'try later', 'anna@company.test'),
                 ERROR_UNAVAILABLE),
                (smtplib.SMTPSenderRefused(553, b'not yours', 'anna@company.test'),
                 ERROR_ACCESS_DENIED),
                (smtplib.SMTPRecipientsRefused({to: (450, b'greylisted')}), ERROR_UNAVAILABLE),
                (smtplib.SMTPRecipientsRefused({to: (550, b'no such user')}), None),
                (smtplib.SMTPDataError(452, b'insufficient storage'), ERROR_UNAVAILABLE),
                (smtplib.SMTPDataError(554, b'spam'), None)):
            with self.subTest(error=error):
                result = self._result(return_value=LosingSmtp(error))
                self.assertEqual(result['error_code'], expected)
                if expected is None:
                    self.assertTrue(result['not_sent'], 'refused in so many words')

    def test_reaching_the_server_is_short_while_a_person_waits(self):
        with self._smtp(side_effect=TimeoutError('timed out')) as smtp, mute_logger(*LOGGERS):
            with person_sends():
                self.client.send_message(self._mail(), self.mailbox, self.account)
            self.client.send_message(self._mail(), self.mailbox, self.account)
        self.assertEqual([call.kwargs['timeout'] for call in smtp.call_args_list],
                         [INTERACTIVE_TIMEOUT_SECONDS, SMTP_TIMEOUT])

    # -------------------------------------------------------------- the mail

    def test_the_mail_is_kept_and_goes_out_once(self):
        mail = self._mail()
        with self._smtp(side_effect=TimeoutError('timed out')), mute_logger(*LOGGERS):
            mail.send()
        self.assertEqual(mail.state, 'outgoing')
        self.assertGreater(mail.scheduled_date, fields.Datetime.now() + timedelta(minutes=4))
        mail.scheduled_date = fields.Datetime.now() - timedelta(minutes=1)
        smtp = FakeSmtp()
        with self._smtp(return_value=smtp), self._imap():
            self.env['mail.mail'].process_email_queue(mail.ids)
            self.env['mail.mail'].process_email_queue(mail.ids)
        self.assertEqual(mail.state, 'sent')
        self.assertEqual(len(smtp.sent), 1)

    def test_a_batch_knocks_once_on_a_server_that_is_away(self):
        """Three recipients were three half minutes (91 seconds on screen)."""
        mails = self._mail('A') | self._mail('B') | self._mail('C')
        Error = self.env['pan.mail.error']
        domain = [('code', '=', 'outgoing.provider_unavailable')]
        before = Error.search_count(domain)
        with self._smtp(side_effect=TimeoutError('timed out')) as smtp, mute_logger(*LOGGERS):
            mails.send()
        self.assertEqual(smtp.call_count, 1)
        self.assertEqual(set(mails.mapped('state')), {'outgoing'})
        self.assertTrue(all(mails.mapped('scheduled_date')))
        self.assertEqual(Error.search_count(domain), before + 1, 'one outage, one issue')

    def test_the_queue_runs_when_the_mail_is_due(self):
        """Odoo's queue runs once an hour, and the wait is five minutes."""
        cron = self.env.ref('mail.ir_cron_mail_scheduler_action')
        Trigger = self.env['ir.cron.trigger'].sudo()
        before = Trigger.search([('cron_id', '=', cron.id)])
        mail = self._mail()
        with self._smtp(side_effect=TimeoutError('timed out')), mute_logger(*LOGGERS):
            mail.send()
        trigger = Trigger.search([('cron_id', '=', cron.id)]) - before
        self.assertEqual(len(trigger), 1)
        self.assertGreaterEqual(trigger.call_at, mail.scheduled_date)
        self.assertLess(trigger.call_at, mail.scheduled_date + timedelta(minutes=2))
