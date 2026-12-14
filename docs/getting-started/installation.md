# Installation

Three steps and about ten minutes: add the code to your Odoo, install Mail
Pro, and connect it to your Pantalytics account.

> 💡 You need Odoo 19.0, Community or Enterprise, on Odoo.sh, Cloudpepper or
> your own server. Odoo Online does not allow extra modules.

**Someone else manages your Odoo, such as an Odoo partner?** Send them this
page. They do steps 1 and 2. Step 3 is yours, because it signs in with your
Pantalytics account.

## Step 1: Add the code

Mail Pro needs two repositories, both public on GitHub, both on branch `19.0`:

| Repository | Module |
|------------|--------|
| `https://github.com/pantalytics/pan_mail_pro` | Mail Pro (`pan_mail_pro`) |
| `https://github.com/pantalytics/odoo-pantalytics-app-store` | Pantalytics Apps (`pan_apps`), which connects your Odoo to Pantalytics |

Add both. Mail Pro does not install without Pantalytics Apps next to it.

Mail Pro is also listed on the
<a href="https://apps.odoo.com/apps/modules/19.0/pan_mail_pro" target="_blank">Odoo Apps Store</a>
for 19.0. The steps below use GitHub, so updates reach you without a new
download.

### Odoo.sh

Start on a staging branch, not on production. Do this once per repository:

1. Open the branch, click **Submodule** at the top right, then **Run on
   Odoo.sh**
2. Repository URL: `git@github.com:pantalytics/pan_mail_pro.git` (Odoo.sh
   only takes this form, not `https://`). The second time:
   `git@github.com:pantalytics/odoo-pantalytics-app-store.git`
3. Branch: `19.0`. Path: leave what Odoo.sh fills in
4. Click **Add a submodule**. Odoo.sh commits it and builds the branch

Or from the command line:

```bash
git submodule add -b 19.0 https://github.com/pantalytics/pan_mail_pro pantalytics/pan_mail_pro
git submodule add -b 19.0 https://github.com/pantalytics/odoo-pantalytics-app-store pantalytics/odoo-pantalytics-app-store
git commit -m "Add Mail Pro" && git push
```

### Cloudpepper

Do this once per repository:

1. Open your instance and go to the **Addons** tab
2. Click **Add Git repository**, not **Add from GitHub** or **Upload to
   GitHub** beside it
3. In the **Add module** dialog: the repository URL, **Branch** `19.0`, copy
   method **All addons (recommended)**. Click **Add module**
4. Click **Settings** on the new row, switch on **Install Python requirements
   on update** and **Auto upgrade module(s) on update**, then click **Close**

Keep both switches on, on production too, so Cloudpepper keeps Mail Pro up to
date.

### Your own server or Docker

```bash
cd /opt/odoo
git clone -b 19.0 https://github.com/pantalytics/pan_mail_pro
git clone -b 19.0 https://github.com/pantalytics/odoo-pantalytics-app-store
# odoo.conf: addons_path = ...,/opt/odoo/pan_mail_pro,/opt/odoo/odoo-pantalytics-app-store
```

Restart Odoo. Odoo's Python needs `cryptography` and `requests`; the official
`odoo:19.0` image has both.

## Step 2: Install Mail Pro

**Apps > Update Apps List**, search "Mail Pro", click **Install**. Pantalytics
Apps installs with it. This takes a few minutes.

> ⚠️ On Odoo.sh, merging into production does not install the module there.
> Open **Apps** on production and install Mail Pro once more.

## Step 3: Connect to Pantalytics

Open **Settings > Mail Pro** and click the **Pantalytics Account** row, which
reads **Set Up**. Sign in to Pantalytics, check the page names this Odoo, and
approve. You land back in Odoo, connected. No account yet? You create one on
that same page. Details in [Connect to Pantalytics](connect-pantalytics.md).

> ✅ The Settings page now shows the next row, **Email Provider**. Continue
> with [Microsoft 365](azure-setup.md), [Google Workspace](google-setup.md)
> or [IMAP/SMTP](imap-setup.md).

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

The screens show what production set up, without red counts and without
buttons a copy cannot use.

## Updating to a new release

- **Odoo.sh or git:** `git submodule update --remote`, commit, push. A
  submodule never moves on its own, so you decide when.
- **Cloudpepper:** with the two switches from step 1 on, it pulls the release
  and restarts by itself.

If **Apps > Mail Pro** still shows the old version afterwards, click
**Upgrade** there. A release that adds fields or screens needs it.
