# Connect to Pantalytics

Mail Pro works on an Odoo instance that is connected to a Pantalytics account.
The connection is made by Pantalytics Apps, and it is the first row of
**Settings > Mail Pro**: **Pantalytics Account**. If you activated Mail Pro
from **Apps**, you approved it then and the row is already connected. Until it is connected, the Settings page shows only that row and
the Inbox shows only **Connect to Pantalytics**. Sending through Odoo's own
mail server keeps working; no mailbox can be connected yet.

You need a Pantalytics account with your work email address. If you do not
have one, you create it on the page the row opens. Colleagues can join the
same workspace later, under **Members**.

## Connect

1. Go to **Settings > Mail Pro**
2. Click the **Pantalytics Account** row, which reads **Set Up**. The page
   moves to `mcp.pantalytics.com`
3. Sign in with your Pantalytics account, or create one
4. Check that the page names this Odoo instance, and approve
5. You land back in Odoo. The row shows your workspace name and the **Email
   Provider** row appears below it

Came back without approving? Click the row again: it opens the approval page
once more, or picks up the approval if you gave it. The same connection shows
under **Settings > General Settings > Pantalytics Apps**, with **Connect to
Pantalytics** and **Check approval**.

Only an administrator of the Pantalytics workspace can approve. If the page
says this Odoo instance belongs to a workspace you do not administer, ask an
administrator of that workspace.

## The account page

Once connected, the **Pantalytics Account** row opens a page with the status,
the plan, **Valid Until**, who connected it and when, and the last check.
**Usage and Billing** opens your workspace at Pantalytics. **Connection**
opens the Pantalytics Apps settings.

A red count on the row means something needs you. The page says what, with
the fix under it: **Add a Card**, **Update Payment**, **Choose a Plan** or
**Connect Again**. **Check Again** asks Pantalytics at once; the instance also
asks by itself every ten minutes while something is wrong.

## Price

Every connected Odoo instance gets 500 mails a month free, sent and received
together. The first import of a mailbox does not count. Above that it is EUR
6 per 100, billed monthly through your Pantalytics workspace.

Used the 500 without a card on the workspace? Incoming sync waits until you
add one, or until the next month. Sending never stops.

## Once a day

The instance reports in once a day and gets a signed answer back. If
Pantalytics cannot be reached, the last answer stays valid until its **Valid
Until** date; after that incoming sync pauses until the next good check.
Sending never stops for a licence reason.

## On a staging copy

A staging copy of your Odoo instance, or a restored backup, connects the same
way. The Pantalytics page asks which production it is a copy of. A copy is
never billed and its mails do not count. The row then reads **Staging**.

On a copy, Mail Pro sends nothing through Microsoft, Google or your mail
server and reads no mailbox. Outgoing mail goes to the copy's own Odoo mail
server, so you can look at it there.

A copy restored with production's connection usually has an id of its own.
The row then shows a red **1**; click it to connect the copy again.

## What leaves your server

One report a day to `mcp.pantalytics.com`: the instance id, the Mail Pro and
Odoo version, how many accounts are connected, whether sync is healthy, how
many mails were sent and received, and for the last 24 hours how many mails
were linked to a document, to a contact only, or to nothing, per matching
rule. A staging copy also says that it is one. Counts and rule names only,
never an address from your mail, a subject, a body or a name.

When you connect, the Odoo URL is sent too, so the approval page can name
this instance. See [Security](../security.md).

## Help improve Mail Pro

Off unless an administrator of your Pantalytics workspace turns it on, under
**Workspace settings** at Pantalytics. When it is on, the Mail Pro Inbox
reports which screens, tabs and buttons are used, and records the session
with every word, field and attribute masked: a wireframe, never a mail, an
address, a name or a subject. It covers Mail Pro's own screens only and goes
to Pantalytics only. Recordings are kept 30 days.

An Odoo administrator can refuse it for one instance by switching off **Help
improve Mail Pro** at the bottom of **Settings > Mail Pro**. Telling the
people who use your Odoo is your part.

## Problems

- **Connecting says the server or Pantalytics "did not answer".** Try again
  in a minute. If it keeps failing, this server probably cannot make outgoing
  HTTPS requests to `mcp.pantalytics.com`; ask whoever runs it.
- **A user sees "Connect this Odoo instance to Pantalytics" when connecting
  their mailbox.** The instance is not connected, or its connection lapsed.
  An administrator connects it under **Settings > Mail Pro**. Existing
  accounts can still reconnect.
