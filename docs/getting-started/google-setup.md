# Google Workspace Setup

Mail Pro signs in to Gmail through an OAuth client in your own Google Cloud
project. Making one takes about ten minutes and needs a Google Workspace
administrator. You do it once; after that everybody connects their mailbox
with their own Google sign-in.

You only need this if your mail is hosted at Google Workspace. For Microsoft 365
see [Microsoft 365 Setup](azure-setup.md); for any other host see
[IMAP/SMTP Setup](imap-setup.md). A personal @gmail.com account cannot be
connected: Mail Pro on Google is for Workspace accounts only.

Before you start, connect this Odoo to Pantalytics: the **Pantalytics
Account** row of **Settings > Mail Pro**.

Three ways to do it, same result: follow the clicks below, use the direct links
in each step if you know Google Cloud, or [let your AI assistant guide
you](#with-your-ai-assistant).

## Step 1: Pick Google Workspace in Odoo

1. Go to **Settings > Mail Pro** and click **Email Provider**
2. Set **Provider** to **Google Workspace**, then click the **Client ID** row
   under **Your Google App**
3. Copy the **Redirect URI** it shows. It looks like
   `https://your-odoo-domain.com/google_oauth/callback`

Google refuses a Redirect URI that starts with `http://`. It comes from
Odoo's `web.base.url` (**Settings > Technical > System Parameters**), so set
that to your `https://` address first.

Leave this tab open; you come back to it in Step 5.

## Step 2: Create a Google Cloud project

1. Open <a href="https://console.cloud.google.com/projectcreate" target="_blank">Google Cloud Console → New project</a>,
   signed in with your Workspace administrator account. The round icon at the
   top right shows which account you are in
2. Name it `Odoo Mail Pro` and press **Create**. Keep your organization as its
   location. Only **No organization** in the list? Create it anyway, the steps
   below work the same
3. Check that the new project is selected in the picker at the top

## Step 3: Turn on the Gmail API

1. In the menu at the left, open **APIs & Services > Library**, or go straight
   to the <a href="https://console.cloud.google.com/apis/library/gmail.googleapis.com" target="_blank">Gmail API</a>
2. Search for `Gmail API` and click the card **Gmail API**. Not Gmail MCP or
   Gmail Postmaster Tools API, which stand next to it
3. Press **Enable**. Its **Status** then reads **Enabled**

Google now offers a **Create credentials** button. Leave it: the sign-in screen
comes first.

Skip this step and the sign-in still works, but every mail Mail Pro sends or
reads afterwards fails.

## Step 4: Set up the sign-in screen and the client

1. In the menu, open **APIs & Services > OAuth consent screen**, or go straight
   to the <a href="https://console.cloud.google.com/auth/overview" target="_blank">Google Auth Platform</a>.
   Press **Get started**
2. **App information:** app name `Odoo Mail Pro`, and your own address as
   **User support email**. Press **Next**
3. **Audience:** choose **Internal** and press **Next**. Only accounts in your
   Workspace can then sign in, which is what Mail Pro needs, and Google does
   not review the app
4. **Contact information:** your address. Press **Next**, agree to the policy
   and press **Create**
5. Press **Create OAuth client**, or go to **Clients** and press **Create client**
6. **Application type:** *Web application*. Name: `Odoo Mail Pro`
7. Scroll past **Authorized JavaScript origins**, which stays empty. Under
   **Authorized redirect URIs**, press **Add URI** and paste the Redirect URI
   from Step 1
8. Leave **Use this client for an AI-powered agent** off
9. Press **Create**, then copy the **Client ID** and the **Client secret**

Google shows the client secret only now. Copy it, or press **Download JSON**,
before you close the dialog. Lost it? Open the client, add a new secret, and
use that one.

An Internal app needs nothing under **Data Access**: Google does not list
scopes on the sign-in screen for an app that only your own Workspace uses.

## Step 5: Enter the client in Odoo

1. Back on the Google Workspace page, paste the **Client ID** and **Client Secret**
2. Click **Sign In with Google** and pick your own Workspace account. Not in
   the list? Choose **Use another account**
3. Confirm your **Internal Domains** (Mail Pro proposes the domain of your
   address) and click **Save Domains**

Your own mailbox now exists, and sends Odoo's system email for now. Open the
**Mailboxes** row of **Settings > Mail Pro**: **Send Test Mail** to an address
outside your company, reply to it from there, and click **Start Sync**. Your
colleagues then connect their own mailboxes: see [User Setup](user-setup.md).

Google says a new client can take from five minutes to a few hours to work. An
error about the redirect URI right after Step 4 may only need a short wait.

## With your AI assistant

Paste this into the assistant you use. It guides you; the clicks, the sign-in
and the client secret stay yours.

```
Help me create a Google OAuth client for Mail Pro, an email app in our Odoo.
I am a Google Workspace administrator. Give me one step at a time and wait
until I say it is done.

1. A new Google Cloud project named "Odoo Mail Pro".
2. Enable the Gmail API (gmail.googleapis.com) in that project.
3. Google Auth Platform: audience Internal, my address as support and contact.
4. An OAuth client of type Web application, with this as the only authorized
   redirect URI: [paste the Redirect URI from Odoo]
   No JavaScript origins.
5. I paste the Client ID and Client Secret into Odoo myself.

Never ask me for the client secret or a password, and tell me not to paste
them here.
```

## What Mail Pro asks for

| Scope | Why |
|-------|-----|
| `openid`, `email` | Which Workspace account just signed in |
| `https://www.googleapis.com/auth/gmail.modify` | Read, label and send mail, and keep drafts |

`gmail.modify` covers sending, so Mail Pro does not ask for `gmail.send` as
well. It never asks for `https://mail.google.com/`, which would also allow
deleting mail for good.

## Shared addresses on Gmail

On Microsoft 365 a colleague sends *as* `sales@` with their own sign-in. On
Google, Mail Pro signs in once as `sales@` itself, and that sign-in reads and
sends for everybody. So `sales@` has to be a Workspace user somebody can sign
in as.

Not supported yet: reading `sales@` through a colleague's access to it (Google's
**Shared inbox** and Gmail delegation). A Google Group has no mailbox to sign in
to and cannot be connected either.

1. Add the mailbox from the **Mailboxes** row of **Settings > Mail Pro**, with
   no **Owner**
2. Open it and open its **Owner** row. A red row says it is not signed in
   yet: click **Sign In** under it
3. Google asks which account to use. Choose **Use another account** and sign
   in as `sales@`

Signed in as anybody else, Mail Pro stores nothing and says which address it
expected. Only a mailbox manager sees the Sign In row.

The same goes for the notification mailbox. An `accounts@` that carries
Odoo's system email is signed in as `accounts@`, whoever its **Owner** is:
a Google sign-in reads and sends its own mailbox and no other.
