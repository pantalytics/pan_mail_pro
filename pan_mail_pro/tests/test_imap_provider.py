# -*- coding: utf-8 -*-
"""IMAP/SMTP client: credentials, dispatch, sending, and IMAP normalization.

`imap.smtp.client` is the third implementation of the `mail.provider.client`
contract and the first without OAuth, so most of what is asserted here is that
it behaves like the other two where the contract says it must, and differs only
where the protocols genuinely do: credentials are a password, a message id is a
folder-scoped UID, and a thread key is the References root.

imaplib and smtplib are faked at the class boundary — no sockets, no server.
"""
import imaplib
import re
from datetime import datetime
from email import message_from_bytes, policy
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_mail_pro.models.mail_provider_client import (
    FOLDER_INBOX,
    FOLDER_SENT,
    ThrottledError,
    get_provider_client,
)

from odoo.addons.pan_mail_pro.models.providers.imap_smtp.imap_client import (
    SMTP_TIMEOUT as IMAP_SMTP_TIMEOUT,
)
from .common import MailProTestCase

IMAP_MODULE = 'odoo.addons.pan_mail_pro.models.providers.imap_smtp.imap_client'

# Reads the UID out of a FETCH metadata line so the fake can serve exactly the
# messages that were asked for.
_UID_IN_META = re.compile(rb'\bUID (\d+)')


class FakeImap:
    """Just enough IMAP4 to answer the calls the client makes."""

    def __init__(self, uids=(), fetch=None, folders=None, uidvalidity=b'42',
                 internaldates=None):
        self.uids = list(uids)
        self.fetch_data = fetch or []
        # {uid: INTERNALDATE} answered to the metadata-only probe the client
        # uses to narrow a widened SEARCH SINCE window. See `_dates_for`.
        self.internaldates = internaldates or {}
        self.folders = folders or [b'(\\HasNoChildren \\Sent) "." "Sent Items"']
        self.uidvalidity = uidvalidity
        self.selected = None
        self.readonly = None
        self.searched = None
        self.appended = []
        self.logged_out = False

    # -- connection ------------------------------------------------------- #
    def login(self, user, password):
        self.credentials = (user, password)
        return ('OK', [b'Logged in'])

    def logout(self):
        self.logged_out = True
        return ('BYE', [b''])

    # -- folders ---------------------------------------------------------- #
    def list(self, *args, **kwargs):
        return ('OK', self.folders)

    def select(self, name, readonly=False):
        self.selected = name
        self.readonly = readonly
        return ('OK', [b'1'])

    def response(self, key):
        return (key, [self.uidvalidity])

    # -- messages --------------------------------------------------------- #
    def uid(self, command, *args):
        if command == 'SEARCH':
            self.searched = args
            return ('OK', [b' '.join(self.uids)])
        if command == 'FETCH':
            requested = args[0]
            if isinstance(requested, str):
                requested = requested.encode()
            asked = set(requested.split(b','))
            if 'BODY' not in args[-1]:
                # The date probe. A metadata-only FETCH has no literal, so the
                # server answers with bare lines rather than (meta, body) pairs.
                self.probed = args
                return ('OK', [
                    b'1 (UID %s INTERNALDATE "%s")' % (uid, self.internaldates[uid])
                    for uid in requested.split(b',') if uid in self.internaldates
                ])
            self.fetched = args
            # Honour the UID set that was asked for. A fake that answers with
            # everything regardless lets a test about *which* messages come
            # back pass on code that picked the wrong ones.
            served = []
            for entry in self.fetch_data:
                if not isinstance(entry, tuple):
                    served.append(entry)
                    continue
                found = _UID_IN_META.search(entry[0])
                if found and found.group(1) in asked:
                    served.append(entry)
            return ('OK', served)
        raise AssertionError(f'unexpected IMAP command {command}')

    def append(self, folder, flags, date_time, message):
        self.appended.append((folder, flags, message))
        return ('OK', [b'Appended'])


class FakeSmtp:
    def __init__(self):
        self.sent = []
        self.quit_called = False

    def login(self, user, password):
        self.credentials = (user, password)

    def send_message(self, msg, from_addr=None, to_addrs=None):
        self.sent.append({'msg': msg, 'from': from_addr, 'to': to_addrs})

    def quit(self):
        self.quit_called = True


def imap_fetch_item(raw, uid=b'7', flags='\\Seen',
                    internaldate='12-May-2026 10:00:00 +0200'):
    """One imaplib FETCH response entry: (metadata line, literal)."""
    meta = b'1 (UID %s FLAGS (%s) INTERNALDATE "%s" BODY[] {%d}' % (
        uid, flags.encode(), internaldate.encode(), len(raw))
    return [(meta, raw), b')']


