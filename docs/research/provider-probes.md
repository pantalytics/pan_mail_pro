# What each provider answers to a probe

The response matrix behind `inspect_mailbox()` (ARCHITECTURE §2, the plan in
`docs/plans/verified-setup.md` §4 and §8). One row per question the module
asks, the call it makes, and what came back.

**Status of each cell.** `documented` is the vendor's own reference;
`observed` is a response seen on a real tenant, with where; `unverified` is
the module's reading and still to be confirmed against a tenant. A ladder
built on a guessed code is the Emovr bug with better wording, so every
`unverified` cell is a task, not a fact. The test fixtures in
`tests/test_mailbox_access.py` carry the same strings as this file.

## Microsoft 365 (Graph, delegated token)

Every call below is `GET`, with the sign-in's own token, against
`https://graph.microsoft.com/v1.0`.

### Rung 1: the token

| Response | Meaning | Status |
|----------|---------|--------|
| token refreshed | identity still works | observed, every customer |
| `invalid_grant` | consent withdrawn, password changed, token expired | observed (`refresh_access_token`) |

### Rung 2: can this sign-in read the mailbox

`/users/{address}/mailFolders/inbox?$select=id`

| `error.code` | HTTP | Meaning | Status |
|--------------|------|---------|--------|
| (none) | 200 | Full Access, or the sign-in's own mailbox. A mailbox exists at the address: `address_kind = mailbox` until rung 3 says which kind | observed; Juffermans `facturen@` 2-12-2026, own tenant info@/support@ |
| `ErrorAccessDenied` | 403 | a mailbox exists; this sign-in may not read it | documented (outlook-share-messages-folders: "return an error"); the code is what the send path has seen on the draft |
| `ErrorItemNotFound` | 404 | "The specified object was not found in the store": the same refusal, phrased by the store rather than by the permission check | observed at Emovr 2026-10-05 on `POST /users/info@emovr.nl/messages` with robert@stalero.nl's token: 17 mails. The message text is confirmed; that the code is `ErrorItemNotFound` is the module's reading of the message and is **unverified** |
| `ErrorInvalidUser` | 404 | "The requested user 'x' is invalid": no mailbox at this address | observed at Emovr on `info@ticomit.nl`, 2116 sync failures (`fetch_messages`, same shape of URL) |
| `MailboxNotEnabledForRESTAPI` | 404 | a user the directory knows, with no Exchange Online mailbox: on-premises, unlicensed, or never given one | documented (Graph known issues); observed 16-12-2026, where `/users/{addr}` answered with `mail: null` |
| `ResourceNotFound` | 404 | the directory object does not exist | unverified |

### Rung 3: what the mailbox is

`/users/{address}/mailboxSettings/userPurpose`, scope `MailboxSettings.Read`.

| Response | `address_kind` | Status |
|----------|----------------|--------|
| `{"value": "user"}` | `user` | documented (`mailboxSettings` resource) |
| `{"value": "linked"}` | `user` | documented |
| `{"value": "shared"}` | `shared` | documented |
| `room`, `equipment`, `others` | `resource` | documented |
| a value not in the list | `mailbox` (rung 2 already proved one) | by construction |
| the grant lacks `MailboxSettings.Read`, or `granted_scopes` is empty (a grant from before it was recorded) | `mailbox` from rung 2, no sentence | by construction: the module reads `granted_scopes` and does not make the call. The scope is requested only when `pan_mail_pro.graph_inspect_scopes` is set |
| 403 `ErrorAccessDenied` with the scope held | the rung-2 refusal again; `kind` is left as it was | unverified |

### Shared, user or group with a sending grant only: no call answers it

Researched 9 Dec 2026 against learn.microsoft.com, for the customers whose
grant is the default one (`Mail.ReadWrite`, `Mail.ReadWrite.Shared`,
`Mail.Send`, `Mail.Send.Shared`, `User.Read`, `offline_access`). Verdict:
nothing ships; `mailbox` is what can be said without a new scope.

