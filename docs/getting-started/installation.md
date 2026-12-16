# Installation

You install Mail Pro through **Pantalytics Apps** (`pan_apps`), a free module
that adds our apps to Odoo's own Apps menu. Activate Mail Pro there, approve
the connection to your Pantalytics account, and Mail Pro installs itself.
About ten minutes.

> 💡 You need Odoo 19.0, Community or Enterprise, on Odoo.sh, Cloudpepper or
> your own server. Odoo Online does not allow extra modules.

**Someone else manages your Odoo, such as an Odoo partner?** Send them this
page. They add Pantalytics Apps (step 1). Approving the connection is yours,
because it signs in with your Pantalytics account.

## Step 1: Add Pantalytics Apps

Pantalytics Apps is public on GitHub:
`https://github.com/pantalytics/odoo-pantalytics-app-store`. Use the branch
`19.0`. It is not on the Odoo Apps Store.

### Cloudpepper

Open your instance, go to the **Addons** tab and click **Add Git repository**.
Do this twice, both times with **Branch** `19.0` and copy method **All addons
(recommended)**:

- `https://github.com/pantalytics/odoo-pantalytics-app-store`
- `https://github.com/pantalytics/pan_mail_pro`

Then **Apps > Update Apps List**, search "Pantalytics Apps" and click
**Activate**.

### Your own server or Docker

Clone the repository and add it to your addons path:

```bash
cd /opt/odoo
git clone -b 19.0 https://github.com/pantalytics/odoo-pantalytics-app-store
# odoo.conf: addons_path = ...,/opt/odoo/odoo-pantalytics-app-store
```

Restart Odoo. Then **Apps > Update Apps List**, search "Pantalytics Apps" and
click **Activate**.

**Several Odoo instances on one server**, such as production next to its
staging copy? Add `https://github.com/pantalytics/pan_mail_pro` the same way on
each of them. An app that Pantalytics Apps downloads itself would be loaded by
every instance that shares the same `data_dir`.

### Odoo.sh

Odoo.sh rebuilds every branch from your git repository, so an app has to be
in it. Add **both** repositories as submodules, on a staging branch first:

```bash
git submodule add -b 19.0 https://github.com/pantalytics/odoo-pantalytics-app-store pantalytics/odoo-pantalytics-app-store
git submodule add -b 19.0 https://github.com/pantalytics/pan_mail_pro pantalytics/pan_mail_pro
git commit -m "Add Mail Pro" && git push
```

Or in Odoo.sh: open the branch, click **Submodule**, then **Run on Odoo.sh**,
and enter `git@github.com:pantalytics/odoo-pantalytics-app-store.git` with
your branch. Do the same for `git@github.com:pantalytics/pan_mail_pro.git`.

## Step 2: Activate Mail Pro

1. Go to **Apps**, open the filter and choose **Pantalytics Apps**
2. Click **Activate** on Mail Pro
3. Odoo opens the Pantalytics page. Sign in, or create an account with your
   work email address. Check that the page names this Odoo, and approve
4. You land back in Odoo. Mail Pro installs by itself; this takes a few
   minutes and Odoo restarts once

Did you add the Mail Pro repository yourself (Odoo.sh, Cloudpepper)? Then the
code is already there: **Activate** installs Mail Pro at once, and you connect
in step 3.

> ⚠️ On Odoo.sh, merging into production does not install the module there.
> Open **Apps** on production and activate Mail Pro once more.

## Step 3: Set up Mail Pro

Open **Settings > Mail Pro**.

1. **Pantalytics Account** shows your workspace name: it is already
   connected. If it reads **Set Up**, click it and approve. See
   [Connect to Pantalytics](connect-pantalytics.md)
2. **Email Provider**: for Microsoft 365, click **Sign In with Microsoft**.
   It uses the Pantalytics app, so you do not need the Azure portal. Then
   confirm your **Internal Domains**. See [Microsoft 365](azure-setup.md),
   [Google Workspace](google-setup.md) or [IMAP/SMTP](imap-setup.md)
3. **Mailboxes**: send a test mail and start the sync

## On a staging copy

A staging branch, or any restored copy of your Odoo instance, is a copy as
far as Mail Pro is concerned. The **Pantalytics Account** row reads
**Staging**.

- **Outgoing mail** leaves through the copy's own Odoo mail server, never
  through Microsoft 365, Gmail or your mail host. On Odoo.sh it lands on the
  branch's **Mails** tab; elsewhere in whatever catches the copy's mail, such
  as Mailpit or MailHog. Each mail shows the address it would have been sent
  from.
- **Incoming mail** is not read, and nothing in a real mailbox is marked read
  or moved.
- **Connecting to Pantalytics** works: the copy is linked as staging of your
  production and is never billed.

On your own server, **Activate** does not install on a copy.
Install on production, then make the copy.

## Updating to a new release

- **Cloudpepper:** open the instance's **Addons** tab and update both
  repositories. If **Apps > Mail Pro** still shows the old version afterwards,
  click **Upgrade** there.
- **Your own server:** with **Automatic updates** on
  (**Settings > General Settings > Pantalytics Apps**), a new version installs by itself once a
  day. With it off, Mail Pro shows **Update** in Apps.
- **Odoo.sh:** `git submodule update --remote`, commit, push. A submodule
  never moves on its own, so you decide when. If **Apps > Mail Pro** still
  shows the old version afterwards, click **Upgrade** there.
