# Deploying on Cloudpepper

Internal runbook. Not published to the knowledge base.

Cloudpepper has **two independent update tracks** and they are not
interchangeable:

| Track | What moves | Trigger | Runs `-u`? |
|-------|-----------|---------|------------|
| **Odoo core** | the framework at `/var/odoo/<inst>/src` | server autoUpdate (Sun/Mon 10:00 CET) or `update_instance_odoo` | **No** |
| **Addons** | our git repo in `extra-addons/` | push to the tracked branch (webhook), or `update_module_branch` | Only if `auto_upgrade` is on |

Neither track migrates the database on its own. That gap is where the
white screens come from.

## The order, always

1. **Backup.** `create_backup` on anything that is not a throwaway.
2. **Odoo core first.** A core update swaps the framework and restarts.
   It leaves the database on the old schema.
3. **Then the addons.** Push, or `update_module_branch`, so the module
   code matches the core it now runs on.
4. **Then the upgrade.** `-u pan_mail_pro` (auto_upgrade, or the Apps UI).
   This is the step that rewrites views, assets and schema.
5. **Restart** and load one page before calling it done.

Reversing 2 and 3 gives you a module built for the new core running on
the old one, or the other way round. Both look like a white screen.

## Release with pan_apps (19.0.56.0.0 and later)

From 19.0.56.0.0 Mail Pro depends on `pan_apps`, the module that connects an
Odoo to Pantalytics (repository `pantalytics/odoo-pantalytics-app-store`, one
branch per Odoo series). A dependency in another repository means the order
between three deploys matters, on top of the order above:

1. **The platform first.** `odoo-mcp-pro-admin` with the carried apps
   (`claude/pan-apps-carries-apps`), so pan_apps' heartbeat can carry the
   `mail_pro` section. Before it, Mail Pro keeps its own heartbeat: nothing
   breaks, nothing is carried.
