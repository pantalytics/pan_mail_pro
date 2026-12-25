# Security

Mail Pro asks for the least it needs: delegated permissions only, and every
credential encrypted at rest.

## Authentication

Three providers, two kinds of credential:

| Provider | Credential | Who holds it |
|----------|------------|--------------|
| Microsoft 365 | OAuth 2.0, delegated permissions only | Each user signs in; a shared address is sent *as* with the user's own token |
| Google Workspace | OAuth 2.0, delegated permissions only | Each user signs in; a shared address is its own Workspace account, authorized once |
| IMAP/SMTP | Server, login and password | Entered by an administrator, per address |

### OAuth 2.0 with Delegated Permissions

On Microsoft 365 and Google Workspace the app acts on behalf of the signed-in
user, never as an administrator.

| Aspect | Implementation |
|--------|----------------|
| Protocol | OAuth 2.0 Authorization Code Flow; on Microsoft 365 with PKCE and no client secret |
| App | Microsoft 365: the Pantalytics Mail Pro app, registered once by Pantalytics, so you register nothing in Azure. Google Workspace: an OAuth client in your own Google Cloud project |
| Identity Provider | Microsoft Entra ID (Azure AD) or Google |
| Permission Type | Delegated only |
| Token Lifetime | Access: 1 hour, Refresh: provider policy (Microsoft: 90 days of inactivity) |

### Required Permissions

#### Microsoft 365

**Personal mailbox:**

| Permission | Purpose |
|------------|---------|
| `Mail.ReadWrite` | Create drafts, read emails |
| `Mail.Send` | Send emails |
| `offline_access` | Obtain refresh tokens |
| `User.Read` | Read user profile for identification |

**Shared mailbox (additional):**

| Permission | Purpose |
|------------|---------|
| `Mail.ReadWrite.Shared` | Create drafts in shared mailbox |
| `Mail.Send.Shared` | Send from shared mailbox |

**Optional, off by default** (requested only when the system parameter
`pan_mail_pro.graph_inspect_scopes` is set to `True`):

| Permission | Purpose |
|------------|---------|
| `MailboxSettings.Read` | Whether a configured address is a user, a shared mailbox or a room |
| `User.ReadBasic.All` | Whether a configured address is a mailbox's own or an alias on it |

The access check itself (can this sign-in read the mailbox, did the send go
through) needs nothing beyond the permissions above.

All permissions are delegated. Users authorize their own accounts.

#### Google Workspace

| Scope | Purpose |
|-------|---------|
| `openid`, `email` | Which Workspace account just signed in |
| `https://www.googleapis.com/auth/gmail.modify` | Read, label and send mail, and keep drafts |

`gmail.modify` is a restricted scope. It covers sending, so Mail Pro does not
ask for `gmail.send` as well (it did before 19.0.40.0.0; a grant from then
keeps working). It never asks for `https://mail.google.com/`, which would also
allow deleting mail for good. The OAuth client is Internal to your Workspace,
so no account outside it can grant anything. A shared address is its own
Workspace account and grants the same scopes once, for itself.

#### IMAP/SMTP

No scopes and no consent screen. The account holds the server names, a login
and a password, and can do whatever that login can do on that server.

## Token Security

### Encryption at Rest

Every credential the module holds is encrypted before storage: OAuth access
and refresh tokens, IMAP/SMTP passwords, and the client secret of a Google app
or an older own Azure app:

- **Algorithm:** Fernet (AES-128-CBC with HMAC)
- **Key:** A random 32-byte key generated on first use and stored in
  `ir.config_parameter` under `pan_mail_pro.encryption_key`
- **Storage:** Encrypted in PostgreSQL

