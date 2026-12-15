# -*- coding: utf-8 -*-
"""Gmail client: dispatch, credentials, sending, incoming and the token lifecycle.

`google.gmail.client` is the second implementation of the `mail.provider.client`
contract, so most of what is asserted here is that it behaves like the Graph one
where the contract says it must, and differs only where providers genuinely
differ — chiefly that a Gmail shared mailbox is its own Workspace account rather
than a SendAs on somebody else's token.

The HTTP is mocked at the requests boundary, the same way common.py mocks Graph.
No real network, no real Google client.
"""
from datetime import datetime, timedelta

from odoo import fields
from unittest.mock import MagicMock, patch

import requests
import urllib3

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_mail_pro.models.mail_mail import RoutingError
from odoo.addons.pan_mail_pro.models.mail_provider_client import (
    ERROR_UNAVAILABLE,
    FOLDER_INBOX,
    INTERACTIVE_TIMEOUT_SECONDS,
    ThrottledError,
    get_provider_client,
    interactive,
)
from odoo.addons.pan_mail_pro.models.providers.http_utils import MAX_RETRIES
from odoo.addons.pan_mail_pro.models.providers.google import gmail_client as gmail_mod
from .common import groups_field, registry_test_mode

# Patch requests.post specifically, not the whole module — the client catches
# requests.exceptions.RequestException, which must stay a real class.
GMAIL_POST = 'odoo.addons.pan_mail_pro.models.providers.google.gmail_client.requests.post'
GMAIL_GET = 'odoo.addons.pan_mail_pro.models.providers.google.gmail_client.requests.get'
GMAIL_SLEEP = 'odoo.addons.pan_mail_pro.models.providers.google.gmail_client.time.sleep'


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestGoogleProvider(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Mail Pro refuses to create a mailbox while the internal domain
        # list is empty. A domain nothing in this fixture uses, so the gate
        # opens without turning any fixture address internal.
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        cls.Account = cls.env['pan.mail.account']
        cls.client = get_provider_client(cls.env, 'gmail')
        cls.user = cls.env['res.users'].create({
            'name': 'Gmail User', 'login': 'gmail_user@test.local', 'email': 'gmail_user@test.local',
        })
        cls.env['pan.mail.provider'].create({
            'provider': 'gmail',
            'client_id': 'test-client-id.apps.googleusercontent.com',
        })

    def _google_account(self, **vals):
        base = {'email': 'gmail_user@test.local', 'provider': 'gmail', 'user_id': self.user.id}
        base.update(vals)
        return self.Account.create(base)

    # ------------------------------------------------------------------ #
    # Retries: a first sync is a burst, and Gmail answers bursts with 429
    # ------------------------------------------------------------------ #
    def _status(self, code, headers=None, body=None):
        response = MagicMock()
        response.status_code = code
        response.headers = headers or {}
        response.json.return_value = body if body is not None else {}
        response.raise_for_status.return_value = None
        return response

    def test_a_rate_limited_get_is_retried_and_answered(self):
        account = self._google_account(access_token='t', token_expiry=fields.Datetime.now() + timedelta(hours=1))
        with patch(GMAIL_GET, side_effect=[
                self._status(429, {'Retry-After': '2'}), self._status(200, body={'id': 'm1'})]), \
                patch(GMAIL_SLEEP) as sleep:
            data = self.client._api_get(account, 'https://gmail.googleapis.com/gmail/v1/users/me/messages/m1')
        self.assertEqual(data, {'id': 'm1'})
        sleep.assert_called_once_with(2)

    def test_a_long_retry_after_is_not_slept_inside_the_cron(self):
        account = self._google_account(access_token='t', token_expiry=fields.Datetime.now() + timedelta(hours=1))
        with patch(GMAIL_GET, return_value=self._status(429, {'Retry-After': '90'})), \
                patch(GMAIL_SLEEP) as sleep, \
                self.assertRaisesRegex(UserError, 'asked to wait'):
            self.client._api_get(account, 'https://gmail.googleapis.com/gmail/v1/users/me/messages/m1')
        sleep.assert_not_called()

    def test_a_long_wait_on_the_last_attempt_is_still_a_throttle(self):
        """Gmail's own loop used to return the final 429 and let the caller
        fail the mail; Graph's raised ThrottledError so the mail was deferred.
        The shared loop takes Graph's answer on every attempt, the last one
        included, and this is what keeps that a decision rather than a drift."""
        account = self._google_account(access_token='t', token_expiry=fields.Datetime.now() + timedelta(hours=1))
        short = self._status(429, {'Retry-After': '2'})
        with patch(GMAIL_GET, side_effect=[short, short, short,
                                            self._status(429, {'Retry-After': '90'})]), \
                patch(GMAIL_SLEEP) as sleep, \
                self.assertRaises(ThrottledError):
            self.client._api_get(account, 'https://gmail.googleapis.com/gmail/v1/users/me/messages/m1')
        self.assertEqual(sleep.call_count, MAX_RETRIES)

    def test_a_send_is_never_repeated_after_a_timeout(self):
        with patch(GMAIL_POST, side_effect=requests.exceptions.Timeout('slow')) as post, \
                patch(GMAIL_SLEEP):
            with self.assertRaises(requests.exceptions.Timeout):
                self.client._request_with_retry(
                    'post', 'https://gmail.googleapis.com/gmail/v1/users/me/messages/send',
                    idempotent=False, json={}, timeout=30)
        self.assertEqual(post.call_count, 1)

    def test_a_server_error_is_retried_and_then_reported(self):
        account = self._google_account(access_token='t', token_expiry=fields.Datetime.now() + timedelta(hours=1))
        with patch(GMAIL_GET, return_value=self._status(503)) as get, patch(GMAIL_SLEEP):
            with self.assertRaises(UserError):
                # The final answer is still a 503; raise_for_status is what
                # turns it into the UserError, so make the fake do its job.
                get.return_value.raise_for_status.side_effect = requests.exceptions.HTTPError('503')
                self.client._api_get(account, 'https://gmail.googleapis.com/gmail/v1/users/me/messages/m1')
        self.assertEqual(get.call_count, 1 + MAX_RETRIES)

    def test_a_read_somebody_waits_on_is_one_short_attempt(self):
        """The Inbox's live reads run inside `interactive()`: a 503 is
        reported at once, after one call with the short timeout, instead of
        three backed-off retries at 30s each holding the screen for two
        minutes. The cron, outside the block, keeps retrying (above)."""
        account = self._google_account(access_token='t', token_expiry=fields.Datetime.now() + timedelta(hours=1))
        with patch(GMAIL_GET, return_value=self._status(503)) as get, \
                patch(GMAIL_SLEEP) as sleep, interactive():
            get.return_value.raise_for_status.side_effect = requests.exceptions.HTTPError('503')
            with self.assertRaises(UserError):
                self.client._api_get(account, 'https://gmail.googleapis.com/gmail/v1/users/me/messages/m1')
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.kwargs['timeout'], INTERACTIVE_TIMEOUT_SECONDS)
        sleep.assert_not_called()

    # ------------------------------------------------------------------ #
    # Dispatch
    # ------------------------------------------------------------------ #
    def test_gmail_mailbox_dispatches_to_the_gmail_client(self):
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'team@test.local',
            'provider': 'gmail',
        })
        self.assertEqual(mailbox._get_client()._name, 'google.gmail.client')
        self.assertEqual(mailbox._get_client().provider_code(), 'gmail')

    def test_gmail_supports_the_three_types_but_not_send_as(self):
        # 'shared' works, but as a service account — not by lending the author's
        # token the way Microsoft's SendAs does.
        self.assertEqual(set(self.client.supported_mailbox_types),
                         {'personal', 'shared'})
        self.assertFalse(self.client.supports_shared_mailbox)

    # ------------------------------------------------------------------ #
    # Credentials
    # ------------------------------------------------------------------ #
    def test_account_for_user_finds_the_gmail_account(self):
        account = self._google_account()
        self.assertEqual(self.client.account_for_user(self.user), account)

    def test_user_can_hold_microsoft_and_google_accounts(self):
        """Different providers, one user — UNIQUE(user_id, provider) allows it.

        This is the whole reason credentials moved off res.users: a user
        connecting both Microsoft and Google needs somewhere for the second.
        """
        ms = self.Account.create({
            'email': 'gmail_user@test.local', 'provider': 'outlook', 'user_id': self.user.id})
        google = self._google_account()
        self.assertNotEqual(ms, google)
        self.assertEqual(self.client.account_for_user(self.user), google)

    def test_shared_mailbox_sends_with_a_service_account(self):
        """A Gmail shared mailbox is its own account: user_id null, keyed on the
        address. Not the author's token (that is the Microsoft SendAs model)."""
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'sales@test.local',
            'provider': 'gmail',
        })
        service = self.Account.create({
            'email': 'sales@test.local', 'provider': 'gmail', 'user_id': False,
            'refresh_token': 'service-refresh',
        })
        # Even with an author who has their own Gmail account, a shared mailbox
        # resolves to the service account — the author is irrelevant here.
        self._google_account(refresh_token='personal-refresh')

        resolved = mailbox._get_client().resolve_sending_account(
            mailbox, author_user=self.user)
        self.assertEqual(resolved, service)
        self.assertFalse(resolved.user_id)

    def test_personal_mailbox_sends_with_the_owner_account(self):
        account = self._google_account(refresh_token='owner-refresh')
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'gmail_user@test.local',
            'provider': 'gmail',
            'owner_user_id': self.user.id,
        })
        self.assertEqual(
            mailbox._get_client().resolve_sending_account(mailbox), account)
        self.assertEqual(
            mailbox._get_client().resolve_receiving_account(mailbox), account)

    def test_notification_mailbox_on_another_address_is_its_own_sign_in(self):
        """Dorset, 19 Nov: accounts@ carried the system email, owned by a
        person signed in to Google as herself. Her token read her own inbox
        under accounts@'s name and sent as her. On Gmail a token reaches its
        own mailbox only, so the owner's serves only its own address, and
        the screens ask for a sign-in as accounts@ and call it shared."""
        self._google_account(refresh_token='owner-refresh')
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'accounts@test.local', 'provider': 'gmail',
            'owner_user_id': self.user.id, 'is_notification_mailbox': True,
        })
        client = mailbox._get_client()
        self.assertFalse(client.resolve_receiving_account(mailbox))
        self.assertFalse(client.resolve_sending_account(mailbox))
        self.assertFalse(mailbox._has_working_credentials())
        self.assertTrue(mailbox.signs_in_as_itself)
        self.assertIn('Sign in to Gmail as accounts@test.local', mailbox._no_credentials_error())

        service = self.Account.create({
            'email': 'Accounts@test.local', 'provider': 'gmail', 'user_id': False,
            'refresh_token': 'service-refresh',
        })
        mailbox.invalidate_recordset()
        self.assertEqual(client.resolve_receiving_account(mailbox), service)
        self.assertEqual(client.resolve_sending_account(mailbox), service)
        mailbox.sudo().write({'address_kind': 'user'})
        self.assertEqual(mailbox.provider_type, 'shared',
                         'Google calls it a user; nobody\'s sign-in is behind it')

    def test_the_owner_s_own_address_stays_personal(self):
        self._google_account(refresh_token='owner-refresh')
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'gmail_user@test.local', 'provider': 'gmail',
            'owner_user_id': self.user.id, 'is_notification_mailbox': True,
        })
        mailbox.sudo().write({'address_kind': 'user'})
        self.assertFalse(mailbox.signs_in_as_itself)
        self.assertEqual(mailbox.provider_type, 'personal')

    # ------------------------------------------------------------------ #
    # OAuth flow — connect, store, connected flag, disconnect
    # ------------------------------------------------------------------ #
    def test_connect_stores_state_and_returns_consent_url(self):
        action = self.user.action_connect_mailbox('gmail')
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertIn('accounts.google.com', action['url'])
        # The state in the URL must match what was stored, or the callback rejects it.
        self.assertTrue(self.user.sudo().x_pan_mail_oauth_state)
        self.assertIn(f"state={self.user.sudo().x_pan_mail_oauth_state}", action['url'])

    def test_store_tokens_creates_then_updates_one_account(self):
        Account = self.Account
        acc = Account._store_tokens(
            'gmail', self.user, 'gmail_user@test.local', 'AT1', 'RT1',
            fields.Datetime.now() + timedelta(hours=1))
        self.assertEqual(acc.provider, 'gmail')
        self.assertEqual(acc._get_refresh_token(), 'RT1')

        # Re-authorizing: Google omits the refresh token, and the same account
        # must be reused, not duplicated.
        again = Account._store_tokens(
            'gmail', self.user, 'gmail_user@test.local', 'AT2', None,
            fields.Datetime.now() + timedelta(hours=1))
        self.assertEqual(again, acc)
        again.invalidate_recordset()
        self.assertEqual(again._get_access_token(), 'AT2')
        self.assertEqual(again._get_refresh_token(), 'RT1')  # preserved
        self.assertEqual(
            Account.search_count([('user_id', '=', self.user.id), ('provider', '=', 'gmail')]), 1)

    def test_google_credentials_make_the_user_connected(self):
        self.assertFalse(self.user.x_pan_mail_connected)

        self._google_account(refresh_token='goog')

        self.assertTrue(self.user.x_pan_mail_connected)
        self.assertTrue(self.Account._for_user(self.user, 'gmail').connected)

    def test_disconnect_google_clears_the_account(self):
        self._google_account(access_token='a', refresh_token='r')
        self.user.action_disconnect_mailbox('gmail')

        account = self.Account.search([('user_id', '=', self.user.id), ('provider', '=', 'gmail')])
        self.assertFalse(account.refresh_token_encrypted)
        self.assertFalse(self.user.x_pan_mail_connected)

    # ------------------------------------------------------------------ #
    # Sending
    # ------------------------------------------------------------------ #
    def _sendable(self):
        """A google shared mailbox + its live service account, ready to send."""
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'sales@test.local', 'provider': 'gmail',
        })
        account = self.Account.create({
            'email': 'sales@test.local', 'provider': 'gmail', 'user_id': False,
            'access_token': 'live-token', 'refresh_token': 'r',
            'token_expiry': fields.Datetime.now() + timedelta(hours=1),
        })
        return mailbox, account

    def _capture_send(self):
        """Patch the Gmail send endpoint, returning (patcher_cm, captured)."""
        captured = {}

        def _fake_post(url, headers=None, json=None, timeout=None, **kw):
            captured['url'] = url
            captured['json'] = json
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            resp.json.return_value = {'id': 'gmail-id-1', 'threadId': 'thread-1'}
            return resp

        return patch(GMAIL_POST, side_effect=_fake_post), captured

    def _decode_raw(self, captured):
        import base64
        from email import message_from_bytes, policy
        raw = base64.urlsafe_b64decode(captured['json']['raw'])
        # policy.default gives the modern EmailMessage API (get_body/get_content).
        return message_from_bytes(raw, policy=policy.default)

    def test_send_builds_message_and_returns_ids(self):
        mailbox, account = self._sendable()
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'body_html': '<p>Hi there</p>',
            'email_to': 'customer@example.com',
        })
        cm, captured = self._capture_send()
        with cm, self._sent_as('<CAA-real@mail.gmail.com>') as read:
            result = mailbox._get_client().send_message(mail, mailbox, account)

        self.assertTrue(result['success'])
        self.assertEqual(result['thread_id'], 'thread-1')
        # Gmail sends under an id of its own: that one, read off the sent
        # message, not the one we set on the MIME.
        self.assertEqual(result['message_id'], '<CAA-real@mail.gmail.com>')
        self.assertTrue(read.call_args.args[0].endswith('/messages/gmail-id-1'))
        self.assertTrue(captured['url'].endswith('/messages/send'))

        mime = self._decode_raw(captured)
        self.assertEqual(mime['To'], 'customer@example.com')
        self.assertEqual(mime['From'], 'sales@test.local')
        self.assertEqual(mime['Subject'], 'Hello')
        self.assertIn('@test.local>', mime['Message-ID'])
        self.assertIn('Hi there', mime.get_body(('html',)).get_content())

    def _sent_as(self, message_id):
        return patch(GMAIL_GET, return_value=self._status(200, body={
            'id': 'gmail-id-1',
            'payload': {'headers': [{'name': 'Message-Id', 'value': message_id}]}}))

    def _mail(self, **vals):
        return self.env['mail.mail'].create(dict({
            'subject': 'Hello', 'body_html': '<p>Hi</p>', 'email_to': 'customer@example.com',
        }, **vals))

    def _no_connection(self):
        """What `requests` raises when the connection never opened."""
        reason = urllib3.exceptions.NewConnectionError(None, 'Connection refused')
        return requests.exceptions.ConnectionError(
            urllib3.exceptions.MaxRetryError(None, '/send', reason))

    def test_google_away_before_the_send_can_be_tried_again(self):
        mailbox, account = self._sendable()
        with patch(GMAIL_POST, side_effect=self._no_connection()):
            result = self.client.send_message(self._mail(), mailbox, account)
        self.assertEqual(result['error_code'], ERROR_UNAVAILABLE)
        self.assertTrue(result['unreachable'])

    def test_a_token_google_cannot_refresh_now_can_be_tried_again(self):
        mailbox, account = self._sendable()
        account.sudo().token_expiry = fields.Datetime.now() - timedelta(hours=1)
        down = self._status(503)
        down.raise_for_status.side_effect = requests.exceptions.HTTPError('503', response=down)
        for answer in ({'side_effect': requests.exceptions.ConnectionError('gone')},
                       {'return_value': down}):
            with patch(GMAIL_POST, **answer):
                result = self.client.send_message(self._mail(), mailbox, account)
            self.assertEqual(result['error_code'], ERROR_UNAVAILABLE)

    def test_a_gmail_send_that_may_have_left_is_not_tried_again(self):
        """Gmail's send is one call: a lost answer or a 503 may hide a mail."""
        mailbox, account = self._sendable()
        down = self._status(503)
        down.raise_for_status.side_effect = requests.exceptions.HTTPError('503', response=down)
        for answer in ({'side_effect': requests.exceptions.ReadTimeout('timed out')},
                       {'side_effect': requests.exceptions.ConnectionError('aborted')},
                       {'return_value': down}):
            with patch(GMAIL_POST, **answer):
                result = self.client.send_message(self._mail(), mailbox, account)
            self.assertFalse(result['success'])
            self.assertNotEqual(result['error_code'], ERROR_UNAVAILABLE)
            self.assertIs(result['not_sent'], False)

    def test_a_gmail_refusal_did_not_leave(self):
        mailbox, account = self._sendable()
        refused = self._status(400)
        refused.raise_for_status.side_effect = requests.exceptions.HTTPError('400', response=refused)
        with patch(GMAIL_POST, return_value=refused):
            result = self.client.send_message(self._mail(), mailbox, account)
        self.assertTrue(result['not_sent'])

    def test_a_sent_mail_whose_id_cannot_be_read_is_still_sent(self):
        """The mail is out: a failed, throttled or empty read answers the id
        we set, after one attempt and without sleeping."""
        mailbox, account = self._sendable()
        for answer in ({'side_effect': requests.exceptions.ConnectionError('down')},
                       {'return_value': self._status(429, {'Retry-After': '90'})},
                       {'return_value': self._status(200, body={'id': 'gmail-id-1'})}):
            cm, captured = self._capture_send()
            with cm, patch(GMAIL_GET, **answer) as read, patch(GMAIL_SLEEP) as sleep:
                result = mailbox._get_client().send_message(self._mail(), mailbox, account)
            self.assertTrue(result['success'])
            self.assertEqual(result['message_id'], self._decode_raw(captured)['Message-ID'])
            self.assertEqual(read.call_count, 1)
            sleep.assert_not_called()

    def test_the_next_mail_answers_the_id_the_recipient_saw(self):
        """Two mails from Odoo in a row: the second names the first by the id
        Gmail gave it, not by ours, which nobody received (15 Dec)."""
        mailbox, _account = self._sendable()
        partner = self.env['res.partner'].create({'name': 'C', 'email': 'customer@example.com'})
        vals = {'model': 'res.partner', 'res_id': partner.id, 'message_type': 'email',
                'x_send_from_mailbox_id': mailbox.id, 'auto_delete': False}
        cm, captured = self._capture_send()
        with cm, self._sent_as('<CAA-first@mail.gmail.com>'):
            self._mail(**vals).send()
        with cm, self._sent_as('<CAA-second@mail.gmail.com>'):
            self._mail(**vals).send()
        self.assertEqual(self._decode_raw(captured)['In-Reply-To'], '<CAA-first@mail.gmail.com>')

    def test_a_sent_draft_answers_the_id_it_left_under(self):
        mailbox, account = self._sendable()

        def read(url, **kw):
            headers = [{'name': 'Message-Id', 'value': '<draft@test.local>'}]
            if '/drafts/' in url:
                return self._status(200, body={'message': {'payload': {'headers': headers}}})
            return self._status(200, body={'payload': {'headers': [
                {'name': 'Message-Id', 'value': '<CAA-draft@mail.gmail.com>'}]}})

        with patch.object(type(self.client), '_api_call',
                          return_value={'id': 'gmail-id-1', 'threadId': 'thread-1'}), \
                patch(GMAIL_GET, side_effect=read):
            result = self.client.send_draft(account, mailbox, 'draft-1')
        self.assertEqual(result['message_id'], '<CAA-draft@mail.gmail.com>')

    def test_send_sets_the_odoo_loop_guard_headers(self):
        """Outgoing mail must carry X-Odoo-* so the incoming sync skips it and
        never re-imports our own sent messages."""
        mailbox, account = self._sendable()
        partner = self.env['res.partner'].create({'name': 'C', 'email': 'c@example.com'})
        mail = self.env['mail.mail'].create({
            'subject': 'x', 'body_html': '<p>x</p>', 'email_to': 'c@example.com',
            'model': 'res.partner', 'res_id': partner.id,
        })
        cm, captured = self._capture_send()
        with cm:
            mailbox._get_client().send_message(mail, mailbox, account)

        mime = self._decode_raw(captured)
        self.assertEqual(mime['X-Odoo-Model'], 'res.partner')
        self.assertEqual(mime['X-Odoo-Record-Id'], str(partner.id))
        self.assertEqual(mime['X-Odoo-Mail-Id'], str(mail.id))

    def test_send_collects_recipients_from_partners_and_cc(self):
        mailbox, account = self._sendable()
        p1 = self.env['res.partner'].create({'name': 'One', 'email': 'one@example.com'})
        mail = self.env['mail.mail'].create({
            'subject': 'x', 'body_html': '<p>x</p>',
            'recipient_ids': [(6, 0, [p1.id])], 'email_cc': 'boss@example.com',
        })
        cm, captured = self._capture_send()
        with cm:
            mailbox._get_client().send_message(mail, mailbox, account)

        mime = self._decode_raw(captured)
        self.assertIn('one@example.com', mime['To'])
        self.assertIn('boss@example.com', mime['Cc'])

    def test_send_attaches_files(self):
        mailbox, account = self._sendable()
        mail = self.env['mail.mail'].create({
            'subject': 'x', 'body_html': '<p>x</p>', 'email_to': 'c@example.com',
            'attachment_ids': [(0, 0, {
                'name': 'report.pdf', 'raw': b'%PDF-1.4 data', 'mimetype': 'application/pdf',
            })],
        })
        cm, captured = self._capture_send()
        with cm:
            mailbox._get_client().send_message(mail, mailbox, account)

        mime = self._decode_raw(captured)
        names = [p.get_filename() for p in mime.walk() if p.get_filename()]
        self.assertIn('report.pdf', names)

    def test_send_without_recipients_is_a_no_recipients_error(self):
        mailbox, account = self._sendable()
        mail = self.env['mail.mail'].create({'subject': 'x', 'body_html': '<p>x</p>'})
        with patch(GMAIL_POST) as post:
            result = mailbox._get_client().send_message(mail, mailbox, account)
            post.assert_not_called()  # never hit the network without a recipient
        self.assertFalse(result['success'])
        self.assertEqual(result['error_code'], 'no_recipients')

    # ------------------------------------------------------------------ #
    # OAuth URL
    # ------------------------------------------------------------------ #
    def test_authorization_url_requests_offline_consent_and_gmail_scopes(self):
        url = self.client.get_authorization_url('https://odoo.test/google_oauth/callback', state='abc')
        # Offline + consent is what makes Google hand back a refresh token.
        self.assertIn('access_type=offline', url)
        # The account choice comes with it, also for a browser signed in to
        # one (personal) Google account.
        self.assertIn('prompt=select_account%20consent', url)
        self.assertIn('gmail.modify', url)
        # modify covers sending: a second Gmail scope is one more line on the
        # consent screen and nothing the client calls (19.0.40.0.0).
        self.assertNotIn('gmail.send', url)
        self.assertIn('state=abc', url)

    # ------------------------------------------------------------------ #
    # Incoming — normalization and fetch
    # ------------------------------------------------------------------ #
    def _b64(self, text):
        import base64
        return base64.urlsafe_b64encode(text.encode()).decode()

    def _gmail_message(self, headers, html=None, plain=None, parts_extra=None,
                       gmail_id='g1', thread_id='t1', internal_date='1700000000000'):
        header_list = [{'name': k, 'value': v} for k, v in headers.items()]
        parts = []
        if plain is not None:
            parts.append({'mimeType': 'text/plain', 'body': {'data': self._b64(plain)}})
        if html is not None:
            parts.append({'mimeType': 'text/html', 'body': {'data': self._b64(html)}})
        parts.extend(parts_extra or [])
        return {
            'id': gmail_id, 'threadId': thread_id, 'internalDate': internal_date,
            'payload': {'headers': header_list, 'mimeType': 'multipart/mixed', 'parts': parts},
        }

    def test_normalize_maps_gmail_into_the_neutral_shape(self):
        raw = self._gmail_message(
            {'Message-Id': '<abc@mail.gmail.com>', 'Subject': 'Re: Quote',
             'From': 'Jane Doe <jane@example.com>', 'To': 'sales@test.local',
             'Cc': 'boss@example.com, cc2@example.com',
             'In-Reply-To': '<parent@x>', 'References': '<root@x> <parent@x>'},
            html='<p>Hello</p>')
        msg = self.client._normalize_message(raw)

        self.assertEqual(msg['message_id'], '<abc@mail.gmail.com>')
        self.assertEqual(msg['provider_message_id'], 'g1')
        self.assertEqual(msg['thread_id'], 't1')
        self.assertEqual(msg['subject'], 'Re: Quote')
        self.assertEqual(msg['from'], {'name': 'Jane Doe', 'email': 'jane@example.com'})
        self.assertEqual(msg['to'], [{'name': '', 'email': 'sales@test.local'}])
        self.assertEqual([r['email'] for r in msg['cc']],
                         ['boss@example.com', 'cc2@example.com'])
        self.assertEqual(msg['body_html'], '<p>Hello</p>')
        self.assertTrue(msg['body_is_html'])
        self.assertEqual(msg['date'], datetime(2023, 11, 14, 22, 13, 20))  # epoch ms -> naive UTC
        # Threading reads In-Reply-To out of `headers`, lowercased by the client.
        self.assertEqual(msg['headers']['in-reply-to'], '<parent@x>')
        self.assertFalse(msg['has_attachments'])

    def test_normalize_falls_back_to_plain_text(self):
        raw = self._gmail_message(
            {'Message-Id': '<p@x>', 'From': 'a@b.com', 'To': 'c@d.com'},
            plain='just text')
        msg = self.client._normalize_message(raw)
        self.assertEqual(msg['body_html'], 'just text')
        self.assertFalse(msg['body_is_html'])

    def test_normalize_prefers_html_over_plain(self):
        raw = self._gmail_message(
            {'Message-Id': '<h@x>', 'From': 'a@b.com', 'To': 'c@d.com'},
            plain='plain', html='<p>rich</p>')
        msg = self.client._normalize_message(raw)
        self.assertEqual(msg['body_html'], '<p>rich</p>')
        self.assertTrue(msg['body_is_html'])

    def test_fetched_messages_are_folder_mapped_and_sorted_ascending(self):
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'gmail_user@test.local', 'provider': 'gmail',
            'owner_user_id': self.user.id,
        })
        account = self._google_account(refresh_token='r', access_token='a',
                                       token_expiry=fields.Datetime.now() + timedelta(hours=1))

        # Gmail returns newest-first; ids 'new' then 'old'.
        listed = [{'id': 'new'}, {'id': 'old'}]
        meta = {
            'new': self._gmail_message({'Message-Id': '<new@x>', 'Subject': 'New'},
                                       gmail_id='new', internal_date='1700000600000'),
            'old': self._gmail_message({'Message-Id': '<old@x>', 'Subject': 'Old'},
                                       gmail_id='old', internal_date='1700000000000'),
        }
        Client = type(self.env['google.gmail.client'])
        with patch.object(Client, '_gmail_list_ids', return_value=listed) as list_mock, \
             patch.object(Client, '_gmail_get_message',
                          side_effect=lambda acc, gid, **kw: meta[gid]):
            messages = self.client.fetch_messages(
                account=account, mailbox=mailbox, folder=FOLDER_INBOX, limit=50)

        # The contract's folder id mapped onto Gmail's system label.
        self.assertEqual(list_mock.call_args.args[1], 'INBOX')
        # Sorted oldest-first: the sync cursor advances to the last item's date.
        self.assertEqual([m['message_id'] for m in messages], ['<old@x>', '<new@x>'])
        self.assertEqual(messages[-1]['date'], datetime(2023, 11, 14, 22, 23, 20))

    def test_list_takes_the_oldest_of_a_backlog_and_not_the_newest(self):
        """Gmail's list is newest-first and paged, which inverts the contract.

        `fetch_messages` promises oldest-first, and the fetcher advances its
        cursor to the last message of the batch it gets. Handing back the first
        page therefore hands back the *newest* `limit` of a backlog, and every
        older message is stepped over and never asked for again — a mailbox
        1000 behind syncs 200 and loses 800, with nothing to show for it.
        """
        account = self._google_account(
            refresh_token='r', access_token='a',
            token_expiry=fields.Datetime.now() + timedelta(hours=1))
        pages = [
            {'messages': [{'id': 'newest'}, {'id': 'newer'}], 'nextPageToken': 'p2'},
            {'messages': [{'id': 'older'}, {'id': 'oldest'}]},
        ]
        Client = type(self.env['google.gmail.client'])
        with patch.object(Client, '_api_get', side_effect=pages) as api:
            listed = self.client._gmail_list_ids(
                account, 'INBOX', after_epoch=1700000000, limit=2)

        self.assertEqual([m['id'] for m in listed], ['older', 'oldest'])
        self.assertEqual(api.call_count, 2, 'The pages have to be walked to the end')
        self.assertEqual(api.call_args_list[1].args[-1]['pageToken'], 'p2')

    def test_list_stops_when_gmail_runs_out_of_pages(self):
        account = self._google_account(
            refresh_token='r', access_token='a',
            token_expiry=fields.Datetime.now() + timedelta(hours=1))
        pages = [{'messages': [{'id': 'a'}], 'nextPageToken': 'p2'},
                 {'messages': [{'id': 'b'}]}]
        Client = type(self.env['google.gmail.client'])
        with patch.object(Client, '_api_get', side_effect=pages) as api:
            self.client._gmail_list_ids(account, 'INBOX', after_epoch=1, limit=50)

        self.assertEqual(api.call_count, 2, 'No nextPageToken means no third call')

    def test_a_first_sync_does_not_page_the_whole_mailbox(self):
        """Without a cursor there is no backlog to be at the wrong end of.

        The only caller in that position is the first-sync connection test,
        which asks for one id and throws the answer away. Paging an entire
        mailbox to serve it would turn one request into a hundred.
        """
        account = self._google_account(
            refresh_token='r', access_token='a',
            token_expiry=fields.Datetime.now() + timedelta(hours=1))
        Client = type(self.env['google.gmail.client'])
        with patch.object(
                Client, '_api_get',
                return_value={'messages': [{'id': 'only'}],
                              'nextPageToken': 'more'}) as api:
            listed = self.client._gmail_list_ids(account, 'INBOX', limit=1)

        self.assertEqual([m['id'] for m in listed], ['only'])
        self.assertEqual(api.call_count, 1,
                         'An uncursored list must not follow nextPageToken')
        self.assertEqual(api.call_args.args[-1]['maxResults'], 1)

    def test_get_attachments_handles_inline_and_regular(self):
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'gmail_user@test.local', 'provider': 'gmail',
            'owner_user_id': self.user.id,
        })
        account = self._google_account(refresh_token='r', access_token='a',
                                       token_expiry=fields.Datetime.now() + timedelta(hours=1))

        raw = self._gmail_message(
            {'Message-Id': '<a@x>', 'From': 'a@b.com', 'To': 'c@d.com'},
            html='<p>see <img src="cid:logo"></p>',
            parts_extra=[
                {'mimeType': 'image/png', 'filename': 'logo.png',
                 'headers': [{'name': 'Content-Id', 'value': '<logo>'},
                             {'name': 'Content-Disposition', 'value': 'inline'}],
                 'body': {'data': self._b64('PNGDATA')}},
                {'mimeType': 'application/pdf', 'filename': 'doc.pdf',
                 'headers': [{'name': 'Content-Disposition', 'value': 'attachment'}],
                 'body': {'attachmentId': 'att-1', 'size': 9}},
            ])
        Client = type(self.env['google.gmail.client'])
        with patch.object(Client, '_gmail_get_message', return_value=raw), \
             patch.object(Client, '_gmail_get_attachment_data', return_value=b'PDFBYTES'):
            attachments = self.client.get_message_attachments(account, mailbox, 'g1')

        by_name = {a['name']: a for a in attachments}
        # content_id is stripped of angle brackets, as the contract specifies.
        self.assertEqual(by_name['logo.png']['content_id'], 'logo')
        self.assertTrue(by_name['logo.png']['is_inline'])
        self.assertEqual(by_name['logo.png']['content'], b'PNGDATA')
        self.assertEqual(by_name['logo.png']['mimetype'], 'image/png')
        self.assertFalse(by_name['doc.pdf']['is_inline'])
        self.assertIsNone(by_name['doc.pdf']['content_id'])
        self.assertEqual(by_name['doc.pdf']['content'], b'PDFBYTES')  # fetched via attachmentId

    def test_a_file_over_the_cap_is_listed_not_downloaded(self):
        """Gmail says each part's size before its body is fetched; a file over
        the cap comes back with no content and costs no download."""
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'gmail_user@test.local', 'provider': 'gmail',
            'owner_user_id': self.user.id,
        })
        account = self._google_account(refresh_token='r', access_token='a',
                                       token_expiry=fields.Datetime.now() + timedelta(hours=1))
        raw = self._gmail_message(
            {'Message-Id': '<a@x>', 'From': 'a@b.com', 'To': 'c@d.com'},
            parts_extra=[
                {'mimeType': 'application/pdf', 'filename': 'scan.pdf',
                 'headers': [{'name': 'Content-Disposition', 'value': 'attachment'}],
                 'body': {'attachmentId': 'att-big', 'size': 50}},
            ])
        Client = type(self.env['google.gmail.client'])
        with patch.object(Client, '_gmail_get_message', return_value=raw), \
             patch.object(Client, '_gmail_get_attachment_data') as download, \
             patch.object(gmail_mod, 'MAX_INCOMING_ATTACHMENT_BYTES', 10):
            attachments = self.client.get_message_attachments(account, mailbox, 'g1')

        download.assert_not_called()
        self.assertEqual([(a['name'], a['content'], a['size']) for a in attachments],
                         [('scan.pdf', None, 50)])

    def test_the_full_message_is_not_fetched_twice_for_its_files(self):
        """`format=full` already carries every part, so the files are read
        off the message the fetcher just fetched rather than fetched again.
        One GET for the message and its attachments; and a message that is
        not the one asked about is not trusted for it."""
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'gmail_user@test.local', 'provider': 'gmail',
            'owner_user_id': self.user.id,
        })
        account = self._google_account(refresh_token='r', access_token='a',
                                       token_expiry=fields.Datetime.now() + timedelta(hours=1))
        raw = self._gmail_message(
            {'Message-Id': '<a@x>', 'From': 'a@b.com', 'To': 'c@d.com'},
            html='<p>see attached</p>',
            parts_extra=[
                {'mimeType': 'application/pdf', 'filename': 'doc.pdf',
                 'headers': [{'name': 'Content-Disposition', 'value': 'attachment'}],
                 'body': {'attachmentId': 'att-1', 'size': 9}},
            ])
        Client = type(self.env['google.gmail.client'])
        with patch.object(Client, '_gmail_get_message', return_value=raw) as get, \
             patch.object(Client, '_gmail_get_attachment_data', return_value=b'PDFBYTES'):
            message = self.client.get_message(account, mailbox, 'g1')
            attachments = self.client.get_message_attachments(
                account, mailbox, 'g1', full_message=message)
            self.assertEqual(get.call_count, 1, 'the files came off the kept payload')
            self.assertEqual([a['name'] for a in attachments], ['doc.pdf'])
            self.assertEqual(attachments[0]['content'], b'PDFBYTES')

            self.client.get_message_attachments(
                account, mailbox, 'g2', full_message=message)
            self.assertEqual(get.call_count, 2, 'another id is fetched, not trusted')

        self.assertTrue(message['has_attachments'])
        self.assertIs(message['_source'], raw)

    def test_an_attachment_failure_keeps_the_message_and_leaves_a_row(self):
        """The contract says an attachment failure must not sink the message.
        It also must not be silent: the mail is then in Odoo looking complete
        when it is not, and the only trace was a log line."""
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'gmail_user@test.local', 'provider': 'gmail',
            'owner_user_id': self.user.id,
        })
        account = self._google_account(refresh_token='r', access_token='a',
                                       token_expiry=fields.Datetime.now() + timedelta(hours=1))
        Client = type(self.env['google.gmail.client'])
        with patch.object(Client, '_gmail_get_message',
                          side_effect=requests.exceptions.ConnectionError('gone')):
            attachments = self.client.get_message_attachments(account, mailbox, 'g1')

        self.assertEqual(attachments, [])
        row = self.env['pan.mail.error'].search(
            [('code', '=', 'incoming.attachments_failed')], limit=1)
        self.assertTrue(row)
        self.assertEqual(row.level, 'warning')
        self.assertEqual(row.account_id, account)
        self.assertEqual(row.provider, 'gmail')

    def test_a_throttle_during_the_attachment_fetch_is_not_an_attachment_failure(self):
        """Google asked the mailbox to wait, not to go without this file.
        Swallowed, the message lands without its attachments and the
        duplicate gate never lets it back; raised, the fetcher keeps what
        landed, holds the cursor and tries again next run."""
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'gmail_user@test.local', 'provider': 'gmail',
            'owner_user_id': self.user.id,
        })
        account = self._google_account(refresh_token='r', access_token='a',
                                       token_expiry=fields.Datetime.now() + timedelta(hours=1))
        Client = type(self.env['google.gmail.client'])
        with patch.object(Client, '_gmail_get_message',
                          side_effect=ThrottledError('asked to wait', 90)):
            with self.assertRaises(ThrottledError):
                self.client.get_message_attachments(account, mailbox, 'g1')

        self.assertFalse(self.env['pan.mail.error'].search(
            [('code', '=', 'incoming.attachments_failed')], limit=1))

    # ------------------------------------------------------------------ #
    # Token lifecycle
    # ------------------------------------------------------------------ #
    def _ok_response(self, payload):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = payload
        return resp

    def _http_error(self, payload):
        """A real requests exception carrying a Google error body."""
        resp = MagicMock(status_code=400)
        resp.json.return_value = payload
        exc = requests.exceptions.RequestException('400 Client Error')
        exc.response = resp
        return exc

    def test_exchange_code_returns_tokens(self):
        with patch(GMAIL_POST, return_value=self._ok_response(
                {'access_token': 'AT', 'refresh_token': 'RT', 'expires_in': 3600})):
            tokens = self.client._exchange_code_for_tokens('code', 'https://odoo.test/cb')

        self.assertEqual(tokens['access_token'], 'AT')
        self.assertEqual(tokens['refresh_token'], 'RT')
        self.assertGreater(tokens['token_expiry'], fields.Datetime.now())

    def test_get_valid_token_returns_live_token_without_refresh(self):
        account = self._google_account(
            access_token='still-good', refresh_token='r',
            token_expiry=fields.Datetime.now() + timedelta(hours=1))
        with patch(GMAIL_POST) as post:
            token = self.client.get_valid_token(account)
            post.assert_not_called()
        self.assertEqual(token, 'still-good')

    def test_get_valid_token_refreshes_when_expired(self):
        account = self._google_account(
            access_token='stale', refresh_token='the-refresh',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        # Google omits refresh_token on refresh — the old one must survive.
        with patch(GMAIL_POST, return_value=self._ok_response(
                {'access_token': 'fresh', 'expires_in': 3600})):
            token = self.client.get_valid_token(account)

        self.assertEqual(token, 'fresh')
        account.invalidate_recordset()
        self.assertEqual(account._get_access_token(), 'fresh')
        self.assertEqual(account._get_refresh_token(), 'the-refresh')

    def test_invalid_grant_tells_the_user_to_reconnect(self):
        """A revoked/expired refresh token must surface as a reconnect prompt,
        distinct from a transient network failure.

        The client also clears the dead tokens as defense-in-depth, but that
        write is best-effort: it lands only if the caller commits the
        transaction, and Odoo rolls it back when this UserError propagates out of
        a request. So the *message* is the contract worth pinning; the clearing
        is not unit-testable without asserting on caller commit semantics.
        """
        account = self._google_account(
            access_token='stale', refresh_token='revoked',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        with patch(GMAIL_POST, side_effect=self._http_error({'error': 'invalid_grant'})):
            with self.assertRaises(UserError) as ctx:
                self.client.get_valid_token(account)

        self.assertIn('reconnect', str(ctx.exception).lower())

    def test_a_revoked_token_is_cleared_even_though_the_refresh_raised(self):
        """Same contract as the Microsoft test of the same name: the clear is
        committed on a cursor of its own (`_revoke_refresh_token`), so the
        raise that follows cannot roll it back. Under registry test mode that
        cursor is a savepoint on this test's, and a plain try/except rather
        than `assertRaises` keeps Odoo's own savepoint out of the way."""
        account = self._google_account(
            access_token='stale', refresh_token='revoked',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        self.assertTrue(account.connected)
        with registry_test_mode(self), \
                patch(GMAIL_POST, side_effect=self._http_error({'error': 'invalid_grant'})):
            try:
                self.client.get_valid_token(account)
            except UserError as e:
                self.assertIn('reconnect', str(e).lower())
            else:
                self.fail('invalid_grant did not raise')

        self.assertFalse(account.refresh_token_encrypted)
        self.assertFalse(account.access_token_encrypted)
        self.assertFalse(account.connected)
        row = self.env['pan.mail.error'].search([('code', '=', 'oauth.token_revoked')], limit=1)
        self.assertEqual(row.account_id, account)

    def test_transient_refresh_error_is_not_a_reconnect_prompt(self):
        """A network blip must NOT tell the user their connection is revoked."""
        account = self._google_account(
            access_token='stale', refresh_token='still-valid',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        with patch(GMAIL_POST, side_effect=self._http_error({'error': 'temporarily_unavailable'})):
            with self.assertRaises(UserError) as ctx:
                self.client.get_valid_token(account)

        self.assertNotIn('reconnect', str(ctx.exception).lower())


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestGmailMailboxIsUsableEndToEnd(TransactionCase):
    """Phase 3: a Gmail mailbox must actually work, not merely be selectable.

    The orchestration layer used to ask "is this user connected to Microsoft",
    so a Gmail mailbox with a perfectly good Google account reported `error`,
    never enabled incoming sync, and fell back to the notification mailbox on
    send. The owner dropdown listed Google-connected users, which made the gap
    look like it was closed when it was not. These tests fail against that code.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Account = cls.env['pan.mail.account']
        cls.Mailbox = cls.env['pan.mail.mailbox']
        cls.user = cls.env['res.users'].create({
            'name': 'Gmail Only', 'login': 'gmail_only@test.local',
            'email': 'gmail_only@test.local',
            groups_field(cls.env): [(6, 0, [cls.env.ref('base.group_user').id])],
        })
        # Connected to Google and *only* Google — the case that used to break.
        cls.account = cls.Account.create({
            'email': 'gmail_only@test.local', 'provider': 'gmail',
            'user_id': cls.user.id, 'refresh_token': 'goog-refresh',
        })
        # Enabling incoming sync on any mailbox requires a Notification mailbox
        # to exist — see the constraint in pan_mail_mailbox.py. It handles mail
        # from authors with no Odoo user, so it is a real product rule, not test
        # scaffolding.
        # The gate has to open before the fixture builds a mailbox, not after:
        # the constraint runs on create, so ordering is the whole of it.
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        cls.notification_mailbox = cls.Mailbox.create({
            'email': 'notifications@test.local', 'provider': 'gmail',
            'is_notification_mailbox': True, 'owner_user_id': cls.user.id,
        })
        # Incoming sync is gated on internal domains being declared. A domain
        # nothing in this fixture uses, so the gate opens without turning any
        # fixture address internal.

    def _gmail_mailbox(self, **vals):
        base = {'email': 'gmail_only@test.local', 'provider': 'gmail',
                'owner_user_id': self.user.id}
        base.update(vals)
        return self.Mailbox.create(base)

    # ------------------------------------------------------------------ #
    # Health + incoming sync
    # ------------------------------------------------------------------ #
    def test_gmail_mailbox_with_connected_owner_is_healthy(self):
        mailbox = self._gmail_mailbox()
        self.assertFalse(self.Account._for_user(self.user, 'outlook'),
                         "fixture must be Google-only for this to mean anything")
        self.assertEqual(mailbox.health_status, 'healthy')

    def test_gmail_mailbox_without_credentials_is_an_error(self):
        self.account.write({'refresh_token_encrypted': False})
        mailbox = self._gmail_mailbox()
        self.assertEqual(mailbox.health_status, 'error')

    def test_gmail_mailbox_is_picked_up_by_the_sync_cron(self):
        mailbox = self._gmail_mailbox(sync_level='everyone')
        self.assertTrue(mailbox._syncs_new_conversations())
        self.assertTrue(mailbox._has_working_credentials())

    def test_connecting_later_makes_the_mailbox_syncable(self):
        """A service account is found by address, so no field path leads to it.

        This used to be a stored compute (x_incoming_enabled) that had to be
        invalidated by hand from the account's write; the cron asks
        _has_working_credentials() at the moment it needs the answer instead,
        which is always right and needs no invalidation at all.
        """
        self.account.write({'refresh_token_encrypted': False})
        mailbox = self._gmail_mailbox(sync_level='everyone')
        self.assertFalse(mailbox._has_working_credentials())

        self.account.write({'refresh_token': 'reconnected'})
        self.assertTrue(mailbox._has_working_credentials())

    def test_shared_gmail_mailbox_is_healthy_on_its_service_account(self):
        """No owner at all: on Gmail a shared address is its own account."""
        self.Account.create({
            'email': 'sales@test.local', 'provider': 'gmail',
            'user_id': False, 'refresh_token': 'service-refresh',
        })
        mailbox = self.Mailbox.create({
            'email': 'sales@test.local', 'provider': 'gmail',
            'sync_level': 'contacts',
        })
        self.assertFalse(mailbox.owner_user_id)
        self.assertTrue(mailbox._has_working_credentials())
        self.assertTrue(mailbox._syncs_new_conversations())

    def test_shared_gmail_mailbox_is_configurable_before_it_is_authorized(self):
        """Creation must not be blocked on credentials that do not exist yet.

        Microsoft demands an Owner on a synced shared mailbox, because reading it
        means borrowing that person's delegated token. Applying that rule to
        Gmail would be a deadlock: the shared address is its own account, so
        there is no owner to name, and the admin could never save the mailbox in
        order to go and authorize it. The missing credentials surface as an
        `error` health status instead — the same way every other unconnected
        mailbox does.
        """
        mailbox = self.Mailbox.create({
            'email': 'unauthorized@test.local', 'provider': 'gmail',
            'sync_level': 'contacts',
        })
        self.assertFalse(mailbox.owner_user_id)
        self.assertFalse(mailbox._has_working_credentials())
        self.assertEqual(mailbox.health_status, 'error')

    def test_shared_microsoft_mailbox_still_requires_an_owner(self):
        """The Microsoft rule must survive being made provider-aware."""
        with self.assertRaises(UserError):
            self.Mailbox.create({
                'email': 'shared_ms@test.local', 'provider': 'outlook',
                'sync_level': 'contacts',
            })

    # ------------------------------------------------------------------ #
    # Sending — the author's default-mailbox path
    # ------------------------------------------------------------------ #
    def test_gmail_user_sends_from_their_default_mailbox(self):
        mailbox = self._gmail_mailbox()
        self.user.x_default_mailbox_id = mailbox
        mail = self.env['mail.mail'].with_user(self.user).sudo().create({
            'subject': 'Hi', 'body_html': '<p>x</p>',
            'email_to': 'customer@example.com',
            'author_id': self.user.partner_id.id,
        })

        resolved_mailbox, account = mail._resolve_route()

        self.assertEqual(resolved_mailbox, mailbox)
        self.assertEqual(account, self.account)

    def test_shared_gmail_default_mailbox_sends_as_the_service_account(self):
        """Gmail has no SendAs: a shared mailbox must send with its own
        credentials, not the author's personal token."""
        service = self.Account.create({
            'email': 'sales@test.local', 'provider': 'gmail',
            'user_id': False, 'refresh_token': 'service-refresh',
        })
        mailbox = self.Mailbox.create({
            'email': 'sales@test.local', 'provider': 'gmail',
        })
        self.user.x_default_mailbox_id = mailbox
        mail = self.env['mail.mail'].with_user(self.user).sudo().create({
            'subject': 'Hi', 'body_html': '<p>x</p>',
            'email_to': 'customer@example.com',
            'author_id': self.user.partner_id.id,
        })

        resolved_mailbox, account = mail._resolve_route()

        self.assertEqual(resolved_mailbox, mailbox)
        self.assertEqual(account, service)
        self.assertFalse(account.user_id)
        self.assertNotEqual(account, self.account)

    def test_missing_credentials_error_names_the_right_provider(self):
        """A Gmail user must not be told to connect Microsoft.

        The reason comes from the router that made the decision, rather than
        being reconstructed afterwards by walking the same tree a second time -
        two implementations of one decision can disagree, and did.
        """
        self.account.write({'refresh_token_encrypted': False})
        mailbox = self._gmail_mailbox()
        self.user.x_default_mailbox_id = mailbox
        mail = self.env['mail.mail'].with_user(self.user).sudo().create({
            'subject': 'Hi', 'body_html': '<p>x</p>',
            'email_to': 'customer@example.com',
            'author_id': self.user.partner_id.id,
        })

        with self.assertRaises(RoutingError) as ctx:
            mail._resolve_route()
        self.assertIn('Gmail', str(ctx.exception))
        self.assertNotIn('Microsoft', str(ctx.exception))