| Call | Scope | What it tells | Status |
|------|-------|---------------|--------|
| `GET /users/{address}/mailboxSettings/userPurpose` | `MailboxSettings.Read` (least), `MailboxSettings.ReadWrite` | user / shared / room / equipment / linked | documented (user-get-mailboxsettings); the scope is not in the sending grant, so this is rung 3 behind the opt-in |
| `POST /me/getMailTips`, `MailTipsOptions: totalMemberCount, externalMemberCount, recipientScope, mailboxFullStatus` | `Mail.Read` (least), `Mail.Read.Shared`, `MailTips.ReadBasic.Shared` | `totalMemberCount` / `externalMemberCount` "if the recipient is a distribution list"; `recipientScope` internal / external; `mailboxFull`. No property names shared against user | documented (user-getmailtips, mailtips resource). That `Mail.ReadWrite` satisfies a call whose least scope is `Mail.Read` is unverified. A group or list is already told by rung 2 (`ErrorInvalidUser`), so the call adds nothing the ladder lacks |
| `GET /users/{address}` | `User.ReadBasic.All` | a principal, not its mailbox type | documented; rung 4 behind the opt-in |

### Rung 4: is the address a principal or an alias

`/users/{address}?$select=mail,userPrincipalName`, scope `User.ReadBasic.All`.

| Response | Meaning | Status |
|----------|---------|--------|
| 200, `mail` equals the address | the address is this mailbox's primary | documented (user-get: resolves by `id` or `userPrincipalName`) |
| 200, `mail` differs | the address is a UPN whose primary SMTP is something else; the mailbox is still its own | unverified how often this occurs |
| 404 `Request_ResourceNotFound`, and rung 2 passed | Exchange resolves the address (a proxy address) but the directory does not: an alias of some other mailbox | unverified: that the directory refuses a proxy address is documented, the exact code is not |
| 404, and rung 2 said `ErrorInvalidUser` | no mailbox and no principal: a group, a distribution list, a typo | unverified |

### Is this address the sign-in's own (#506)

The owner rule calls a mailbox personal when its address is the owner's own.
An alias or a second domain of the owner's mailbox (fabio@qubiccnc.nl on the
mailbox of fabio@qubiccnc.com, Qubic CNC, 9 Dec) failed a string match and read
as shared. Asked of the sign-in itself, at consent and once for an older grant
by the access check (`pan.mail.account.own_addresses`). No scope beyond the
sending grant, so no rollout (CLAUDE.md, 19.0.28.1.0).

| Call | Scope | What it tells | Status |
|------|-------|---------------|--------|
| `GET /me?$select=mail,proxyAddresses` | `User.Read`, in every grant | every SMTP address of the signed-in user's own mailbox: `SMTP:` the primary, `smtp:` the aliases and second domains; `SIP:`, `X500:` are not mail addresses and are skipped | documented: user-get ("Delegated: User.Read" least privileged for `GET /me`, which "allows the app to read the profile ... of the signed-in user"); user resource (`proxyAddresses`: "Requires `$select` to retrieve", "a list of mail addresses for a user that are tied to a single mailbox"). No extra permission is named for it, unlike `employeeLeaveDateTime` or `otherMails`. Observed on a real alias: not yet (mailpro-dev, the issue's last step) |
| `GET /users/{address}?$select=id`, compared with `provider_user_id` | `User.ReadBasic.All` | the object behind the address; the same id is the same person | documented; not used: the scope is opt-in only, and a proxy address does not resolve in the directory anyway (rung 4) |
| `otherMails` | `User-Mail.ReadWrite.All` | addresses outside the tenant, not mailbox aliases | documented (user-get); the wrong question |

The answer is a list of strings and the string match stays its fallback: a
grant that never named its aliases, Gmail (a send-as alias is a different
question, sendAs above) and IMAP compare the address alone. Whether Exchange
sends *from* the alias rather than rewriting it to the primary is the tenant's
`SendFromAliasEnabled`: unverified here.

### Sending