def run_fetch_cron(env):
    """The fetch cron past the setup and license gates, which are not what
    these tests are about."""
    with patch.object(type(env['pan.mail.setup']), 'is_ready', return_value=True), \
            patch.object(type(env['pan.mail.license']), 'sync_allowed', return_value=True), \
            patch.object(type(env['pan.mail.license']), 'incoming_paused', return_value=False):
        env['pan.mail.fetcher']._cron_fetch_incoming_mail()


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestImapProvider(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Account = cls.env['pan.mail.account']
        cls.client = get_provider_client(cls.env, 'imap')
        cls.user = cls.env['res.users'].create({
            'name': 'IMAP User', 'login': 'imap_user@test.local',
            'email': 'imap_user@test.local',
        })
        # Incoming sync is gated on internal domains being declared. A domain
        # nothing in this fixture uses, so the gate opens without turning any
        # fixture address internal.
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])

    def _imap_account(self, email='info@company.test', **vals):
        base = {
            'email': email, 'provider': 'imap', 'user_id': False,
            'imap_host': 'imap.soverin.net', 'imap_port': 993, 'imap_security': 'ssl',
            'smtp_host': 'smtp.soverin.net', 'smtp_port': 465, 'smtp_security': 'ssl',
            'password': 'hunter2',
        }
        base.update(vals)
        return self.Account.create(base)

    def _mailbox(self, email='info@company.test', **vals):
        base = {'email': email, 'provider': 'imap'}
        base.update(vals)
        return self.env['pan.mail.mailbox'].create(base)

    # ------------------------------------------------------------------ #
    # Dispatch and capabilities
    # ------------------------------------------------------------------ #
    def test_imap_mailbox_dispatches_to_the_imap_client(self):
        mailbox = self._mailbox()
        self.assertEqual(mailbox._get_client()._name, 'imap.smtp.client')
        self.assertEqual(mailbox._get_client().provider_code(), 'imap')

    def test_imap_services_every_mailbox_type_but_lends_no_token(self):
        # An address is a login: there is no send-as to borrow and nothing to
        # delegate, so a shared mailbox is its own account.
        self.assertEqual(set(self.client.supported_mailbox_types),
                         {'personal', 'shared'})
        self.assertFalse(self.client.supports_shared_mailbox)

    def test_shared_imap_mailbox_needs_no_owner(self):
        """The constraint that demands an owner is Microsoft's SendAs model.
        Requiring one here would make the mailbox unconfigurable."""
        self.env['pan.mail.mailbox'].create({
            'email': 'notifications@company.test',
            'is_notification_mailbox': True, 'provider': 'imap',
            'owner_user_id': self.user.id,
        })
        mailbox = self._mailbox(sync_level='contacts')
        self.assertFalse(mailbox.owner_user_id)

    # ------------------------------------------------------------------ #
    # Credentials
    # ------------------------------------------------------------------ #
    def test_connected_means_password_not_refresh_token(self):
        """The OAuth definition of "connected" would report every IMAP account
        as dead, which is exactly the bug `account_is_connected` prevents."""
        account = self._imap_account()
        self.assertTrue(account.connected)
        self.assertFalse(account.refresh_token_encrypted)

        account.password = False
        self.assertFalse(account.connected)

    def test_connected_requires_both_halves(self):
        account = self._imap_account(smtp_host=False)
        self.assertFalse(account.connected)
        account.smtp_host = 'smtp.soverin.net'
        self.assertTrue(account.connected)

    def test_password_is_encrypted_at_rest(self):
        account = self._imap_account()
        self.assertTrue(account.password_encrypted)
        self.assertNotIn('hunter2', account.password_encrypted)
        account.invalidate_recordset()
        self.assertEqual(account._get_password(), 'hunter2')
        self.assertFalse(account.password)

    def test_account_resolves_by_address_for_send_and_receive(self):
        account = self._imap_account()
        mailbox = self._mailbox()
        self.assertEqual(mailbox._get_client().resolve_receiving_account(mailbox), account)
        # The author is irrelevant on SMTP — no send-as to lend a token to.
        self.assertEqual(
            mailbox._get_client().resolve_sending_account(mailbox, author_user=self.user),
            account)

    def test_the_owners_login_serves_no_other_address(self):
        """A login opens its own inbox. The owner of info@ signed in as
        themselves is not signed in as info@: not to read, not to send, and
        every screen says so."""
        self._imap_account(email='imap_user@test.local', user_id=self.user.id)
        mailbox = self._mailbox(owner_user_id=self.user.id)
        client = mailbox._get_client()
        self.assertFalse(client.resolve_receiving_account(mailbox))
        self.assertFalse(client.resolve_sending_account(mailbox, author_user=self.user))
        self.assertFalse(mailbox._has_working_credentials())
        self.assertEqual(mailbox.sign_in_problem, 'Not Signed In')
        self.assertEqual(mailbox.health_status, 'error')
        self.assertFalse(mailbox._verify_access(), 'nothing to ask with')
        with patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL') as dialled:
            run_fetch_cron(self.env)
        dialled.assert_not_called()

        # Entering the address's own login signs it in. The new account is
        # not filed under the owner, who already has one.
        action = mailbox.action_open_account()
        self.assertFalse(action['context']['default_user_id'])
        account = self._imap_account()
        self.assertEqual(client.resolve_receiving_account(mailbox), account)

    def test_a_login_filed_under_the_owner_serves_the_address_it_logs_in_as(self):
        account = self._imap_account(
            email='imap_user@test.local', user_id=self.user.id, username='info@company.test')
        mailbox = self._mailbox(owner_user_id=self.user.id)
        self.assertEqual(mailbox._get_client().resolve_receiving_account(mailbox), account)

    def test_a_connected_imap_account_makes_a_selectable_owner(self):
        """The owner dropdowns filter on the provider-neutral flag; a per-provider
        one would hide a user whose only account is IMAP."""
        self.assertFalse(self.user.x_pan_mail_connected)
        self._imap_account(email='imap_user@test.local', user_id=self.user.id)
        self.assertTrue(self.user.x_pan_mail_connected)
        self.assertFalse(self.env['pan.mail.account']._for_user(self.user, 'outlook'))

    def test_entering_credentials_makes_the_mailbox_syncable(self):
        """A service account is found by address, so no field path leads to it.

        This was a stored compute that needed invalidating by hand from the
        account's write; the cron asks _has_working_credentials() when it needs
        the answer instead, so there is nothing left to keep in sync.
        """
        self.env['pan.mail.mailbox'].create({
            'email': 'notifications@company.test',
            'is_notification_mailbox': True, 'provider': 'imap',
            'owner_user_id': self.user.id,
        })
        mailbox = self._mailbox(sync_level='everyone')
        self.assertFalse(mailbox._has_working_credentials())

        self._imap_account()
        self.assertTrue(mailbox._has_working_credentials())

    # ------------------------------------------------------------------ #
    # No OAuth
    # ------------------------------------------------------------------ #
    def test_oauth_methods_refuse_in_the_contracts_terms(self):
        account = self._imap_account()
        for call in (
            lambda: self.client.get_authorization_url('https://odoo.test/cb'),
            lambda: self.client._exchange_code_for_tokens('code', 'https://odoo.test/cb'),
            lambda: self.client.refresh_access_token(account),
            lambda: self.client.get_valid_token(account),
        ):
            with self.assertRaises(UserError):
                call()

    # ------------------------------------------------------------------ #
    # Sending
    # ------------------------------------------------------------------ #
    def _patch_smtp(self, smtp):
        return patch(f'{IMAP_MODULE}.smtplib.SMTP_SSL', return_value=smtp)

    def _patch_imap(self, imap):
        return patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', return_value=imap)

    def test_send_builds_the_message_and_files_a_copy_in_sent(self):
        account, mailbox = self._imap_account(), self._mailbox()
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'body_html': '<p>Hi there</p>',
            'email_to': 'customer@example.com',
        })
        smtp, imap = FakeSmtp(), FakeImap()
        with self._patch_smtp(smtp), self._patch_imap(imap):
            result = self.client.send_message(mail, mailbox, account)

        self.assertTrue(result['success'])
        self.assertIn('@company.test>', result['message_id'])
        sent = smtp.sent[0]
        self.assertEqual(sent['from'], 'info@company.test')
        self.assertEqual(sent['to'], ['customer@example.com'])
        self.assertEqual(sent['msg']['Subject'], 'Hello')
        self.assertEqual(sent['msg']['Message-ID'], result['message_id'])
        self.assertIn('Hi there', sent['msg'].get_body(('html',)).get_content())

        # SMTP files nothing by itself; the copy in Sent is ours to APPEND.
        self.assertTrue(imap.appended)
        folder, flags, raw = imap.appended[0]
        self.assertEqual(folder, '"Sent Items"')  # from the server's \Sent flag
        self.assertIn(b'Hi there', raw)

    def test_sent_copy_is_not_duplicated_when_the_host_already_filed_one(self):
        """Some hosts file their own copy on SMTP submission. The probe on
        Message-ID makes the APPEND conditional, so those hosts get one copy
        and the rest (Soverin included) still get theirs."""
        account, mailbox = self._imap_account(), self._mailbox()
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'body_html': '<p>Hi</p>',
            'email_to': 'customer@example.com',
        })
        # The fake answers every SEARCH with its uids: a non-empty answer to
        # the Message-ID probe reads as "the host already filed this".
        smtp, imap = FakeSmtp(), FakeImap(uids=(b'9',))
        with self._patch_smtp(smtp), self._patch_imap(imap):
            result = self.client.send_message(mail, mailbox, account)

        self.assertTrue(result['success'])
        self.assertTrue(smtp.sent)
        self.assertEqual(imap.appended, [])
        # The probe asked the right question in the right folder.
        self.assertIn('Message-ID', imap.searched)
        self.assertEqual(imap.selected, '"Sent Items"')
        self.assertTrue(imap.readonly)

    def test_a_failed_probe_still_files_the_copy(self):
        """A duplicate in Sent beats no copy at all — the probe is an
        optimisation, never a gate."""

        class ProbelessImap(FakeImap):
            def select(self, name, readonly=False):
                raise imaplib.IMAP4.error('SELECT refused')

        account, mailbox = self._imap_account(), self._mailbox()
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'body_html': '<p>Hi</p>',
            'email_to': 'customer@example.com',
        })
        imap = ProbelessImap()
        with self._patch_smtp(FakeSmtp()), self._patch_imap(imap):
            result = self.client.send_message(mail, mailbox, account)

        self.assertTrue(result['success'])
        self.assertTrue(imap.appended)

    def test_oversize_mail_is_refused_before_data(self):
        """RFC 1870: the server names its limit in the EHLO reply, so a mail
        that cannot fit is refused before the upload, with a reason the sender
        can act on — not after it, with the server's."""
        account, mailbox = self._imap_account(), self._mailbox()
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'body_html': '<p>' + 'x' * 2048 + '</p>',
            'email_to': 'customer@example.com',
        })
        smtp, imap = FakeSmtp(), FakeImap()
        smtp.esmtp_features = {'size': '1024'}
        with self._patch_smtp(smtp), self._patch_imap(imap):
            result = self.client.send_message(mail, mailbox, account)

        self.assertFalse(result['success'])
        self.assertIn('MB', result['error'])
        self.assertEqual(smtp.sent, [])
        self.assertEqual(imap.appended, [])

    def test_a_server_advertising_no_limit_is_left_alone(self):
        account, mailbox = self._imap_account(), self._mailbox()
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'body_html': '<p>Hi</p>',
            'email_to': 'customer@example.com',
        })
        smtp = FakeSmtp()  # no esmtp_features at all
        with self._patch_smtp(smtp), self._patch_imap(FakeImap()):
            result = self.client.send_message(mail, mailbox, account)
        self.assertTrue(result['success'])

    def test_smtp_timeout_scales_with_the_payload(self):
        """A flat timeout silently demands a fast uplink for a large
        attachment; the scaled one makes a slow send a working send."""
        flat = self.client._smtp_timeout(0)
        scaled = self.client._smtp_timeout(25 * 1024 * 1024)
        self.assertEqual(flat, IMAP_SMTP_TIMEOUT)
        self.assertGreaterEqual(scaled, flat + 500)

    def test_send_sets_the_odoo_loop_guard_headers(self):
        account, mailbox = self._imap_account(), self._mailbox()
        partner = self.env['res.partner'].create({'name': 'C', 'email': 'c@example.com'})
        mail = self.env['mail.mail'].create({
            'subject': 'x', 'body_html': '<p>x</p>', 'email_to': 'c@example.com',
            'model': 'res.partner', 'res_id': partner.id,
        })
        smtp = FakeSmtp()
        with self._patch_smtp(smtp), self._patch_imap(FakeImap()):
            self.client.send_message(mail, mailbox, account)

        msg = smtp.sent[0]['msg']
        self.assertEqual(msg['X-Odoo-Model'], 'res.partner')
        self.assertEqual(msg['X-Odoo-Record-Id'], str(partner.id))
        self.assertEqual(msg['X-Odoo-Mail-Id'], str(mail.id))

    def test_send_puts_cc_on_the_envelope(self):
        """A Cc recipient only receives the mail if it is in the envelope; the
        header alone delivers to nobody."""
        account, mailbox = self._imap_account(), self._mailbox()
        partner = self.env['res.partner'].create({'name': 'One', 'email': 'one@example.com'})
        mail = self.env['mail.mail'].create({
            'subject': 'x', 'body_html': '<p>x</p>',
            'recipient_ids': [(6, 0, [partner.id])], 'email_cc': 'boss@example.com',
        })
        smtp = FakeSmtp()
        with self._patch_smtp(smtp), self._patch_imap(FakeImap()):
            self.client.send_message(mail, mailbox, account)

        self.assertEqual(sorted(smtp.sent[0]['to']),
                         ['boss@example.com', 'one@example.com'])
        self.assertIn('boss@example.com', smtp.sent[0]['msg']['Cc'])

    def test_send_without_recipients_is_a_no_recipients_error(self):
        account, mailbox = self._imap_account(), self._mailbox()
        mail = self.env['mail.mail'].create({'subject': 'x', 'body_html': '<p>x</p>'})
        with patch(f'{IMAP_MODULE}.smtplib.SMTP_SSL') as smtp_ssl:
            result = self.client.send_message(mail, mailbox, account)
            smtp_ssl.assert_not_called()  # never open a socket without a recipient
        self.assertFalse(result['success'])
        self.assertEqual(result['error_code'], 'no_recipients')

    def test_a_failing_sent_copy_does_not_fail_the_send(self):
        """The mail is already delivered; failing to file a copy is not a send
        failure and must not be reported as one. It is recorded, though: a
        Sent folder with holes is the admin's to hear about, not a user's to
        notice."""
        account, mailbox = self._imap_account(), self._mailbox()
        mail = self.env['mail.mail'].create({
            'subject': 'x', 'body_html': '<p>x</p>', 'email_to': 'c@example.com'})
        with self._patch_smtp(FakeSmtp()), \
                patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', side_effect=OSError('imap down')):
            result = self.client.send_message(mail, mailbox, account)
        self.assertTrue(result['success'])
        row = self.env['pan.mail.error'].search(
            [('code', '=', 'outgoing.sent_copy_failed')], limit=1)
        self.assertTrue(row)
        self.assertEqual(row.level, 'warning')
        self.assertEqual(row.account_id, account)
        self.assertIn('imap down', row.message)

    def test_a_refused_append_names_the_folder_it_tried(self):
        """'Sent' is the last-resort name and the server may not have it
        (GreenMail has no \\Sent flag and no Sent folder until something
        creates one). When the APPEND is refused the warning says which
        folder was tried, which is the one thing the admin needs to fix it."""
        account, mailbox = self._imap_account(), self._mailbox()
        mail = self.env['mail.mail'].create({
            'subject': 'x', 'body_html': '<p>x</p>', 'email_to': 'c@example.com'})

        class RefusingImap(FakeImap):
            def append(self, folder, flags, date_time, message):
                raise imaplib.IMAP4.error('APPEND command error: BAD [TRYCREATE]')

        imap = RefusingImap(folders=[b'(\\HasNoChildren) "." "INBOX"'])
        with self._patch_smtp(FakeSmtp()), self._patch_imap(imap), \
                self.assertLogs(IMAP_MODULE, 'WARNING') as logs:
            result = self.client.send_message(mail, mailbox, account)

        self.assertTrue(result['success'])
        self.assertTrue(any("folder 'Sent'" in line for line in logs.output), logs.output)
        row = self.env['pan.mail.error'].search(
            [('code', '=', 'outgoing.sent_copy_failed')], limit=1)
        self.assertEqual(row.account_id, account)
        self.assertIn('TRYCREATE', row.message)

    def test_a_no_to_the_append_is_a_failure_too(self):
        """imaplib returns a NO, it does not raise it: the copy was missing
        and nothing said so. The mail itself left and stays sent, and the
        issue closes with the next copy that is filed, not with the send."""
        account, mailbox = self._imap_account(), self._mailbox()

        class NoImap(FakeImap):
            def append(self, folder, flags, date_time, message):
                return ('NO', [b'[TRYCREATE] No such mailbox'])

        def send(imap):
            mail = self.env['mail.mail'].create({
                'subject': 'x', 'body_html': '<p>x</p>', 'email_to': 'c@example.com'})
            with self._patch_smtp(FakeSmtp()), self._patch_imap(imap):
                result = self.client.send_message(mail, mailbox, account)
            self.assertTrue(result['success'])
            return self.env['pan.mail.error'].search(
                [('code', '=', 'outgoing.sent_copy_failed')], limit=1)

        row = send(NoImap())
        self.assertIn('TRYCREATE', row.message)
        self.assertEqual((row.level, row.mailbox_id, row.fix_key, row.fix_label),
                         ('warning', mailbox, 'sent_folder', 'Set Sent Folder'))
        self.assertEqual(row.action_fix()['res_id'], account.id)
        self.env['pan.mail.error']._resolve(mailbox, ('outgoing',))
        self.assertEqual(row.state, 'open')
        self.assertEqual(send(FakeImap()).state, 'resolved')

    def test_smtp_failure_is_reported_not_raised(self):
        import smtplib
        account, mailbox = self._imap_account(), self._mailbox()
        mail = self.env['mail.mail'].create({
            'subject': 'x', 'body_html': '<p>x</p>', 'email_to': 'c@example.com'})
        with patch(f'{IMAP_MODULE}.smtplib.SMTP_SSL',
                   side_effect=smtplib.SMTPAuthenticationError(535, b'Bad login')):
            result = self.client.send_message(mail, mailbox, account)
        self.assertFalse(result['success'])
        self.assertIn('Bad login', result['error'])

    def test_a_reply_keeps_the_threads_key(self):
        """MIME has no thread id, so the References root stands in — the sent
        reply and the message it answers share one key."""
        account, mailbox = self._imap_account(), self._mailbox()
        mail = self.env['mail.mail'].create({
            'subject': 'Re: x', 'body_html': '<p>x</p>', 'email_to': 'c@example.com',
            'references': '<root@client.test> <parent@client.test>',
        })
        smtp = FakeSmtp()
        with self._patch_smtp(smtp), self._patch_imap(FakeImap()):
            result = self.client.send_message(mail, mailbox, account)

        self.assertEqual(result['thread_id'], '<root@client.test>')
        self.assertEqual(smtp.sent[0]['msg']['In-Reply-To'], '<parent@client.test>')

    # ------------------------------------------------------------------ #
    # Receiving
    # ------------------------------------------------------------------ #
    @staticmethod
    def _raw_email(subject='Quote request', html='<p>Hello</p>',
                   message_id='<abc@client.test>', extra_headers=None):
        headers = {
            'Message-ID': message_id,
            'Subject': subject,
            'From': 'Ann <ann@client.test>',
            'To': 'Sales <sales@company.test>',
            'Cc': 'bob@client.test, carl@client.test',
            'Date': 'Tue, 12 May 2026 12:00:00 +0200',
        }
        headers.update(extra_headers or {})
        lines = [f'{k}: {v}' for k, v in headers.items()]
        lines += ['MIME-Version: 1.0', 'Content-Type: text/html; charset="utf-8"', '']
        lines.append(html)
        return '\r\n'.join(lines).encode()

    def test_fetch_normalizes_and_sorts_oldest_first(self):
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(
            uids=[b'7', b'9'],
            fetch=imap_fetch_item(self._raw_email(), uid=b'7',
                                  internaldate='12-May-2026 10:00:00 +0200')
            + imap_fetch_item(self._raw_email(message_id='<later@client.test>'), uid=b'9',
                              internaldate='13-May-2026 09:00:00 +0000'),
        )
        with self._patch_imap(imap):
            messages = self.client.fetch_messages(account, mailbox, folder=FOLDER_INBOX)

        self.assertEqual([m['message_id'] for m in messages],
                         ['<abc@client.test>', '<later@client.test>'])
        first = messages[0]
        # INTERNALDATE is +0200 -> naive UTC, which is what the cursor compares.
        self.assertEqual(first['date'], datetime(2026, 5, 12, 8, 0, 0))
        self.assertEqual(first['subject'], 'Quote request')
        self.assertEqual(first['from'], {'name': 'Ann', 'email': 'ann@client.test'})
        self.assertEqual([c['email'] for c in first['cc']],
                         ['bob@client.test', 'carl@client.test'])
        self.assertTrue(first['body_is_html'])
        self.assertIn('Hello', first['body_html'])
        self.assertTrue(first['is_read'])
        # Selected read-only: syncing must never mark somebody's mail as read.
        self.assertTrue(imap.readonly)

    def test_a_busy_day_of_slack_does_not_empty_the_batch(self):
        """SEARCH SINCE is date-granular, so the window is asked a day wide.

        Cutting that window to `limit` before applying the real cutoff hands
        back a batch consisting only of the slack day — on a mailbox busier
        than `limit` messages a day, every one of them then fails the exact
        `>= since` test and the fetch comes back empty. An empty fetch reads as
        "caught up", so `_process_mailbox` jumps the cursor to now() and the
        mail in between is gone for good.
        """
        account, mailbox = self._imap_account(), self._mailbox()
        since = datetime(2026, 5, 12, 0, 0, 0)
        imap = FakeImap(
            # Three from the slack day, one genuinely after the cursor.
            uids=[b'1', b'2', b'3', b'9'],
            internaldates={
                b'1': b'11-May-2026 08:00:00 +0000',
                b'2': b'11-May-2026 09:00:00 +0000',
                b'3': b'11-May-2026 10:00:00 +0000',
                b'9': b'12-May-2026 09:00:00 +0000',
            },
            fetch=imap_fetch_item(self._raw_email(), uid=b'9',
                                  internaldate='12-May-2026 09:00:00 +0000'),
        )
        with self._patch_imap(imap):
            messages = self.client.fetch_messages(
                account, mailbox, folder=FOLDER_INBOX,
                since_datetime=since, limit=3)

        self.assertEqual(len(messages), 1, 'The slack day must not eat the batch')
        self.assertTrue(messages[0]['provider_message_id'].endswith(':9'))
        # And only the survivor is pulled in full — the point of probing first.
        self.assertEqual(imap.fetched[0], b'9')

    def test_the_first_nine_days_of_a_month_still_have_a_date(self):
        """RFC 3501 space-pads the day, so the 1st arrives as `" 1-May-..."`.

        Requiring a digit there made INTERNALDATE unreadable for roughly a
        third of the calendar — silently, because the caller just fell back to
        the header Date, and the cursor narrowing then had nothing to narrow
        with.
        """
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(
            uids=[b'7'],
            fetch=imap_fetch_item(self._raw_email(), uid=b'7',
                                  internaldate=' 1-May-2026 10:00:00 +0000'),
        )
        with self._patch_imap(imap):
            messages = self.client.fetch_messages(account, mailbox, folder=FOLDER_INBOX)

        self.assertEqual(messages[0]['date'], datetime(2026, 5, 1, 10, 0, 0))

    def test_a_padded_day_narrows_the_cursor_like_any_other(self):
        """The consequence of the above, at the place that depends on it."""
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(
            uids=[b'1', b'9'],
            internaldates={
                b'1': b' 3-May-2026 08:00:00 +0000',   # before the cursor
                b'9': b' 5-May-2026 09:00:00 +0000',   # after it
            },
            fetch=imap_fetch_item(self._raw_email(), uid=b'9',
                                  internaldate=' 5-May-2026 09:00:00 +0000'),
        )
        with self._patch_imap(imap):
            messages = self.client.fetch_messages(
                account, mailbox, folder=FOLDER_INBOX,
                since_datetime=datetime(2026, 5, 4, 0, 0, 0), limit=1)

        self.assertEqual(len(messages), 1)
        self.assertEqual(imap.fetched[0], b'9')

    def test_no_cursor_means_no_date_probe(self):
        """A first sync has nothing to narrow against, so it skips the probe."""
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(self._raw_email(), uid=b'7'))
        with self._patch_imap(imap):
            self.client.fetch_messages(account, mailbox, folder=FOLDER_INBOX)

        self.assertFalse(hasattr(imap, 'probed'))

    def test_fetch_reads_the_inbox_and_the_servers_own_sent_folder(self):
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(uids=[], fetch=[])
        with self._patch_imap(imap):
            self.client.fetch_messages(account, mailbox, folder=FOLDER_INBOX)
            self.assertEqual(imap.selected, '"INBOX"')
            self.client.fetch_messages(account, mailbox, folder=FOLDER_SENT)
            # Not hardcoded 'Sent': taken from the \Sent special-use flag.
            self.assertEqual(imap.selected, '"Sent Items"')

        account.imap_sent_folder = 'INBOX.Verzonden'
        with self._patch_imap(imap):
            self.client.fetch_messages(account, mailbox, folder=FOLDER_SENT)
        self.assertEqual(imap.selected, '"INBOX.Verzonden"')

    def test_a_sent_folder_under_inbox_is_found_without_the_flag(self):
        """Courier and some Dovecot namespace setups advertise no \\Sent and
        file sent mail in INBOX.Sent. The literal fallback `Sent` does not
        exist there, so the APPEND failed, the copy was lost, and the only
        trace was a warning in a log nobody reads."""
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(uids=[], fetch=[], folders=[
            b'(\\HasNoChildren) "." "INBOX"',
            b'(\\HasNoChildren) "." "INBOX.Sent"',
        ])
        with self._patch_imap(imap):
            self.client.fetch_messages(account, mailbox, folder=FOLDER_SENT)
        self.assertEqual(imap.selected, '"INBOX.Sent"')

    def test_the_special_use_flag_still_beats_a_folder_named_sent(self):
        """The flag is the server saying which folder it is. A name is a
        guess, so it is only consulted when there is no flag."""
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(uids=[], fetch=[], folders=[
            b'(\\HasNoChildren) "." "INBOX.Sent"',
            b'(\\HasNoChildren \\Sent) "." "Sent Items"',
        ])
        with self._patch_imap(imap):
            self.client.fetch_messages(account, mailbox, folder=FOLDER_SENT)
        self.assertEqual(imap.selected, '"Sent Items"')

    def test_a_server_with_no_sent_folder_at_all_falls_back(self):
        """Nothing is created on a guess: the literal name is the last word,
        and a failed APPEND must still not fail a delivered mail."""
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(uids=[], fetch=[], folders=[
            b'(\\HasNoChildren) "." "INBOX"',
        ])
        with self._patch_imap(imap):
            self.client.fetch_messages(account, mailbox, folder=FOLDER_SENT)
        self.assertEqual(imap.selected, '"Sent"')

    def test_headers_are_lowercased_for_the_loop_guard(self):
        account, mailbox = self._imap_account(), self._mailbox()
        raw = self._raw_email(extra_headers={
            'X-Odoo-Model': 'crm.lead', 'In-Reply-To': '<parent@x>'})
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(raw))
        with self._patch_imap(imap):
            message = self.client.fetch_messages(account, mailbox)[0]

        self.assertEqual(message['headers']['x-odoo-model'], 'crm.lead')
        self.assertEqual(message['headers']['in-reply-to'], '<parent@x>')

    def test_thread_key_is_the_references_root(self):
        account, mailbox = self._imap_account(), self._mailbox()
        raw = self._raw_email(extra_headers={
            'References': '<root@x> <parent@x>', 'In-Reply-To': '<parent@x>'})
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(raw))
        with self._patch_imap(imap):
            message = self.client.fetch_messages(account, mailbox)[0]
        self.assertEqual(message['thread_id'], '<root@x>')

        # A message that starts a thread is its own root.
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(self._raw_email()))
        with self._patch_imap(imap):
            message = self.client.fetch_messages(account, mailbox)[0]
        self.assertEqual(message['thread_id'], '<abc@client.test>')

    def test_message_reference_carries_folder_and_uidvalidity(self):
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(self._raw_email()))
        with self._patch_imap(imap):
            message = self.client.fetch_messages(account, mailbox)[0]
        self.assertEqual(message['provider_message_id'], 'inbox:42:7')

        with self._patch_imap(imap):
            full = self.client.get_message(account, mailbox, 'inbox:42:7')
        self.assertEqual(full['message_id'], '<abc@client.test>')

    def test_renumbered_folder_is_refused_rather_than_misread(self):
        """A UID means nothing once UIDVALIDITY changes; fetching whatever now
        sits at that number would import the wrong message."""
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(self._raw_email()),
                        uidvalidity=b'99')
        with self._patch_imap(imap), self.assertRaises(UserError):
            self.client.get_message(account, mailbox, 'inbox:42:7')

    def test_search_since_is_widened_and_then_filtered_exactly(self):
        """IMAP's SINCE is date-granular and server-local, so it is asked wide
        and narrowed here."""
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(
            uids=[b'7', b'9'],
            fetch=imap_fetch_item(self._raw_email(), uid=b'7',
                                  internaldate='12-May-2026 10:00:00 +0000')
            + imap_fetch_item(self._raw_email(message_id='<new@client.test>'), uid=b'9',
                              internaldate='14-May-2026 10:00:00 +0000'),
        )
        with self._patch_imap(imap):
            messages = self.client.fetch_messages(
                account, mailbox, since_datetime=datetime(2026, 5, 13, 0, 0, 0))

        self.assertIn('SINCE', imap.searched)
        self.assertIn('12-May-2026', imap.searched)  # a day of slack
        self.assertEqual([m['message_id'] for m in messages], ['<new@client.test>'])

    def test_backlog_is_walked_oldest_first(self):
        """Taking the newest N would step over everything older, and the caller's
        cursor would never come back for it."""
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(uids=[b'1', b'2', b'3'], fetch=[])
        with self._patch_imap(imap):
            self.client.fetch_messages(account, mailbox, limit=2)
        self.assertEqual(imap.fetched[0], b'1,2')

    def test_attachments_are_normalized_inline_and_regular(self):
        account, mailbox = self._imap_account(), self._mailbox()
        raw = self._attachment_raw()
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(raw))
        with self._patch_imap(imap):
            message = self.client.get_message(account, mailbox, 'inbox:42:7')
            attachments = self.client.get_message_attachments(
                account, mailbox, 'inbox:42:7')

        self.assertTrue(message['has_attachments'])
        by_name = {a['name']: a for a in attachments}
        self.assertEqual(by_name['logo.png']['content'], b'hello')
        self.assertTrue(by_name['logo.png']['is_inline'])
        self.assertEqual(by_name['logo.png']['content_id'], 'logo123')
        self.assertFalse(by_name['report.pdf']['is_inline'])

    @staticmethod
    def _attachment_raw(message_id=b'<att@client.test>'):
        """A multipart mail with an inline image and a regular file."""
        return (
            b'Message-ID: ' + message_id + b'\r\n'
            b'From: ann@client.test\r\n'
            b'To: sales@company.test\r\n'
            b'Subject: With files\r\n'
            b'MIME-Version: 1.0\r\n'
            b'Content-Type: multipart/mixed; boundary="B"\r\n'
            b'\r\n'
            b'--B\r\n'
            b'Content-Type: text/html; charset="utf-8"\r\n\r\n'
            b'<p>See <img src="cid:logo123"/></p>\r\n'
            b'--B\r\n'
            b'Content-Type: image/png\r\n'
            b'Content-Disposition: inline; filename="logo.png"\r\n'
            b'Content-ID: <logo123>\r\n'
            b'Content-Transfer-Encoding: base64\r\n\r\n'
            b'aGVsbG8=\r\n'
            b'--B\r\n'
            b'Content-Type: application/pdf\r\n'
            b'Content-Disposition: attachment; filename="report.pdf"\r\n'
            b'Content-Transfer-Encoding: base64\r\n\r\n'
            b'JVBERi0=\r\n'
            b'--B--\r\n'
        )

    def test_the_message_is_not_fetched_twice_for_its_files(self):
        """`BODY[]` is the whole message, files included. Handed the message
        it just fetched, the attachment read parses those bytes rather than
        dialling in a second time: one connection, one FETCH."""
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(self._attachment_raw()))
        with self._patch_imap(imap) as imap_ssl:
            message = self.client.get_message(account, mailbox, 'inbox:42:7')
            self.assertEqual(imap_ssl.call_count, 1)
            imap.fetched = None
            attachments = self.client.get_message_attachments(
                account, mailbox, 'inbox:42:7', full_message=message)
            self.assertEqual(imap_ssl.call_count, 1, 'the files came off the kept bytes')
            self.assertIsNone(imap.fetched, 'no second FETCH either')
        self.assertEqual(sorted(a['name'] for a in attachments), ['logo.png', 'report.pdf'])
        self.assertIsInstance(message['_source'], bytes)

        # A message that is not the one asked about is not trusted for it.
        with self._patch_imap(imap) as imap_ssl:
            self.client.get_message_attachments(
                account, mailbox, 'inbox:42:8', full_message=message)
            self.assertEqual(imap_ssl.call_count, 1)

    def test_attachment_failure_returns_empty_rather_than_raising(self):
        """The contract says an attachment failure must not sink the message.
        It also must not be silent: the mail is then in Odoo looking complete
        when it is not."""
        account, mailbox = self._imap_account(), self._mailbox()
        with patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', side_effect=OSError('imap down')):
            self.assertEqual(
                self.client.get_message_attachments(account, mailbox, 'inbox:42:7'), [])
        row = self.env['pan.mail.error'].search(
            [('code', '=', 'incoming.attachments_failed')], limit=1)
        self.assertTrue(row)
        self.assertEqual(row.level, 'warning')
        self.assertEqual(row.account_id, account)
        self.assertEqual(row.provider, 'imap')

    def test_a_throttle_during_the_attachment_fetch_is_not_an_attachment_failure(self):
        """The same rule as the other clients: a server asking the mailbox to
        wait is raised through, not recorded as a missing file, so the
        fetcher's mid-batch throttle handling sees it from every provider."""
        account, mailbox = self._imap_account(), self._mailbox()
        with patch.object(type(self.client), '_fetch_one',
                          side_effect=ThrottledError('asked to wait', 90)):
            with self.assertRaises(ThrottledError):
                self.client.get_message_attachments(account, mailbox, 'inbox:42:7')
        self.assertFalse(self.env['pan.mail.error'].search(
            [('code', '=', 'incoming.attachments_failed')], limit=1))

    def test_a_draft_with_two_recipients_is_sent_to_both(self):
        """The envelope used to be read with `parseaddr`, which answers
        ('', '') for a header holding two addresses -- so a draft addressed
        to two people was refused as having no recipients at all."""
        account, mailbox = self._imap_account(), self._mailbox()
        raw = (
            b'Message-ID: <draft@company.test>\r\n'
            b'From: info@company.test\r\n'
            b'To: Ann <ann@client.test>, bob@client.test\r\n'
            b'Cc: carl@client.test\r\n'
            b'Subject: Two of you\r\n'
            b'Date: Tue, 12 May 2026 12:00:00 +0200\r\n'
            b'MIME-Version: 1.0\r\n'
            b'Content-Type: text/plain; charset="utf-8"\r\n'
            b'\r\n'
            b'Hello both\r\n'
        )

        class DraftImap(FakeImap):
            def uid(self, command, *args):
                if command in ('STORE', 'EXPUNGE'):
                    return ('OK', [b'Done'])
                return super().uid(command, *args)

        smtp, imap = FakeSmtp(), DraftImap(uids=[b'7'], fetch=imap_fetch_item(raw))
        with self._patch_smtp(smtp), self._patch_imap(imap):
            result = self.client.send_draft(account, mailbox, 'drafts:42:7')

        self.assertTrue(result['success'], result['error'])
        self.assertEqual(sorted(smtp.sent[0]['to']),
                         ['ann@client.test', 'bob@client.test', 'carl@client.test'])
        self.assertEqual(result['message_id'], '<draft@company.test>')

    def test_a_mail_without_a_message_id_gets_the_same_one_every_run(self):
        """Dedup is on Message-ID and the fetch is inclusive on the cursor
        date, so a mail with no header was imported again on every run. The
        id minted for it is the folder, UIDVALIDITY and UID -- the triple the
        provider id already carries -- so the duplicate gate sees one id for
        one mail, run after run, and a real header is never second-guessed."""
        account, mailbox = self._imap_account(), self._mailbox()
        raw = (b'From: ann@client.test\r\nTo: sales@company.test\r\n'
               b'Subject: No id\r\nDate: Tue, 12 May 2026 12:00:00 +0200\r\n'
               b'Content-Type: text/plain\r\n\r\nHello\r\n')
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(raw, uid=b'7'))
        with self._patch_imap(imap):
            first = self.client.fetch_messages(account, mailbox, folder=FOLDER_INBOX)
            again = self.client.fetch_messages(account, mailbox, folder=FOLDER_INBOX)
            full = self.client.get_message(account, mailbox, 'inbox:42:7')

        self.assertEqual(first[0]['message_id'], '<inbox.42.7@pan-mail-pro.imap>')
        self.assertEqual(again[0]['message_id'], first[0]['message_id'])
        self.assertEqual(full['message_id'], first[0]['message_id'])
        # No References either, so the thread key is the minted id too.
        self.assertEqual(full['thread_id'], first[0]['message_id'])

        # A real header wins: the synthetic id is for the mail that has none.
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(self._raw_email(), uid=b'7'))
        with self._patch_imap(imap):
            real = self.client.fetch_messages(account, mailbox, folder=FOLDER_INBOX)
        self.assertEqual(real[0]['message_id'], '<abc@client.test>')

    def test_plain_text_mail_is_not_marked_html(self):
        account, mailbox = self._imap_account(), self._mailbox()
        raw = (b'Message-ID: <p@x>\r\nFrom: a@b.com\r\nTo: c@d.com\r\n'
               b'Subject: plain\r\nContent-Type: text/plain; charset="utf-8"\r\n\r\n'
               b'just text\r\n')
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(raw))
        with self._patch_imap(imap):
            message = self.client.fetch_messages(account, mailbox)[0]
        self.assertFalse(message['body_is_html'])
        self.assertIn('just text', message['body_html'])

    def test_unseen_message_is_reported_unread(self):
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(uids=[b'7'],
                        fetch=imap_fetch_item(self._raw_email(), flags='\\Recent'))
        with self._patch_imap(imap):
            message = self.client.fetch_messages(account, mailbox)[0]
        self.assertFalse(message['is_read'])
        self.assertFalse(message['is_flagged'])

    def test_flagged_message_is_reported_flagged(self):
        account, mailbox = self._imap_account(), self._mailbox()
        imap = FakeImap(uids=[b'7'], fetch=imap_fetch_item(
            self._raw_email(), flags='\\Seen \\Flagged'))
        with self._patch_imap(imap):
            message = self.client.fetch_messages(account, mailbox)[0]
        self.assertTrue(message['is_flagged'])

    # ------------------------------------------------------------------ #
    # Test connection
    # ------------------------------------------------------------------ #
    def test_test_connection_checks_both_halves(self):
        account = self._imap_account()
        with self._patch_imap(FakeImap()), self._patch_smtp(FakeSmtp()):
            result = self.client.test_connection(account)
        self.assertTrue(result['success'])
        self.assertEqual(result['email'], 'info@company.test')

        # A mailbox that reads but cannot send is broken, and says which half.
        import smtplib
        with self._patch_imap(FakeImap()), \
                patch(f'{IMAP_MODULE}.smtplib.SMTP_SSL',
                      side_effect=smtplib.SMTPAuthenticationError(535, b'Bad login')):
            result = self.client.test_connection(account)
        self.assertFalse(result['success'])
        self.assertTrue(re.match(r'Outgoing mail:', result['error']))
        self.assertIn('login or password', result['error'])
        self.assertNotIn('535', result['error'])

    def test_test_connection_says_what_went_wrong_in_plain_words(self):
        """The server's own text ("LOGIN failed", "-2 Name or service not
        known", "111 Connection refused") stays in the log."""
        import imaplib
        import socket
        account = self._imap_account()
        cases = (
            (imaplib.IMAP4.error(b'LOGIN failed. Invalid login/password'), 'login or password'),
            (socket.gaierror(-2, 'Name or service not known'), 'was not found'),
            (ConnectionRefusedError(111, 'Connection refused'), 'refused the connection'),
            (TimeoutError('timed out'), 'security setting'),
        )
        for error, words in cases:
            with patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', side_effect=error):
                result = self.client.test_connection(account)
            self.assertFalse(result['success'])
            self.assertTrue(result['error'].startswith('Incoming mail:'), result['error'])
            self.assertIn(words, result['error'])
            for raw in ('LOGIN failed', '-2', '111', 'timed out', 'IMAP'):
                self.assertNotIn(raw, result['error'])

    def test_incomplete_credentials_are_refused_before_dialling(self):
        account = self._imap_account(imap_host=False)
        with patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL') as imap_ssl:
            result = self.client.test_connection(account)
            imap_ssl.assert_not_called()
        self.assertFalse(result['success'])


