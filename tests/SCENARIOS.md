# Mail Pro scenarios

The user stories, taken from what the product promises (docs/product-brief.md:
setup that finishes, mail from a person that lands on a record, the
conversation with the record beside it; docs/plans/mvp.md: a new admin from
Install to the first incoming mail on the right record in 15 minutes, on
Microsoft 365 and Google, on Odoo.sh, Cloudpepper and self-hosted, a staging
copy included). Not from the code. One line per flow.

Kinds: happy, edge, error, rights, version (18/19/20, Community/Enterprise),
upgrade, UI.
Kept at the repository root, outside the module, so it never ships and never asks
for a version bump.
How proven: **suite** (`tools/ci.sh test`, a real Odoo), **browser**
(`tools/ui_check.py` in CI, Odoo 19 only), **rehearsal** (a `tools/` script
run by hand, not in CI), **manual** (TESTPLAN.md, a real tenant), **API**
(calls against a running platform stack), **hurried** (somebody who does not
know the screens, timed).
Status: ✓ proven, ✗ known gap, ? unproven.

Cross-repository flows (pan_apps, the platform) are also in odoo-mcp-pro-admin
`docs/plans/platform-scenarios.md`; the seam is written down on both sides.

## Getting it running

| Flow | Kinds | How proven | Status |
|---|---|---|---|
| Install Mail Pro on a fresh Odoo 19, with pan_apps on the path | happy, version | suite (fresh), suite (module-only, as Odoo.sh deploys it) | ✓ (2026-12-16: 1926 tests, 0 failed, against pan_apps main 19.0.1.15.0; iteration 1 check: 1946 tests, 0 failed, 2 skipped); iteration 2: 1946 tests, 0 failed, 2 skipped; iteration 2 check: 1957 tests, 0 failed, 2 skipped |
| Install on Odoo 18 and 20 | version | suite (`--series`, the checkout cut per series) | ✓ |
| Install from Apps > Pantalytics Apps, Mail Pro arriving through the store | happy, cross-repo | none in this repository; the store's half is pan_apps' and the platform's | ? |
| Install without pan_apps available (Apps store, Odoo.sh with one submodule) | error, version | docs/getting-started/installation.md says to add both; nothing checks it | ?; ✓ refused, iteration 2 (2026-12-16, API on the running preview with the platform's route code): `-i pan_mail_pro` without pan_apps on the path stops at Odoo's own "depends on module pan_apps ... not available in your system"; ✗ no words of our own, and docs still say Odoo 19.0 only |
| Settings > Mail Pro shows one card, rows appear one step at a time, next step says Set Up | happy, UI | suite (`test_first_run`, `test_setup_rows`), browser (`settings`, `FirstRun`) | ✓; ✗ iteration 3 UI (2026-12-16, browser 1440/2000/393): the card says "Mailboxes 2 to fix" and the Inbox marks support@ red, but the Mailboxes list and support@'s own page say "On" with nothing to fix; only sales@ carries the red count (evidence: shots/pan_mail_pro/v3ui/d_02_settings.png, d_10_mailbox_list.png, d_11_mailbox_support.png) |
| Connect the Pantalytics account through pan_apps, approve, land back where Connect was pressed | happy, cross-repo | suite (`test_pan_apps_connection`, `test_inbox_gate`), browser with the platform stood in (`pan_apps_status`, `pan_apps_approved`) | ✓ against a stand-in; API ✓ 2026-12-16 against the platform's own route code on a fake database (start, pending poll, approve, key, carried heartbeat signed; bad key refused; 20s timeout says "could not be reached"); ✗ Connect twice loses the first approval (pan_apps); ? approval page and Postgres layer; iteration 2 (2026-12-16, API on the running preview with the platform's route code): ✓ Connect from the Inbox gate (`action_connect_open`), approve, key collected, Mail Pro carried; ✓ three Inbox gates collecting the same approval at once: one key, all open; ✓ 20 s timeout sentence; ✗ platform down reads "(HTTP 503)" (pan_apps 19.0.1.15.0); ✗ Connect twice still loses the first approval |
| Closed tab instead of the way back: waiting, then the key is collected | edge | suite (`test_license`, `test_pan_apps_carried` waiting cases) | ✓ |
| A database that paired through Mail Pro itself keeps its key, pan_apps takes over later | upgrade, cross-repo | suite (`test_pan_apps_carried`), rehearsal (`tools/ci_pan_apps_migration.sh`) | ✓ in the suite, rehearsal not in CI; API ✓ 2026-12-16 (own Connect and own heartbeat through the platform's real routes, then pan_apps Connect: carried) |
| Mail Pro's section rides pan_apps' heartbeat and the signed answer lands on the license | happy, cross-repo | suite against a mocked platform answer | ✓ module side; API ✓ 2026-12-16 against the platform's real `pan_apps_carried.py` and `heartbeat.answer` (body validated, signed, stored; bad signature, 503 and timeout keep the last answer); ✓ (iteration 1) a refused pan_apps heartbeat (wrong database, key refused) now stops Mail Pro at once (suite `test_pan_apps_refused_*`; API: revoked at the platform, Mail Pro revoked, sync off, Connect again through pan_apps restores it); ✗ on a revoke that comes as a signed answer the reason reads "Try again later, or contact support" instead of Connect again; ✗ a store-sync error on pan_apps' row also holds Mail Pro's next heartbeat (Check now, setup push) for RETRY_MINUTES; ✗ no shared body fixture with the platform; iteration 2 (2026-12-16, API on the running preview with the platform's route code): ✓ a refused pan_apps key (401) makes Mail Pro "Key Refused" and its Connect Again starts a new pairing; ✗ Mail Pro removed on the panel (`{"status":"revoked"}`): "Try again later, or contact support", and Connect Again opens General Settings where the Pantalytics row has nothing to press (no way back from Odoo with pan_apps 19.0.1.15.0); ✗ store-sync error still holds the setup push (fetch cron run 80 s after a domain change: 0 heartbeats); iteration 2 check (2026-12-16, API on the preview against the platform's route code): ✓ Mail Pro removed on the panel reads "Mail Pro is turned off for this Odoo in your Pantalytics workspace", Connect Again asks once and lands on the approval page, approving brings Mail Pro back; ✓ pan_apps' own revoke keeps "no longer accepts the connection ... Connect again"; ✓ a store error on pan_apps' row no longer holds the setup push (1 heartbeat 65 s after a change); ✗ Connect Again disconnects pan_apps before the approval, so an approval left unfinished pauses every app on this Odoo and the confirm does not say so; while it waits the row still says Connect Again (it opens General Settings) instead of Check Again (evidence: shots/pan_mail_pro/v2, spmail/v2/walk*.log) |
| pan_apps disconnected: Mail Pro's carried answer dropped, incoming stops, sending goes on | error, cross-repo | suite (`_drop_carried` cases) | ✓; API ✓ 2026-12-16 (revoked: Mail Pro revoked, sync stops); ✗ Disconnect after a revoke keeps "Revoked" and its reason on the account; iteration 2 (2026-12-16, API on the running preview with the platform's route code): ✗ reconfirmed, after a panel revoke Disconnect leaves "Revoked" and "Try again later"; Connect Again then does start a pairing, and a new pairing brings Mail Pro back |
| Sign in with Microsoft 365 through the Pantalytics app | happy | suite (routes, stand-in Graph), manual (TESTPLAN A'0, real consent) | ? real consent not walked this release; API ✓ iteration 2 (2026-12-16, API on the running preview with the platform's route code): the start under pan_apps' key answers state, client id and an https redirect, for an administrator and a plain user; a revoked Mail Pro and a copy get a sentence; an http redirect is refused ("does not understand") |
| Sign in with Microsoft 365 through an own Azure app | happy, edge | suite, browser (`provider_level_own_app`) | ✓ stand-in, ? real consent |
| Sign in with Google (own Google Cloud client) | happy | suite (`test_google_provider`, `test_gmail_address_sign_in`), manual | ? real consent; redirect URI on the 20 dev instance not registered |
| Connect an IMAP/SMTP mailbox | happy | suite (fake imaplib, and GreenMail in `test_imap_live`) | ✓ (GreenMail run 2026-12-16); API ✓ iteration 2 (2026-12-16, API on the running preview with the platform's route code) against GreenMail: connection check, a new contact's mail at "everyone" lands on a new contact, the reply goes out over SMTP with In-Reply-To, the customer's answer threads back at "replies", unrelated mail stays out; ? wrong password (this GreenMail accepts any) |
| A sign-in from another tenant, or a consumer Google account | error, rights | suite (`test_identity`) | ✓ |
| First sign-in claims the person's own mailbox and proposes the company domain | happy | suite, browser (`domain_suggestion`) | ✓ |
| A new admin from Install to the first incoming mail on the right record in 15 minutes | happy, UI | hurried (timed walk per provider, per host) | ? never measured end to end on a local stack |

## Sending

| Flow | Kinds | How proven | Status |
|---|---|---|---|
| A reply from a record goes out as the person, from their own mailbox | happy | suite (`test_outgoing_mail`, `test_mailbox_routing`) | ✓; API ✓ iteration 2 (2026-12-16, API on the running preview with the platform's route code) over IMAP/SMTP: subject from the mail answered, From the chosen mailbox |
| Pick another mailbox in the composer's Send From | happy, rights | suite (`test_mailbox_permission`), browser | ✓ |
| Nobody may send from a mailbox that is not theirs to send from | rights | suite (`test_mailbox_permission`) | ✓ |
| A mail that cannot go out says why on the mail, and Send Again works | error | suite (`test_failed_mail`, `test_failed_reply`), browser (`retry_button`) | ✓ |
| Mail server away: the mail is kept and goes out once, later | error | suite (`test_outage`) | ✓ |
| The customer's reply threads under the mail Odoo sent | happy | suite (`test_outgoing_threading`, `test_reply_sync`) | ✓ |
| Over the month's free mails without a card: sending goes on, incoming waits | edge, cross-repo | suite (`test_mail_limit`), browser (`settings_mail_limit`) | ✓ module side, ? with a real invoice through the platform; ? iteration 2 (2026-12-16, API on the running preview with the platform's route code): the platform answers the beta plan with no limit, so the pause could not be walked |
| Mail reaches an outside recipient through a real host | happy | manual (TESTPLAN, a real mailbox) | ? |
| Send with nothing written is stopped with "Write a message first." | error, UI | suite (`test_composer_send`, static), browser walk 1440 and 393 | ✓ (2026-12-16, iteration 1 check); ✓ iteration 3 UI: only spaces gives "Write a message first." at 1440, 2000 and 393 (shots/pan_mail_pro/v3ui/d_07_send_spaces.png) |
| A reply waiting to go out shows in the Mail tab as Sending, not as a note | edge, UI | suite (`test_failed_reply`), browser walk | ✓ (iteration 1); ✗ the toast says "Email sent." next to the Sending badge; reversal of the old answer waits for Rutger; iteration 2 check: ✓ browser 1440 and 393, the toast says "Sending." next to the Sending badge (evidence: shots/pan_mail_pro/v2, spmail/v2/walk*.log); iteration 3 UI: ✓ a double click on Send sends once (one message per click run, shots/pan_mail_pro/v3ui/d_08_send_dblclick.png); ✗ while the provider cannot be reached the reply reads "Sending" for up to 4 hours with no reason on screen (the waiting reason is kept raw, not as a sentence) |

## Receiving

| Flow | Kinds | How proven | Status |
|---|---|---|---|
| A reply lands on its record with no setting | happy | suite (`test_incoming_sync`, `test_mail_matcher`) | ✓ |
| Sync levels: replies only up to everyone, each keeping more | happy, UI | suite (`test_sync_level_slider`, `test_user_sync_level`), browser (`sync_slider`) | ✓ |
| Internal mail between our own domains is never synced; no domain set means nothing syncs | rights, error | suite (`test_internal_domains`, `test_incoming_gates`) | ✓ |
| A synced mail notifies nobody (no copy back to the sender) | edge | suite (`test_sync_sends_nothing`) | ✓ |
| New mail routed to a team creates a lead or a ticket | happy, version | suite (CRM); Helpdesk is Enterprise only | ✗ Helpdesk has no automated test |
| One expired sign-in does not stop the others | error | provider tests touch it (19.0.60.0.0); no one test pins it | ?; iteration 2 (2026-12-16, API on the running preview with the platform's route code): ✓ four unreachable Microsoft mailboxes, the IMAP one still synced; each costs 14 s of retries (one cron run 57 s), the next run skips them (0.3 s) |
| Why did this mail land here: the Mail Log answers | happy | suite (`test_routing_log`) | ✓ |

## The Inbox

| Flow | Kinds | How proven | Status |
|---|---|---|---|
| Four panes: mailboxes, conversations, the conversation, the Odoo record | happy, UI | browser (`conversation_view`, `panes`) | ✓ on 19, ? on 18 and 20 (by hand, `tools/ui_local.sh --series`); iteration 2 check: ✓ a long link and a long `pre` line wrap inside the mail card at 1440 and 393; ✓ the record pane's field groups stack in one column at 1440; ✗ the contact's name and email beside the avatar are still cut off in the pane ("Vander", "bart@v"); iteration 3 UI: ✗ the contact's name in the Odoo record now breaks mid-word ("Vander molen Techni ek B.V.") and the email still reads "bart..." at 1440 (shots/pan_mail_pro/v3ui/d_h_emma_03_conversation.png); first visit: the tour pointer sits on the record's title with no text until hovered (shots/pan_mail_pro/v3ui/d_04_record_title_crop.png) |
| Reply in the pane, save a draft, leave and come back | happy, UI | suite (`test_drafts`), browser (`drafts`, `draft_on_leaving`) | ✓; iteration 3 UI: Save Draft offline shows Odoo's "Connection lost" and keeps the text, nothing saved and no word that it was not; Esc keeps the reply open (shots/pan_mail_pro/v3ui/d_16_offline_save_draft.png, d_17_back_online.png) |
| Link a conversation to another record, or make the record there | happy, UI | suite (`test_linking`), browser (`linking`, `creating`) | ✓ |
| Read state follows the mailbox | happy | suite (`test_read_state`), browser (`read_state`) | ✓ |
| Read your own mailbox live, add a mail to Odoo | happy, rights | suite (`test_live_mailbox`), browser (`live_folder`) | ✓ |
| A user who may read a record but not post on it gets no Reply or Log note | rights, UI | suite (`TestCanPost`), API (`can_post` matches Odoo's own refusal of message_post), browser walk 1440 and 393 | ✓ (iteration 1); ✗ hurried: the buttons are gone with no word why, the user is stuck; iteration 2 check: ✓ browser 1440 and 393, "You can read this mail but not reply to it." where Reply would be, on Mail and Mail + notes; ? not walked by a fresh hurried user |
| A half-written reply asks before a reload or Back | edge, UI | static test, browser walk (beforeunload dialog seen) | ✓ (iteration 1) |
| New Email: pick where the mail goes | happy, UI | suite (`TestNewEmailWords`), browser walk | ✗ hurried: the box says "Search contact, lead, order..." but a customer's name finds nothing (it searches kinds); a plain user sees only Calendar Event under "New email to"; iteration 2 check: ✓ browser 1440 and 393, "Keersluis" lists Keersluis Onderhoud (Contact) and one click opens the composer to them; ✗ a plain user (no rights on contacts) still sees only Calendar Event, and a customer name gives "Nothing matches that." with no reason; ? not walked by a fresh hurried user; iteration 3 UI (admin, 1440 and 393): ✓ empty box lists Contact, Calendar Event, Lead; ✓ emoji and 500 characters give "Nothing matches that."; ✗ only spaces, or any two letters a customer name starts with ("ac" for Acme), lists IAP Account, Mail Blacklist, Phone Blacklist, Scheduled Actions, Server Action, Sales Team Member (the search skips the rule the empty list follows) (shots/pan_mail_pro/v3ui/d_12_newmail_spaces.png); ✓ Esc closes the dialog |
| Somebody else's mailbox is not readable, not even for an admin who logs in as them | rights | suite (`test_conversation_api`, `test_live_verify`) | ✓ |
| Not connected: the Inbox shows one card with one button | edge, UI | browser (`inbox_not_connected`) | ✓ |
| Open in mail from a record's chatter | happy | browser (`chatter_door`) | ✓ |
| Phone width: one pane at a time, a way back from each | UI | browser (`phone`, `swipe`) | ✓ on 19 |
| Dark mode readable | UI, version | browser with a community stand-in (`dark_mode`) | ✓ stand-in, ? on real Enterprise |
| Enterprise web client loads with the module (no white screen) | version | none in CI (community image only) | ✗ |

## Copies, upgrades, rollout

| Flow | Kinds | How proven | Status |
|---|---|---|---|
| A staging copy shows production's setup and sends nothing out | edge | suite (`test_copy`, `test_copy_screens`, `test_neutralized`), browser (`copy_screens`) | ✓ |
| A copy connects as staging of its production, through pan_apps too | edge, cross-repo | suite (`test_staging`), browser (`inbox_gate_on_copy`) | ✓ stand-in; API ✓ iteration 2 (2026-12-16, API on the running preview with the platform's route code): the start says `staging: true`, Microsoft sign-in refused with a sentence, a reply is not sent through the mailbox |
| Upgrade from the last release with crons running | upgrade | suite (`--mode=upgrade`, `test_upgrade_columns`) | ✓ |
| Upgrade from a database paired before pan_apps | upgrade, cross-repo | rehearsal (`tools/ci_pan_apps_migration.sh`) | ? not in CI |
| Release on 18, 19 and 20 with the same version | version | `tools/ci_series_level.sh` on the release PR | ✓ |
| Every instance runs the release (Cloudpepper ran `-u`) | upgrade | `tools/fleet_versions.sh`, by hand | ? |
| Nothing on a screen in technical words, no empty rows | UI | browser (`no_empty_fact_rows`, `rows_only_report`), suite (`test_ui_reasons`, `test_field_labels`) | ✓ |
| A hurried user finds the Inbox, replies and links one mail without help | UI | hurried | ? not run yet; iteration 3 UI (stand-in for a hurried user, 1440): admin and a plain user reach the Inbox in 2 clicks from the app grid and a conversation in 3; the plain user meets two purple buttons at once (Connect my mailbox, New Email) and red marks on two mailboxes she cannot fix (shots/pan_mail_pro/v3ui/d_h_emma_03_conversation.png); ? not a real person |