| `error.code` | When | Status |
|--------------|------|--------|
| `ErrorSendAsDenied` | `POST .../send`, no Send As and no Send on Behalf | documented (outlook-send-mail-from-other-user, example 2) |
| `ErrorAccessDenied` | `POST /users/{address}/messages`, no Full Access | observed (`_DELEGATION_ERRORS`, 19.0.25) |
| `ErrorItemNotFound` | same draft call, same cause, phrased by the store | observed at Emovr (see rung 2) |

Verbatim from the docs: "It's not currently possible to use Microsoft Graph
to query which mailboxes the authenticated user has permissions for." A send
is the only proof of Send As.

## Google Workspace (Gmail API)

Every Gmail call is `users/me/...` with the sign-in's own token. Checked
against Google's reference on 20 Nov 2026; why Google has no shared type is in
`shared-mailboxes.md`.

### Identity

| Source | Field | Status |
|--------|-------|--------|
| id_token (`openid email`) | `sub`: "unique among all Google Accounts and never reused"; the identifier to key on, never `email`, which "could change over time" | documented (OpenID Connect) |
| id_token | `hd`: "Provided only if the user belongs to a Google Cloud organization"; absent means not a hosted domain. Trusted from the token, never from the `hd` request hint | documented. Which domain a secondary-domain user carries: unverified |
| id_token signature | not checked: it comes straight from the token endpoint over TLS, which Google says is enough. Passing it on to other components would need the check | documented |
| `users/me/profile` | `emailAddress`, `messagesTotal`, `threadsTotal`, `historyId`. No type, no delegates | documented, observed (`read_user_info`) |
| refresh token | only with `access_type=offline`, and only on the first code exchange; `prompt=consent` forces that exchange to count as first | documented (offline); `prompt=consent` is the module's reading |

### What the address is, and whether this sign-in may send as it

`users/me/settings/sendAs`, covered by `gmail.modify` (documented:
`sendAs.list` accepts `gmail.modify`, `gmail.readonly`, `gmail.settings.basic`
or `mail.google.com`).

| Entry for the address | `address_kind` | `can_send` | Status |
|-----------------------|----------------|------------|--------|
| `isPrimary: true` ("the primary address used to login to the account") | `user` | yes | documented. Also true for every shared address: Google has no other type |
| `verificationStatus: accepted`, not primary | `alias` | yes | documented ("Aliases that don't require verification have a verification status of accepted") |
| `verificationStatus: pending` | `alias` | no | documented |
| absent | `none` | no | by construction |
| a user alias the Workspace admin added | ? | ? | **unverified**: Google does not say whether it is in the list without the user adding it |

Can read: the profile call, on the account's own address only. Google's
reference accepts any `userId` and does not say what another address returns;
community reports agree a delegate's token sees its own mailbox only, and the
only documented route to another mailbox is a service account with
domain-wide delegation. **unverified on a tenant.**

What else the API could say, and does not use: Admin SDK `users.get` with
`viewType=domain_public` works for a non-admin (scope
`admin.directory.user.readonly`, contact sharing on) and accepts an alias as
`userKey`, so it tells primary from alias. The User resource has no field for
a shared inbox; `isMailboxSetup` is the only mailbox field. `settings.delegates`
is "only available to service account clients that have been delegated
domain-wide authority".

### Sending

| Case | What happens | Status |
|------|--------------|--------|
| `From:` is the account's primary or an accepted send-as | sent as that address | documented (`sendAsEmail`: "The email address that appears in the From: header") |
| `From:` is not in the send-as list | community: Gmail rewrites `From:` to the primary and sends, no error | **unverified**, and not documented. This is how Dorset's system mail went out as nikki@ before 19.0.40.2.2 |
| 403 "Delegation denied for <address>" | community: a `userId` other than the token's own address. The module always calls `users/me`, so `_delegation_denied_reason` should never fire | **not documented** (absent from the error reference); earlier marked documented here, wrong |

The module's guard against the rewrite is upstream: since 19.0.40.2.2 a Gmail
mailbox sends only with the account whose address it is
(`resolve_receiving_account`), so `From:` is always that account's primary.

## IMAP/SMTP

