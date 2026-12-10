# Staging: what a copy shows

Status: **shipped, 19.0.52.0.0**. Builds on #379 (a copy shows mail and sends
none), #384 (a copy connects as staging) and #508 (the rows screens).

## Goal

A customer tests on a staging copy (Cloudpepper staging, an Odoo.sh staging
branch, a restored backup) and trusts what they see: the screens show what
production configured, nothing on them is red because it is a copy, nothing
offers an action a copy refuses, and one line says where the mail goes.

## Done when

- Settings, the Email Provider level and a mailbox page on a copy carry one
  line at the top: "This is a copy. Mail goes to the test inbox, not to
  anyone." The Inbox and My Preferences say the same line.
- No red count on any of those screens is caused by the copy: no sign-in
  (the credentials were dropped on purpose), no access check, no sync run.
- No row offers what a copy refuses: Run Now, Catch Up, Skip Missed Mail,
  Check Now, Open Admin Center, Sign In, Sign In Again, Edit Server Login,
  Disconnect, the live folder, Connect mailbox.
- Mail sent on a copy appears in the Inbox's Sent, under the mailbox
  production would have sent it from, with that mailbox as From in the
  catcher.

## Per screen

| Screen | Row | On a copy |
|---|---|---|
| Settings | copy line | Above the card |
| | Pantalytics Account | Unchanged. Connect works on a copy (#384), so a broken link is red and actionable |
| | Email Provider | The provider's name, never red |
| | Internal Domains | Unchanged: editable on a copy, and empty after set-up is a real fault |
| | Mailboxes | "N mailboxes", never red |
| Email Provider level | copy line | At the top |
| | Signed In As | Production's account, whether or not its token survived |
| | My Mailbox, Notification Mailbox | Values only, no Set Up, no red |
| | Disconnect | Not shown |
| Mailbox page | copy line | At the top |
| | Owner, Sync, Access | Values, no counts. Sync reads On or Off |
| | Owner level | Owner, Signed In As; no reason, no Sign In, no Edit Server Login |
| | Access level | The facts production found; no reason, no Admin Center, no Check Now |
| | Sync level | Switch, level, Import From, Last Run, Runs; no reason, no Run Now, no Catch Up |
| | Mail Log, Errors, Archive | Unchanged (production's history; archiving works) |
| Inbox | copy line | As before; no live folder, no red mailbox alert |
| My Preferences | Connect mailbox | Replaced by the copy line |

## Decisions

- **`data/neutralize.sql` no longer archives mailboxes and accounts.** It
  still drops every credential. Archived, a copy's Settings read as a first
  set-up (no mailbox, Set Up on the provider) and its mailbox list was empty,
  so a tester saw nothing of production. The archive was never one of the
  layers that keep a copy from sending: `database_is_copy`, the decryption
  gate and the dropped credentials are, and `tests/test_neutralized.py`
  already proved a mailbox put back changes nothing. A copy neutralized by
  an older version keeps its archived mailboxes until its next refresh.
- **A mailbox that broke in production is not red on its copy.** Its health
  is production's, and nothing on the copy can fix it (Run Now and Sign In
  are refused there). Production's own screens say it.
- **Sent mail is stamped on a copy.** Direction, mailbox and recipients, as
  production writes them; no account and no thread index, since nothing
  carried the mail. This reverses the earlier "the lens is not stamped" in
  ARCHITECTURE.md §9.9: the route is what a tester came to see. The Mail Log
  stays incoming mail only, so it reads 0 on a copy, which is true.