2. **Then pan_apps on every instance**, before the Mail Pro version that
   needs it: attached as a git addon on Cloudpepper (the branch of the
   instance's series), a submodule on Odoo.sh, listed in the Apps store
   next to Mail Pro for store installs. Attached is enough; the `-u` of step
   3 installs it.
3. **Then Mail Pro 19.0.56.0.0 or later**, with its `-u`. `-u pan_mail_pro`
   installs `pan_apps` as a new dependency.
4. **Check both.** `latest_version` of `pan_apps` and `pan_mail_pro` in
   `ir_module_module` (`list_installed_modules`) equal their manifests, and
   both are `installed`.

**What breaks if the order is wrong.** Odoo builds its module graph from the
manifests on disk. A Mail Pro whose manifest names `pan_apps`, on an
instance where pan_apps is not installed, is *skipped from the graph*
("some depends are not loaded, skipped"): its models, its mail routing and
its views are gone from the registry while its tables and the views that
other modules inherit from it are still in the database. That is the
window between the pull and the `-u` (code ahead of the database), and it
lasts for good when pan_apps is not on the addons path at all, because
`-u pan_mail_pro` then refuses ("depends on pan_apps, but this module is not
available"). So pan_apps is attached before the pull, never after, and a
Mail Pro that did not upgrade is checked for a missing pan_apps first.
Measured by `tools/ci_pan_apps_migration.sh` (19.0.54.0.0 to 19.0.57.0.0, and 42.2.1 to 60.0.2 on 18.0 and 20.0):
`-u` exits 255 with "You try to upgrade the module pan_mail_pro that depends
on the module: pan_apps. But this module is not available in your system."
and leaves `latest_version` at the old one; a plain start then loads without
Mail Pro, and every mail goes to the `[Mail Pro] SMTP Disabled` server and
ends in `exception`, not sent. In the browser (measured on Odoo 18 and 20)
the home screen, Apps, Discuss and the CRM open, but every form Mail Pro adds
a field to ends in an error dialog: every contact, every user, Settings and
My Preferences ("x_email_sync_blocked field is undefined").

**Getting out of it.** Nothing is lost: the tables, the credentials and the
pairing are still there. Put pan_apps on the addons path, run
`-u pan_mail_pro`, and every check of that script passes on the same
database. Mail that failed meanwhile stays failed until somebody sends it
again.

**How the 19.0.57.0.1 release went (2026-12-14).** pan_apps attached on all
fourteen instances first, backups, then the merge into `19.0`. The webhook
pulled on eight of them within a minute; six never got it and needed
`update_module_branch`. On three, the `-u` started while Cloudpepper was
restarting Odoo after its pull, and deadlocked on `ir_module_module` (`ALTER
TABLE ... ADD COLUMN pan_rating_count`): the database stayed on the old
version with the new code on disk, so Mail Pro was out of the registry until
the second run. `tools/cloudpepper_upgrade.sh` is that release written down:
it waits for the code, then for the restart, then stops the service before
`-u`. Do not run it before the merge has pulled, and never next to a
Cloudpepper `-u` on the same database.

A database paired through Mail Pro's own key keeps working through all of
this: nothing is migrated, and its own heartbeat stays until pan_apps is
connected and answers for Mail Pro (ARCHITECTURE.md §9.17).

## When is a release done

**When every instance runs it, not when the branch is merged.** That holds for
`pan_apps` as much as for Mail Pro. Odoo.sh projects that move their submodules
every night take whatever is on the release branch; Cloudpepper instances wait
for a pull, and for `pan_apps` that pull did not come by itself. A release
that stops at the merge is therefore live on Odoo.sh the next morning, with
nobody watching, and nowhere else: `pan_apps` 19.0.1.11.0 did that on
2026-12-15.

So, in one sitting: merge, pull (`update_module_branch` where the webhook did
not), `tools/cloudpepper_upgrade.sh`, the Odoo.sh submodule update, and then

```bash
tools/fleet_versions.sh HOST [HOST...]
```

It compares the code on disk and the version in the database of every instance
with the release branch of its series, and exits 1 when one is behind or a
server cannot be read. No time for the whole round: leave the PR to the
release branch open.

## Why the white screen

Odoo only runs `-u` when `__manifest__.py`'s version is **higher** than
the version in `ir.module.module`. Forget the bump and Cloudpepper pulls
the code, restarts, and serves the old views and the old asset bundles
against new Python. The page renders empty and the log is clean.

So: **every push that touches a view, an asset or a field needs a version
bump.** Python-only changes survive on the restart alone, but the bump
costs nothing and removes the judgement call.

The other two causes, in order of how often they hit:

- **Stale asset attachments.** The bundle in the database no longer matches
  the files. Symptom is a white screen with 404s on `/web/assets/...`.
  ```sql
  DELETE FROM ir_attachment WHERE url LIKE '/web/assets/%';
  ```
  then restart. Odoo regenerates them.
- **A core update with no module upgrade after it.** Same fix as step 4.

## Crons keep running during -u

Cloudpepper runs `-u` next to the live service, and there is no setting to
pause the crons (Cloudpepper support, 30-11-2026). The fetch cron writes
`pan_mail_mailbox` every minute. A new stored field with a default makes the
ORM fill every row inside the upgrade's repeatable-read transaction; a row the
cron wrote meanwhile aborts the upgrade, and Cloudpepper restarts on the new
code anyway. That was Juffermans prod on 26-11-2026: `column
pan_mail_mailbox.sync_enabled does not exist` from 09:25 to 14:40 UTC.

- **A new field with a default:** a pre-migrate in the new version's folder
  makes the column with `pan_mail_pro/upgrade.py`'s `add_column`. No row is
  written, and Odoo skips its own fill. `tools/ci_upgrade_columns.py` fails a
  branch that forgets it.
- **Anything that rewrites rows** of a table a cron writes (a data migration, a
  rename, a new stored compute): switch the cron off on each instance first,
  release, check `ir_module_module`, switch it back on.
- **A failed upgrade** shows in the Cloudpepper dashboard's notification
  center. After every release with a schema change, compare
  `list_installed_modules` with the manifest anyway.

## Flags per instance

`set_module_auto_deploy` carries two independent switches:

- `webhook` -- push re-pulls the code. On everywhere.
- `auto_upgrade` -- the re-pull also runs `-u <module>`. On for dev and
  staging. On production it means every push runs a live migration, so
  turn it on only where you accept that.

`mailpro-dev` runs both on, tracking `19.0`. That is the point of it: push,
wait a minute, click through a real OAuth consent screen.

## Server autoUpdate

The server applies OS packages Sunday and Odoo packages Monday, both 10:00
CET. Security updates are always applied regardless. So the core can move
under you on a Monday morning without anyone deciding to move it -- and
nothing runs `-u` afterwards. If an instance goes white on a Monday, run
step 4 before debugging anything else.

## Checking, not guessing

| Question | Call |
|---|---|
| what core version is this server on | `get_server_version` |
| what code is deployed | `list_managed_modules` (repo + branch) |
| what is installed in the database | `list_installed_modules` (version per module) |
| did it break | `find_log_errors`, then `tail_instance_log` |

The first two disagreeing with the third is the diagnosis, nearly always.