| Question | Call | Answer | Status |
|----------|------|--------|--------|
| identity | login | the login; nothing else exists | by construction |
| kind | none | `account` | by construction |
| can read | `SELECT INBOX` read-only | `OK`, or an `IMAP4.error` | observed (GreenMail in CI, `test_connection`) |
| can send | `MAIL FROM:<address>` then `RSET` | `250` proves nothing; `5xx` is a refusal with the server's own line | GreenMail: `250` to any address (observed in CI). Exchange Online SMTP AUTH: `550 5.7.60 SMTP; Client does not have permissions to send as this sender` on a `MAIL FROM` the login may not use -- documented in Exchange's NDR codes, unverified from this module |

## Listing the mailboxes that exist (#510)

The question: can the notification mailbox, and any team mailbox, be picked
from a list of what exists at the provider instead of typed? Qubic CNC typed
`notifications@qubiccnc.com`, which did not exist. Researched 9 Dec 2026
against learn.microsoft.com and developers.google.com.

### Microsoft 365

Verbatim, from Graph's shared-mailbox page (quoted under *Sending* above):
"It's not currently possible to use Microsoft Graph to query which mailboxes
the authenticated user has permissions for." So no call lists "the mailboxes I
have Full Access to", with any scope. Automapping (the shared mailboxes
Outlook shows by itself) is an Exchange setting on the user's mailbox and has
no Graph surface.

| Call | Scope | What it lists | Status |
|------|-------|---------------|--------|
| (the sending grant: `Mail.ReadWrite`, `Mail.ReadWrite.Shared`, `Mail.Send`, `Mail.Send.Shared`, `User.Read`) | none new | nothing: no endpoint in it enumerates other mailboxes. It can only *test* an address, which rung 2 already does | documented (user-list permissions; the quote above) |
| `GET /users?$select=displayName,mail,userPrincipalName` | `User.ReadBasic.All` (least), no admin consent | every user object in the tenant, and a shared mailbox **is** a user object (sign-in blocked). Basic profile only: `displayName`, `givenName`, `id`, `mail`, `photo`, `securityIdentifier`, `surname`, `userPrincipalName`. Groups and distribution lists are not users, so they are not in it | documented (user-list; permissions-reference: "This basic profile includes only the following properties"; create-a-shared-mailbox: "every new shared mailbox has sign-in blocked") |
| the same, telling a shared mailbox from a person | `accountEnabled` needs `User.Read.All` (admin consent) plus `User.EnableDisableAccount.All` | not available under the basic scope | documented (user-list, *Permissions for specific scenarios*) |
| `GET /users/{address}/mailboxSettings/userPurpose` per candidate | `MailboxSettings.Read` | `shared` / `user` / room; on another person's mailbox only where the sign-in has Full Access, which is the set that matters for the notification mailbox | the scope: documented. The 403 without Full Access: **unverified** (rung 3's last row) |
| `GET /me/people` | `People.Read`, no admin consent | the people (and groups) the sign-in corresponds with, ranked by relevance; a shared address appears only if mail went to or from it. The People API "is in maintenance mode" | documented (user-list-people). A new scope for a list that is a guess: not worth it |
| `GET /beta/me/findRooms` | `User.Read` | rooms only (up to 100), beta | documented (user-findrooms). Not mailboxes we want |
| recipients of the sign-in's own recent mail (`/me/messages?$select=toRecipients,ccRecipients,from`) at an internal domain, each then tested with rung 2 | the sending grant | candidates from the admin's own correspondence, filtered to what the sign-in can read | the calls are documented; as a picker it is the module's idea, **unverified** on a tenant, and it reads the admin's own mail to build a list |

**The scope is already asked for on the default app.** `graph_client.py`
requests `INSPECT_SCOPES` (`MailboxSettings.Read`, `User.ReadBasic.All`)
whenever the registration is the Pantalytics app (`public_client`), and on an
own registration only behind `pan_mail_pro.graph_inspect_scopes`. So the
picker costs no new scope where the database signs in through the Pantalytics
app, and a sign-in whose `granted_scopes` lacks `User.ReadBasic.All` (an own
registration, or a grant from before the scope was asked) falls back to the
typed address.