class SessionImap(FakeImap):
    """FakeImap that counts what a sync run costs the server."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.selects = []

    def select(self, name, readonly=False):
        self.selects.append((name, readonly))
        return super().select(name, readonly)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestImapReceivingSession(MailProTestCase):
    """A mailbox run is one login, not one per read.

    Every contract call used to dial in on its own, so a message the fetcher
    kept cost a login for the listing, one for the body and one for its
    files. `receiving_session` keeps one connection for the run, with the
    folder it has open, and the run below -- two new messages, one with a
    file -- is what that costs now.
    """

    def setUp(self):
        super().setUp()
        self.client = get_provider_client(self.env, 'imap')
        self.env['pan.mail.account'].create({
            'email': 'imap_sync@company.test', 'provider': 'imap', 'user_id': False,
            'imap_host': 'imap.soverin.net', 'imap_port': 993, 'imap_security': 'ssl',
            'smtp_host': 'smtp.soverin.net', 'smtp_port': 465, 'smtp_security': 'ssl',
            'password': 'hunter2',
        })
        self.mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'imap_sync@company.test',
            'provider': 'imap',
            'sync_level': 'everyone',
            'last_sync_date': '2026-01-01 00:00:00',
        })

    def _messages_from(self, email):
        partner = self.env['res.partner'].search([('email', '=', email)])
        return self.env['mail.message'].search([
            ('model', '=', 'res.partner'), ('res_id', 'in', partner.ids),
            ('message_type', '=', 'email'),
        ])

    def test_a_run_is_one_login_and_one_select_per_folder(self):
        plain = TestImapProvider._raw_email(
            message_id='<one@client.test>', subject='First')
        with_file = TestImapProvider._attachment_raw(b'<two@client.test>')
        imap = SessionImap(
            uids=[b'7', b'8'],
            fetch=imap_fetch_item(plain, uid=b'7',
                                  internaldate='12-May-2026 10:00:00 +0200')
            + imap_fetch_item(with_file, uid=b'8',
                              internaldate='12-May-2026 11:00:00 +0200'),
        )
        with patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', return_value=imap) as imap_ssl:
            held = self.env['pan.mail.fetcher']._process_mailbox(self.mailbox)

        self.assertIsNone(held)
        self.assertEqual(imap_ssl.call_count, 1, 'one login for the whole run')
        self.assertTrue(imap.logged_out, 'and logged out when the run ended')
        # The listing, both bodies and the files were read off the inbox on
        # that one connection: one SELECT for it, one for the Sent folder
        # the sync level also reads, and nothing re-opened a folder it had.
        self.assertEqual(
            [name for name, _readonly in imap.selects],
            ['"INBOX"', '"Sent Items"'],
        )
        self.assertTrue(all(readonly for _name, readonly in imap.selects),
                        'a sync never opens a folder for writing')

        messages = self._messages_from('ann@client.test')
        self.assertEqual(sorted(messages.mapped('message_id')),
                         ['<one@client.test>', '<two@client.test>'])
        with_attachment = messages.filtered(lambda m: m.message_id == '<two@client.test>')
        self.assertIn('report.pdf', with_attachment.attachment_ids.mapped('name'))

    def _run_without_a_sent_folder(self, error=None):
        class NoSent(SessionImap):
            def select(self, name, readonly=False):
                super().select(name, readonly)
                if name != '"INBOX"':
                    if error:
                        raise error
                    return ('NO', [b'No such mailbox'])
                return ('OK', [b'1'])

        imap = NoSent(uids=[b'7'], folders=[b'(\\HasNoChildren) "." "INBOX"'],
                      fetch=imap_fetch_item(TestImapProvider._raw_email(
                          message_id='<only@client.test>'), uid=b'7'))
        with patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', return_value=imap):
            run_fetch_cron(self.env)

    def test_a_missing_sent_folder_does_not_stop_the_inbox(self):
        self.env['pan.mail.mailbox'].search([('id', '!=', self.mailbox.id)]).sync_enabled = False
        self.mailbox._write_sync_state({'last_sent_sync_date': datetime(2026, 1, 2)})
        self._run_without_a_sent_folder()

        self.assertEqual(self._messages_from('ann@client.test').message_id, '<only@client.test>')
        self.assertEqual(self.mailbox.last_sync_date, datetime(2026, 5, 12, 8, 0))
        self.assertEqual(self.mailbox.last_sent_sync_date, datetime(2026, 1, 2),
                         'its own cursor holds: nothing sent is stepped over')
        self.assertFalse(self.mailbox.sync_retry_at, 'the inbox is read again next minute')
        self.assertFalse(self.mailbox.sync_failure_count)

        # The reason and the way to the setting, on the Sync page and Issues.
        words, fix = self.mailbox._stop_reason()
        self.assertEqual((words, self.mailbox._fix_row(fix)['label']),
                         ('Sent Folder Not Read', 'Set Sent Folder'))
        account = self.client.resolve_receiving_account(self.mailbox)
        self.assertEqual(self.mailbox.action_open_row(fix)['res_id'], account.id)
        self.assertIn('Sent folder', self.mailbox.status_message)
        Issue = self.env['pan.mail.error']
        issue = [('code', '=', 'incoming.sent_folder_failed')]
        self.assertIn('"Sent"', Issue.search(issue).message)
        self.assertEqual(Issue.search(issue).fix_label, 'Set Sent Folder')

        # A minute later: the same, once.
        self._run_without_a_sent_folder()
        self.assertEqual(Issue.search_count(issue), 1)

        imap = SessionImap(uids=[b'7'], fetch=imap_fetch_item(
            TestImapProvider._raw_email(message_id='<only@client.test>'), uid=b'7'))
        with patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', return_value=imap):
            run_fetch_cron(self.env)
        self.assertEqual(self.mailbox.state, 'active')
        self.assertFalse(self.mailbox.error_message)
        self.assertEqual(Issue.search(issue).state, 'resolved')

    def test_a_sent_folder_met_by_an_outage_is_not_a_setting(self):
        self.env['pan.mail.mailbox'].search([('id', '!=', self.mailbox.id)]).sync_enabled = False
        self._run_without_a_sent_folder(error=imaplib.IMAP4.abort('socket error: EOF'))
        self.assertEqual(len(self._messages_from('ann@client.test')), 1)
        self.assertEqual(self.mailbox.state, 'active')
        self.assertFalse(self.env['pan.mail.error'].search_count(
            [('code', '=', 'incoming.sent_folder_failed')]))

    def test_outside_a_session_every_call_is_still_its_own_connection(self):
        """The actions, a live read and the Sent copy of a send dial in on
        their own and hang up, as they always did."""
        account = self.client.resolve_receiving_account(self.mailbox)
        imap = SessionImap(uids=[b'7'], fetch=imap_fetch_item(
            TestImapProvider._raw_email(), uid=b'7'))
        with patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', return_value=imap) as imap_ssl:
            self.client.fetch_messages(account, self.mailbox)
            self.assertTrue(imap.logged_out)
            imap.logged_out = False
            self.client.get_message(account, self.mailbox, 'inbox:42:7')
            self.assertTrue(imap.logged_out)
        self.assertEqual(imap_ssl.call_count, 2)

    def test_a_dropped_connection_is_dialled_again_once(self):
        """A socket the server drops mid-run is let go, the call that lost
        it fails as it would have, and the next read dials in again."""
        account = self.client.resolve_receiving_account(self.mailbox)

        class DroppingImap(SessionImap):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.drop_next = False

            def uid(self, command, *args):
                if self.drop_next:
                    self.drop_next = False
                    raise imaplib.IMAP4.abort('socket error: EOF')
                return super().uid(command, *args)

        imap = DroppingImap(uids=[b'7'], fetch=imap_fetch_item(
            TestImapProvider._raw_email(), uid=b'7'))
        with patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', return_value=imap) as imap_ssl, \
                self.client.receiving_session(account):
            self.client.fetch_messages(account, self.mailbox)
            imap.drop_next = True
            with self.assertRaises(imaplib.IMAP4.abort):
                self.client.get_message(account, self.mailbox, 'inbox:42:7')
            self.assertTrue(imap.logged_out, 'the dead connection was let go')
            imap.logged_out = False
            message = self.client.get_message(account, self.mailbox, 'inbox:42:7')
            self.assertEqual(message['message_id'], '<abc@client.test>')
            self.assertEqual(imap_ssl.call_count, 2, 'dialled again, once')
            self.assertFalse(imap.logged_out, 'and kept for the rest of the run')
        self.assertTrue(imap.logged_out)
        # The folder was re-opened on the new connection rather than assumed.
        self.assertEqual([name for name, _ro in imap.selects], ['"INBOX"', '"INBOX"'])


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestImapOutgoingRouting(TransactionCase):
    """mail.mail must route an IMAP mailbox without asking for an access token."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Mail Pro refuses to create a mailbox while the internal domain
        # list is empty. A domain nothing in this fixture uses, so the gate
        # opens without turning any fixture address internal.
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        cls.user = cls.env['res.users'].create({
            'name': 'IMAP Sender', 'login': 'imap_sender@test.local',
            'email': 'imap_sender@test.local',
        })
        cls.account = cls.env['pan.mail.account'].create({
            'email': 'sales@company.test', 'provider': 'imap', 'user_id': cls.user.id,
            'imap_host': 'imap.soverin.net', 'smtp_host': 'smtp.soverin.net',
            'password': 'hunter2',
        })
        cls.mailbox = cls.env['pan.mail.mailbox'].create({
            'email': 'sales@company.test', 'provider': 'imap',
            'owner_user_id': cls.user.id,
        })
        cls.user.x_default_mailbox_id = cls.mailbox

    def test_mail_is_sent_through_the_imap_client(self):
        mail = self.env['mail.mail'].create({
            'subject': 'Routed', 'body_html': '<p>Routed</p>',
            'email_to': 'customer@example.com',
            'author_id': self.user.partner_id.id,
        })
        smtp = FakeSmtp()
        with patch(f'{IMAP_MODULE}.smtplib.SMTP_SSL', return_value=smtp), \
                patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', return_value=FakeImap()):
            mail.send()

        self.assertEqual(mail.state, 'sent')
        self.assertEqual(smtp.sent[0]['from'], 'sales@company.test')
        self.assertTrue(self._wire_message_id(mail))

    def test_a_mail_without_a_default_mailbox_leaves_from_the_own_one(self):
        """Nothing sets a default on IMAP, so this is every chatter mail."""
        self.user.x_default_mailbox_id = False
        mail = self.env['mail.mail'].create({
            'subject': 'Plain', 'body_html': '<p>x</p>',
            'email_to': 'customer@example.com',
            'author_id': self.user.partner_id.id,
        })
        smtp = FakeSmtp()
        with patch(f'{IMAP_MODULE}.smtplib.SMTP_SSL', return_value=smtp), \
                patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', return_value=FakeImap()):
            mail.send()
        self.assertEqual(mail.state, 'sent', mail.failure_reason)
        self.assertEqual(smtp.sent[0]['from'], 'sales@company.test')

    def test_the_composer_names_no_button_imap_does_not_have(self):
        """No sign-in screen on IMAP, so no Connect Mailbox to press."""
        self.env['pan.mail.provider'].search([]).unlink()
        self.env['pan.mail.provider'].create({'provider': 'imap'})
        stranger = self.env['res.users'].create({
            'name': 'Bob', 'login': 'bob@test.local', 'email': 'bob@test.local'})
        warning = self.env['mail.compose.message'].with_user(stranger).new({}).x_setup_warning
        self.assertNotIn('Connect', warning)
        self.assertNotIn('My Preferences', stranger._pan_mail_no_sender_error())

    def test_sent_message_id_is_stored_for_dedup(self):
        """The incoming sync skips anything whose Message-ID it already has;
        that only works if the send recorded one."""
        mail = self.env['mail.mail'].create({
            'subject': 'Dedup', 'body_html': '<p>x</p>',
            'email_to': 'customer@example.com',
            'author_id': self.user.partner_id.id,
        })
        smtp = FakeSmtp()
        with patch(f'{IMAP_MODULE}.smtplib.SMTP_SSL', return_value=smtp), \
                patch(f'{IMAP_MODULE}.imaplib.IMAP4_SSL', return_value=FakeImap()):
            mail.send()

        raw = smtp.sent[0]['msg'].as_bytes()
        sent = message_from_bytes(raw, policy=policy.default)
        self.assertEqual(self._wire_message_id(mail), sent['Message-ID'])

    def _wire_message_id(self, mail):
        """The Message-ID the send recorded for dedup, from the ref index."""
        ref = self.env['pan.mail.message.ref'].search([
            ('mail_message_id', '=', mail.mail_message_id.id),
            ('source', '=', 'provider'),
        ], limit=1)
        return ref.message_id
