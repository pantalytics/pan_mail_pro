# IMAP/SMTP Setup

Use this when your mail is not at Microsoft 365 or Google Workspace: Soverin,
Fastmail, your own mail server, or any host that offers IMAP and SMTP.

There is no app to register and no sign-in screen. Each address gets a
server, a login and a password once, entered by an administrator.

Before you start, connect this Odoo to Pantalytics: the **Pantalytics
Account** row of **Settings > Mail Pro**.

## Step 1: Your own account

1. Go to **Settings > Mail Pro** and click **Email Provider**
2. Set **Provider** to **Other (IMAP/SMTP)** and click **Sign In**. Your own
   account opens, with your address filled in
3. Enter the servers and the password:

| Field | Typical value |
|-------|---------------|
| IMAP Server | `imap.yourhost.com` |
| IMAP Port | `993` |
| IMAP Security | SSL/TLS |
| SMTP Server | `smtp.yourhost.com` |
| SMTP Port | `465` |
| SMTP Security | SSL/TLS |
| Login | defaults to the email address |
| Password | the mailbox password, or an app password |

Known hosts fill in their own servers: a `@soverin.net` address sets the
Soverin servers and ports for you.

If your host requires an **app password** (most do with two-factor
authentication on), create one there and use it here. A normal password is
refused.

4. Save, then click **Test Connection**. It checks reading and sending both

## Step 2: Internal domains and your mailbox

1. On **Settings > Mail Pro**, open **Email Provider**, click **Internal
   Domains** and add your company's mail domain. Nothing syncs until this
   list has an entry
2. Open the **Mailboxes** row, click **New**, and add your own address with
   yourself as **Owner**. It syncs from then on
3. Open the mailbox, and under **Advanced** switch on **Notification
   Mailbox** if Odoo's system email should go out from it

## Colleagues and shared addresses

Colleagues cannot connect an IMAP mailbox themselves. For each address, an
administrator adds an account under **Settings > Technical > Email > Mail Pro
> Email Accounts** (developer mode), the same way as step 1:

- **Set Odoo User** for a person's own mailbox. Only that user sees it in the
  composer.
- **Leave Odoo User empty** for a shared address such as `info@` or `sales@`.
  The address is its own account, visible to everyone.

Then add the mailbox with the same address from the **Mailboxes** row. See
[Mailboxes](../configuration/mailboxes.md).

## The Sent folder

Plain SMTP does not file a copy of what it sends, so Mail Pro puts the copy
in your Sent folder itself. That is why mail sent from Odoo shows up in your
own mail client too.

Mail Pro finds the folder from the server's `\Sent` flag. If your server names
it differently, set **Sent Folder** on the account. If filing the copy fails,
the mail was still delivered; it is logged, not reported as a failed send.

## Known limitations

**Threading.** IMAP has no thread id, so Mail Pro threads on the `References`
header of each mail. A correspondent whose mail client strips that header
starts a new thread.

**Sync window.** IMAP searches by date, not time, on the server's clock. Mail
Pro asks for a wider window and narrows it in Odoo, so the sync may look at
mails it then skips. That is expected.