**Recommendation.** One list, in three layers, the first two with no call:

1. addresses Odoo already knows: the connected accounts' addresses and the
   internal users' emails at the internal domains;
2. where `account.has_scope('User.ReadBasic.All')`: `GET /users` with
   `$select=displayName,mail,userPrincipalName`, `$top=999`, paged, kept to
   `mail` at an internal domain (filtered in Python: `endswith` on `mail`
   needs the advanced-query header, and whether the basic scope accepts that
   is **unverified**);
3. always: a typed address, as today.

Whichever row is picked, the save runs the existing access check
(`pan_mail_verify_on_save`): rung 2 says whether the owner's sign-in can read
it, rung 3 whether it is shared. Probing every candidate up front is one call
per user per open; probing the picked one is one. The list shows people and
shared mailboxes together, and says so, rather than guessing which is which.

### Google Workspace

| Call | Scope | What it lists | Status |
|------|-------|---------------|--------|
| `users/me/settings/sendAs` | `gmail.modify` (held) | the sign-in's primary, its aliases and any "send mail as" address. Each entry is an address *this* account may send as; it is not a mailbox Mail Pro can read, because a token reads `users/me` only | documented (sendAs.list scopes, see above) |
| Admin SDK `users.list`, `customer=my_customer`, `viewType=domain_public` | `admin.directory.user.readonly`: **new** (Google: sensitive) | every user of the domain, for a non-admin too, "Contact sharing must be enabled for the domain". No field says shared inbox | documented (manage-users, *Retrieve users as a non-administrator*; users.list) |
| `groups.list` (a Google Group as a collaborative inbox) | `admin.directory.group.readonly`: new | groups; a group has no Gmail mailbox, the API cannot read or send from it | the scope: documented; non-admin access: **unverified** |
| `users.settings.delegates` | service account with domain-wide delegation only | delegates | documented (quoted above) |

**Recommendation.** No directory call. A Gmail mailbox reads and sends with
the account whose address it is (`resolve_receiving_account`), so the only
addresses that can serve are accounts somebody signed in as. The picker lists
the connected Google accounts in Odoo, plus the signing-in user's `sendAs`
entries marked "needs its own sign-in" when they are not a primary: choosing
one starts the consent round for that address. No new scope.

### IMAP/SMTP

Nothing to list: the protocol knows the login and its folders, not other
mailboxes. The picker is the typed address; the access check (SELECT, the
SMTP envelope) is what verifies it.

### Create new

Creating a mailbox through an API is out of scope (Graph cannot; Exchange
needs `Exchange.ManageAsApp` and an admin role), so "Create new" is a link.

| Provider | Link | Who | Status |
|----------|------|-----|--------|
| Microsoft 365, shared mailbox | `https://go.microsoft.com/fwlink/p/?linkid=2066847` (Teams & groups > Shared mailboxes > + Add a shared mailbox), which redirected to `https://admin.cloud.microsoft/?#/SharedMailbox` on 9 Dec 2026. Link the fwlink, not the target: Microsoft moved the admin center from admin.microsoft.com once already | Exchange admin role. No licence needed below 50 GB. Then grant the owner **Full Access** and each sender **Send As** (EAC, Recipients > Mailboxes > Manage mailbox delegation): "Both permissions are required for successful shared mailbox operation" | documented (create-a-shared-mailbox); the redirect target observed |
| Microsoft 365, a user mailbox | `https://go.microsoft.com/fwlink/p/?linkid=834822` (Users > Active users), redirected to `https://admin.cloud.microsoft/?#/users` | user administrator; a licence | documented; redirect observed |
| Google Workspace, an account for the address | `https://admin.google.com/ac/users` (Directory > Users > Add new user) | super admin or user management admin; a licence. Someone then signs in to Mail Pro as that address | the path: documented in Google's admin help; the URL: **unverified** (needs a signed-in admin) |
| IMAP/SMTP | none: the hoster's own panel | | by construction |

## What each sync level reads (#512)

The code, not the labels: `_folders_to_sync` and `_gate_wanted` in
`pan_mail_fetcher.py`, the three rung questions on `pan.mail.mailbox`. The
table per level is in ARCHITECTURE §3 (*What each level needs from the
provider*); this is the evidence per call.

