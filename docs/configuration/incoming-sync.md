# Incoming Email Sync

Mail Pro reads your mailboxes every minute and puts mail on the right Odoo
record. It can also create CRM leads or Helpdesk tickets from new mail.

## Before it runs

1. **Internal domains are set**, on the Email Provider page of **Settings >
   Mail Pro**. Nothing syncs until the list has an entry
2. **The mailbox has a working sign-in**: on Microsoft 365 its owner's; on
   Gmail and IMAP/SMTP the address's own account
3. **The Odoo instance is connected to Pantalytics**

## Choosing what comes in

1. Open the **Mailboxes** row of **Settings > Mail Pro**, then a mailbox
2. Open its **Sync** row. The **Sync** switch turns reading on or off
3. Replies in a conversation that is already in Odoo always come in, with no
   setting at all. Move the **Sync Level** slider for the rest. Each stop
   keeps strictly more than the one before it, and the grid under the slider
   shows which emails Mail Pro brings into Odoo:
   - **Replies** (default)
   - **Received and sent replies** - also your own replies from your mail
     app, in the conversation they answer
   - **Replies and existing contacts** - also new conversations from people
     who are already contacts
   - **Replies, existing and new contacts** - also new conversations from new
     contacts, whom Mail Pro adds as contacts. A new conversation you start in
     your mail app never comes into Odoo, whatever the level. Only your
     replies do.
4. On Microsoft 365, set the **Owner** whose sign-in reads the mailbox
5. Set **Routing** if new conversations should create a record (below)

## Routing Configuration

By default, mail that starts a new conversation lands on the sender's contact.
Pick an alias in the mailbox's **Routing** row to have it create a record
instead:

| Alias belongs to | What is created |
|------------------|-----------------|
| CRM team | A lead or opportunity |
| Helpdesk team (Enterprise) | A ticket |
| Any model with an alias | That model's record, through Odoo's own alias |

The alias is configured on the team itself, in that app's settings. Mail Pro
only points the mailbox at it. When no alias is set, mail falls back to the
contact's chatter, and the Mail Log flags that row for review.

## Sync Behavior

### What Gets Synced

- **Inbox:** Incoming emails
- **Sent Items:** replies to conversations Odoo already has, so mail
  written in your own mail app lands on the record it continues

### Filtering

- **Internal domains:** Required, set once in Settings > Mail Pro. Mail Pro
  proposes the domain of the first sign-in; nothing syncs until the list has
  at least one entry. Mail where *every* party is one of your own
  domains is never synced. A mail with any outside recipient is
  correspondence and is still logged
- **Block list:** Per-contact exclusion

### Timing

- Sync runs every minute
- Set **Import From** on the mailbox's Sync level to import older mail
- A mailbox that fails keeps trying, waiting longer each time and at most an
  hour. After 5 failures in a row its owner and the mailbox managers get a
  message, and another once it works again

## Block List

To exclude specific contacts from sync:

1. Open the contact's form
2. Go to the **Mail Pro** tab
3. Tick **Block Email Sync**

Emails from blocked contacts are skipped across all mailboxes. The block holds
for the email address, also when another contact has the same address or the
blocked contact is archived.

## Monitoring

- The mailbox's **Sync** row: **Last Run**, **Runs** today and **Run Now**
- A red count on the mailbox, or on the **Mailboxes** row of Settings, says
  something needs you; the level it opens says what
- **Settings > Technical > Email > Mail Pro > Issues**: every failure Mail Pro
  caught, with its reason
