# Microsoft 365 Setup

You do not need the Azure portal. Mail Pro signs in through the **Pantalytics
Mail Pro** app, which Pantalytics registered once for every organization. It
uses no client secret: each sign-in carries a one-time PKCE code instead.

Before you start, connect this Odoo to Pantalytics: the **Pantalytics
Account** row of **Settings > Mail Pro**.

## Sign in

1. Go to **Settings > Mail Pro** and click **Email Provider**
2. Set **Provider** to **Microsoft 365** and click **Sign In with Microsoft**
3. Sign in with your own Microsoft 365 account and accept the permissions
4. Back in Odoo, confirm your **Internal Domains** (Mail Pro proposes the
   domain of your address) and click **Save Domains**

Your own mailbox now exists, and sends Odoo's system email for now. Open the
**Mailboxes** row: **Send Test Mail** to an address outside your company,
reply to it from there, and click **Start Sync**. Your colleagues then connect
their own mailboxes: see [User Setup](user-setup.md).

## When Microsoft asks for an administrator

Many organizations do not let users approve apps themselves. Microsoft then
shows an approval screen instead of the permissions, and Odoo shows a red
**Admin Approval Needed** row.

- **You are a Microsoft 365 administrator:** sign in again and choose
  **Approve for the organization** when Odoo offers it. Everybody can connect
  after that.
- **You are not:** click **Copy Approval Link** and send it to your
  administrator. Once they approve, click **Sign In with Microsoft** again.

## What Mail Pro asks for

All permissions are delegated: Mail Pro acts as the person who signed in,
never as an administrator.

| Permission | Why |
|------------|-----|
| `Mail.ReadWrite`, `Mail.Send` | Read your mail, keep drafts, send |
| `Mail.ReadWrite.Shared`, `Mail.Send.Shared` | The same on shared mailboxes you have rights on |
| `offline_access` | Keep the sign-in working without asking again |
| `User.Read` | Which account just signed in |

## Shared mailboxes

A shared address such as `sales@` is read and sent with the sign-in of its
**Owner** in Odoo. In the Exchange admin center, give that person **Full
Access** and **Send As** on the mailbox before you add it. Exchange can take
up to an hour to apply them. See [Mailboxes](../configuration/mailboxes.md).

## Your own app registration

New Odoo instances always use the Pantalytics Mail Pro app. If your IT
department requires an app of its own in Microsoft Entra ID, contact
Pantalytics.

**Already on your own app registration** from an earlier version? The Email
Provider level shows **Your Azure App**. Open it and click **Use Mail Pro's
Microsoft App**. You sign in once straight away. Your colleagues each see a
banner asking them to sign in once too; their mail keeps working through your
own app until they do. When the last one has, Mail Pro removes your app's
details from Odoo by itself, and you can delete the app in Azure.