| Level | Folders read | Calls | Status |
|-------|--------------|-------|--------|
| every level | Inbox | Graph `GET /users/{address}/mailFolders/inbox/messages` (`$select` incl. `isRead`), then `GET /users/{address}/messages/{id}` and its `/attachments`; Gmail `users/me/messages` list and `get` (`format=full`); IMAP `SELECT INBOX` read-only, `UID FETCH ... BODY.PEEK[]` | observed (the sync, every customer); read-only by construction: no PATCH, `modify` or `STORE` on the sync path |
| `both`, `contacts`, `everyone` | + Sent | the same calls on Graph's `sentitems`, Gmail's `SENT` label, the IMAP folder flagged `\Sent` (else the override, else `Sent`) | observed (Graph, Gmail); IMAP's fallback observed on GreenMail |
| `contacts`, `everyone` | no change | `_gate_wanted` admits a new conversation; `everyone` also from a sender with no contact | by construction |

What the provider has to allow, per case:

| Case | Needs | Status |
|------|-------|--------|
| Microsoft, the sign-in's own mailbox | the sending grant | observed |
| Microsoft, shared mailbox | the owner's sign-in has **Full Access** (rung 2 is the probe); `Mail.ReadWrite.Shared` in the grant | documented (outlook-share-messages-folders), observed (Juffermans `facturen@`) |
| Microsoft, shared mailbox at `both` | Full Access covers Sent Items. What lands there is Exchange's choice: a reply a person sends *as* the shared mailbox from Outlook is copied to its Sent Items only with `MessageCopyForSentAsEnabled` (Send on Behalf: `MessageCopyForSendOnBehalfEnabled`); otherwise it stays in the person's own Sent Items and the rung finds nothing | the setting: documented (sent-mail-is-not-saved). Its default on a new shared mailbox: **unverified** |
| Gmail, any address | a sign-in *as* that address with `gmail.modify`; delegation and send-as give a token nothing to read | documented (`users/me`), see *Can read* above |
| IMAP | the login may SELECT INBOX and, from `both`, the Sent folder | observed (GreenMail) |
| Send As / Send on Behalf | no level: the sync sends nothing. Replies from Odoo need it at every level alike | by construction |

The access table answers `can_read` from rung 2, the Inbox. No probe reads
Sent: on Microsoft and Gmail one grant covers both folders, so that is a gap
only on an IMAP server that refuses one folder and not the other.

## The step-0 matrix still to run

On the Pantalytics tenant, one sign-in with and one without Full Access,
against: a user mailbox, a shared mailbox, an alias of each, a distribution
list, a Microsoft 365 group, a deleted address. Each cell's `error.code` and
`message` into the tables above, and `tests/test_mailbox_access.py`'s
fixtures updated where a reading above was wrong.

The Workspace tenant is on a domain of its own, not pantalytics.com: that
domain's MX is Microsoft's, so a Gmail inbox there would never receive mail
from outside. Business Starter or higher (the native Shared inbox is Business
editions only), its own OAuth client as an Internal app, three users: two
people and one shared address. Decided 20 Nov: the Unicorn demo brand (`unicorn-inc.cloudpepper.site`, CRM
and Sales, Mail Pro still to install), so the tenant is the Google demo as
well as the test. "Unicorn" is too generic for anyone to own; not Bean Forge,
which a real coffee roaster trades as (thebeanforge.com). Domain: unicornfactory.nl
had no DNS on 20 Nov.

On that tenant, through the OAuth Playground with our own client id
(its redirect URI registered; Google's own client revokes refresh tokens
after 24h): a pending and an accepted send-as alias; an admin-added user
alias in `sendAs.list`; `messages.list` with `userId` set to a mailbox the
signed-in user is a delegate of; `messages.send` with a `From:` outside the
send-as list, then the `From:` of the copy in Sent; `hd` of a user on a
secondary domain; and a native Shared inbox (Admin console, Users): can it
sign in, does it list as a user.
