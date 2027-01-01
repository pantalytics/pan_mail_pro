# -*- coding: utf-8 -*-
import base64
import html
import logging
import mimetypes
import re
import requests
# `time` is not read here any more -- the retry loop lives in `http_utils`
# -- but the tests patch `graph_client.time.sleep`, which is the same
# `time` module, so it stays importable from this one.
import time  # noqa: F401
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from odoo import models, fields, api, _
from odoo.exceptions import UserError
from odoo.tools import consteq
from ....compat import attachment_bytes
from ... import encryption_utils
from .. import http_utils
from ...mail_provider_client import (
    FOLDER_ARCHIVE, FOLDER_DRAFTS, FOLDER_INBOX, FOLDER_JUNK,
    FOLDER_ROLES, FOLDER_SENT, FOLDER_TRASH, UNREAD_CAP,
    MAX_INCOMING_ATTACHMENT_BYTES,
    ERROR_ACCESS_DENIED, ERROR_THROTTLED, ERROR_UNAVAILABLE,
    ThrottledError, UnavailableError,
    access_shape, decode_jwt_claims, identity_shape, no_recipients_result,
)
from .. import mime_utils

_logger = logging.getLogger(__name__)

# Microsoft's OAuth endpoints. The same two URLs for every tenant on the public
# cloud, which is why they are constants and not settings: they were config
# parameters on the settings page, where the only thing an admin could do with
# them was mistype one - and a mistyped endpoint cannot be fixed from a UI that
# needs the endpoint to log you in.
AUTH_URL = 'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize'
TOKEN_URL = 'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token'
ADMIN_CONSENT_URL = 'https://login.microsoftonline.com/{tenant}/v2.0/adminconsent'
ADMIN_CONSENT_SCOPE = 'https://graph.microsoft.com/.default'

# The Pantalytics Mail Pro app: multitenant, a public client (no secret), so
# the authority is the work-and-school one. A personal outlook.com account is
# out on purpose. Its client id is not a constant: the platform hands it out
# with every start, and `pan.mail.provider.pantalytics_client_id` keeps the
# last one, which is what a refresh is made with.
PANTALYTICS_TENANT = 'organizations'
# What Microsoft answers when the tenant wants an administrator to approve
# the app before a user may consent: `consent_required`, or an access_denied
# whose description carries one of these.
ADMIN_CONSENT_CODES = ('AADSTS65001', 'AADSTS90094')

# Every delegated permission the consent screen asks for. The README and the
# manifest list the same names; `tests/test_microsoft_provider.py` holds the
# three to one another.
GRAPH_SCOPES = (
    'openid',
    'profile',
    'email',
    'offline_access',
    'User.Read',
    'Mail.ReadWrite',
    'Mail.ReadWrite.Shared',
    'Mail.Send',
    'Mail.Send.Shared',
)
# The two `inspect_mailbox` reads beyond what a sending grant carries: what an
# address is (rung 3) and whether it is a mailbox's own (rung 4). Asked for
# only when `INSPECT_SCOPES_PARAM` is set, because a scope in the request that
# the customer's registration does not carry turns every reconnect into a
# "needs admin approval" screen on a tenant without user consent. Off, the
# two rungs are skipped in silence and `address_kind` stays `mailbox`; rung 2
# and the send outcomes need nothing a sending grant lacks. Each is checked
# against the account's `granted_scopes` before the call is made: a probe
# that would 403 for want of consent is not a refusal of rights.
SCOPE_MAILBOX_SETTINGS = 'MailboxSettings.Read'
SCOPE_DIRECTORY_READ = 'User.ReadBasic.All'
INSPECT_SCOPES = (SCOPE_MAILBOX_SETTINGS, SCOPE_DIRECTORY_READ)
INSPECT_SCOPES_PARAM = 'pan_mail_pro.graph_inspect_scopes'

# What Azure's AADSTS codes mean in terms of the three fields on the provider
# form. Azure's own error_description is accurate and unreadable ("AADSTS7000215:
# Invalid client secret provided. Ensure the secret being sent in the request is
# the client secret value..."), and it names no field an admin can see. The raw
# text is still shown underneath; this is the line that says which box to fix.
AADSTS_HINTS = {
    'AADSTS7000215': 'The Client Secret Value is wrong. In Azure, under '
                     'Certificates & secrets, copy the Value column -- it is '
                     'shown once, right after you create the secret. The '
                     'Secret ID is a different string and is not used here.',
    'AADSTS7000222': 'The Client Secret Value has expired. Create a new secret '
                     'in Azure under Certificates & secrets and paste its '
                     'Value here.',
    'AADSTS700016': 'Azure does not know this Application (client) ID in this '
                    'directory. Check it and the Directory (tenant) ID against '
                    "the app registration's Overview page.",
    'AADSTS90002': 'Azure does not know this Directory (tenant) ID. Copy it '
                   "from the app registration's Overview page -- it is a GUID, "
                   'not the client secret.',
    'AADSTS900023': 'That is not a Directory (tenant) ID. Copy it from the app '
                    "registration's Overview page -- it is a GUID, not the "
                    'client secret.',
    'AADSTS50011': 'The Redirect URI on this form is not one of the redirect '
                   'URIs of the app registration. Paste it into Azure exactly '
                   'as it is shown here.',
}

# Microsoft's own ceiling on `internetMessageHeaders`: a sixth custom header
# is refused with InvalidInternetMessageHeaderCollection on the draft.
GRAPH_MAX_CUSTOM_HEADERS = 5

# Attachment size threshold: Graph API allows max 3MB per direct attachment upload.
# Larger files must use the upload session API (supports up to 150MB).
DIRECT_ATTACHMENT_LIMIT = 3 * 1024 * 1024  # 3MB in bytes


# The threading headers as MAPI properties, for when Graph does not hand back
# `internetMessageHeaders` at all. That happens — the property is optional, it
# only ever appears under an explicit `$select`, and Exchange drops it on some
# items — and when it does, In-Reply-To and References go missing, the matcher
# has nothing to resolve, and a reply to our own mail lands on a subject guess.
# These three properties are on the item itself and are always there.
HEADER_EXTENDED_PROPERTIES = {
    'String 0x1035': 'message-id',    # PidTagInternetMessageId
    'String 0x1039': 'references',    # PidTagInternetReferences
    'String 0x1042': 'in-reply-to',   # PidTagInReplyToId
}
HEADER_EXTENDED_PROPERTIES_FILTER = ' or '.join(
    "id eq '%s'" % prop_id for prop_id in HEADER_EXTENDED_PROPERTIES
)


def _send_result(success, error=None, error_code=None, message_id=None,
                 thread_id=None, draft_id=None, **extra):
    """A normalized send result (see the contract), every key present.

    `draft_id` is Graph's own addition: the draft a send went out as, or the
    draft `save_draft` asked for. `extra` carries `retry_after` on a throttle.
    """
    return {
        'success': success,
        'error': error,
        'error_code': error_code,
        'message_id': message_id,
        'thread_id': thread_id,
        'draft_id': draft_id,
        **extra,
    }