> **Key and ciphertext live in the same database.** A backup of your Odoo
> instance therefore contains both, so handle it like the tokens themselves. On
> a restored copy Mail Pro reads no credential and sends nothing through your
> provider (see [Installation](getting-started/installation.md#on-a-staging-copy)).

For deployments that need the key held outside the database, set the
`PAN_MAIL_ENCRYPTION_KEY` environment variable; when present it takes precedence
over the stored parameter and nothing is written to `ir.config_parameter`.

### Token Handling

- Access tokens are short-lived (1 hour) and refreshed automatically
- A refresh token is replaced when the provider issues a new one; Google
  usually does not, so the stored one is kept
- Tokens are never logged or exposed in error messages
- Tokens are cleared on disconnect, and removed when Odoo neutralizes a copy
  (a staging or test copy)

## Shared Mailbox Access

- **Microsoft 365:** each user authenticates with their own account and needs
  **SendAs permission** on the shared address. No shared credentials.
- **Google Workspace:** the shared address is its own Workspace account,
  signed in once by a mailbox manager with **Sign In** on the mailbox's
  **Owner** row. Mail Pro stores the tokens only when Google names exactly that
  address. Its refresh token is stored like any other, with no Odoo user
  attached.
- **IMAP/SMTP:** the address's login and password, entered by an administrator
  and stored encrypted.

## Who a Mail Is Sent As

- A mail uses the mailboxes and the sign-in of the user who made it, whatever
  author the message names. A personal mailbox sends only for its owner.
- Mail Odoo makes itself (a scheduled action, a shop order) has no such user:
  it leaves from the default mailbox of its author.
- Mail made in a portal user's session leaves from the notification mailbox.

## Your Own Mailbox, Read Live

The Inbox reads a user's own mailbox straight from the provider, without
storing it. An Odoo session as that user is not enough to read it: a
hoster's "log in as", an administrator who resets the password and the user
all hold one. Before the live read answers, the provider has to confirm, in
that browser session, that the person is the sign-in behind the mailbox:

- **Microsoft 365 / Google Workspace:** one sign-in round through the
  provider, compared on the account's stable id (object id / `sub`), not
  the address. The tokens of that round are discarded.
- **IMAP/SMTP:** one login with the mailbox password typed by the user,
  which is never compared with the stored one and never kept.

The proof is held in the Odoo session (a file, not a database row) for the
session's lifetime, so it cannot be granted from the database and a fresh
session starts without it. Mail Odoo already imported is governed by Odoo's
own record rules, as before.

What this does not cover: a person at the user's unlocked, signed-in
computer, and a server administrator who holds the database and the
encryption key.

## Data Flow

```
User → Odoo → Microsoft Graph API / Gmail API / IMAP+SMTP host
         ↑
   credential
   (encrypted)
```

1. User initiates action in Odoo
2. Odoo retrieves the encrypted credential
3. Credential decrypted in memory
4. Call made to the provider
5. Response processed in Odoo

The one exception is the daily report to `mcp.pantalytics.com`, sent through
Pantalytics Apps, the whole of which is: the instance id, the Mail Pro and Odoo version, how many
accounts are connected, whether sync is healthy, how many mails were sent and
received, and the last 24 hours of link
coverage as counts and rule names, and on a staging copy a yes that it is one;
plus the Odoo URL once, when the instance
is connected, so the approval page can name it. Never an address, a subject, a
body or a name. With **Help improve Mail Pro** switched on for your workspace,
the browser also sends named events and a masked recording of the Mail Pro
inbox to the same host; every word, field and attribute is masked before it
leaves the browser, and the check that proves it runs on every release. See
[Connect to Pantalytics](getting-started/connect-pantalytics.md).

## Audit Trail

All email operations are logged:

- Sent emails indexed by the Message-ID the provider put on the wire
- Sending logged with the `[Outgoing Mail]` tag, sync with `[Incoming Mail]`
- Provider API errors logged with `[Graph API]`, `[Gmail API]`, `[IMAP]` or `[SMTP]`

## Compliance

- **GDPR:** User data processed per the provider's data processing terms
- **Data residency:** Determined by the provider's tenant configuration
- **Odoo data:** Stored where your Odoo instance runs
