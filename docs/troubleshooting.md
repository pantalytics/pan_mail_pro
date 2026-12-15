# Troubleshooting

## Sending Issues

### "… cannot send from …" (Microsoft 365)

**Cause:** The sign-in named in the message lacks a delegation on the shared
mailbox in Microsoft 365. Sending from a shared address needs two: **Full
Access** and **Send As**.

The address named is the one the user is connected as (**My Preferences →
Mail Pro → Connected as**), which is not always the address on their Odoo
user. Grant the rights to that one.

**Solution:**
1. Go to [Exchange Admin Center](https://admin.exchange.microsoft.com)
2. Navigate to **Recipients → Mailboxes**
3. Select the shared mailbox
4. **Delegation → Read and manage (Full Access)** → Add the user
5. **Delegation → Send As** → Add the user

### "… cannot read …", "There is no mailbox at …", "… is a user account"

Mail Pro asks the provider what a configured address is and whether the
sign-in that serves it may read it, once an hour and at every sign-in. What
it found is on the mailbox's **Access** row; the table behind it is
**Settings > Technical > Email > Mail Pro > Mailbox Access**, one line per
sign-in and mailbox.

| The sentence says | What it means | What to do |
|---|---|---|
| *X cannot read Y* | the sign-in X has no Full Access on mailbox Y | grant Full Access on Y to X in the Exchange admin center. The hourly check, or **Check Now** on the mailbox's Access level, asks again |
| *There is no mailbox at Y* | Y is a group, a distribution list, a typo, or deleted | use a mailbox's own address, or create the mailbox |
| *Y is a user account. Connect it as its own sign-in, or grant X Full Access and Send As on it* | Y is a person's mailbox, owned in Odoo by somebody signed in as X | the simple way: have somebody sign in to Odoo as Y and make them the owner. The other: both rights on Y for X |
| *Y is an alias on another mailbox* | Y is an extra address on some mailbox, not one of its own | configure that mailbox's primary address |
| *X has no send-as address for Y* (Google) | the Workspace account X may not put Y in From | sign in as Y, or add Y under Send mail as in X's Gmail settings |
| *Y is a send-as alias of X that Google has not verified yet* | the alias is pending | finish the verification mail in Gmail settings |
| *X may not send as Y: the server refused the sender* (SMTP) | the login may not use Y as MAIL FROM | ask the hoster to allow Y for that login, or use the login's own address |

Send As on Microsoft 365 and SMTP is only ever proven by a send. A mailbox
nobody has sent from yet is fine and turns green with its first email.

### "Mailbox not connected" warning, or the banner will not go away

**Cause:** The user has not connected their account yet.

**Solution:**
1. Go to **My Preferences > Mail Pro**
2. Click **Connect Mailbox** and complete the sign-in

On IMAP/SMTP there is nothing for the user to press: an administrator enters
the server, login and password on the account. The banner is not shown at all
on an IMAP/SMTP Odoo instance.

### "Connect this Odoo instance to Pantalytics"

**Cause:** The instance is not connected to a Pantalytics account, or its
connection lapsed. Incoming sync and new mailbox connections need one; sending
does not.

**Solution:** An administrator connects it under **Settings > Mail Pro**, see
[Connect to Pantalytics](getting-started/connect-pantalytics.md). The message
names the state it is in (waiting for approval, key refused, replaced) and
what to press. Existing accounts can still reconnect meanwhile.

### Email stuck in outbox

**Cause:** The credentials expired or were revoked.

**Solution:**
- Microsoft 365 and Google Workspace: disconnect and reconnect the account
- IMAP/SMTP: open the account, re-enter the password, press **Test Connection**

A mail that meets a mail server or provider that is down waits too: it is
tried again after 5 minutes, then less often, for four hours.

### A mail was not sent

The message has a red envelope; click it for the reason. The person who wrote
it, or an administrator, presses **Retry** there to send it again (on Odoo 18:
**Resend**). Without a button the mail may have arrived: look in Sent in your
mail app first. An administrator can still send it again with **Retry** under
**Settings > Technical > Email > Emails**. A failed mail stays under **Issues**
until it is sent or cancelled.

### Gmail: "Request had insufficient authentication scopes"

**Cause:** The account was authorized before a scope was added, so its token
does not carry it.

**Solution:** Disconnect and reconnect the account. Adding a scope in Google
Cloud does not change tokens that were already issued.

### IMAP/SMTP: mail sends but never appears in Sent

**Cause:** The server names its Sent folder something the `\Sent` special-use
flag does not point at.

**Solution:** Set **Sent Folder** on the account. Delivery already succeeded, so
this only affects the copy in your own mail client.

The same setting fixes **Sent Folder Not Read** on a mailbox's Sync level: new
mail comes in, and only your own replies from your mail app are missing until
the folder is found.

## Sync Issues

### Emails not syncing

**Checklist:**
1. The mailbox's **Sync** switch is on
2. If the missing mail is not a reply, the mailbox's **Sync Level** includes new email (the third or fourth option)
3. On Microsoft 365: the **Owner** has connected; on Gmail and IMAP/SMTP: the address has its own account with **Test Connection** green
4. **Internal Domains** are set: nothing syncs until that list has an entry
5. The Odoo instance is connected to Pantalytics, and has not used its free mails without a card on the workspace
6. The sender is not blocked (**Block Email Sync** on the contact), and the mail is not between your own domains

### A mailbox keeps failing

When a run fails, for example because Microsoft or Google is down for a
while, the sync stays on and tries again: after 1 minute, then 2, 4, 8, and
from then on at most once an hour. After 5 failures in a row the mailbox
shows **Error**, and its owner and the mailbox managers get a message with
what the provider said. When a run gets through, they hear that too, and the
mail it missed comes in. **Run Now** on the mailbox's Sync level tries at
once.

### Odoo's own email fails, other mailboxes are fine

**Cause:** The mailbox that sends Odoo's own email lost its sign-in. It is
red under **Settings > Mail Pro > Mailboxes**. The other mailboxes keep
syncing.

**Solution:** Sign that mailbox in again, or pick another one under
**Settings > Mail Pro > Email Provider > Notification Mailbox**.

### "This mailbox is not being read"

**Cause:** The mailbox has not completed a sync run in fifteen minutes. Its
credentials are fine and nothing failed; the sync is simply not happening. The
usual reason is that Odoo has deactivated the scheduled action, which it does
when a job keeps running out of time.

**Solution:** Click **Run Now** on the mailbox's Sync level. If that works, the
mailbox itself is healthy and the schedule is the problem: turn **Mail Pro:
Fetch Incoming Mail** back on under **Settings > Technical > Scheduled
Actions**.

### "0 mailbox(es)" in logs

**Cause:** Mailbox configuration incomplete.

**Solution:** No mailbox has usable credentials. On Microsoft 365 the owner
connects their account; on Gmail and IMAP/SMTP the address has its own account
and needs no owner. The mailbox's **Sync level** decides how much is read.

### Reply threading not working

**Cause:** Usually the original email was never synced, so there was nothing to
thread onto.

Mail Pro tries four rules, strongest first, and stops at the first confident
answer:

1. **Odoo's own headers**: mail we sent carries the record it came from
2. **The `References` chain**: the standard email threading headers
3. **The provider's thread id**: `conversationId` on Microsoft, `threadId` on
   Gmail, the root of the References chain on IMAP; all scoped to one mailbox
4. **Subject and participants**: only ever a suggestion, never acted on alone

**Solution:** Open the mail's row under **Settings > Technical > Email > Mail
Pro > Mail Log**. It records which rule placed it and every candidate it
rejected. To thread onto older conversations, set an **Import From** date on
the mailbox that predates them.

### Duplicate emails created

**Cause:** Email synced before deduplication data was stored.

**Solution:** The system uses Message-ID headers to prevent duplicates. If duplicates occur, check that the original message is indexed under the Message-ID the provider sent it with (developer mode → model `pan.mail.message.ref`, one row per Message-ID a message is known under).

## Authentication Issues

### Sign-in fails

- **Microsoft 365 shows an approval screen, or Odoo shows Admin Approval
  Needed:** your organization lets only an administrator approve apps. See
  [Microsoft 365 Setup](getting-started/azure-setup.md#when-microsoft-asks-for-an-administrator).
- **Google says the redirect URI does not match:** copy the **Redirect URI**
  from the Google Workspace page in Odoo into the OAuth client in Google
  Cloud, character for character.
- **Google sign-in works but every mail fails:** the Gmail API is not enabled
  in the Google Cloud project, or the client secret expired.

### Token refresh failing

**Cause:** The refresh token expired (Microsoft: 90 days of inactivity) or the
user revoked access.

**Solution:** The user reconnects their account under **My Preferences > Mail Pro**.

Google only issues a refresh token on the first consent. If an account stops
working an hour after connecting, it was authorized without one: disconnect and
connect again so the consent screen is shown afresh.

## Getting Help

If issues persist:

1. Open **Settings > Technical > Email > Mail Pro > Issues**: every failure
   Mail Pro caught, with its reason
2. Check Odoo logs for `[Outgoing Mail]` and `[Incoming Mail]` entries, and
   `[Graph API]`, `[Gmail API]`, `[IMAP]` or `[SMTP]` for the provider's own errors
3. Contact support at support@pantalytics.com
