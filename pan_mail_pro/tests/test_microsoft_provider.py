# -*- coding: utf-8 -*-
"""Microsoft Graph client: the OAuth token lifecycle.

The rest of the Graph client is covered indirectly by the routing, composer and
sync suites, which drive it through `mock_graph` in common.py. That fixture
stubs `get_valid_token` outright, so the token lifecycle itself — refresh,
rotation, expiry buffer, revocation — was the one part of the provider that
nothing exercised. Gmail had these tests from the start; Microsoft is the
provider customers actually run, so it needs the same floor.

Mirrors `test_google_provider.py::TestGoogleProvider` token-lifecycle block on
purpose: where the two providers must behave the same, the tests read the same,
and the places they legitimately differ (Microsoft rotates the refresh token,
Google usually omits it) are asserted rather than assumed.

HTTP is mocked at the requests boundary. No real network, no Azure app.
"""
from datetime import timedelta

from odoo import fields
from unittest.mock import MagicMock, patch

import requests

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.pan_mail_pro.models.mail_provider_client import (
    ERROR_THROTTLED,
    ERROR_UNAVAILABLE,
    get_provider_client,
)
from .common import registry_test_mode

# Patch requests.post specifically, not the whole module — the client catches
# requests.exceptions.RequestException, which must stay a real class.
GRAPH_POST = 'odoo.addons.pan_mail_pro.models.providers.microsoft.graph_client.requests.post'
GRAPH_GET = 'odoo.addons.pan_mail_pro.models.providers.microsoft.graph_client.requests.get'
GRAPH_DELETE = 'odoo.addons.pan_mail_pro.models.providers.microsoft.graph_client.requests.delete'


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestMicrosoftTokenLifecycle(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Account = cls.env['pan.mail.account']
        cls.client = get_provider_client(cls.env, 'outlook')
        cls.user = cls.env['res.users'].create({
            'name': 'Graph User', 'login': 'graph_user@test.local',
            'email': 'graph_user@test.local',
        })
        cls.env['pan.mail.provider'].create({
            'provider': 'outlook',
            'client_id': 'test-client-id',
            'tenant_id': '11111111-2222-3333-4444-555555555555',
        })

    def _account(self, **vals):
        base = {
            'email': 'graph_user@test.local',
            'provider': 'outlook',
            'user_id': self.user.id,
        }
        base.update(vals)
        return self.Account.create(base)

    def _ok_response(self, payload):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = payload
        return resp

    def _http_error(self, payload):
        """A real requests exception carrying a Microsoft error body."""
        resp = MagicMock()
        resp.json.return_value = payload
        exc = requests.exceptions.RequestException('400 Client Error')
        exc.response = resp
        return exc

    # ------------------------------------------------------------------ #
    # Code exchange
    # ------------------------------------------------------------------ #
    def test_exchange_code_returns_tokens(self):
        with patch(GRAPH_POST, return_value=self._ok_response(
                {'access_token': 'AT', 'refresh_token': 'RT', 'expires_in': 3600})):
            tokens = self.client._exchange_code_for_tokens('code', 'https://odoo.test/cb')

        self.assertEqual(tokens['access_token'], 'AT')
        self.assertEqual(tokens['refresh_token'], 'RT')
        self.assertGreater(tokens['token_expiry'], fields.Datetime.now())

    def test_exchange_code_failure_raises_user_error(self):
        """A failed exchange must surface as a UserError, not a raw HTTP error:
        it happens inside the OAuth callback, where the user is watching."""
        with patch(GRAPH_POST, side_effect=self._http_error(
                {'error': 'invalid_client', 'error_description': 'bad secret'})):
            with self.assertRaises(UserError):
                self.client._exchange_code_for_tokens('code', 'https://odoo.test/cb')

    # ------------------------------------------------------------------ #
    # get_valid_token
    # ------------------------------------------------------------------ #
    def test_get_valid_token_returns_live_token_without_refresh(self):
        account = self._account(
            access_token='still-good', refresh_token='r',
            token_expiry=fields.Datetime.now() + timedelta(hours=1))
        with patch(GRAPH_POST) as post:
            token = self.client.get_valid_token(account)
            post.assert_not_called()
        self.assertEqual(token, 'still-good')

    def test_token_inside_the_five_minute_buffer_is_refreshed_early(self):
        """A token valid for two more minutes is refreshed now.

        The buffer is the point: a send that starts with three minutes left
        must not have the token expire mid-flight, between the draft POST and
        the send POST.
        """
        account = self._account(
            access_token='nearly-stale', refresh_token='the-refresh',
            token_expiry=fields.Datetime.now() + timedelta(minutes=2))
        with patch(GRAPH_POST, return_value=self._ok_response(
                {'access_token': 'fresh', 'refresh_token': 'rotated', 'expires_in': 3600})) as post:
            token = self.client.get_valid_token(account)
            post.assert_called_once()

        self.assertEqual(token, 'fresh')

    def test_token_outside_the_buffer_is_left_alone(self):
        """The other side of the buffer boundary — six minutes is not urgent."""
        account = self._account(
            access_token='fine', refresh_token='r',
            token_expiry=fields.Datetime.now() + timedelta(minutes=6))
        with patch(GRAPH_POST) as post:
            self.assertEqual(self.client.get_valid_token(account), 'fine')
            post.assert_not_called()

    def test_get_valid_token_refreshes_when_expired(self):
        account = self._account(
            access_token='stale', refresh_token='old-refresh',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        with patch(GRAPH_POST, return_value=self._ok_response(
                {'access_token': 'fresh', 'refresh_token': 'rotated', 'expires_in': 3600})):
            token = self.client.get_valid_token(account)

        self.assertEqual(token, 'fresh')
        account.invalidate_recordset()
        self.assertEqual(account._get_access_token(), 'fresh')
        # Microsoft rotates the refresh token on every refresh; the new one must
        # be stored or the next refresh replays a spent token.
        self.assertEqual(account._get_refresh_token(), 'rotated')
        self.assertGreater(account.token_expiry, fields.Datetime.now())

    def test_refresh_without_a_new_refresh_token_keeps_the_old_one(self):
        """Rotation is Microsoft's norm, not its contract. When the response
        omits the refresh token the stored one must survive — clearing it would
        silently disconnect the account an hour later."""
        account = self._account(
            access_token='stale', refresh_token='still-mine',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        with patch(GRAPH_POST, return_value=self._ok_response(
                {'access_token': 'fresh', 'expires_in': 3600})):
            self.client.get_valid_token(account)

        account.invalidate_recordset()
        self.assertEqual(account._get_refresh_token(), 'still-mine')

    # ------------------------------------------------------------------ #
    # A grant from before the identity was kept learns it at a refresh (#351)
    # ------------------------------------------------------------------ #
    def test_a_refresh_reads_me_once_for_a_grant_that_never_said_who_it_is(self):
        """Emovr: the migration wrote `info@` on an account whose sign-in is
        anna@stalero. The first refresh asks `/me` and keeps the answer; the
        address the mailboxes route on is left alone."""
        account = self._account(
            email='info@emovr.test', access_token='stale', refresh_token='r',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        me = self._ok_response({'id': 'obj-anna', 'mail': 'anna@stalero.test',
                                'userPrincipalName': 'anna@stalero.test',
                                'displayName': 'Anna'})
        with patch(GRAPH_POST, return_value=self._ok_response(
                {'access_token': 'fresh', 'expires_in': 3600})), \
                patch(GRAPH_GET, return_value=me) as get:
            self.client.get_valid_token(account)
        get.assert_called_once()
        self.assertEqual(get.call_args.kwargs['headers']['Authorization'], 'Bearer fresh')
        self.assertEqual(account.provider_user_id, 'obj-anna')
        self.assertEqual(account.principal_name, 'anna@stalero.test')
        self.assertEqual(account.identity_name, 'Anna')
        self.assertEqual(account.email, 'info@emovr.test')
        self.assertEqual(account._sign_in_address(), 'anna@stalero.test')

        # Known now: the next refresh asks nothing.
        account.token_expiry = fields.Datetime.now() - timedelta(minutes=1)
        with patch(GRAPH_POST, return_value=self._ok_response(
                {'access_token': 'fresher', 'expires_in': 3600})), \
                patch(GRAPH_GET) as get:
            self.client.get_valid_token(account)
        get.assert_not_called()

    def test_a_grant_that_knows_its_identity_is_not_asked_again(self):
        account = self._account(
            access_token='stale', refresh_token='r', principal_name='graph_user@test.local',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        with patch(GRAPH_POST, return_value=self._ok_response(
                {'access_token': 'fresh', 'expires_in': 3600})), \
                patch(GRAPH_GET) as get:
            self.client.get_valid_token(account)
        get.assert_not_called()
        self.assertFalse(account.provider_user_id)

    def test_me_not_answering_writes_nothing_and_the_refresh_still_works(self):
        account = self._account(
            access_token='stale', refresh_token='r',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        with patch(GRAPH_POST, return_value=self._ok_response(
                {'access_token': 'fresh', 'expires_in': 3600})), \
                patch(GRAPH_GET, side_effect=requests.exceptions.ConnectionError('down')):
            self.assertEqual(self.client.get_valid_token(account), 'fresh')
        self.assertFalse(account.principal_name)
        self.assertFalse(account.provider_user_id)

    def test_a_delegation_refusal_names_the_principal_not_the_stale_address(self):
        account = self._account(email='info@emovr.test',
                                principal_name='anna@stalero.test')
        mailbox = MagicMock(email='verkoop@emovr.test')
        exc = self._http_error({'error': {'code': 'ErrorAccessDenied'}})
        reason = self.client._delegation_denied_reason(exc, account, mailbox)
        self.assertIn('anna@stalero.test', reason)
        self.assertNotIn('info@emovr.test', reason)

    def test_no_expiry_and_no_access_token_raises(self):
        """An account that was never authorized must say so, not return None
        and fail later with an opaque 401 from Graph."""
        account = self._account(refresh_token='r')
        with self.assertRaises(UserError) as ctx:
            self.client.get_valid_token(account)
        self.assertIn('connect', str(ctx.exception).lower())

    # ------------------------------------------------------------------ #
    # refresh_access_token failure modes
    # ------------------------------------------------------------------ #
    def test_refresh_without_a_refresh_token_raises(self):
        account = self._account(access_token='a')
        with self.assertRaises(UserError) as ctx:
            self.client.refresh_access_token(account)
        self.assertIn('reconnect', str(ctx.exception).lower())

    def test_invalid_grant_tells_the_user_to_reconnect(self):
        """A revoked refresh token, an expired one, or a changed password must
        surface as a reconnect prompt, distinct from a transient failure.

        The client also clears the dead tokens as defense-in-depth, but that
        write is best-effort: it lands only if the caller commits, and Odoo
        rolls it back when this UserError propagates out of a request. So the
        *message* is the contract worth pinning — same reasoning as the Gmail
        equivalent.
        """
        account = self._account(
            access_token='stale', refresh_token='revoked',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        with patch(GRAPH_POST, side_effect=self._http_error({'error': 'invalid_grant'})):
            with self.assertRaises(UserError) as ctx:
                self.client.get_valid_token(account)

        self.assertIn('reconnect', str(ctx.exception).lower())

    def test_a_revoked_token_is_cleared_even_though_the_refresh_raised(self):
        """The clear outlives the raise. The sync cron runs each mailbox in a
        savepoint and a request rolls back on a UserError, so a clear written
        in the same transaction never landed: the account stayed connected,
        was retried every minute and recorded `oauth.token_revoked` every
        minute, and nobody was asked to reconnect.

        `_revoke_refresh_token` writes on a cursor of its own; under registry
        test mode that cursor is a savepoint on this test's, so the write is
        visible here and rolls back with the test. Not `assertRaises`: Odoo's
        wraps the call in a savepoint it rolls back, which is the very thing
        the clear has to survive.
        """
        account = self._account(
            access_token='stale', refresh_token='revoked',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        self.assertTrue(account.connected)
        with registry_test_mode(self), \
                patch(GRAPH_POST, side_effect=self._http_error({'error': 'invalid_grant'})):
            try:
                self.client.get_valid_token(account)
            except UserError as e:
                self.assertIn('reconnect', str(e).lower())
            else:
                self.fail('invalid_grant did not raise')

        self.assertFalse(account.refresh_token_encrypted)
        self.assertFalse(account.access_token_encrypted)
        self.assertFalse(account.token_expiry)
        self.assertFalse(account.connected)
        row = self.env['pan.mail.error'].search([('code', '=', 'oauth.token_revoked')], limit=1)
        self.assertEqual(row.account_id, account)

    def test_a_locked_row_is_cleared_in_this_transaction_instead(self):
        """The own cursor locks the row NOWAIT. When this transaction already
        holds it, or created it, the other cursor cannot have it: the helper
        says so and clears the tokens in-transaction, which is what the
        caller used to get. Here the cursor itself is made to fail, which is
        the branch a test cursor on the same connection never takes."""
        account = self._account(
            access_token='stale', refresh_token='revoked',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        with patch.object(self.env.registry, 'cursor',
                          side_effect=LookupError('row locked by this transaction')), \
                patch(GRAPH_POST, side_effect=self._http_error({'error': 'invalid_grant'})), \
                self.assertLogs('odoo.addons.pan_mail_pro.models.mail_provider_client',
                                level='WARNING') as logs:
            # Not `assertRaises`: its savepoint would roll the in-transaction
            # clear back, which is the thing this test reads afterwards.
            try:
                self.client.get_valid_token(account)
            except UserError:
                pass
            else:
                self.fail('invalid_grant did not raise')

        self.assertFalse(account.refresh_token_encrypted)
        self.assertFalse(account.access_token_encrypted)
        self.assertFalse(account.connected)
        self.assertTrue(any('in this transaction' in line for line in logs.output))

    def test_invalid_client_blames_the_secret_and_keeps_the_tokens(self):
        """An expired or mistyped app secret in Azure is the administrator's
        problem, not this user's. It used to clear every user's refresh token
        as it went, so fixing the secret still left the whole company
        re-consenting. Now it names the secret and touches nothing."""
        account = self._account(
            access_token='stale', refresh_token='r',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        with patch(GRAPH_POST, side_effect=self._http_error({
                'error': 'invalid_client',
                'error_description': 'AADSTS7000222: The provided client secret keys are expired'})):
            with self.assertRaises(UserError) as ctx:
                self.client.get_valid_token(account)

        self.assertIn('Client Secret', str(ctx.exception))
        self.assertNotIn('reconnect', str(ctx.exception).lower())
        account.invalidate_recordset()
        self.assertEqual(account._get_refresh_token(), 'r')

    def test_a_long_retry_after_is_not_slept_inside_the_cron(self):
        """Graph asks for two minutes: the mailbox records it and the next
        run tries again, instead of the worker sleeping through every other
        mailbox's turn."""
        throttled = MagicMock()
        throttled.status_code = 429
        throttled.headers = {'Retry-After': '120'}
        with patch(GRAPH_GET, return_value=throttled), \
                patch('odoo.addons.pan_mail_pro.models.providers.microsoft.graph_client.time.sleep') as sleep:
            with self.assertRaisesRegex(UserError, 'asked to wait'):
                self.client._request_with_retry('get', 'https://graph.microsoft.com/v1.0/me', {})
        sleep.assert_not_called()

    def test_a_send_is_never_repeated_after_a_timeout(self):
        """The answer to /send was lost, not the send: Microsoft may well have
        delivered it. Retrying it is a customer mailed twice; a 429, which
        means refused, is still retried."""
        with patch(GRAPH_POST, side_effect=requests.exceptions.Timeout('slow')) as post, \
                patch('odoo.addons.pan_mail_pro.models.providers.microsoft.graph_client.time.sleep'):
            with self.assertRaises(requests.exceptions.Timeout):
                self.client._request_with_retry(
                    'post', 'https://graph.microsoft.com/v1.0/me/messages/x/send', {},
                    idempotent=False)
        self.assertEqual(post.call_count, 1)
        refused = MagicMock()
        refused.status_code = 429
        refused.headers = {'Retry-After': '1'}
        fine = MagicMock()
        fine.status_code = 202
        with patch(GRAPH_POST, side_effect=[refused, fine]) as post, \
                patch('odoo.addons.pan_mail_pro.models.providers.microsoft.graph_client.time.sleep'):
            response = self.client._request_with_retry(
                'post', 'https://graph.microsoft.com/v1.0/me/messages/x/send', {},
                idempotent=False)
        self.assertIs(response, fine)

    def test_a_short_retry_after_is_honoured(self):
        throttled = MagicMock()
        throttled.status_code = 429
        throttled.headers = {'Retry-After': '3'}
        fine = MagicMock()
        fine.status_code = 200
        with patch(GRAPH_GET, side_effect=[throttled, fine]), \
                patch('odoo.addons.pan_mail_pro.models.providers.microsoft.graph_client.time.sleep') as sleep:
            response = self.client._request_with_retry('get', 'https://graph.microsoft.com/v1.0/me', {})
        self.assertIs(response, fine)
        sleep.assert_called_once_with(3)

    def test_transient_refresh_error_is_not_a_reconnect_prompt(self):
        """A network blip must NOT tell the user their connection is revoked —
        and must not clear tokens that are still perfectly good."""
        account = self._account(
            access_token='stale', refresh_token='still-valid',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        with patch(GRAPH_POST, side_effect=self._http_error(
                {'error': 'temporarily_unavailable',
                 'error_description': 'Service is temporarily unavailable'})):
            with self.assertRaises(UserError) as ctx:
                self.client.get_valid_token(account)

        self.assertNotIn('reconnect', str(ctx.exception).lower())
        account.invalidate_recordset()
        self.assertEqual(account._get_refresh_token(), 'still-valid')

    def test_error_body_that_is_not_json_still_raises_cleanly(self):
        """Graph fronted by a proxy can return HTML. Parsing it must not turn a
        refresh failure into an unhandled ValueError."""
        resp = MagicMock()
        resp.json.side_effect = ValueError('not json')
        exc = requests.exceptions.RequestException('502 Bad Gateway')
        exc.response = resp
        account = self._account(
            access_token='stale', refresh_token='r',
            token_expiry=fields.Datetime.now() - timedelta(minutes=1))
        with patch(GRAPH_POST, side_effect=exc):
            with self.assertRaises(UserError):
                self.client.get_valid_token(account)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestGraphAuthorizationScopes(TransactionCase):
    """The scope list is the permission list, and there is only one of each.

    A token carries the scopes that were *requested*. A permission granted in
    the Azure portal and left out of this URL simply is not in the token, which
    is how the draft->send flow ran for so long on Mail.ReadWrite alone: it
    worked wherever an admin had also granted Mail.Send tenant-wide, and 403'd
    where consent was incremental. Gmail has had this test since it was
    written; Graph is the provider actually in production and had none.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.client = get_provider_client(cls.env, 'outlook')
        cls.env['pan.mail.provider'].create({
            'provider': 'outlook',
            'client_id': 'test-client-id',
            'tenant_id': '11111111-2222-3333-4444-555555555555',
        })

    def test_both_halves_of_the_draft_then_send_flow_are_requested(self):
        url = self.client.get_authorization_url(
            'https://odoo.test/microsoft_oauth/callback', state='abc')
        for scope in ('Mail.ReadWrite', 'Mail.ReadWrite.Shared',
                      'Mail.Send', 'Mail.Send.Shared',
                      'offline_access', 'User.Read'):
            with self.subTest(scope=scope):
                self.assertIn(scope, url)
        self.assertIn('state=abc', url)

    def test_the_documented_permissions_are_the_requested_ones(self):
        """Four places used to disagree about this list. The manifest is the
        one a buyer reads before configuring Azure, so it is the one pinned."""
        import ast
        import pathlib
        manifest_path = pathlib.Path(__file__).resolve().parent.parent / '__manifest__.py'
        described = ast.literal_eval(manifest_path.read_text())['description']
        url = self.client.get_authorization_url(
            'https://odoo.test/microsoft_oauth/callback')
        for scope in ('Mail.ReadWrite', 'Mail.ReadWrite.Shared',
                      'Mail.Send', 'Mail.Send.Shared'):
            with self.subTest(scope=scope):
                self.assertIn(scope, described)
                self.assertIn(scope, url)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestGraphDelegationRefused(TransactionCase):
    """What a shared mailbox refuses, said in words that name the right person.

    Exchange refuses a send on a shared address with `ErrorAccessDenied`
    (no Full Access, on the draft) or `ErrorSendAsDenied` (no Send As, on
    the send). The identity it refused is the account's address, which is
    not always the Odoo user's: the raw Graph line sent admins to the wrong
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.client = get_provider_client(cls.env, 'outlook')
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        cls.user = cls.env['res.users'].create({
            'name': 'Anna', 'login': 'anna@test.local', 'email': 'anna@test.local',
        })
        # Connected as somebody else: the customer case.
        cls.account = cls.env['pan.mail.account'].create({
            'email': 'danielle@test.local', 'provider': 'outlook',
            'user_id': cls.user.id, 'refresh_token': 'r', 'access_token': 'a',
        })
        cls.mailbox = cls.env['pan.mail.mailbox'].create({'email': 'sales@test.local'})

    def _response(self, status_code, payload=None):
        resp = MagicMock()
        resp.status_code = status_code
        resp.json.return_value = payload or {}
        resp.raise_for_status.return_value = None
        return resp

    def _refusal(self, code, status_code=403):
        """A response whose raise_for_status raises with a Graph error body."""
        resp = self._response(status_code, {'error': {'code': code, 'message': 'denied'}})
        exc = requests.exceptions.HTTPError(f'{status_code} Client Error')
        exc.response = resp
        resp.raise_for_status.side_effect = exc
        return resp

    def _send(self, refusal):
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'body_html': '<p>Hi</p>', 'email_to': 'to@example.com',
            'author_id': self.user.partner_id.id,
        })
        with patch.object(type(self.client), 'get_valid_token', return_value='t'), \
                patch(GRAPH_POST, return_value=refusal):
            return self.client.send_email_via_graph(mail, self.mailbox, self.account)

    def test_a_denied_send_names_the_identity_exchange_refused(self):
        for code in ('ErrorSendAsDenied', 'ErrorAccessDenied'):
            with self.subTest(code=code):
                result = self._send(self._refusal(code))
                self.assertFalse(result['success'])
                self.assertEqual(
                    result['error'],
                    'danielle@test.local cannot send from sales@test.local. An '
                    'administrator grants Full Access and Send As on that address '
                    'in the Exchange admin center.')

    def test_another_refusal_keeps_graphs_own_words(self):
        result = self._send(self._refusal('ErrorMessageSizeExceeded'))
        self.assertFalse(result['success'])
        self.assertNotIn('Full Access', result['error'])
        self.assertIn('Graph API error', result['error'])


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestGraphFailedSendLeavesNoDraft(TransactionCase):
    """Graph sends draft-then-send, so a send that fails after the first POST
    leaves a finished draft in the user's Outlook Drafts. `mail.mail` retries
    a throttled mail, so one stuck send used to grow a draft per minute."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.client = get_provider_client(cls.env, 'outlook')
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        cls.user = cls.env['res.users'].create({
            'name': 'Bram', 'login': 'bram@test.local', 'email': 'bram@test.local',
        })
        cls.account = cls.env['pan.mail.account'].create({
            'email': 'bram@test.local', 'provider': 'outlook',
            'user_id': cls.user.id, 'refresh_token': 'r', 'access_token': 'a',
        })
        cls.mailbox = cls.env['pan.mail.mailbox'].create({'email': 'orders@test.local'})

    def _response(self, status_code, payload=None, headers=None):
        resp = MagicMock()
        resp.status_code = status_code
        resp.headers = headers or {}
        resp.json.return_value = payload or {}
        resp.raise_for_status.return_value = None
        return resp

    def _draft(self):
        return self._response(201, {
            'id': 'draft-1', 'internetMessageId': '<d@test.local>', 'conversationId': 'conv',
        })

    def _send(self, on_send, on_delete=None):
        """A send whose draft POST succeeds and whose `/send` answers `on_send`."""
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'body_html': '<p>Hi</p>', 'email_to': 'to@example.com',
            'author_id': self.user.partner_id.id,
        })

        def post(url, headers=None, json=None, timeout=None, **kwargs):
            return on_send if url.endswith('/send') else self._draft()

        with patch.object(type(self.client), 'get_valid_token', return_value='t'), \
                patch(GRAPH_POST, side_effect=post), \
                patch(GRAPH_DELETE, **(on_delete or {'return_value': self._response(204)})) as delete:
            result = self.client.send_email_via_graph(mail, self.mailbox, self.account)
        return result, delete

    def test_a_throttled_send_discards_its_draft(self):
        throttled = self._response(429, headers={'Retry-After': '90'})
        result, delete = self._send(throttled)

        self.assertFalse(result['success'])
        self.assertEqual(result['error_code'], ERROR_THROTTLED)
        delete.assert_called_once()
        url = delete.call_args.args[0]
        self.assertTrue(url.endswith('/users/orders@test.local/messages/draft-1'), url)

    def test_a_refused_send_discards_its_draft(self):
        refused = self._response(403, {'error': {'code': 'ErrorMessageSizeExceeded',
                                               'message': 'too big'}})
        refused.raise_for_status.side_effect = requests.exceptions.HTTPError('403', response=refused)
        result, delete = self._send(refused)

        self.assertFalse(result['success'])
        self.assertIn('Graph API error', result['error'])
        delete.assert_called_once()

    def test_a_failed_discard_does_not_change_the_result(self):
        """The user needs the send's own verdict; the cleanup is a footnote."""
        throttled = self._response(429, headers={'Retry-After': '90'})
        with self.assertLogs('odoo.addons.pan_mail_pro.models.providers.microsoft.graph_client',
                             'WARNING') as logs:
            result, delete = self._send(
                throttled, on_delete={'side_effect': requests.exceptions.ConnectionError('gone')})

        self.assertFalse(result['success'])
        self.assertEqual(result['error_code'], ERROR_THROTTLED)
        self.assertEqual(result['retry_after'], 90)
        delete.assert_called_once()
        self.assertTrue(any('discard draft draft-1' in line for line in logs.output), logs.output)

    def _bad_gateway(self):
        down = self._response(502, {'error': {'code': 'UnknownError', 'message': ''}})
        down.raise_for_status.side_effect = requests.exceptions.HTTPError('502', response=down)
        return down

    def test_an_outage_before_send_can_be_tried_again(self):
        """13-11-2026: Microsoft answered 502 on the draft POST all morning.
        Nothing was accepted, so the mail may wait and go again."""
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'body_html': '<p>Hi</p>', 'email_to': 'to@example.com',
            'author_id': self.user.partner_id.id,
        })
        with patch.object(type(self.client), 'get_valid_token', return_value='t'), \
                patch(GRAPH_POST, return_value=self._bad_gateway()):
            result = self.client.send_email_via_graph(mail, self.mailbox, self.account)

        self.assertFalse(result['success'])
        self.assertEqual(result['error_code'], ERROR_UNAVAILABLE)

    def test_no_connection_before_send_can_be_tried_again(self):
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'body_html': '<p>Hi</p>', 'email_to': 'to@example.com',
            'author_id': self.user.partner_id.id,
        })
        with patch.object(type(self.client), 'get_valid_token', return_value='t'), \
                patch(GRAPH_POST, side_effect=requests.exceptions.ConnectionError('gone')):
            result = self.client.send_email_via_graph(mail, self.mailbox, self.account)

        self.assertEqual(result['error_code'], ERROR_UNAVAILABLE)

    def test_an_outage_on_send_itself_is_not_tried_again(self):
        """A 502 on `/send` may hide a mail that left: retrying it risks a
        duplicate to the customer, so it fails as before."""
        result, _delete = self._send(self._bad_gateway())

        self.assertFalse(result['success'])
        self.assertNotEqual(result['error_code'], ERROR_UNAVAILABLE)

    def test_a_refusal_before_send_is_not_an_outage(self):
        refused = self._response(400, {'error': {'code': 'ErrorInvalidRecipients', 'message': 'no'}})
        refused.raise_for_status.side_effect = requests.exceptions.HTTPError('400', response=refused)
        mail = self.env['mail.mail'].create({
            'subject': 'Hello', 'body_html': '<p>Hi</p>', 'email_to': 'to@example.com',
            'author_id': self.user.partner_id.id,
        })
        with patch.object(type(self.client), 'get_valid_token', return_value='t'), \
                patch(GRAPH_POST, return_value=refused):
            result = self.client.send_email_via_graph(mail, self.mailbox, self.account)

        self.assertNotEqual(result['error_code'], ERROR_UNAVAILABLE)

    def test_a_sent_mail_is_not_deleted(self):
        """Graph moves the draft to Sent Items on send; a DELETE after a
        success would remove the sent copy, which is worse than a stray draft."""
        result, delete = self._send(self._response(202))

        self.assertTrue(result['success'])
        delete.assert_not_called()


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestGraphAttachmentFailureIsRecorded(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.client = get_provider_client(cls.env, 'outlook')
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        cls.user = cls.env['res.users'].create({
            'name': 'Cas', 'login': 'cas@test.local', 'email': 'cas@test.local',
        })
        cls.account = cls.env['pan.mail.account'].create({
            'email': 'cas@test.local', 'provider': 'outlook',
            'user_id': cls.user.id, 'refresh_token': 'r', 'access_token': 'a',
        })
        cls.mailbox = cls.env['pan.mail.mailbox'].create({'email': 'support@test.local'})

    def test_an_attachment_failure_keeps_the_message_and_leaves_a_row(self):
        """The contract says an attachment failure must not sink the message.
        It also must not be silent: the mail is then in Odoo looking complete
        when it is not, and the only trace was a log line."""
        refused = MagicMock()
        refused.status_code = 404
        refused.headers = {}
        refused.json.return_value = {'error': {'code': 'ErrorItemNotFound', 'message': 'gone'}}
        refused.raise_for_status.side_effect = requests.exceptions.HTTPError('404', response=refused)
        with patch.object(type(self.client), 'get_valid_token', return_value='t'), \
                patch(GRAPH_GET, return_value=refused):
            attachments = self.client.get_message_attachments(self.account, self.mailbox, 'MSG-1')

        self.assertEqual(attachments, [])
        row = self.env['pan.mail.error'].search(
            [('code', '=', 'incoming.attachments_failed')], limit=1)
        self.assertTrue(row)
        self.assertEqual(row.level, 'warning')
        self.assertEqual(row.account_id, self.account)
        self.assertEqual(row.provider, 'outlook')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestGraphCredentialTest(TransactionCase):
    """The check the provider form runs on save.

    Before it, the only feedback an Azure registration got was `status`, which
    reads "Not Connected" both for three correct fields nobody has signed in
    to yet and for three wrong ones. The difference surfaced at the consent
    screen, after the admin had emailed everybody to go and sign in.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.client = get_provider_client(cls.env, 'outlook')
        cls.provider = cls.env['pan.mail.provider'].create({
            'provider': 'outlook',
            'client_id': 'test-client-id',
            'client_secret': 'test-secret',
            'tenant_id': '11111111-2222-3333-4444-555555555555',
        })

    def _response(self, status_code, payload):
        resp = MagicMock()
        resp.status_code = status_code
        resp.json.return_value = payload
        return resp

    def test_azure_is_asked_for_an_app_token_not_a_user_one(self):
        """The client-credentials grant is the only check that needs no user —
        which is the whole point, since there is nobody signed in yet."""
        with patch(GRAPH_POST) as post:
            post.return_value = self._response(200, {'access_token': 'app-token'})
            result = self.client.test_credentials()

        self.assertTrue(result['success'])
        url, kwargs = post.call_args[0][0], post.call_args[1]
        self.assertIn('11111111-2222-3333-4444-555555555555', url)
        self.assertEqual(kwargs['data']['grant_type'], 'client_credentials')
        self.assertEqual(kwargs['data']['client_secret'], 'test-secret')

    def test_a_rejected_secret_names_the_field_to_fix(self):
        """AADSTS7000215 is accurate and unreadable, and names no field an
        admin can see on this form."""
        with patch(GRAPH_POST) as post:
            post.return_value = self._response(401, {
                'error': 'invalid_client',
                'error_description':
                    'AADSTS7000215: Invalid client secret provided.\r\n'
                    'Trace ID: abc\r\nCorrelation ID: def',
            })
            result = self.client.test_credentials()

        self.assertFalse(result['success'])
        self.assertIn('Client Secret Value', result['message'])
        # Azure's own sentence is kept, its trace ids are not.
        self.assertIn('AADSTS7000215', result['message'])
        self.assertNotIn('Trace ID', result['message'])

    def test_an_unknown_tenant_points_at_the_tenant_field(self):
        """The mistake this button exists for: the Client Secret pasted into
        the Tenant ID box. Azure answers about a tenant it cannot find."""
        with patch(GRAPH_POST) as post:
            post.return_value = self._response(400, {
                'error': 'invalid_request',
                'error_description': 'AADSTS90002: Tenant not found.',
            })
            result = self.client.test_credentials()

        self.assertFalse(result['success'])
        self.assertIn('Directory (tenant) ID', result['message'])

    def test_inline_trace_ids_are_dropped_too(self):
        """Some refusals carry the trace id on the same line as the sentence."""
        with patch(GRAPH_POST) as post:
            post.return_value = self._response(400, {
                'error': 'invalid_request',
                'error_description': 'AADSTS90002: Tenant not found. '
                                     'Trace ID: abc Correlation ID: def',
            })
            result = self.client.test_credentials()

        self.assertIn('AADSTS90002', result['message'])
        self.assertNotIn('Trace ID', result['message'])

    def test_empty_fields_are_answered_without_calling_azure(self):
        self.provider.tenant_id = False
        with patch(GRAPH_POST) as post:
            result = self.client.test_credentials()

        post.assert_not_called()
        self.assertFalse(result['success'])
        self.assertIn('Directory (tenant) ID', result['message'])

    def test_saving_reports_the_verdict(self):
        with patch(GRAPH_POST) as post:
            post.return_value = self._response(200, {'access_token': 'app-token'})
            result = self.provider.verify_registration()
        self.assertIs(result['verified'], True)

        with patch(GRAPH_POST) as post:
            post.return_value = self._response(401, {'error': 'invalid_client'})
            result = self.provider.verify_registration()
        self.assertIs(result['verified'], False)
        self.assertTrue(result['message'])

    def test_google_is_verified_by_signing_in(self):
        """Google has no call that checks a client id and secret without a
        user, so the dialog skips straight to the sign-in."""
        self.provider.provider = 'gmail'
        with patch(GRAPH_POST) as post:
            result = self.provider.verify_registration()
        post.assert_not_called()
        self.assertIsNone(result['verified'])

    def test_signing_in_from_the_provider_form_is_the_consent_screen(self):
        """The credential test cannot check the Callback URL or the granted
        permissions. Only a real sign-in does, so the form offers one."""
        action = self.provider.action_connect_myself()
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertIn('login.microsoftonline.com', action['url'])
        self.assertIn('11111111-2222-3333-4444-555555555555', action['url'])

    def test_a_provider_without_a_registration_has_nothing_to_verify(self):
        """IMAP has no registration, so the form never opens the dialog and
        the method refuses rather than pretending to check."""
        self.provider.provider = 'imap'
        self.assertFalse(self.provider.uses_oauth)
        with self.assertRaises(UserError):
            self.provider.verify_registration()
