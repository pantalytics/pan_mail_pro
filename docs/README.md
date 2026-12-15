# Mail Pro

Send and receive email in Odoo from your own mailboxes, on Microsoft 365,
Google Workspace or any IMAP/SMTP mailbox.

## What is Mail Pro?

Mail Pro connects your Odoo instance to your real mailboxes, so that:

- **Sending** goes out from the address you chose, not from `notifications@`
- **Receiving** files mail onto the right lead, ticket, order or contact
- **Shared mailboxes** work for team addresses (sales@, support@, info@)
- **Reply threading** keeps conversations together across mail clients

## Providers

| Provider | How it connects | Shared mailboxes |
|----------|-----------------|------------------|
| **Microsoft 365** | Graph API, OAuth 2.0 through the Pantalytics Mail Pro app; nothing to register in Azure | Colleagues send as the address with their own sign-in (Send As) |
| **Google Workspace** | Gmail API, OAuth 2.0 through an app in your own Google Cloud | The address is its own Workspace account |
| **IMAP/SMTP** | Server, login and password | The address is its own login |

An Odoo instance uses one provider.

## Odoo versions

Mail Pro is made for Odoo 19.0, Community or Enterprise, and these pages
describe that version. The `18.0` and `20.0` branches carry an earlier
release without this setup; ask us before you use them.

## Key Features

| Feature | Description |
|---------|-------------|
| Send From dropdown | Choose which mailbox to send from in the composer |
| Sync level | Per mailbox: replies, then also your sent replies, then new conversations from existing contacts, then from new contacts. Every minute |
| Reply threading | Replies attach to the correct record |
| Personal mailboxes | Auto-created when users connect |
| Shared mailboxes | Team addresses visible to all users |
| Contact routing | Route incoming mail to a team so it creates leads or tickets |
| Internal domain filter | Your own internal email is never synced |
| Block list | Exclude specific contacts from sync |
| Mail Log | See where every email landed, and why |
| Link Coverage | Measure how much of your mail actually lands on a document |

## Security

- OAuth 2.0 with **delegated permissions only** where the provider offers it
- Tokens encrypted at rest
- Internal domains must be configured before any mailbox may sync

See [Security](security.md) for the full picture.

## Price

Every connected Odoo instance gets 500 mails a month free, sent and received
together. Above that it is EUR 6 per 100, billed through your Pantalytics
account. See [Connect to Pantalytics](getting-started/connect-pantalytics.md).

## Getting Started

1. [Installation](getting-started/installation.md): add Mail Pro and
   Pantalytics Apps to your Odoo instance and install Mail Pro
2. [Connect to Pantalytics](getting-started/connect-pantalytics.md): the first
   row of **Settings > Mail Pro**
3. Set up your provider: [Microsoft 365](getting-started/azure-setup.md),
   [Google Workspace](getting-started/google-setup.md) or
   [IMAP/SMTP](getting-started/imap-setup.md)
4. [User Setup](getting-started/user-setup.md): your colleagues connect their
   own mailboxes
5. [Mailboxes](configuration/mailboxes.md): shared addresses, sending and sync

Once mail is flowing, [Where Mail Lands](configuration/where-mail-lands.md)
explains how to check it is going where you expect.

Sending newsletters or campaigns? [Mailboxes and Email Marketing](configuration/marketing-mail.md)
explains which mail goes through your mailbox and which through a service like Brevo.

## Need Help?

- Check the [Troubleshooting](troubleshooting.md) guide
- Contact support at support@pantalytics.com
