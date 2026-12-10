# Onboarding: from Install to the first mail on a record

Status: **design, 2026-12-10, for Rutger's review. No screens and no code
until he agrees.** Replaces the plan of 2026-10-20 (five stations). What that
plan shipped stays: the two defaults (internal domain and the admin's own
mailbox, from the first sign-in) and the team mailbox check at Save
(19.0.44.2.0, see the last section). The settings card of rows
([setup-flow.md](setup-flow.md), 19.0.49.0.0) stays as the page you return
to after setup.

Why a new design: the last round of setup screens was rejected. They had no
step indicator on every step, sentences where labels belong, a "Mail Pro is
ready" end screen, and no personal sign-in after the organization was
connected, so the admin got lost. Screen rules: vault
`_meta/Product UI uses standard interface words.md`.

## Goal

From Install in Odoo Apps to the first incoming mail on the right record in
15 minutes or less, without help, on Microsoft 365 and Google, on Odoo.sh,
Cloudpepper and self-hosted ([mvp.md](mvp.md), *Goal and done*).

The first result the admin sees is the point of the flow: **a reply from
outside lands on the Odoo record the mail was sent from.** Every step before
it is cost.

## Research: what applies to us

| Source | Finding | What we take |
|---|---|---|
| NN/g, [Wizards](https://www.nngroup.com/articles/wizards/) | Wizards suit "novice users or infrequent processes (e.g., configuration or setup)". Show the list of steps and highlight the current one; label steps descriptively; name the button after the action, not "Next" | A fixed order and a step indicator for first setup only. Buttons say what they do: Sign In, Send, Open Record |
| Baymard, [Progress indicators](https://baymard.com/blog/progress-indicator-ui-ux) | The indicator must match the real number of steps; do not mark the current step by colour alone | Five steps, the same five on every screen, current step in bold with its number |
| Apple HIG, [Onboarding](https://developer.apple.com/design/human-interface-guidelines/onboarding) | "Teach through interactivity." "Postpone nonessential setup flows or customization steps. Provide reasonable default settings" | The admin sends a real mail and gets a real reply. Domains, notification mailbox and sync level are defaults, not steps |
| NN/g, [Progressive disclosure](https://www.nngroup.com/articles/progressive-disclosure/) | Defer secondary options to a later screen; what is on the first screen reads as important | Team mailboxes, aliases, other users and an own Azure app are out of the first run |
| Appcues, [Aha moment](https://www.appcues.com/blog/aha-moment-guide), [Time to value](https://www.appcues.com/blog/time-to-value) | Map the path from signup to the first value event and drop every step that does not move toward it. Measure time to first key action | One event per step, so the 15 minutes is measured, not guessed |
| Stripe Apps, [Onboarding](https://docs.stripe.com/stripe-apps/patterns/onboarding-experience) | Keep it brief; onboarding runs as a post-install step with the account connection in it | The install opens step 1 (already true since #504) |
| NN/g, [Empty states](https://www.nngroup.com/articles/empty-state-interface-design/) | An empty state helps people start the key task | An empty Inbox or Mailboxes list during setup shows the step indicator and one button, not a paragraph |

Checklist or wizard: a wizard for the first run, because the steps depend on
each other and run once. After it, the settings card is the checklist: red
counts for what broke, nothing for what works.

## Roles

| | Customer admin | End user | Pantalytics |
|---|---|---|---|
| Who | Runs the business or does light IT. At Juffermans: René. Not an Odoo or Azure expert | Sales, support, finance. Answers customers | Rutger (technical), Daniel (customer contact) |
| Knows | Their own login, their mail domain, that Microsoft or Google runs their mail. Maybe where the admin center is | Their own mail address and password | Every step, and which installs are stuck |
| Wants | Mail from Odoo to go out as a person and replies to land on the record. Done in one sitting | Their mail in Odoo without extra work | Installs that finish without a call |
| Must do | Install, connect the Pantalytics account, sign in personally, send one mail, reply to it, check the mailbox | Sign in once | Approve the Microsoft app at platform level (done), help an install stuck for a day |
| We explain | Only where a choice needs a fact: admin approval at Microsoft, the Google Client ID. One short sentence each | Nothing. The banner says Sign In | n/a |

The admin is also an end user. Their own mailbox is the first mailbox; a shared
mailbox comes later.

## User stories

1. As an admin I want to see all steps and where I am on every screen, so that
   I know how long this takes.
   *Done when* each first-run screen in Odoo shows the same five steps with the
   current one marked, including the screens after a return from Microsoft,
   Google and Pantalytics.
2. As an admin I want to connect Mail Pro to my Pantalytics account in one
   click, so that I can go on.
   *Done when* Connect, approve on the platform, and the browser lands back on
   step 2 without a second Connect button.
3. As an admin on Microsoft 365 I want to sign in with my own account, so that
   my mailbox is the first one connected.
   *Done when* after Sign In (and admin approval, if the tenant asks for it)
   I land on step 3 with my mailbox and my domain filled in.
4. As an admin whose tenant needs admin approval I want the approval and my own
   sign-in to be one path, so that I do not get lost after approving.
   *Done when* approving returns straight into my personal sign-in, and a
   non-admin can copy the approval link for their admin.
5. As an admin on Google I want to create the OAuth client with the values I
   need on screen, so that I do not search for them.
   *Done when* the Google screen shows the redirect URI to copy, two fields,
   and a link to Google Cloud, and Sign In with Google works on save.
6. As an admin I want to send a real mail from an Odoo record, so that I see it
   leave as me.
   *Done when* Send opens Odoo's composer on a record, and the step shows the
   mail as sent, from my address.
7. As an admin I want to see the reply land on that record, so that I trust the
   sync.
   *Done when* within two minutes of my reply the step shows it and Open
   Record opens the record with the reply in its chatter.
8. As an admin I want to set this mailbox's sync level after I saw it work, so
   that I choose with a result in front of me.
   *Done when* the last step opens my mailbox page (Sync, Import From) and the
   step indicator ends there. No end screen.
9. As an end user I want to sign in once from the banner, so that my mail goes
   out as me.
   *Done when* one click on Sign In, one consent, and the banner is gone.
10. As Pantalytics we want to see which step each install stops at, so that we
    can help the ones that are stuck.
    *Done when* the panel lists installs per step, from the heartbeat.

## Step indicator

Five steps, one or two words each, and the result at the end of the line.

| # | Step | Done when | Result shown on the step |
|---|------|-----------|--------------------------|
| 1 | Account | The Pantalytics account is connected | Account name |
| 2 | Sign In | The admin's own mailbox is connected (provider, consent, own sign-in) | The address, signed in |
| 3 | Send | A mail went out from an Odoo record through Mail Pro | Sent, from the address, to whom |
| 4 | Reply | A reply to that mail landed on the record | The reply's subject and the record name |
| 5 | Mailbox | The admin saved or confirmed the mailbox page | The sync level |

End of the line: **Mail on your records**. Install is drawn done before step 1
(the admin did it; a head start that is true).

Rules:

- The same five on every first-run screen in Odoo: the settings card, the
  provider level, the Google level, the composer's record, the waiting step, the
  mailbox page. Pages outside Odoo (Microsoft, Google consent) cannot carry it;
  the Pantalytics approval page can, and should.
- One button per step, named after its action: Connect, Sign In, Send, Open
  Record, Save.
- The indicator disappears for good after step 5. The settings card takes
  over.
- A step that fails stays current and shows a red count, the same badge as
  the card.

## Order decision

One mailbox end to end first: the admin's own. Teams, aliases and shared
mailboxes come after the line is done, from the settings card.

Moves out of the first run:

| Out | Where it goes | Default meanwhile |
|---|---|---|
| Internal domains | Settings card row | The admin's mail domain, proposed at sign-in (`propose_internal_domain`, shipped) |
| Notification mailbox | Email Provider level and mailbox form | The admin's own mailbox (#509) |
| Shared and team mailboxes, aliases, routing | Mailboxes row, *After setup* below | none |
| Other users' sign-in | The connect banner, per user | Mail they send goes out from the notification mailbox until they sign in |
| Own Azure app registration | Email Provider level, advanced | Mail Pro's Microsoft app |
| Sync levels above Replies, Import From | Step 5 shows them; changing them is optional | Replies, from today |
| Inbox tour | First time the Inbox has mail | Offered once, as today |

IMAP takes the same line; at step 2 the provider form is the sign-in.

## Flow

```mermaid
flowchart TD
    A["Admin: Install in Odoo Apps"] --> B["Odoo opens Settings, Mail Pro<br/>(ir.actions.todo, #504)"]
    B --> S1["Step 1 Account: Connect"]
    S1 --> P["Pantalytics: approve on the platform"]
    P --> S2["Step 2 Sign In: choose provider"]
    S2 --> D1{Provider}
    D1 -->|Microsoft 365| D2{App}
    D2 -->|Mail Pro's app, default| MS["Sign In with Microsoft"]
    D2 -->|Own app, advanced| OWN["Tenant, Client ID, Secret"] --> MS
    MS --> D3{"Tenant needs<br/>admin approval?"}
    D3 -->|No| CB
    D3 -->|"Yes, I am admin"| AC["Microsoft: approve for the organization"] --> MS2["Back into the personal sign-in<br/>(the missing step)"] --> CB
    D3 -->|"Yes, I am not admin"| FW["Copy approval link for the admin<br/>step stays current"] -.-> AC
    D1 -->|Google| GC["Google Cloud: OAuth client<br/>redirect URI shown to copy"] --> GS["Client ID, Secret, Sign In with Google"] --> CB
    D1 -->|Other| IM["IMAP and SMTP form, Save"] --> CB
    CB["Callback: own mailbox claimed,<br/>domain proposed, sync on at Replies"] --> S3["Step 3 Send: Odoo composer on a record<br/>to an outside address the admin owns"]
    S3 --> R1(["First result: Sent, from the admin's address"])
    R1 --> S4["Step 4 Reply: admin replies from that outside address"]
    S4 --> W["Mail Pro fetches within a minute"]
    W --> R2(["Result: reply on the record, Open Record"])
    R2 --> S5["Step 5 Mailbox: the mailbox page,<br/>Sync and Import From, Save"]
    S5 --> E["Settings card. Line done"]
    E -.-> T["Later: team mailboxes, other users, the Inbox"]
```

Who does what: the admin does every box in Odoo; Microsoft or Google shows the
consent; Pantalytics' platform shows the approval page. Nobody at Pantalytics
acts during a normal install.

### Hosts

- **Microsoft with Mail Pro's app**: the redirect runs through the platform
  (`/mail_pro/microsoft/return`), so Odoo.sh, Cloudpepper and self-hosted are
  the same flow.
- **Google and own Azure app**: the redirect URI is the host's own URL. The
  screen shows the exact value from `web.base.url`, with Copy. Self-hosted
  without public HTTPS cannot finish this; the step says so with a red count.
- **A staging copy** never asks a provider. The line stops at step 3: the mail
  goes to the host's catcher and step 4 cannot happen. The indicator shows
  Staging in place of steps 4 and 5.

## Steps 3 and 4 in detail

The record: a contact for the outside address the admin types (their own
Gmail or phone mail). Every Odoo has contacts, and the matcher puts the reply on
that contact through the References header, which is how every reply lands.

The outside address must not be at an internal domain: mail between internal
domains is not synced, so a colleague's address would never come back. The
field refuses an internal address with a red line under it, not a sentence on
the page.

Step 4 waits on screen. It shows Waiting and the time since Send, checks every
few seconds for the reply on the record, and offers Check Now (the fetch the
mailbox page already has). When the reply is there the step shows its subject
and Open Record. After ten minutes without a reply the step offers Mail Log,
which says why the mail was refused or where it went.

## What we explain, and what we show

Explain, one short sentence each, run through the humanizer and shown to
Rutger before building:

- Step 2, Microsoft, when Microsoft refuses for want of approval: who must
  approve (the Microsoft 365 admin) and that it is once per organization.
- Step 2, Google: that the OAuth client is made in the company's own Google
  Cloud project.
- Step 3: the address field's label is enough ("Send To, outside address").
  No sentence.

Show, as results, not as messages:

- Step 1: the account name.
- Step 2: the signed-in address, and the domain filled in.
- Step 3: the sent mail (from, to, subject, time) as it is in the chatter.
- Step 4: the reply on the record, and the record itself one click away.
- Step 5: the mailbox's sync level.

No end screen. Step 5's Save lands on the settings card, all rows filled.

## Shared mailbox detection (notification mailbox dropdown)

Short answer: **Mail Pro cannot list the shared mailboxes a user has access
to, on either provider. It can list candidates and check the one picked.**
Full evidence: [provider-probes.md](../research/provider-probes.md),
*Listing the mailboxes that exist (#510)*.

**Microsoft 365.**

- No Graph call answers "which mailboxes may I open". Microsoft: "It's not
  currently possible to use Microsoft Graph to query which mailboxes the
  authenticated user has permissions for"
  ([Send from another user](https://learn.microsoft.com/en-us/graph/outlook-send-mail-from-other-user)).
  The sending grant (`Mail.ReadWrite(.Shared)`, `Mail.Send(.Shared)`,
  `User.Read`) can only test an address, which the access check already does.
- Candidates: `GET /users?$select=displayName,mail,userPrincipalName` with
  `User.ReadBasic.All`
  ([List users](https://learn.microsoft.com/en-us/graph/api/user-list),
  least privileged delegated scope, no admin consent). A shared mailbox is a
  user object, so it is in the list, but the basic profile cannot tell it from
  a person.
- Mail Pro's Microsoft app already asks `User.ReadBasic.All` and
  `MailboxSettings.Read` (`INSPECT_SCOPES` in `graph_client.py`, sent when the
  registration is the public client). An own registration asks them only with
  `pan_mail_pro.graph_inspect_scopes` set. Without the scope: a typed address.
- After a pick, `GET /users/{address}/mailboxSettings` (`userPurpose`) says
  shared or user where the sign-in has Full Access
  ([mailboxSettings](https://learn.microsoft.com/en-us/graph/api/resources/mailboxsettings)),
  and the existing check at Save says whether the owner can read it.

**Google Workspace.**

- `users.settings.sendAs.list` with `gmail.modify` (held) lists "the primary
  send-as address associated with the account as well as any custom 'from'
  aliases"
  ([sendAs.list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.settings.sendAs/list)).
  These are addresses this user may send as, not mailboxes Mail Pro can read.
- Google has no shared mailbox type: a shared address is a Workspace user of its
  own and needs its own sign-in. Listing the domain's users needs
  `admin.directory.user.readonly`, a new sensitive scope. Not worth it.
- Dropdown: the connected Google accounts in Odoo, plus the sendAs entries
  marked as needing their own sign-in; picking one starts that sign-in.

**Add new.** Not through an API: Graph cannot create a mailbox (Exchange needs
an admin role and PowerShell), and Google needs the Admin console. So the
dropdown's last row is **Create in Microsoft 365** or **Create in Google
Admin**, opening the admin center
(`https://go.microsoft.com/fwlink/p/?linkid=2066847`,
`https://admin.google.com/ac/users`), and the mailbox form then offers Check
Again. On Microsoft the owner also needs Full Access and Send As, which the
alert at Save names.

Dropdown order: addresses Odoo already knows (connected accounts, internal
users at the internal domains), then the directory list where the scope is
granted, then Create, then a typed address.

## After setup: a mailbox per team

Shipped in 19.0.44.2.0, decided with Rutger on 08-12-2026, unchanged here:
new mailbox in Odoo, Save checks it at the provider, an alert names what is
missing and links to the admin center, Check Again. Team mailboxes start at
the Everyone level, personal ones at Replies. The sync shows Import From,
Catching Up, Live and Stopped.

## Measuring

One PostHog event per step reached (`onboarding_step`, the step number and
the installation id, no names or addresses), and the minutes since install.
The heartbeat already carries the setup answers; the panel captures what it
receives. The timed walkthrough per provider ([mvp.md](mvp.md)) is the check.

## Open questions

1. **Which record does step 3 send from?** Default: a contact for the outside
   address the admin types. Alternative: a CRM lead (crm is a dependency),
   which shows a non-contact record but leaves a test lead behind.
2. **Is Mailbox (step 5) part of the line, or after the result?** Default: in
   the line, last, so the line ends on a setting the admin chose with a result
   in front of them. The end label stays "Mail on your records".
3. **Can the admin skip Send and Reply?** Default: yes, a Skip on steps 3 and 4
   that marks them skipped (grey), because some admins only want the transport.
   The settings card then shows Finish Setting Up, iPhone style.
4. **Where is the indicator drawn on Odoo's own pages (composer, record)?**
   Default: a slim strip at the top of the action, from one component, shown
   while the line is open and only to the admin who runs it.
5. **The admin approval sentence at Microsoft.** Default: shown only after
   Microsoft refuses (AADSTS65001 / 90094), never before; the earlier line on
   the provider form (#505) goes.
