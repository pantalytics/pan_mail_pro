# Mailboxes

Mailboxes define which email addresses can be used to send and receive emails in Odoo.

## Accessing Mailbox Configuration

Click the **Mailboxes** row of **Settings > Mail Pro**.

## Mailbox Types

### Personal Mailbox

- **Purpose:** Individual user's email
- **Visibility:** Only the owner
- **Credentials:** the owner's own sign-in, or on IMAP/SMTP the account's login and password
- **Creation:** made when the user connects their account (IMAP/SMTP: added
  by an administrator, alongside the account)

### Shared Mailbox

- **Purpose:** Team email addresses (sales@, support@, info@)
- **Visibility:** All users
- **Credentials (Microsoft 365):** the owner's sign-in reads and sends it, so
  the owner needs **Full Access** and **Send As** on the mailbox in the
  Microsoft 365 admin center. Give both before you add the mailbox; Exchange
  can take up to an hour to apply them
- **Credentials (Gmail):** the address is its own Workspace user, so the
  mailbox needs no owner. Open it, open its **Owner** row and click
  **Sign In** under the red row, then sign in to Google as that address
- **Credentials (IMAP/SMTP):** the address has its own account with a login
  and password

### The notification mailbox

Not a third type: a switch, **Notification Mailbox**, under **Advanced** on
the one mailbox that sends Odoo's system email (user invitations, password
resets, activity reminders). It sends with its owner's sign-in.

The first administrator to sign in gets their own mailbox switched on as the
notification mailbox. While no mailbox has the switch on, the administrator's
own mailbox sends system email to colleagues only; mail to customers waits
until one is switched on.

To move it, for example to `notifications@` (which has to exist at Microsoft
or Google first), add that mailbox and switch on **Notification Mailbox**
there. Only one mailbox has it at a time.

## Providers

Every mailbox names the provider that services it:

| Provider | Credentials |
|----------|-------------|
| Microsoft 365 | OAuth 2.0, connected by the user |
| Gmail | OAuth 2.0, connected by the user (a shared address is authorized once, on its own) |
| IMAP / SMTP | Server, login and password, entered by an admin |

An IMAP/SMTP address needs its account first, with server, login and
password: see [IMAP/SMTP Setup](../getting-started/imap-setup.md).

## Creating a Mailbox

1. Press **New**
2. Fill in:
   - **Mailbox:** The address, as the provider knows it. It is also what the
     Send From dropdown shows, so there is no separate display name
   - **Owner:** The user whose credentials the mailbox sends with (Personal,
     and Shared on Microsoft 365). The type follows from it: an owner on their
     own address is personal, no owner is shared. A new mailbox starts with
     you as owner
3. Save

A new mailbox asks for its owner and nothing else until it is saved. On a
personal mailbox the owner cannot be changed: whoever connected the address
owns it. To give it to someone else, archive the mailbox and have them
connect. A shared mailbox keeps its owner editable on the **Owner** level.

The mailbox made at your first sign-in starts with its sync off. **Start Sync**
switches it on, and so does the first mail you send to a customer from it, so
the answers come in.

There is nothing to test by hand. Mail Pro checks every hour who can read and
send from the mailbox, and if a send fails, the email says why.

## The mailbox page

The page is grouped rows: a label, a grey value and a chevron. A row opens
its own level; a red count marks only what is broken, and the level says why
with the fix as a row under it.

| Row | What it holds |
|-----|---------------|
| Owner | The user whose credentials are used, and Signed In As. A sign-in that does not work shows its reason in red with **Sign In** under it |
| Sync | On or off. Its level holds the Sync switch, the Sync Level (how much of the mailbox is read; replies to Odoo's own mail always are), Import From, Last Run, Runs and **Run Now** |
| Routing | Where a new conversation goes: a team's alias, or the sender's contact when empty |
| Mail Log | Where each incoming mail landed and why; the value counts today's |
| Advanced | Notification Mailbox (the one mailbox that sends the system email), Access (who can read and send, with **Check Now**) and Errors |
| Archive | A red row at the end. Mail Pro stops reading and sending with the address |

## Order in the Inbox

The Inbox lists **All mailboxes** first, then each mailbox in the order of
this list. Out of the box that is alphabetical by address, because every new
mailbox gets the same position.

To change it, drag a mailbox by the handle on the left of its row. The Inbox
follows on the next load.

## Next Steps

To enable incoming email sync, see [Incoming Email Sync](incoming-sync.md).