class MicrosoftGraphClient(models.AbstractModel):
    """Microsoft 365 implementation of the `mail.provider.client` contract.

    Everything Graph-specific lives here: URLs, OAuth endpoints, the
    draft-then-send flow, the 3MB attachment threshold, and the shapes of
    Graph's JSON payloads. Callers see only the normalized structures
    documented in `mail_provider_client.py`.
    """
    _name = 'microsoft.graph.client'
    _inherit = 'mail.provider.client'
    _description = 'Microsoft Graph API Client'

    # Microsoft 365 supports send-as on shared mailboxes: a user sends with
    # their own delegated token, given SendAs rights in Exchange.
    supports_shared_mailbox = True
    supported_mailbox_types = ('personal', 'shared')
    # Azure answers "are these three fields the ones I issued?" on its own
    # token endpoint, with no user and no consent — see `test_credentials`.
    supports_credential_test = True
    # Exchange admin center, Recipients > Mailboxes: where a shared mailbox is
    # created and where Full Access and Send As are granted.
    admin_console_url = 'https://admin.exchange.microsoft.com/#/mailboxes'

    # Odoo's folder roles -> Graph's well-known folder names. Graph accepts one
    # of these wherever it accepts a folder id, which is why a role needs no
    # lookup here: 'deleteditems' addresses the Trash of a mailbox in any
    # language.
    _FOLDER_MAP = {
        FOLDER_INBOX: 'Inbox',
        FOLDER_SENT: 'SentItems',
        FOLDER_DRAFTS: 'Drafts',
        FOLDER_TRASH: 'DeletedItems',
        FOLDER_ARCHIVE: 'Archive',
        FOLDER_JUNK: 'JunkEmail',
    }
    # The reverse, for reading a role off a folder Graph handed back. Keyed
    # lowercase because `wellKnownName` is always lowercase, where the names
    # above are the spelling Graph's own documentation uses in a URL — the two
    # are the same folder and Graph is case-insensitive about which you send.
    _WELL_KNOWN_ROLES = {name.lower(): role for role, name in _FOLDER_MAP.items()}

    @api.model
    def provider_code(self):
        return 'outlook'

    @api.model
    def provider_label(self):
        return 'Microsoft 365'

    @api.model
    def account_for_user(self, user):
        """Every Microsoft account hangs off a person, so this is a lookup."""
        return self.env['pan.mail.account']._for_user(user, self.provider_code())

    @api.model
    def resolve_sending_account(self, mailbox, author_user=None):
        """Notification and personal mailboxes send with the owner's token;
        shared mailboxes send with the author's own token (SendAs)."""
        return self.account_for_user(self._resolve_sending_user(mailbox, author_user))

    @api.model
    def resolve_receiving_account(self, mailbox):
        """Reading a Microsoft mailbox always uses the owner's delegated token."""
        return self.account_for_user(mailbox.owner_user_id)

    @api.model
    def _resolve_sending_user(self, mailbox, author_user=None):
        """Whose token sends from `mailbox`.

        Microsoft-specific by construction: every account here belongs to a
        person. Gmail answers the same question with a mailbox's own service
        account and no user at all, which is why `resolve_sending_account` is
        the contract method and this one is not.
        """
        if mailbox.mailbox_type == 'personal' or mailbox.is_notification_mailbox:
            return mailbox.owner_user_id
        if author_user:
            return author_user
        # In cron context env.user is the cron runner, not the sender — which is
        # why the author is preferred above and this is only the last resort.
        env_user = self.env.user
        if env_user and not env_user._is_public():
            return env_user
        return self.env['res.users']

    @api.model
    def _graph_folder(self, folder):
        """Translate a contract folder role into a Graph folder name.

        Roles only: `fetch_messages` reads the two folders the sync knows about
        and has no business being handed a folder id. Everything in the actions
        surface goes through `_graph_folder_id` instead.
        """
        self._check_folder_role(folder)
        return self._FOLDER_MAP[folder]

    @api.model
    def _graph_folder_id(self, folder):
        """A role or a folder id, resolved to whatever Graph takes in a URL.

        Graph makes this easy: a well-known name and a folder id are the same
        path segment, so a role maps and anything else is already an id.
        """
        if not folder:
            raise UserError(_('No mail folder given.'))
        return self._FOLDER_MAP.get(folder, folder)

    @api.model
    def _get_config_params(self, registration=None):
        """Microsoft's own application registration — its `pan.mail.provider` row.

        Looked up by provider code, not by which provider is active: a
        database that switched to Gmail and back must find its old Azure
        registration exactly as it left it.

        A row that signs in through the Pantalytics app answers with that
        app's client id, no secret and the `organizations` authority, and
        says so (`public_client`): every call below then sends the PKCE
        verifier where it would have sent the secret.

        `registration` names the app outright, whatever the row chooses for
        new sign-ins: a token is refreshed by the app that issued it
        (`pan.mail.account.registration`), so an account signed in through
        the customer's own app keeps refreshing with that app's id, secret
        and tenant after the row moved to the Pantalytics app (§9.20).
        """
        provider = self.env['pan.mail.provider'].sudo().search(
            [('provider', '=', 'outlook')], limit=1)
        if (registration or provider.registration) == 'pantalytics':
            return {
                'client_id': provider.pantalytics_client_id,
                'client_secret': False,
                'tenant_id': PANTALYTICS_TENANT,
                'public_client': True,
            }
        client_secret = encryption_utils.decrypt_value(
            self.env, provider.client_secret_encrypted
        ) if provider.client_secret_encrypted else False

        return {
            'client_id': provider.client_id,
            'client_secret': client_secret,
            'tenant_id': provider.tenant_id,
            'public_client': False,
        }

    @api.model
    def _account_config(self, account):
        """The registration that issued `account`'s token, which is the one
        that refreshes it. An account that predates the field has none, and
        takes the row's choice, which is what it was issued by."""
        return self._get_config_params(account.registration or None)

    @api.model
    def get_authorization_url(self, redirect_uri, state=None, login_hint=None,
                              prompt=None, code_challenge=None, registration=None):
        """Generate OAuth authorization URL with CSRF state parameter.

        Args:
            redirect_uri: The OAuth callback URL
            state: CSRF state token (generated via generate_oauth_state())
            login_hint: the address the sign-in screen opens on
            prompt: Microsoft's `prompt` (`none` fails silently rather than
                asking, which is the first try of a confirm-it's-you round)
            code_challenge: the S256 PKCE challenge, for the Pantalytics app
            registration: whose app the round goes through; the row's
                choice when not given

        Returns:
            str: The authorization URL to redirect the user to
        """
        config = self._get_config_params(registration)
        tenant_id = config['tenant_id']
        client_id = config['client_id']

        if not tenant_id or not client_id:
            raise UserError(_('Please configure Microsoft Client ID and Tenant ID in Settings.'))

        auth_url = AUTH_URL.format(tenant=tenant_id)

        # The draft->send flow needs both halves, and they are different
        # permissions: Mail.ReadWrite creates and patches the draft,
        # Mail.Send performs POST /messages/{id}/send. Asking only for the
        # first left sending on borrowed consent — it works wherever an admin
        # happened to grant Mail.Send tenant-wide in Azure (which is what the
        # setup guide tells them to do), and 403s on a tenant that relies on
        # incremental consent. A permission granted in the portal but absent
        # from this list is not in the token; the .Shared pair is the same
        # story for a shared mailbox.
        #
        # The Pantalytics app carries the two inspection scopes on its own
        # registration, so asking for them costs no customer an Azure change
        # (the lesson behind `INSPECT_SCOPES_PARAM` is about a registration
        # the customer owns). An own registration keeps the opt-in.
        scopes = list(GRAPH_SCOPES)
        if config.get('public_client') or self._inspect_scopes_wanted():
            scopes.extend(INSPECT_SCOPES)

        params = {
            'client_id': client_id,
            'response_type': 'code',
            'redirect_uri': redirect_uri,
            'scope': ' '.join(scopes),
            'response_mode': 'query',
        }

        # Add state parameter for CSRF protection
        if state:
            params['state'] = state
        if login_hint:
            params['login_hint'] = login_hint
        if prompt:
            params['prompt'] = prompt
        if code_challenge:
            params['code_challenge'] = code_challenge
            params['code_challenge_method'] = 'S256'

        query_string = '&'.join([f'{k}={requests.utils.quote(str(v))}' for k, v in params.items()])
        return f"{auth_url}?{query_string}"

    @api.model
    def get_admin_consent_url(self, redirect_uri, state):
        """Where a Microsoft 365 administrator approves the app for the
        whole organization, once (the Pantalytics app only).

        Asked for when a tenant does not let its users consent themselves
        (`needs_admin_consent`). Microsoft answers on the same callback with
        `admin_consent=True&tenant=...` or an error, and grants every
        permission the app registration carries.
        """
        config = self._get_config_params('pantalytics')
        if not config.get('public_client') or not config.get('client_id'):
            raise UserError(_('Approving for the organization only works with '
                              "Mail Pro's Microsoft app."))
        params = {
            'client_id': config['client_id'],
            'scope': ADMIN_CONSENT_SCOPE,
            'redirect_uri': redirect_uri,
            'state': state,
        }
        query_string = '&'.join(f'{k}={requests.utils.quote(str(v), safe="")}'
                                for k, v in params.items())
        return f"{ADMIN_CONSENT_URL.format(tenant=PANTALYTICS_TENANT)}?{query_string}"

    @api.model
    def needs_admin_consent(self, error, description=None):
        """Did Microsoft refuse because the tenant wants an administrator to
        approve the app first? `consent_required`, or an AADSTS65001 /
        AADSTS90094 in the description of an `access_denied`."""
        if error == 'consent_required':
            return True
        return any(code in (description or '') for code in ADMIN_CONSENT_CODES)

    @api.model
    def _exchange_code_for_tokens(self, authorization_code, redirect_uri,
                                  code_verifier=None, registration=None):
        """Exchange authorization code for access and refresh tokens.

        The Pantalytics app is a public client: no secret, the PKCE verifier
        of the round instead, and `redirect_uri` is the platform's callback
        the code was issued to. `registration` is the app the round went
        through, which a round started before the row switched apps still
        names correctly.
        """
        self._refuse_when_neutralized()
        config = self._get_config_params(registration)
        token_url = TOKEN_URL.format(tenant=config['tenant_id'])

        data = {
            'client_id': config['client_id'],
            'code': authorization_code,
            'redirect_uri': redirect_uri,
            'grant_type': 'authorization_code',
        }
        if not config.get('public_client'):
            data['client_secret'] = config['client_secret']
        if code_verifier:
            data['code_verifier'] = code_verifier

        try:
            response = requests.post(token_url, data=data, timeout=10)
            response.raise_for_status()
            token_data = response.json()

            # Calculate token expiry time
            expires_in = token_data.get('expires_in', 3600)
            expiry = fields.Datetime.now() + timedelta(seconds=expires_in)

            return {
                'access_token': token_data.get('access_token'),
                'refresh_token': token_data.get('refresh_token'),
                'token_expiry': expiry,
                # The OpenID token names the tenant and the object id; the
                # scope line is what this grant actually carries, which is
                # not always what was asked for.
                'id_token': token_data.get('id_token'),
                'scope': token_data.get('scope'),
            }
        except requests.exceptions.RequestException as e:
            # Log detailed error information
            error_detail = str(e)
            if hasattr(e, 'response') and e.response is not None:
                try:
                    error_json = e.response.json()
                    error_detail = f"{e}\nMicrosoft error: {error_json.get('error', 'unknown')}\nDescription: {error_json.get('error_description', 'no description')}"
                    _logger.error(f"Token exchange failed. Request data: client_id={config['client_id']}, redirect_uri={redirect_uri}, tenant_id={config['tenant_id']}")
                    _logger.error(f"Microsoft response: {error_json}")
                except (ValueError, KeyError):
                    pass
            _logger.error(f"Failed to exchange code for tokens: {error_detail}")
            raise UserError(_('Failed to authenticate with Microsoft: %s') % error_detail)

    @api.model
    def refresh_access_token(self, account):
        """Refresh access token using refresh token"""
        refresh_token = account._get_refresh_token()
        if not refresh_token:
            raise UserError(_('No refresh token available. Please reconnect your Microsoft account.'))

        config = self._account_config(account)
        token_url = TOKEN_URL.format(tenant=config['tenant_id'])

        data = {
            'client_id': config['client_id'],
            'refresh_token': refresh_token,
            'grant_type': 'refresh_token',
        }
        # A public client refreshes with its client id alone (measured
        # 2026-10-31 on two tenants: no secret, and not limited to 24 hours).
        if not config.get('public_client'):
            data['client_secret'] = config['client_secret']

        try:
            response = requests.post(token_url, data=data, timeout=10)
            response.raise_for_status()
            token_data = response.json()

            expires_in = token_data.get('expires_in', 3600)
            expiry = fields.Datetime.now() + timedelta(seconds=expires_in)

            # sudo(): the token fields have groups='base.group_system'
            account.sudo().write({
                'access_token': token_data.get('access_token'),
                'refresh_token': token_data.get('refresh_token') or refresh_token,
                'token_expiry': expiry,
            })

            return token_data.get('access_token')
        except requests.exceptions.RequestException as e:
            error_code = None
            error_description = str(e)

            # Extract error details from Microsoft response
            if hasattr(e, 'response') and e.response is not None:
                try:
                    error_json = e.response.json()
                    error_code = error_json.get('error')
                    error_description = error_json.get('error_description', str(e))
                except (ValueError, KeyError):
                    pass

            _logger.error(f"Failed to refresh token for {account.email}: {error_code} - {error_description}")

            # invalid_client / unauthorized_client: the *application's* secret
            # is wrong or expired (AADSTS7000222 is the usual one). That is
            # the admin's problem, not this user's: clearing every user's
            # refresh token for it disconnected the whole company and made
            # everybody re-consent after the secret was fixed. Say what is
            # wrong, keep the tokens.
            if error_code in ('invalid_client', 'unauthorized_client'):
                aadsts = re.search(r'AADSTS\d+', error_description or '')
                if config.get('public_client'):
                    raise UserError(_(
                        "Microsoft refused Mail Pro's Microsoft app (%s). Your "
                        'own connection is unchanged.') % (
                            aadsts.group(0) if aadsts else error_code))
                hint = AADSTS_HINTS.get(aadsts.group(0)) if aadsts else None
                raise UserError(_(
                    'Microsoft refused the application credentials (%s). An '
                    'administrator checks the Client Secret under Settings, '
                    'Mail Pro. Your own connection is unchanged.') % (
                        hint or error_code))

            # invalid_grant: token revoked, expired, or user changed password.
            # This one is the user's, and only a new consent fixes it. The
            # clear is committed on its own cursor (see the contract): the
            # raise below rolls this transaction back, and a clear that
            # rolled back with it kept the account "connected" forever.
            permanent_errors = ('invalid_grant',)
            if error_code in permanent_errors:
                self.env['pan.mail.error']._record(
                    'oauth.token_revoked', account=account,
                    detail=f'{error_code}: {error_description}')
                self._revoke_refresh_token(account)
                raise UserError(_(
                    'Your Microsoft connection has expired or been revoked. '
                    'Please reconnect your Microsoft account.'
                ))

            # Microsoft down is not a refused sign-in: a send waits for it.
            refused = UnavailableError if http_utils.provider_down(e) else UserError
            raise refused(_('Failed to refresh Microsoft token: %s') % error_description)

    @api.model
    def get_valid_token(self, account):
        """Get a valid access token for `account`, refreshing if necessary."""
        self._refuse_when_neutralized()
        # Check if token is expired or about to expire (5 min buffer)
        if account.token_expiry:
            buffer_time = fields.Datetime.now() + timedelta(minutes=5)
            if account.token_expiry <= buffer_time:
                _logger.info(f"Token expired for {account.email}, refreshing...")
                return self.refresh_access_token(account)

        access_token = account._get_access_token()
        if not access_token:
            raise UserError(_('No access token available. Please connect your Microsoft account.'))

        return access_token

    @api.model
    def test_connection(self, account):
        """Does this sign-in still work: a token, and `/me` answering to it."""
        try:
            token = self.get_valid_token(account)
        except UserError as e:
            return {'success': False, 'error': str(e), **identity_shape()}
        identity = self.read_user_info(token)
        if not identity.get('email'):
            return {'success': False, 'error': _('Microsoft 365 did not name the '
                    'signed-in account.'), **identity}
        return {'success': True, 'error': None, **identity}

    # Exchange's own words for the two delegations a shared mailbox needs:
    # `ErrorAccessDenied` on the draft when Full Access is missing,
    # `ErrorSendAsDenied` on the send when Send As is -- and
    # `ErrorItemNotFound` ("The specified object was not found in the
    # store"), which is the same missing Full Access phrased by the store:
    # seventeen quotations at one customer carried that line raw before it
    # was on this list (docs/research/provider-probes.md).
    _DELEGATION_ERRORS = ('ErrorAccessDenied', 'ErrorSendAsDenied', 'ErrorItemNotFound')
    # No mailbox at the address at all: a group, a list, a typo, deleted.
    _NO_MAILBOX_ERRORS = ('ErrorInvalidUser', 'MailboxNotEnabledForRESTAPI', 'ResourceNotFound')
    # What `userPurpose` says, in the contract's words.
    _PURPOSE_KINDS = {
        'user': 'user', 'linked': 'user', 'shared': 'shared',
        'room': 'resource', 'equipment': 'resource', 'others': 'resource',
    }

    def _probe(self, token, path):
        """One GET against Graph for the access check: (status, code, payload).

        A refusal is an answer here, not an exception: the status and
        Exchange's `error.code` come back for the ladder to read, and only
        a transport failure with no response at all raises.

        One attempt, no retry loop: a probe runs inside the consent callback
        and before a Try again, where three backoffs on a dead network would
        hold the page, and the cron asks again within the hour anyway.
        """
        headers = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}
        url = f'https://graph.microsoft.com/v1.0{path}'
        try:
            response = requests.get(url, headers=headers, timeout=10)
            response.raise_for_status()
        except requests.exceptions.RequestException as e:
            response = getattr(e, 'response', None)
            if response is None:
                raise
            return response.status_code, self._graph_error_code(e), {}
        try:
            return response.status_code, None, response.json() or {}
        except ValueError:
            return response.status_code, None, {}

    @api.model
    def _inspect_scopes_wanted(self):
        """Has this database opted in to the two inspection scopes? A system
        parameter, no screen: the admin who sets it is the one who added the
        permissions to the Azure registration, and everyone reconnects after."""
        value = self.env['ir.config_parameter'].sudo().get_param(INSPECT_SCOPES_PARAM, '')
        return str(value).strip().lower() in ('1', 'true', 'yes', 'on')

    @api.model
    def inspect_mailbox(self, account, address):
        """The probe ladder (docs/plans/verified-setup.md §4): can this
        sign-in read the mailbox, what is it, is the address its own.

        Rung order is the contract. The inbox probe comes first because it
        needs no scope a sending grant lacks, so an older grant answers the
        question that matters before being asked to reconnect for the one
        that explains it. Send As is never probed: Graph has no call for
        it, and the answer is left to the first real send.
        """
        token = self.get_valid_token(account)
        who = f'{account.identity_name} ({account.email})' if account.identity_name else account.email
        target = requests.utils.quote(address, safe='@')
        answer = access_shape()

        # Rung 2: Full Access, or the sign-in's own mailbox.
        status, code, _payload = self._probe(token, f'/users/{target}/mailFolders/inbox?$select=id')
        if status == 200:
            # An inbox that answers is a mailbox that exists, whatever the
            # grant: `mailbox` until rung 3 may say user or shared. Exchange
            # also answers for an alias (a proxy address on some mailbox),
            # and only rung 4 tells the two apart, so the word claims no more
            # than this: mail to the address lands in a mailbox this sign-in
            # reads.
            answer.update(kind='mailbox', can_read='yes')
        elif code in self._NO_MAILBOX_ERRORS:
            # Not the same fix: `MailboxNotEnabledForRESTAPI` is a user the
            # directory knows, with no Exchange Online mailbox behind it.
            if code == 'MailboxNotEnabledForRESTAPI':
                error = _('%s is a user in Microsoft 365 without a mailbox.')
            else:
                error = _('There is no mailbox at %s: the address is a group, a '
                          'distribution list, or does not exist.')
            answer.update(kind='none', can_read='no', can_send='no', error=error % address)
            return answer
        elif code in self._DELEGATION_ERRORS or status in (403, 404):
            answer.update(can_read='no', error=_(
                '%(who)s cannot read %(mailbox)s. An administrator grants Full '
                'Access on that address in the Exchange admin center.',
                who=who, mailbox=address))
        else:
            answer['error'] = _('Microsoft 365 answered %(status)s (%(code)s) when asked '
                                'about %(mailbox)s.', status=status, code=code or '-',
                                mailbox=address)
            answer['outage'] = status >= 500 or status == 429
            return answer

        # Rung 3: what the mailbox is. Needs a scope the grant carries only
        # once the database opted in (`INSPECT_SCOPES_PARAM`) and the person
        # reconnected; a probe that would 403 for want of consent cannot be
        # told from a refusal of rights, so without it the rung is skipped
        # and the kind stays `mailbox` from rung 2. Nothing is said about it:
        # a grant that lacks an optional permission is not a fault of the
        # setup. Nothing a sending grant holds
        # answers it either: getMailTips (Mail.Read) reports member counts of
        # a list, never shared against user (docs/research/provider-probes.md).
        if answer['can_read'] == 'yes' and account.has_scope(SCOPE_MAILBOX_SETTINGS):
            status, code, payload = self._probe(
                token, f'/users/{target}/mailboxSettings/userPurpose')
            if status == 200:
                answer['kind'] = self._PURPOSE_KINDS.get(
                    (payload.get('value') or '').lower(), 'mailbox')
                if answer['kind'] == 'resource':
                    answer.update(can_send='no', error=_(
                        '%s is a room or equipment mailbox, not an address mail '
                        'is sent from.') % address)
                    return answer

        # Rung 4: the address's own mailbox, or an alias on one. Exchange
        # resolves any proxy address; the directory resolves only principals.
        if answer['can_read'] == 'yes' and account.has_scope(SCOPE_DIRECTORY_READ):
            status, code, payload = self._probe(
                token, f'/users/{target}?$select=mail,userPrincipalName')
            if status == 404:
                answer.update(kind='alias', error=_(
                    '%s is an alias on another mailbox, not a mailbox of its '
                    'own. Mail sent from it leaves that mailbox, with that '
                    "mailbox's rights.") % address)
        return answer

    def _delegation_denied_reason(self, exception, account, mailbox):
        """The sentence for a send Exchange refused on delegation, or None.

        Names the address on the *account*, which is the identity Exchange
        refused and the one an admin has to grant rights to. The Odoo user
        may be connected as somebody else entirely, and the raw Graph line
        sent admins looking at the wrong person.
        """
        if self._graph_error_code(exception) not in self._DELEGATION_ERRORS:
            return None
        return _(
            '%(who)s cannot send from %(mailbox)s. An administrator grants '
            'Full Access and Send As on that address in the Exchange admin '
            'center.', who=account.email, mailbox=mailbox.email)

    @staticmethod
    def _graph_error_code(exception):
        """The `error.code` in a Graph error body, or None."""
        response = getattr(exception, 'response', None)
        if response is None:
            return None
        try:
            error = response.json().get('error')
        except (ValueError, AttributeError):
            return None
        return error.get('code') if isinstance(error, dict) else None

    @api.model
    def test_credentials(self):
        """Ask Azure whether the client id, secret and tenant are its own.

        The client-credentials grant is the one call that needs no user: Azure
        validates the three fields and hands back a token for the app itself.
        The token is thrown away — nothing here is authorized to read mail with
        it, and it is not meant to be. What is being tested is the registration,
        which is exactly what fails at the consent screen otherwise, an hour
        after the admin has emailed everybody to go and sign in.

        A tenant that grants the app no application permissions still issues
        this token, so a pass means "these three fields are right", not "every
        Graph permission is granted". Permissions are what `test_connection`
        finds out, once somebody has signed in.
        """
        self._refuse_when_neutralized()
        config = self._get_config_params()
        missing = [
            label for key, label in (
                ('client_id', _('Application (client) ID')),
                ('client_secret', _('Client Secret Value')),
                ('tenant_id', _('Directory (tenant) ID')),
            ) if not config[key]
        ]
        if missing:
            return {
                'success': False,
                'message': _('Fill in %s first.') % ', '.join(missing),
            }

        try:
            response = requests.post(
                TOKEN_URL.format(tenant=config['tenant_id']),
                data={
                    'client_id': config['client_id'],
                    'client_secret': config['client_secret'],
                    'scope': 'https://graph.microsoft.com/.default',
                    'grant_type': 'client_credentials',
                },
                timeout=10,
            )
        except requests.exceptions.RequestException as e:
            _logger.warning("[Graph API] Credential test could not reach Azure: %s", e)
            return {
                'success': False,
                'message': _('Could not reach Microsoft: %s') % e,
            }

        if response.status_code == 200 and response.json().get('access_token'):
            return {
                'success': True,
                'message': _(
                    'Azure accepted the Client ID, Client Secret and Tenant ID.'
                ),
            }
        return {'success': False, 'message': self._explain_credential_error(response)}

    @api.model
    def _explain_credential_error(self, response):
        """Turn Azure's token-endpoint refusal into a sentence about a field."""
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        description = (payload.get('error_description') or '').strip()
        # Azure appends a trace id, a correlation id and a timestamp to every
        # description. They matter to a support ticket and to nobody reading a
        # toast, and they push the sentence that does matter off the screen.
        # Usually on a line of their own, but not always: some refusals carry
        # them inline, so cut at the first one as well.
        headline = re.split(r'\s*Trace ID:', description)[0]
        headline = headline.split('\r\n')[0].split('\n')[0].strip()

        code = re.search(r'AADSTS\d+', description)
        hint = AADSTS_HINTS.get(code.group(0)) if code else None
        if not hint and payload.get('error') == 'invalid_client':
            hint = ('Azure rejected the Application (client) ID or the '
                    'Client Secret Value.')
        _logger.warning(
            "[Graph API] Credential test rejected: %s",
            headline or response.status_code,
        )
        if hint and headline:
            return '%s\n\n%s' % (hint, headline)
        return hint or headline or (
            _('Microsoft returned HTTP %s.') % response.status_code)

    @staticmethod
    def _may_embed(attachment_sudo, url, own_attachments):
        """May this image go out as a part of the mail?

        Only what the mail itself brings: one of its own attachments, a public
        file, or a link that carries the file's access token. Odoo puts that
        token on every non-public image it writes into a body (an upload, a
        pasted image, an image that came in by mail), so it is still there in
        a quoted reply. The rights of whoever sends are not asked: a quoted
        text or a signature is somebody else's.
        """
        if attachment_sudo in own_attachments or attachment_sudo.public:
            return True
        # The address can come from a stranger's mail somebody is quoting, so
        # one that does not parse is a no, never a mail that cannot be sent.
        try:
            query = parse_qs(urlsplit(html.unescape(url)).query)
        except ValueError:
            return False
        token = query.get('access_token', [''])[0]
        # As bytes: `consteq` raises on a text that is not ASCII.
        return bool(token and attachment_sudo.access_token and consteq(
            attachment_sudo.access_token.encode(), token.encode(errors='replace')))

    @api.model
    def _prepare_inline_images(self, body_html, own_attachments):
        """
        Convert /web/image/ references in HTML body to cid: inline attachments.

        Parses the body for <img src="/web/image/ID..."> references, loads the
        corresponding ir.attachment records, and replaces the URLs with cid:
        references. Returns the modified body and Graph API inline attachment dicts.
        An image `_may_embed` refuses keeps its URL, and Odoo's own route then
        decides who opens it.

        Args:
            body_html: HTML body string
            own_attachments: the ir.attachment records of the mail itself

        Returns:
            tuple: (processed_body, inline_attachments, inline_attachment_ids)
                - processed_body: HTML with cid: references
                - inline_attachments: list of Graph API attachment dicts (isInline=True)
                - inline_attachment_ids: set of ir.attachment IDs used inline
        """
        if not body_html:
            return body_html, [], set()

        inline_attachments = []
        inline_att_ids = set()
        counter = [0]

        def _replace_with_cid(match):
            try:
                att_id = int(match.group('id'))
            except (ValueError, TypeError):
                return match.group(0)

            attachment = self.env['ir.attachment'].sudo().browse(att_id)
            if not attachment.exists():
                return match.group(0)
            if not self._may_embed(attachment, match.group('url'), own_attachments):
                _logger.info("[Graph API] Inline image %s is not part of this mail, "
                             "left as a link", att_id)
                return match.group(0)
            if not attachment_bytes(attachment):
                return match.group(0)

            counter[0] += 1
            content_id = f"odoo_inline_image_{counter[0]}"

            content_type = attachment.mimetype or mimetypes.guess_type(attachment.name or '')[0] or 'application/octet-stream'
            # `raw`, not `datas`: 20 has no `datas` field, and Graph wants base64.
            att_data = base64.b64encode(attachment_bytes(attachment))

            inline_attachments.append({
                '@odata.type': '#microsoft.graph.fileAttachment',
                'name': attachment.name or f'image{counter[0]}.png',
                'contentType': content_type,
                'contentBytes': att_data.decode('utf-8') if isinstance(att_data, bytes) else att_data,
                'isInline': True,
                'contentId': content_id,
            })
            inline_att_ids.add(att_id)

            return f'src="cid:{content_id}"'

        processed_body = re.sub(
            r'src="(?P<url>[^"]*?/web/image/(?P<id>\d+)[^"]*)"', _replace_with_cid, body_html)

        if inline_attachments:
            _logger.info(f"[Graph API] Converted {len(inline_attachments)} inline image(s) to cid: references")

        return processed_body, inline_attachments, inline_att_ids

    @api.model
    def _add_attachment_to_draft(self, headers, graph_user_id, draft_id, attachment_dict):
        """
        Add a small attachment (< 3MB) directly to a draft message.

        Uses POST /messages/{id}/attachments with the attachment JSON payload.
        This is the standard approach for attachments under 3MB.
        """
        url = f'https://graph.microsoft.com/v1.0/users/{graph_user_id}/messages/{draft_id}/attachments'
        response = self._request_with_retry(
            'post', url, headers, timeout=30, json=attachment_dict, idempotent=False)
        response.raise_for_status()
        _logger.info(f"[Graph API] Added attachment '{attachment_dict['name']}' to draft")

    @api.model
    def _upload_large_attachment(self, headers, graph_user_id, draft_id, name, content_type, raw_bytes, is_inline=False):
        """
        Upload a large attachment (>= 3MB) via upload session.

        Uses the Graph API upload session flow:
        1. Create upload session with attachment metadata
        2. Upload file in chunks (each chunk < 4MB, must be multiple of 320KB)
        3. Session completes automatically after last chunk

        Args:
            headers: Auth headers (used for session creation only, not for chunk uploads)
            graph_user_id: Microsoft user ID / UPN
            draft_id: Draft message ID
            name: Attachment filename
            content_type: MIME type
            raw_bytes: Raw file content (not base64)
            is_inline: Whether this is an inline image
        """
        total_size = len(raw_bytes)
        _logger.info(f"[Graph API] Uploading large attachment '{name}' ({total_size} bytes) via upload session")

        # Step 1: Create upload session
        session_url = f'https://graph.microsoft.com/v1.0/users/{graph_user_id}/messages/{draft_id}/attachments/createUploadSession'
        session_payload = {
            'AttachmentItem': {
                '@odata.type': 'microsoft.graph.attachmentItem',
                'attachmentType': 'file',
                'name': name,
                'size': total_size,
                'contentType': content_type,
                'isInline': is_inline,
            }
        }
        session_response = self._request_with_retry(
            'post', session_url, headers, timeout=30, json=session_payload)
        session_response.raise_for_status()
        upload_url = session_response.json()['uploadUrl']

        # Step 2: Upload in chunks (max 4MB, must be multiple of 320KB)
        # Use ~4MB chunks (4 * 1024 * 1024 = 4194304, nearest 320KB multiple = 4177920)
        chunk_size = 320 * 1024 * 13  # ~4MB, multiple of 320KB
        offset = 0

        while offset < total_size:
            chunk_end = min(offset + chunk_size, total_size) - 1
            chunk_data = raw_bytes[offset:chunk_end + 1]

            # Upload URL has embedded auth — do NOT include Authorization header
            chunk_headers = {
                'Content-Type': 'application/octet-stream',
                'Content-Length': str(len(chunk_data)),
                'Content-Range': f'bytes {offset}-{chunk_end}/{total_size}',
            }

            chunk_response = requests.put(upload_url, headers=chunk_headers, data=chunk_data, timeout=60)
            chunk_response.raise_for_status()
            offset = chunk_end + 1

        _logger.info(f"[Graph API] Upload complete for '{name}'")

    @api.model
    def _upload_attachments(self, headers, graph_user_id, draft_id, attachments):
        """Put `attachments` (the list `_draft_content` built) on a draft.

        Small ones go in one POST each, large ones through an upload
        session; the threshold is Graph's. Shared by the send path and
        `update_draft`, which is the one other place a draft gets its files.
        """
        for att in attachments:
            raw_bytes = base64.b64decode(att['contentBytes'])
            if len(raw_bytes) < DIRECT_ATTACHMENT_LIMIT:
                self._add_attachment_to_draft(headers, graph_user_id, draft_id, att)
            else:
                self._upload_large_attachment(
                    headers, graph_user_id, draft_id,
                    name=att['name'],
                    content_type=att['contentType'],
                    raw_bytes=raw_bytes,
                    is_inline=att.get('isInline', False),
                )

    def _create_draft(self, headers, graph_user_id, message, reply_to_provider_id=None):
        """Create the draft to send, threaded onto a parent message if we can.

        Graph will not let us set `In-Reply-To` or `References`:
        `internetMessageHeaders` accepts custom `x-` headers only. So the only
        way to emit a properly threaded reply is to ask Graph to build one with
        `createReply` — the draft it hands back already carries the right
        In-Reply-To, References and conversationId — and then PATCH our own
        subject, body and recipients over the quoted stub it prefilled.

        Falls back to a plain draft when there is no parent, or when the parent
        has gone: message ids go stale the moment a user moves or deletes the
        mail in Outlook, and a mail that threads badly still beats a mail that
        never goes out.

        Returns the draft's JSON, including `id`, `internetMessageId` and
        `conversationId`.
        """
        base_url = f'https://graph.microsoft.com/v1.0/users/{graph_user_id}/messages'

        if reply_to_provider_id:
            try:
                reply_response = self._request_with_retry(
                    'post', f'{base_url}/{reply_to_provider_id}/createReply',
                    headers, timeout=30, idempotent=False,
                )
                reply_response.raise_for_status()
                draft_id = reply_response.json().get('id')
                if draft_id:
                    patch_response = self._request_with_retry(
                        'patch', f'{base_url}/{draft_id}', headers, timeout=30, json=message,
                    )
                    patch_response.raise_for_status()
                    _logger.info(
                        f"[Graph API] Threaded reply onto message {reply_to_provider_id}"
                    )
                    return patch_response.json()
                _logger.warning(
                    f"[Graph API] createReply on {reply_to_provider_id} returned no draft id; "
                    f"sending unthreaded"
                )
            except requests.exceptions.RequestException as e:
                _logger.warning(
                    f"[Graph API] createReply on {reply_to_provider_id} failed ({e}); "
                    f"sending unthreaded"
                )

        # Through the retry helper: Exchange Online throttles bursts (a batch
        # of invitations from notifications@ is exactly one), and a 429 on
        # the draft used to park the mail in `exception`, which the queue
        # never retries.
        response = self._request_with_retry(
            'post', base_url, headers, timeout=30, json=message, idempotent=False)
        response.raise_for_status()
        return response.json()

    @api.model
    def _graph_recipients(self, pairs):
        """`(name, address)` pairs as Graph's `{'emailAddress': {...}}` list.

        The name key is only there when there is a name: Graph shows an empty
        one as an empty display name rather than falling back to the address.
        """
        recipients = []
        for name, address in pairs:
            recipient = {'emailAddress': {'address': address}}
            if name:
                recipient['emailAddress']['name'] = name
            recipients.append(recipient)
        return recipients

    @api.model
    def _draft_content(self, mail_record, mailbox):
        """Turn one `mail.mail` into the Graph message body and its attachments.

        The half a send and a saved draft have in common, which is all of it
        bar the final POST: recipients, the X-Odoo-* loop guard, inline images
        rewritten to cid: parts, and the regular attachments kept out of the
        JSON so the 4MB payload limit is never the thing that fails.

        Returns:
            tuple: (message dict, attachments list, error) — `error` is a failed
            send result and is None when there is nothing wrong.
        """
        mailbox_email = mailbox.email
        # The same recipient list the MIME senders build, so the three
        # senders cannot disagree about who a mail goes to. It de-duplicates
        # on the address, which the Graph sender did not do before: a partner
        # who was also typed into `email_to` used to be sent the mail twice.
        to_recipients = self._graph_recipients(mime_utils.collect_recipient_pairs(
            mail_record.email_to, mail_record.recipient_ids))
        # Cc is `email_cc`, which Odoo core fills when Sign or the composer
        # adds one.
        cc_recipients = self._graph_recipients(mime_utils.collect_recipient_pairs(
            mail_record.email_cc))

        if not to_recipients and not cc_recipients:
            return None, [], no_recipients_result()

        # The X-Odoo-* loop guard, in Graph's shape. Graph refuses a message
        # carrying more than five custom headers
        # (InvalidInternetMessageHeaderCollection), and a record-bound reply
        # carries exactly five, so the next header has to replace one of
        # these rather than join them. Checked here, where it reads as a
        # refused send in the outgoing tests, rather than discovered as one
        # in production. A plain `if`, not an `assert`: `python -O` strips
        # asserts, and this is a check on code, not on data.
        internet_message_headers = [
            {'name': name, 'value': value}
            for name, value in mime_utils.odoo_headers(mail_record, self.env)
        ]
        if len(internet_message_headers) > GRAPH_MAX_CUSTOM_HEADERS:
            raise UserError(_(
                'Microsoft 365 accepts at most %(limit)s custom headers on a '
                'message; %(count)s were built.',
                limit=GRAPH_MAX_CUSTOM_HEADERS, count=len(internet_message_headers),
            ))

        # Process body: convert /web/image/ URLs to cid: inline attachments
        # This embeds images directly in the email so they work regardless
        # of whether the Odoo server is publicly accessible
        body_html = mail_record.body_html or mail_record.body or ''
        body_html, inline_attachments, inline_att_ids = self._prepare_inline_images(
            body_html, mail_record.attachment_ids)

        # Build regular attachments (skip those already embedded inline)
        regular_attachments = []
        if mail_record.attachment_ids:
            for attachment in mail_record.attachment_ids:
                if attachment.id in inline_att_ids:
                    continue
                content_type = (attachment.mimetype
                                or mimetypes.guess_type(attachment.name or '')[0]
                                or 'application/octet-stream')
                attachment_data = base64.b64encode(attachment_bytes(attachment))
                if attachment_data:
                    regular_attachments.append({
                        '@odata.type': '#microsoft.graph.fileAttachment',
                        'name': attachment.name,
                        'contentType': content_type,
                        'contentBytes': attachment_data.decode('utf-8') if isinstance(attachment_data, bytes) else attachment_data,
                    })

        all_attachments = inline_attachments + regular_attachments

        # Build message payload for draft creation (WITHOUT attachments —
        # attachments are added separately to avoid the 4MB JSON payload limit)
        message = {
            'subject': mail_record.subject or '(No Subject)',
            'body': {
                'contentType': 'HTML',
                'content': body_html
            },
            'toRecipients': to_recipients,
            'from': {
                'emailAddress': {
                    'address': mailbox_email
                }
            },
            'internetMessageHeaders': internet_message_headers
        }
        if cc_recipients:
            message['ccRecipients'] = cc_recipients
        return message, all_attachments, None

    @api.model
    def send_email_via_graph(self, mail_record, mailbox, account, reply_context=None,
                             send=True):
        """
        Send email via Microsoft Graph API using Draft → Send flow.

        Creates a draft first (which returns internetMessageId and conversationId),
        then sends it. This enables proper duplicate detection and threading.

        Args:
            mail_record: mail.mail record to send
            mailbox: pan.mail.mailbox record to send from
            account: pan.mail.account holding a valid Microsoft OAuth token
            reply_context: optional threading hints (see the contract). Only
                `provider_message_id` is usable here — Graph will not accept
                In-Reply-To or References — and it selects the createReply
                draft flow instead of a plain one.
            send: stop after the draft is complete instead of sending it. This
                is what `save_draft` wants, and it is the same code path rather
                than a second one because Graph's send *is* draft-then-send:
                everything a draft needs was already built here, and the last
                POST is the only difference.

        Returns:
            dict: the normalized send result from the contract, with every
            key present (`message_id` is Graph's internetMessageId,
            `thread_id` its conversationId), plus `draft_id`: the draft the
            mail went out as, or the one `save_draft` asked for. A throttled
            result also carries `retry_after`.
        """
        # Set before the try so the cleanup below can tell whether a draft
        # exists to discard: a failed send leaves one in the user's Drafts
        # otherwise, and a throttled mail that is retried leaves one per try.
        # `sent` flips once `/send` was accepted; from then on the draft is
        # the sent copy in Sent Items and must stay.
        draft_id = None
        headers = None
        sent = False
        # Flips just before `/send` is posted. A provider outage before it is
        # safe to try again later; on `/send` itself it is not (see
        # ERROR_UNAVAILABLE).
        sending = False
        graph_user_id = mailbox.email
        try:
            # Use the account's delegated token (principle of least privilege)
            token = self.get_valid_token(account)

            # Graph addresses a mailbox by its email in /users/{id}/...
            mailbox_email = mailbox.email

            _logger.info(f"[Graph API] Using delegated token for {account.email} to send from mailbox: {mailbox_email}")

            message, all_attachments, content_error = self._draft_content(
                mail_record, mailbox)
            if content_error:
                return content_error

            headers = {
                'Authorization': f'Bearer {token}',
                'Content-Type': 'application/json',
            }

            recipient_emails = [r['emailAddress'].get('address', 'NO_ADDRESS')
                                for r in message.get('toRecipients') or []]
            cc_emails = [r['emailAddress'].get('address', 'NO_ADDRESS')
                         for r in message.get('ccRecipients') or []]
            _logger.info(f"[Graph API] {'Sending' if send else 'Drafting'} email from "
                         f"{mailbox_email} to {recipient_emails} cc {cc_emails}")

            # Step 1: Create draft (body + headers only), threaded when we know
            # which message this answers.
            draft_data = self._create_draft(
                headers, graph_user_id, message,
                reply_to_provider_id=(reply_context or {}).get('provider_message_id'),
            )
            draft_id = draft_data.get('id')
            microsoft_message_id = draft_data.get('internetMessageId')
            microsoft_conversation_id = draft_data.get('conversationId')

            _logger.info(f"[Graph API] Created draft - Message-ID: {microsoft_message_id}, Conversation-ID: {microsoft_conversation_id}")

            # Step 2: Add attachments to draft
            self._upload_attachments(headers, graph_user_id, draft_id, all_attachments)

            if not send:
                _logger.info("[Graph API] Stored draft %s", draft_id)
                return _send_result(
                    True, message_id=microsoft_message_id,
                    thread_id=microsoft_conversation_id, draft_id=draft_id)

            # Step 3: Send the draft
            send_url = f'https://graph.microsoft.com/v1.0/users/{graph_user_id}/messages/{draft_id}/send'
            sending = True
            send_response = self._request_with_retry(
                'post', send_url, headers, timeout=30, idempotent=False)
            send_response.raise_for_status()
            sent = True

            _logger.info("[Graph API] Successfully sent email %s", microsoft_message_id)

            return _send_result(
                True, message_id=microsoft_message_id,
                thread_id=microsoft_conversation_id, draft_id=draft_id)

        except ThrottledError as e:
            # Not a failure: the mail waits for the pause Microsoft asked for.
            return _send_result(False, error=str(e), error_code=ERROR_THROTTLED,
                                retry_after=e.wait)
        except UnavailableError as e:
            return _send_result(False, error=str(e), error_code=ERROR_UNAVAILABLE,
                                unreachable=True)
        except requests.exceptions.RequestException as e:
            denied = self._delegation_denied_reason(e, account, mailbox)
            if denied:
                _logger.warning('[Graph API] %s', denied)
                return _send_result(False, error=denied, error_code=ERROR_ACCESS_DENIED)
            error_detail = str(e)
            if hasattr(e, 'response') and e.response is not None:
                try:
                    error_json = e.response.json()
                    error_detail = f"{e}\nGraph API error: {error_json.get('error', {}).get('message', 'unknown')}"
                    _logger.error(f"Graph API response: {error_json}")
                except (ValueError, KeyError):
                    pass

            _logger.error(f"Failed to send email via Graph API: {error_detail}")
            if not sending and http_utils.provider_down(e):
                return _send_result(False, error=error_detail, error_code=ERROR_UNAVAILABLE,
                                    unreachable=http_utils.never_connected(e))
            return _send_result(False, error=error_detail,
                                not_sent=not sending or http_utils.refused(e))
        except Exception as e:
            _logger.exception("Unexpected error sending email via Graph API")
            return _send_result(False, error=str(e), not_sent=not sending)
        finally:
            # One cleanup for every way a send can stop short of `/send`
            # accepting it. A draft that was asked for (`send=False`) is the
            # result, not litter.
            if send and draft_id and not sent:
                self._discard_draft(headers, graph_user_id, draft_id)

    @api.model
    def _discard_draft(self, headers, graph_user_id, draft_id):
        """Delete the draft of a send that did not go through. Best-effort.

        Graph's send is draft-then-send, so everything that fails after the
        first POST -- an attachment refused, a 429 on `/send`, a connection
        that dropped -- leaves a finished draft in the user's Outlook Drafts.
        `mail.mail` reschedules a throttled mail, so one stuck send grew a
        draft per minute until somebody noticed the folder.

        Never raises and never changes the result: the caller is reporting
        the send's own failure, and that is the one the user needs to see.
        One plain DELETE, no retry -- a throttled mailbox would only throttle
        the cleanup too, and the next send will leave its own draft to clean.
        """
        url = f'https://graph.microsoft.com/v1.0/users/{graph_user_id}/messages/{draft_id}'
        try:
            response = requests.delete(url, headers=headers, timeout=30)
            response.raise_for_status()
            _logger.info('[Graph API] Discarded draft %s of a send that failed', draft_id)
        except Exception as e:  # noqa: BLE001 - must not mask the failed send
            _logger.warning('[Graph API] Could not discard draft %s after a failed '
                            'send: %s', draft_id, e)

    @api.model
    def send_message(self, mail_record, mailbox, account, reply_context=None):
        """Send one mail.mail and return a normalized send result.

        Thin adapter over `send_email_via_graph`, which owns the Graph-specific
        draft-then-send flow, inline-image handling and attachment upload, and
        already answers in the contract's keys.
        """
        return self.send_email_via_graph(
            mail_record=mail_record,
            mailbox=mailbox,
            account=account,
            reply_context=reply_context,
        )

    # -------------------------------------------------------------------------
    # Incoming Mail — contract implementation
    #
    # The public methods below satisfy `mail.provider.client` and hand back
    # normalized dicts. The `_graph_*` helpers underneath them are the only
    # code that touches Graph's payload shapes.
    # -------------------------------------------------------------------------

    @api.model
    def fetch_messages(self, account, mailbox, folder=FOLDER_INBOX,
                       since_datetime=None, limit=50):
        """List messages in a folder, oldest first (see contract)."""
        params = {
            '$top': limit,
            '$orderby': 'receivedDateTime asc',
            '$select': 'id,internetMessageId,subject,from,toRecipients,ccRecipients,'
                       'receivedDateTime,bodyPreview,hasAttachments,isRead',
        }
        if since_datetime:
            filter_time = since_datetime.strftime('%Y-%m-%dT%H:%M:%SZ')
            params['$filter'] = f"receivedDateTime gt {filter_time}"
        data = self._graph_call(
            account, 'get',
            f'/users/{mailbox.email}/mailFolders/{self._graph_folder(folder)}/messages',
            params=params)
        raw_messages = data.get('value', [])
        _logger.info(f"[Graph API] Fetched {len(raw_messages)} messages from "
                     f"{mailbox.email}/{self._graph_folder(folder)}")
        return [self._normalize_message(msg) for msg in raw_messages]

    @api.model
    def get_message(self, account, mailbox, provider_message_id):
        """Fetch one message in full, including headers and body."""
        raw = self._graph_call(
            account, 'get', f'/users/{mailbox.email}/messages/{provider_message_id}',
            params={
                '$select': 'id,internetMessageId,internetMessageHeaders,conversationId,subject,from,'
                           'toRecipients,ccRecipients,receivedDateTime,body,hasAttachments,isRead,flag',
                # Belt and braces on the threading headers; see
                # HEADER_EXTENDED_PROPERTIES.
                '$expand': 'singleValueExtendedProperties($filter=%s)'
                           % HEADER_EXTENDED_PROPERTIES_FILTER,
            })
        return self._normalize_message(raw)

    @api.model
    def get_message_attachments(self, account, mailbox, provider_message_id,
                                full_message=None):
        """Return normalized attachments; never raises (see contract).

        `full_message` is accepted and ignored: Graph's message resource
        carries no attachment bodies, they are a call of their own.

        The list is asked for without `contentBytes`, and each file under the
        cap is fetched on its own: one list call with the bytes in it hands a
        worker every file of the message at once, base64, whatever its size.
        A file over the cap is listed with `content: None` and never fetched.
        """
        # A token the provider refuses is the message's problem, not the
        # attachment's: asked for first, outside the catch below, so it
        # propagates the way it always did. `_graph_call` asks again and
        # finds the token this just stored.
        self.get_valid_token(account)
        base = f'/users/{mailbox.email}/messages/{provider_message_id}/attachments'
        attachments = []
        try:
            listed = self._graph_call(account, 'get', base, params={
                '$select': 'id,name,contentType,size,isInline'}).get('value', [])
            for raw in listed:
                # Graph also returns itemAttachment / referenceAttachment, which
                # carry no bytes we can store as an ir.attachment.
                if raw.get('@odata.type') != '#microsoft.graph.fileAttachment':
                    continue
                name = raw.get('name') or 'unnamed'
                size = raw.get('size') or 0
                if size > MAX_INCOMING_ATTACHMENT_BYTES:
                    attachments.append({
                        'name': name,
                        'mimetype': raw.get('contentType') or 'application/octet-stream',
                        'content': None,
                        'size': size,
                        'is_inline': bool(raw.get('isInline')),
                        'content_id': None,
                    })
                    continue
                item = self._graph_call(account, 'get', f"{base}/{raw.get('id')}")
                content_b64 = item.get('contentBytes')
                if not content_b64:
                    continue
                try:
                    content = base64.b64decode(content_b64)
                except Exception as e:
                    _logger.warning(f"[Graph API] Failed to decode attachment {name}: {e}")
                    continue
                attachments.append({
                    'name': name,
                    'mimetype': raw.get('contentType') or 'application/octet-stream',
                    'content': content,
                    'size': len(content),
                    'is_inline': bool(raw.get('isInline')),
                    'content_id': item.get('contentId') or None,
                })
        except ThrottledError:
            # Not an attachment failure: Microsoft asked the whole mailbox to
            # wait, and the fetcher keeps what landed and holds the cursor.
            raise
        except UserError as e:
            # Contract: an attachment failure must not sink the message. It is
            # recorded, because the mail then reads as complete when it is not.
            self.env['pan.mail.error']._record(
                'incoming.attachments_failed', e, level='warning', account=account)
            return []
        return attachments

    # -------------------------------------------------------------------------
    # Graph -> normalized translation
    # -------------------------------------------------------------------------

    @api.model
    def _normalize_recipients(self, raw_recipients):
        """Turn Graph's [{'emailAddress': {...}}] into [{'email', 'name'}]."""
        recipients = []
        for raw in raw_recipients or []:
            address = raw.get('emailAddress') or {}
            email = address.get('address')
            if email:
                recipients.append({'email': email, 'name': address.get('name') or ''})
        return recipients

    @api.model
    def _normalize_message(self, raw):
        """Map a Graph message onto the normalized shape from the contract."""
        sender = self._normalize_recipients([raw.get('from')] if raw.get('from') else [])

        received = raw.get('receivedDateTime')
        date = None
        if received:
            try:
                date = datetime.fromisoformat(
                    received.replace('Z', '+00:00')
                ).replace(tzinfo=None)
            except ValueError:
                _logger.warning(f"[Graph API] Unparseable receivedDateTime: {received}")

        headers = {
            h['name'].lower(): h['value']
            for h in raw.get('internetMessageHeaders') or []
            if h.get('name') and h.get('value')
        }
        # Fill the gaps from the MAPI properties. Graph's header collection is
        # optional and sometimes simply absent; without In-Reply-To and
        # References the matcher has no chain to walk and falls back to a
        # subject guess, which is the bug this closes.
        extended = {
            HEADER_EXTENDED_PROPERTIES[prop['id']]: prop['value']
            for prop in raw.get('singleValueExtendedProperties') or []
            if prop.get('id') in HEADER_EXTENDED_PROPERTIES and prop.get('value')
        }
        for name, value in extended.items():
            headers.setdefault(name, value)

        body = raw.get('body') or {}
        body_html = body.get('content')
        if body_html is None:
            # List responses carry only a preview; get_message() has the body.
            body_html = raw.get('bodyPreview') or ''
        body_html, body_is_html = self.normalize_body(
            body_html, (body.get('contentType') or '').lower() == 'html')

        return {
            'provider_message_id': raw.get('id'),
            'message_id': raw.get('internetMessageId') or extended.get('message-id'),
            'thread_id': raw.get('conversationId'),
            'subject': raw.get('subject') or '',
            'from': sender[0] if sender else {'email': '', 'name': ''},
            'to': self._normalize_recipients(raw.get('toRecipients')),
            'cc': self._normalize_recipients(raw.get('ccRecipients')),
            'date': date,
            'body_html': body_html,
            'body_is_html': body_is_html,
            'has_attachments': bool(raw.get('hasAttachments')),
            'headers': self.normalize_headers(headers),
            'is_read': bool(raw.get('isRead')),
            'is_flagged': (raw.get('flag') or {}).get('flagStatus') == 'flagged',
        }

    # -------------------------------------------------------------------------
    # Graph errors and transport
    # -------------------------------------------------------------------------

    @api.model
    def _extract_graph_error(self, exception):
        """Extract detailed error message from Graph API response."""
        error_detail = str(exception)
        if hasattr(exception, 'response') and exception.response is not None:
            try:
                error_json = exception.response.json()
                error_obj = error_json.get('error', {})
                # Handle both dict (Graph API) and string (OAuth) error formats
                if isinstance(error_obj, dict):
                    error_msg = error_obj.get('message', 'unknown')
                    error_code = error_obj.get('code', 'unknown')
                    error_detail = f"{error_code}: {error_msg}"
                else:
                    # OAuth errors return error as string
                    error_desc = error_json.get('error_description', str(error_obj))
                    error_detail = f"{error_obj}: {error_desc}"
            except (ValueError, KeyError, AttributeError):
                pass
        return error_detail

    def _request_with_retry(self, method, url, headers, timeout=30, idempotent=True, **kwargs):
        """`http_utils.request_with_retry` with this client's name on it.

        Kept as a method, with `headers` positional, because it is the seam
        the tests fake a Graph answer at.
        """
        return http_utils.request_with_retry(
            method, url, label='Microsoft', log_tag='[Graph API]',
            headers=headers, timeout=timeout, idempotent=idempotent, **kwargs)

    @api.model
    def read_user_info(self, token, id_token=None):
        """Who this token is: Graph's `/me` (see contract).

        `mail` is the primary SMTP address; `userPrincipalName` is the sign-in
        and stands in when the directory has no mail attribute. The tenant
        comes off the id_token (`tid`); `/me` does not carry it.
        """
        claims = decode_jwt_claims(id_token) if id_token else {}
        try:
            headers = {
                'Authorization': f'Bearer {token}',
                'Content-Type': 'application/json',
            }
            response = requests.get(
                'https://graph.microsoft.com/v1.0/me'
                '?$select=id,mail,userPrincipalName,displayName',
                headers=headers, timeout=10)
            response.raise_for_status()
            user_info = response.json()
        except Exception as e:
            _logger.warning(f"[Graph API] Could not read the signed-in user: {e}")
            return identity_shape(tenant_id=claims.get('tid'))
        email = user_info.get('mail') or user_info.get('userPrincipalName')
        return identity_shape(
            email=email,
            name=user_info.get('displayName'),
            provider_user_id=user_info.get('id') or claims.get('oid'),
            principal_name=user_info.get('userPrincipalName'),
            tenant_id=claims.get('tid'),
            addresses=self._proxy_addresses(token, user_info.get('mail')),
        )

    @api.model
    def tenant_domains(self, token):
        """The tenant's verified domains (`/organization`, `verifiedDomains`),
        which `User.Read` reads: every grant carries it. One call, no retry:
        it runs inside the consent callback, and a missing answer only means
        the proposal is the signed-in address's domain alone."""
        try:
            response = requests.get(
                'https://graph.microsoft.com/v1.0/organization?$select=verifiedDomains',
                headers={'Authorization': f'Bearer {token}'}, timeout=10)
            response.raise_for_status()
            organizations = response.json().get('value') or []
        except Exception as e:  # noqa: BLE001 - a proposal, never a failure
            _logger.info(f"[Graph API] Could not read the tenant's domains: {e}")
            return []
        domains = []
        for organization in organizations:
            for domain in organization.get('verifiedDomains') or []:
                name = (domain.get('name') or '').strip().lower()
                if name and name not in domains:
                    domains.append(name)
        return domains

    @api.model
    def _proxy_addresses(self, token, mail=None):
        """The SMTP addresses of the signed-in user's own mailbox, lower
        case, or None when `/me` would not say.

        `proxyAddresses` on `/me` needs only `User.Read`, which every grant
        carries (docs/research/provider-probes.md, "Is this address the
        sign-in's own"). `SMTP:` is the primary, `smtp:` an alias or a second
        domain; `SIP:`, `X500:` and the rest are not mail addresses. A call
        of its own rather than one more `$select` on the identity read: an
        identity that came back empty would refuse the whole connect, and
        this answer is worth less than that. No retry loop, as for a probe.
        """
        try:
            response = requests.get(
                'https://graph.microsoft.com/v1.0/me?$select=mail,proxyAddresses',
                headers={'Authorization': f'Bearer {token}'}, timeout=10)
            response.raise_for_status()
            payload = response.json()
        except Exception as e:  # noqa: BLE001 - the string match stands in
            _logger.info('[Graph API] Could not read the sign-in\'s addresses: %s', e)
            return None
        proxies = payload.get('proxyAddresses') if isinstance(payload, dict) else None
        if not isinstance(proxies, list):
            return None
        addresses = []
        for proxy in [f"smtp:{mail or payload.get('mail') or ''}"] + proxies:
            kind, _sep, address = str(proxy).partition(':')
            address = address.strip().lower()
            if kind.lower() == 'smtp' and '@' in address and address not in addresses:
                addresses.append(address)
        return addresses or None

    @api.model
    def account_addresses(self, account):
        """`/me`'s proxy addresses with the account's own token (see contract)."""
        try:
            token = self.get_valid_token(account)
        except Exception as e:  # noqa: BLE001 - no token, nothing to ask with
            _logger.info('[Graph API] No token to read the addresses of %s: %s',
                         account.email, e)
            return None
        return self._proxy_addresses(token, account.email)

    # The tenant placeholders a multi-tenant registration may carry instead of
    # a tenant id. A sign-in from any directory is what those ask for.
    _ANY_TENANT = ('common', 'organizations', 'consumers')

    @api.model
    def identity_refusal(self, identity, registration=None):
        """A sign-in from another tenant than the registration's is refused.

        The registration is single-tenant (README), so Entra itself refuses
        most of these at the consent screen. What reaches here is the case
        Entra allows and the module cannot serve: a guest account, or a
        registration somebody widened to `organizations`, consenting with a
        directory that holds none of the mailboxes. Every later call would
        fail on a mailbox that is not in that directory, with a 404 that
        reads like a missing right.
        """
        config = self._get_config_params(registration)
        expected = (config.get('tenant_id') or '').strip().lower()
        if config.get('public_client'):
            # The Pantalytics app is multitenant, so the registration names
            # no tenant. The directory the mailboxes already connected here
            # belong to is the one this Odoo serves; the first sign-in sets it.
            # A database that moved off its own app and has no tenant on any
            # account yet (grants from before 19.0.28 kept none) still knows
            # it: the own registration's Directory (tenant) ID, kept on the
            # row until an administrator removes it.
            expected = self._connected_tenant() or self._own_registration_tenant()
        actual = (identity.get('tenant_id') or '').strip().lower()
        if not expected or expected in self._ANY_TENANT or not actual:
            return None
        if actual == expected:
            return None
        return _(
            'Signed in with Microsoft tenant %(actual)s, expected '
            '%(expected)s. Sign in with an account of your organization.',
            actual=actual, expected=expected)

    @api.model
    def _connected_tenant(self):
        """The tenant of the Microsoft sign-ins already stored here, lower
        case, or '' before the first one."""
        account = self.env['pan.mail.account'].sudo().with_context(active_test=False).search(
            [('provider', '=', 'outlook'), ('tenant_id', '!=', False)], order='id', limit=1)
        return (account.tenant_id or '').strip().lower()

    @api.model
    def _own_registration_tenant(self):
        """The Directory (tenant) ID of the customer's own app registration,
        when it is one: a GUID, which is what an id token's `tid` is. A
        verified domain or a multi-tenant literal names no directory a
        sign-in can be compared with, so it answers ''."""
        from ...pan_mail_provider import _GUID_RE
        tenant = (self._get_config_params('own').get('tenant_id') or '').strip().lower()
        return tenant if _GUID_RE.match(tenant) else ''

    # -------------------------------------------------------------------------
    # Mailbox actions — contract implementation
    #
    # Folders, search, marking, filing and drafts. Everything here addresses a
    # mailbox as /users/{email}/..., the same delegated token the sync and the
    # send already use, and every folder argument goes through
    # `_graph_folder_id` so a role and a folder id are interchangeable.
    # -------------------------------------------------------------------------

    def _graph_call(self, account, method, path, **kwargs):
        """One authenticated Graph call against the mailbox, JSON in and out.

        Everything below goes through it so that retry, rate limiting and the
        error message an admin actually reads are written once.
        """
        token = self.get_valid_token(account)
        headers = {
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
        }
        url = f'https://graph.microsoft.com/v1.0{path}'
        try:
            response = self._request_with_retry(method, url, headers=headers, **kwargs)
            response.raise_for_status()
        except requests.exceptions.RequestException as e:
            detail = self._extract_graph_error(e)
            _logger.error('[Graph API] %s %s failed: %s', method.upper(), path, detail)
            raise UserError(_('Microsoft 365 refused the request: %s') % detail)
        if response.status_code == 204 or not (response.content or b'').strip():
            return {}
        try:
            return response.json()
        except ValueError:
            return {}

    # ---- folders ------------------------------------------------------------

    @api.model
    def list_folders(self, account, mailbox):
        """Every folder in the mailbox, children included (see contract).

        Graph lists one level at a time, so the children are walked rather than
        asked for: `childFolderCount` says where to descend and nowhere else,
        which keeps this to one call per folder that actually has children.

        The role comes from `wellKnownName` when Graph fills it in, and from
        the folder's position among the well-known folders when it does not —
        never from the display name, which is localized.
        """
        folders = []
        self._walk_folders(account, mailbox, '/mailFolders', folders, depth=0)
        return folders

    def _walk_folders(self, account, mailbox, path, out, depth, prefix=''):
        # Deep enough for any mailbox a person made by hand; a cycle or a
        # pathological hierarchy stops here rather than in a timeout.
        if depth > 6:
            return
        data = self._graph_call(
            account, 'get', f'/users/{mailbox.email}{path}',
            params={'$top': 200},
        )
        for raw in data.get('value') or []:
            folder_id = raw.get('id')
            if not folder_id:
                continue
            name = raw.get('displayName') or ''
            out.append({
                'id': folder_id,
                'name': prefix + name if prefix else name,
                'role': self._folder_role(raw),
            })
            if raw.get('childFolderCount'):
                self._walk_folders(
                    account, mailbox, f'/mailFolders/{folder_id}/childFolders',
                    out, depth + 1, prefix=f'{prefix}{name}/',
                )

    @api.model
    def _folder_role(self, raw):
        """Which contract role a Graph folder claims, if any."""
        well_known = (raw.get('wellKnownName') or '').lower()
        return self._WELL_KNOWN_ROLES.get(well_known)

    @api.model
    def _folder_id_for_role(self, account, mailbox, role):
        """The mailbox's own id for a role's well-known folder."""
        self._check_folder_role(role)
        data = self._graph_call(
            account, 'get',
            f'/users/{mailbox.email}/mailFolders/{self._FOLDER_MAP[role]}',
            params={'$select': 'id,displayName'},
        )
        return data.get('id')

    @api.model
    def _refuse_if_load_bearing(self, account, mailbox, folder, verb):
        """Refuse the inbox and any folder holding a role.

        Every one of them is somewhere mail is filed without anybody asking —
        the Sent copy, the Trash a delete lands in, the Drafts a review sits
        in. Renaming or deleting one breaks that quietly and the next call
        cannot say why, so it is refused by name rather than gated behind a
        confirmation nobody can judge.
        """
        folder_id = self._graph_folder_id(folder)
        for role in FOLDER_ROLES:
            if folder in (role, self._FOLDER_MAP[role]):
                raise UserError(_(
                    'The %(role)s folder cannot be %(verb)s: mail is filed there '
                    'without anyone asking, including by Microsoft 365 itself.',
                    role=role, verb=verb,
                ))
            if self._folder_id_for_role(account, mailbox, role) == folder_id:
                raise UserError(_(
                    'That is this mailbox\'s %(role)s folder, so it cannot be '
                    '%(verb)s: mail is filed there without anyone asking, '
                    'including by Microsoft 365 itself.',
                    role=role, verb=verb,
                ))

    @api.model
    def create_folder(self, account, mailbox, name, parent=None):
        """Create a folder, optionally inside `parent` (see contract)."""
        name = (name or '').strip()
        if not name:
            raise UserError(_('A folder needs a name.'))
        if parent:
            parent_id = self._graph_folder_id(parent)
            path = f'/users/{mailbox.email}/mailFolders/{parent_id}/childFolders'
        else:
            path = f'/users/{mailbox.email}/mailFolders'
        existing = self._graph_call(account, 'get', path, params={'$top': 200})
        for raw in existing.get('value') or []:
            if (raw.get('displayName') or '').lower() == name.lower():
                # Asked for, and already true. Not a failure.
                return raw.get('id'), False
        created = self._graph_call(account, 'post', path, json={'displayName': name})
        return created.get('id'), True

    @api.model
    def rename_folder(self, account, mailbox, folder, new_name):
        """Rename a folder, keeping it where it is (see contract)."""
        new_name = (new_name or '').strip()
        if not new_name:
            raise UserError(_('A folder needs a name.'))
        self._refuse_if_load_bearing(account, mailbox, folder, _('renamed'))
        folder_id = self._graph_folder_id(folder)
        data = self._graph_call(
            account, 'patch', f'/users/{mailbox.email}/mailFolders/{folder_id}',
            json={'displayName': new_name},
        )
        return data.get('id') or folder_id

    @api.model
    def delete_folder(self, account, mailbox, folder):
        """Delete an EMPTY folder (see contract).

        Graph deletes the folder's mail with it, exactly as IMAP does, so the
        emptiness check is not a courtesy — it is the whole reason the caller
        can trust that nothing here loses mail.
        """
        self._refuse_if_load_bearing(account, mailbox, folder, _('deleted'))
        folder_id = self._graph_folder_id(folder)
        raw = self._graph_call(
            account, 'get', f'/users/{mailbox.email}/mailFolders/{folder_id}',
            params={'$select': 'id,displayName,totalItemCount,childFolderCount'},
        )
        if raw.get('childFolderCount'):
            raise UserError(_(
                '"%(name)s" still has %(count)s folder(s) inside it. Delete those '
                'first, innermost one first.',
                name=raw.get('displayName') or folder, count=raw['childFolderCount'],
            ))
        if raw.get('totalItemCount'):
            raise UserError(_(
                '"%(name)s" still holds %(count)s message(s), and deleting a folder '
                'takes its mail with it. Empty it first: delete the messages (they '
                'go to the Deleted Items folder and can be fished back out) or move '
                'them somewhere else.',
                name=raw.get('displayName') or folder, count=raw['totalItemCount'],
            ))
        self._graph_call(account, 'delete', f'/users/{mailbox.email}/mailFolders/{folder_id}')
        return folder_id

    # ---- searching ----------------------------------------------------------

    @api.model
    def search_messages(self, account, mailbox, folder=FOLDER_INBOX, query=None,
                        sender=None, unread_only=False, flagged_only=False,
                        has_attachment=False, limit=50):
        """Search one folder, newest first (see contract).

        Graph refuses `$search` and `$filter` in the same request, which is the
        one thing that shapes this method. With free text we go to `$search`
        and hand it the terms KQL understands (`from:`, `hasAttachment:`);
        without it we go to `$filter`, which is the only way to get
        `$orderby receivedDateTime desc` at all — `$search` orders by
        relevance and will not be told otherwise.

        What KQL cannot express (read and flag state) is verified here, on the
        summaries Graph returned: narrowing in Python after the fact is exact,
        and the alternative is a filter the server would refuse to combine.
        """
        limit = max(1, min(int(limit or 50), 200))
        folder_id = self._graph_folder_id(folder)
        select = ('id,internetMessageId,conversationId,subject,from,toRecipients,'
                  'ccRecipients,receivedDateTime,bodyPreview,hasAttachments,isRead,flag')
        params = {'$top': limit, '$select': select}

        if query:
            terms = [str(query).strip()]
            if sender:
                terms.append('from:%s' % sender)
            if has_attachment:
                terms.append('hasAttachment:true')
            params['$search'] = '"%s"' % ' '.join(terms).replace('"', '')
        else:
            clauses = []
            if sender:
                clauses.append("from/emailAddress/address eq '%s'" % str(sender).replace("'", "''"))
            if has_attachment:
                clauses.append('hasAttachments eq true')
            if unread_only:
                clauses.append('isRead eq false')
            if clauses:
                params['$filter'] = ' and '.join(clauses)
            params['$orderby'] = 'receivedDateTime desc'

        data = self._graph_call(
            account, 'get',
            f'/users/{mailbox.email}/mailFolders/{folder_id}/messages',
            params=params,
        )
        messages = []
        for raw in data.get('value') or []:
            if unread_only and raw.get('isRead'):
                continue
            if flagged_only and (raw.get('flag') or {}).get('flagStatus') != 'flagged':
                continue
            messages.append(self._normalize_message(raw))
        return messages[:limit]

    # ---- message state ------------------------------------------------------

    @api.model
    def unread_message_ids(self, account, mailbox, folder=FOLDER_INBOX,
                           limit=UNREAD_CAP):
        """The unread message ids in one folder (see contract).

        No `$orderby`: Graph answers a filtered list ordered by
        `receivedDateTime` already, and asking it to sort on a property the
        filter does not name is how you get "the restriction or sort order is
        too complex" back instead of mail.
        """
        folder_id = self._graph_folder_id(folder)
        data = self._graph_call(
            account, 'get',
            f'/users/{mailbox.email}/mailFolders/{folder_id}/messages',
            params={'$top': max(1, int(limit or UNREAD_CAP)),
                    '$select': 'id',
                    '$filter': 'isRead eq false'},
        )
        return [raw['id'] for raw in (data.get('value') or []) if raw.get('id')]

    @api.model
    def set_seen(self, account, mailbox, provider_message_ids, seen=True):
        """Mark messages read or unread (see contract)."""
        return self._patch_messages(account, mailbox, provider_message_ids,
                                    {'isRead': bool(seen)})

    @api.model
    def set_flagged(self, account, mailbox, provider_message_ids, flagged=True):
        """Star messages or unstar them (see contract)."""
        status = 'flagged' if flagged else 'notFlagged'
        return self._patch_messages(account, mailbox, provider_message_ids,
                                    {'flag': {'flagStatus': status}})

    def _patch_messages(self, account, mailbox, provider_message_ids, payload):
        """PATCH the same body onto each message. Returns how many were changed.

        One request per message on purpose: Graph's `$batch` would halve the
        round trips and doubles the failure modes (a partial batch reports 200
        with per-item errors inside), and marking a handful of messages is not
        where this module spends its time.
        """
        count = 0
        for message_id in self._as_id_list(provider_message_ids):
            self._graph_call(
                account, 'patch', f'/users/{mailbox.email}/messages/{message_id}',
                json=payload,
            )
            count += 1
        return count

    @api.model
    def _as_id_list(self, provider_message_ids):
        """One id or many, always a list."""
        if not provider_message_ids:
            return []
        if isinstance(provider_message_ids, str):
            return [provider_message_ids]
        return [i for i in provider_message_ids if i]

    # ---- filing -------------------------------------------------------------

    @api.model
    def move_messages(self, account, mailbox, provider_message_ids, destination):
        """Move messages into `destination` (see contract).

        Graph mints a new message id on a move, which is why the new ones come
        back: a caller holding the old id is holding a reference to a message
        that is not there any more.
        """
        destination_id = self._graph_folder_id(destination)
        moved = []
        for message_id in self._as_id_list(provider_message_ids):
            data = self._graph_call(
                account, 'post', f'/users/{mailbox.email}/messages/{message_id}/move',
                json={'destinationId': destination_id},
            )
            moved.append(data.get('id') or message_id)
        return moved

    @api.model
    def delete_messages(self, account, mailbox, provider_message_ids):
        """Move messages to Deleted Items (see contract).

        Not `DELETE /messages/{id}`, which on Graph is a real delete once the
        message is already in Deleted Items — and the point of this method is
        that it is the one mail write a person can undo.
        """
        message_ids = self._as_id_list(provider_message_ids)
        trash_id = self._folder_id_for_role(account, mailbox, FOLDER_TRASH)
        for message_id in message_ids:
            raw = self._graph_call(
                account, 'get', f'/users/{mailbox.email}/messages/{message_id}',
                params={'$select': 'id,parentFolderId'},
            )
            if raw.get('parentFolderId') == trash_id:
                raise UserError(_(
                    'Those messages are already in Deleted Items. Emptying it is not '
                    'something Mail Pro does for you: move them somewhere else, or '
                    'delete them in Outlook.'
                ))
        return self.move_messages(account, mailbox, message_ids, trash_id), trash_id

    # ---- drafts -------------------------------------------------------------

    @api.model
    def save_draft(self, mail_record, mailbox, account, reply_context=None):
        """Store `mail_record` in Drafts without sending (see contract)."""
        result = self.send_email_via_graph(
            mail_record=mail_record, mailbox=mailbox, account=account,
            reply_context=reply_context, send=False,
        )
        if not result.get('success'):
            raise UserError(_('Could not save the draft: %s') % (result.get('error') or ''))
        return result.get('draft_id')

    @api.model
    def update_draft(self, mail_record, mailbox, account, provider_message_id,
                     reply_context=None):
        """Replace a stored draft's content, keeping the draft (see contract).

        PATCHed in place rather than deleted and rebuilt, which is what keeps
        the threading `reply_context` is allowed to be silent about: the draft
        Graph made with `createReply` carries In-Reply-To, References and the
        conversationId, and none of those can be set on a draft made from
        scratch. The attachments are the exception — Graph has no way to
        replace a collection, so they are removed and re-added.
        """
        payload, attachments, error = self._draft_content(mail_record, mailbox)
        if error:
            raise UserError(_('Could not update the draft: %s') % error.get('error'))
        base = f'/users/{mailbox.email}/messages/{provider_message_id}'
        self._graph_call(account, 'patch', base, json=payload)

        existing = self._graph_call(account, 'get', f'{base}/attachments',
                                    params={'$select': 'id'})
        for raw in existing.get('value') or []:
            if raw.get('id'):
                self._graph_call(account, 'delete', f'{base}/attachments/{raw["id"]}')

        token = self.get_valid_token(account)
        headers = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}
        self._upload_attachments(headers, mailbox.email, provider_message_id, attachments)
        return provider_message_id

    @api.model
    def send_draft(self, account, mailbox, provider_message_id):
        """Send a stored draft as it stands (see contract).

        Graph sends the draft itself and files it in Sent Items, so there is no
        draft left to remove afterwards — the one place this provider gets the
        never-fatal cleanup for free.
        """
        base = f'/users/{mailbox.email}/messages/{provider_message_id}'
        # Read the ids before sending: the draft is gone from Drafts the moment
        # it goes out, and these are the handles dedup and threading key on.
        raw = self._graph_call(account, 'get', base,
                               params={'$select': 'id,internetMessageId,conversationId'})
        self._graph_call(account, 'post', f'{base}/send')
        return {
            'success': True,
            'error': None,
            'error_code': None,
            'message_id': raw.get('internetMessageId'),
            'thread_id': raw.get('conversationId'),
        }
