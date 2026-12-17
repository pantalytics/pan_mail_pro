# Claude Code Context

How to *work* on this module: environments, commands, CI, and the Odoo-specific
traps. The **design** — models, seams, and why each decision is what it is —
lives in [ARCHITECTURE.md](ARCHITECTURE.md). Read that first when the question
is "how does this work"; read this one when the question is "how do I change
it".

## Module Overview

**pan_mail_pro** - Microsoft 365, Google Workspace and IMAP/SMTP email
integration for Odoo 18.0, 19.0 and 20.0, Community or Enterprise (one
branch per series, `main` is the source; docs/plans/multi-version.md).

Send and receive emails via the Microsoft Graph API, the Gmail API (both OAuth
2.0 delegated) or plain IMAP/SMTP with a server, login and password.

The vocabulary — chatter vs. email, incoming vs. outgoing, mailbox, account,
provider — is fixed in ARCHITECTURE.md §1 and every name in the code follows
it. The module rename from `pan_outlook_pro` landed in 19.0.4.0.0; the
provider-neutral rename of models, fields, xml ids and config parameters in
19.0.6.0.0 (`migrations/19.0.6.0.0/` is the map).

## Development Principles

1. **Odoo 19 Compatibility** - Before every commit, verify code meets Odoo 19 requirements
2. **Minimal Footprint** - Stay as close to standard Odoo as possible
3. **Code Discipline** - Push back on feature requests that cause unnecessary bloat
4. **Lean Implementation** - Prefer configuration over code, reuse Odoo native features

### Odoo 19 Checklist (verify before commit)
- [ ] No `attrs` in views → use `invisible`, `readonly`, `required` directly
- [ ] No `numbercall` on cron jobs (deprecated)
- [ ] Stored computed fields have `@api.depends` decorator
- [ ] Use `groups` attribute for field access control
- [ ] XML ids follow pattern: `module_name.record_name`
- [ ] Bump version in `__manifest__.py` (format: `19.0.X.Y.Z`)

## Key Files

The module is the `pan_mail_pro/` folder; the paths below are relative to it.
Docs, `tools/` and CI sit at the repository root around it (ARCHITECTURE.md
§9.16 says why).

| File | Purpose |
|------|---------|
| `models/mail_provider_client.py` | Provider-agnostic client contract + registry |
| `models/mail_mail.py` | Outgoing override. `_resolve_route()` decides the sender once, and raises `RoutingError` rather than picking a different one |
| `models/mail_message.py` | The communication lens fields |
| `models/mail_thread.py` | The boundary: a message the sync imported notifies nobody |
| `models/mail_compose_message.py` | Composer "Send From" dropdown + setup warning |
| `models/mail_alias.py` | Cleaner alias display (name only, no domain) |
| `models/pan_mail_mailbox.py` | Mailbox configuration + routing rules |
| `models/pan_mail_account.py` | Credentials for one address on one provider, and what the provider said about the sign-in at consent: its stable id, the principal name, the display name, the tenant, the scope line. `has_scope()` is what the access check reads before a call that needs a permission an older grant lacks |
| `models/pan_mail_mailbox_access.py` | One row per (mailbox, sign-in): can it read, may it send, as the provider last said. Written by `pan.mail.mailbox._verify_access` and by `mail.mail` on every send outcome; read by health, the settings card, the mailbox's Access level. Never asks the provider itself |
| `models/providers/microsoft/graph_client.py` | Microsoft 365 implementation of the contract |
| `models/providers/google/gmail_client.py` | Gmail implementation of the contract |
| `models/providers/imap_smtp/imap_client.py` | IMAP/SMTP implementation of the contract |
| `models/providers/mime_utils.py` | The outgoing message build, shared by every sender: recipients, the X-Odoo-* headers and the database marker, the MIME itself |
| `models/providers/http_utils.py` | One retry-and-throttle loop for the two HTTP clients; the three retry constants live here only |
| `models/pan_mail_fetcher.py` | Incoming email sync (uses `message_new()`) |
| `models/pan_mail_matcher.py` | Thread matching: which Odoo record does this mail belong to |
| `models/pan_mail_thread_index.py` | The two indexes the matcher reads (Message-IDs, thread→record) |
| `models/pan_mail_routing_log.py` | Where each incoming mail landed and why (+ review queue) |
| `models/pan_mail_error.py` | Why it did not work: one row per failure the module caught, under a code from `CODES`. `_record()` writes on its own cursor so a rolled-back transaction keeps its row; `codes_since()` is what the heartbeat carries. Adding a failure to catch is adding a code to the list and one `_record()` call at the catch site |
| `models/pan_mail_domain.py` | Internal domain list + the fail-closed gate on incoming sync |
| `models/pan_mail_provider.py` | The application registration of the provider this database runs on. One row, no toggle. For Microsoft, `registration` is whose app: the Pantalytics app by default (no secret, PKCE, started at our platform by `pan.mail.license.microsoft_start`), or the customer's own. `action_switch_to_pantalytics` moves an own row and keeps its credentials for the accounts still on it (`pan.mail.account.registration`, the app every refresh goes through) |
| `models/pan_mail_setup.py` | Setup steps 2 to 4 and the phase (`setup` / `syncing`) they add up to. Step 1 is the account, below |
| `models/pan_mail_license.py` | Step 1: the link to a Pantalytics account. Connect, who connected and when, the signed entitlement, the daily heartbeat, and `sync_allowed()`: incoming sync and new accounts need a connected instance |
| `models/neutralization.py` | Is this database a copy? `database_is_copy`: Odoo neutralized it, or the platform's signed answer says staging (#384). Asked by `decrypt_value` (the hard gate) and by the callers that can say why. Only the license reads its own two secrets past the gate (`encryption_utils.decrypt_link_secret`) |
| `models/res_partner.py` | Contact block list field |
| `models/res_users.py` | A user's accounts, their connected flag, connect / disconnect, whether to nudge them, and the one mailbox setting they own: the sync level of their own address, on My Preferences |
| `models/res_config_settings.py` | The Settings page: one card of three rows (`_setup_rows`: Pantalytics Account, Email Provider, Mailboxes), each opened by `action_open_row`. During the first setup only the rows up to the next step show, that one saying "Set Up" in the link colour; a red count only for what broke after it |
| `static/src/js/setup_rows.js` | `mailpro_rows`, the one rows widget (#508): the settings card, the Email Provider level, the mailbox page and its levels (Owner, Access, Sync, Runs, Mail Log), a run and My Preferences. A row is a label, a grey value and a chevron; actions (Run Now, Check Now) are rows, Archive and Disconnect red rows |
| `models/encryption_utils.py` | Fernet at rest for every credential, and where the key comes from |
| `models/ir_http.py` | The session flags: does this user still have to connect a mailbox, is this Odoo connected to Pantalytics, may the Inbox report how it is used, and is this database a copy (`pan_mail_copy`) |
| `models/ir_mail_server.py` | A copy's outgoing From, put in place where Odoo builds the message (ARCHITECTURE.md §9.9) |
| `tests/test_copy.py` | A copy routes as production, hands the mail to Odoo's mail server with the From and threading it would have had, never asks a provider, never writes to a live mailbox, and says so in one line |
| `static/src/js/improve.js` | Help improve Mail Pro, the browser side: loads posthog-js from its own lazy bundle only when the session says so, five named events, the errors the Inbox meets as `$exception` with the message scrubbed (`scrubExceptionEvent`), a wireframe recording of the Inbox and nothing else, sent to our proxy, never to PostHog |
| `static/lib/posthog/` | posthog-js, vendored (MIT), pinned so the masking check in `tools/ui_check.py` proves the version that ships |
| `tests/test_improve.py` | What the session carries once the workspace said yes: a host, a token, a pseudonym, nothing that names anyone |
| `tests/test_errors.py` | The error ledger: every code a call site uses is in the list, a row survives, the heartbeat carries codes and counts and no address, a new code is reported within the minute |
| `controllers/main.py` | One OAuth callback implementation, two provider routes, and `/mail_pro/microsoft/return`, where our platform hands back a sign-in through the Pantalytics app (ARCHITECTURE.md §9.20) |
| `models/pan_mail_coverage.py` | Link-coverage measurement: the screen, and `counts_since()`, whose last 24 hours ride the heartbeat |
| `models/pan_mail_draft.py` | The one thing the Inbox stores: a saved composer, on the record its mail will be sent from, private to its author. Not the provider's draft -- see ARCHITECTURE.md §1 |
| `models/pan_mail_conversation.py` | The read side of the Inbox, open to every internal user: the RPC methods behind the screen, no table, no sudo for an answer. `conversation_messages()` is the one the chevron in the conversation list unfolds, and it returns three fields per mail rather than a body |
| `static/src/js/conversation_view/conversation_view.js` | The Inbox itself: four panes (**mailbox list, conversation list, conversation, Odoo record** -- the names are fixed in ARCHITECTURE.md §1), one client action, the tab strip (Mail / Mail + notes / Files / Activities) that replaced the record pane's chatter, the Followers button at its end that opens the chatter's own follower list, the chevron in the conversation list that unfolds a conversation into its own mails and opens the pane on the one you pick, and Odoo's own `SearchBar` over the top: the filters are a search view (`view_pan_mail_inbox_search`), what it produces is a domain over `mail.message` |
| `static/src/js/chatter_door.js` | Door 1: **Open in mail** in Odoo's own chatter, on a record that carries an emailed message. Counts the record's threads, then opens the Inbox on the conversation or on the record's list |
| `static/src/js/conversation_view/use_panes.js` | How wide each pane is, which ones are folded away (the mailbox list from a round button in the top bar left of New Email, the conversation list and the Odoo record from a round button on their own divider), and whether the record has the screen to itself. Dragged, keyboard-resizable, stored in the browser -- except the zoom, which is a reading mode and not a preference, and which slides the record over the other three panes rather than replacing them (`--mailpro-zoom-from` is where it starts, measured by the screen), and the window's shape: below 1400px the conversation and the Odoo record take turns in one column, swapped from the record's divider button; below 768px every pane takes turns and the mailbox list is a drawer. A folded pane stays in the DOM at no width so the fold animates |
| `static/src/js/conversation_view/inbox_tour.js` | The Inbox's tour (#393): Odoo's own `web_tour`, four steps on how mail and records are linked, offered once per user the first time the list has mail (`web_tour.tour` row in `data/web_tour_tour.xml`), and again from the "?" beside the search. Steps advance on a click, never on Next: that is 19.0's tour |
| `static/src/js/conversation_view/swipe.js` | The phone's swipe between panes: right is back, left is the Odoo record. The pane follows the finger, then commits or springs back; the browser's edge gesture and a mail that scrolls sideways are left alone |
| `static/src/js/conversation_view/use_composer.js` | The reply, in the conversation pane instead of a dialog: Odoo's own composer form, the inline view it needs, the Send that saves it and calls `action_send_mail`, and the Save draft beside it that stores the same wizard as a `pan.mail.draft` |
| `tests/test_conversation_api.py` | What the Inbox may show, and to whom |
| `tests/test_read_state.py` | Who decides whether a mail is read: the provider, mirrored onto `mail.message`, and the one way Odoo's own bell is cleared |
| `tests/test_provider_contract.py` | Guards the contract seam itself |
| `tests/test_connect_banner.py` | Who is asked to connect a mailbox, and who is left alone |
| `tests/test_connected_as.py` | Which identity a user is connected as, and whose sign-in a mailbox sends with |
| `tests/test_identity.py` | What the consent callback keeps about a sign-in, and the sign-ins it refuses: another tenant, a consumer Google account |
| `tests/test_mailbox_access.py` | The access check, per provider, driven through `docs/research/provider-probes.md`'s responses: the Graph ladder, Gmail's send-as list, the IMAP select and the SMTP envelope probe, and the table they write |
| `tests/test_mailbox_health.py` | What the screens say once the table has spoken: the red count, the words on the Access level, step 4 of the setup answers. The first case is Emovr's |
| `tests/test_oauth_routes.py` | Every route this module opens, who may call it, and what the OAuth callback stores when it works and when it refuses |
| `tests/test_incoming_mail.py` | Unit tests for incoming mail processor |
| `tests/test_mail_matcher.py` | Unit tests for the matching ladder |
| `tests/test_imap_provider.py` | IMAP/SMTP client (fake imaplib/smtplib, no sockets) |
| `tests/test_imap_live.py` | The same client against a real IMAP/SMTP server (GreenMail in a container). Skips itself when `PAN_TEST_IMAP_HOST` is unset |

The test files above are the ones worth knowing by name. ARCHITECTURE.md §12
is the full inventory, every `tests/test_*.py` in its group.

## Provider Architecture

The design — the contract, the model map, thread matching, outgoing threading,
the routing log and the coverage report — lives in
**[ARCHITECTURE.md](ARCHITECTURE.md)**. It is not repeated here; two copies of a
design drift, and the one in the file you did not open is the one you believe.

What matters while writing code:

```
Odoo (mail.mail, mail.thread, res.users)
    ↓
mail.provider.client                      ← the contract
    ↓
microsoft.graph.client / google.gmail.client / imap.smtp.client   ← implementations
    ↓
pan.mail.account                          ← credentials, one per address+provider
```

**The rule:** nothing outside a provider implementation may build provider URLs,
import provider SDKs, or reason about provider-specific payload shapes.
Everything crossing the boundary uses the normalized message / attachment /
send-result shapes documented in `models/mail_provider_client.py`. The
boundary is enforced by a grep in CI, so breaking it fails the build rather
than review. A second grep keeps `anthropic` out of the module entirely:
19.0.7.0.0 removed the AI seam, and the cheapest way to keep it removed is a
check that fails the moment the import comes back.

Provider implementations live under `models/providers/<vendor>/`, so the
boundary is a directory you can grep rather than a convention you have to
remember. There is exactly **one** layer: the client *is* the contract
implementation.

### Adding a provider

1. Add the code to `PROVIDER_CLIENTS` and `PROVIDER_SELECTION` in `mail_provider_client.py`
2. Create `models/providers/<vendor>/<name>_client.py` with
   `_inherit = 'mail.provider.client'` implementing the contract
3. Declare its capabilities (`supports_shared_mailbox`, `supported_mailbox_types`, `uses_oauth`)
4. Add an ACL row in `security/ir.model.access.csv`
5. If it does not use OAuth, override `account_is_connected()` — the default
   answer is "has a refresh token", which no password provider ever will
6. Document it in the capability table in ARCHITECTURE.md §1

The same code is used by `pan.mail.mailbox.provider` **and**
`pan.mail.account.provider` — both read `PROVIDER_SELECTION`, so an account and
the mailbox it serves can never disagree about the provider's name.

No call site outside the client changes. `tests/test_provider_contract.py` covers
the seam; a new provider must satisfy the same assertions.

### Adding a gate (a reason to refuse incoming mail)

1. Write `_gate_<name>(self, ctx)` on `pan_mail_fetcher`, returning `None` to
   pass or `Skip(reason, detail, quiet=...)` to refuse
2. Add its name to `_gate_rules()`, in the position its assumptions require
3. Say in the docstring what it refuses **and why it sits where it sits** —
   order is the contract, and a gate that moves silently changes what the
   gates after it may assume
4. Decide `quiet`: is this refusal the system working, so often that INFO
   would drown the log? Only the duplicate gate says yes today. Every refusal
   is one log line and nothing else; there is no queue to file into, and a
   gate that refuses on the contact's own objection must leave no other trace
5. Document it in the ladder table in ARCHITECTURE.md §3

Nowhere else. A `return False` inside `_process_message` is the thing this
ladder exists to stop; the last one hid a filter that guarded one folder and
not the other for months.

## Development

Each addon repo can be tested independently with its own `.local/` directory. A shared Dockerfile lives in the parent folder since Odoo Enterprise source is shared.

### Directory structure
```
~/Documents/GitHub/
├── .docker/
│   └── Dockerfile               ← Shared Dockerfile (Enterprise + deps)
├── .dockerignore                 ← Limits build context to odoo-enterprise/
├── odoo-enterprise/              ← Odoo 19 Enterprise source (shared)
├── pan_mail_pro/              ← This repo
│   └── .local/                   ← Per-repo Docker config (gitignored)
│       ├── docker-compose.yml
│       └── odoo.conf
├── odoo-pantalytics/
│   └── .local/                   ← Per-repo Docker config
└── odoo-customer-example/
    └── .local/                   ← Per-repo Docker config
```

### Container filesystem
```
/opt/odoo/odoo-enterprise/       ← COPIED into image (rebuild needed for changes)
/mnt/extra-addons/               ← BIND MOUNT from host (live editing, no commit needed)
/var/lib/odoo/                   ← NAMED VOLUME (persistent filestore + sessions)
/etc/odoo/odoo.conf              ← BIND MOUNT from host (live editing)
```

### Volume mounts per repo

| Repo | Mount | Effect |
|------|-------|--------|
| pan_mail_pro | `..:/mnt/extra-addons` | The repo is the addons path entry; the module is its `pan_mail_pro/` folder |
| odoo-pantalytics | `../addons:/mnt/extra-addons` | All addons via submodules |
| odoo-customer-example | `../addons:/mnt/extra-addons` | All addons via submodules |

Key config: `data_dir = /var/lib/odoo` in odoo.conf MUST match the volume mount in docker-compose.yml.

### Local Docker Setup
```bash
cd .local
docker-compose up -d             # Odoo at http://localhost:8069, db: test_db
```

### Restart after Python changes
```bash
cd .local
docker-compose restart odoo
```

### Upgrade module (apply model/view/data changes)
```bash
cd .local
docker-compose exec -T odoo python -m odoo -c /etc/odoo/odoo.conf -d test_db -u pan_mail_pro --stop-after-init
docker-compose restart odoo
```

### View logs
```bash
cd .local
docker-compose logs -f odoo
```

### Run unit tests
```bash
cd .local
docker-compose stop odoo
docker-compose run --rm odoo python -m odoo -c /etc/odoo/odoo.conf \
  -d test_db -u pan_mail_pro --test-enable --test-tags=pan_mail_pro --stop-after-init
docker-compose start odoo
```

**If it reports `0 tests`**, the module isn't installed in `test_db` — `-u` (update) silently does
nothing for an uninstalled module. Check with:
```bash
docker-compose exec -T db psql -U odoo -d test_db -c \
  "SELECT name,state FROM ir_module_module WHERE name='pan_mail_pro';"
```
If `uninstalled`, use `-i` instead of `-u` once, then `-u` works from then on.

### Rebuild image (only when Dockerfile or odoo-enterprise changes)
```bash
cd .local
docker-compose build odoo && docker-compose up -d
```

### Cloudpepper dev instances

One per series, on a server pinned to that major. Cloudpepper servers are
pinned per Odoo major, so an 18 instance needs an 18 server, which does not
exist yet.

| | 19.0 | 20.0 |
|---|---|---|
| URL | https://mailpro-dev.cloudpepper.site | https://mailpro-dev-20.cloudpepper.site |
| Server | `Pantalytics Demo` (Odoo 19.0 **community**), shared with the demo instances | `Pantalytics Demo v20` (Odoo 20.0 **community**), shared with the two 20 demo instances |
| Tracks | branch `19.0`: a push pulls the code and restarts Odoo, and runs `-u` when `auto_upgrade` is really on and the manifest version is higher (below). Check `ir_module_module` after a bump; if it stayed behind, Apps → Mail Pro → Upgrade | branch `20.0`: webhook and auto-upgrade on since 2026-11-03. The dashboard's Update (`update_module_branch`) pulls and restarts; on 27-11 it ran `-u` on the first pull. Same check after a bump |
| Login | `admin` / secret `CLOUDPEPPER_MAILPRO_DEV_ADMIN_PASSWORD`, project `prod` in Bitwarden Secrets Manager | `admin` / secret `CLOUDPEPPER_MAILPRO_DEV_20_ADMIN_PASSWORD`, same project |
| OAuth redirect URIs | registered at Azure and Google | not registered yet |

Only `pan_mail_pro` and its dependencies (`mail`, `base`, `crm`) are installed, so
each is the closest thing to what CI builds — with a public HTTPS URL in front of it.

**What they are for:** OAuth. Azure and Google redirect URIs here have the same shape
as production, which `localhost:8069` never does. A push to the series branch is live
in about a minute, so the round trip from merge to clicking through a real consent
screen is short.

**What it is not for:**
- **The test suite.** `--test-enable` is a local-Docker / CI thing; there is no way
  to run it against this instance. Nothing here replaces `docker-compose run`.
- **Helpdesk.** Odoo's `helpdesk` ships only in Enterprise, so on a community server
  the alias routing is unreachable: `x_route_to_team` on the mailbox, the
  `alias_id` link to `helpdesk.team`, and ticket creation through `message_new()`.
  `tests/test_incoming_mail.py` skips that class on a missing `helpdesk.team`, here
  as in CI. Test it locally against the Enterprise source — the third-party
  `helpdesk_community` addons are no substitute, because this code names
  `helpdesk.team` and `helpdesk.ticket` directly and those use their own models.

**A push restarts; `-u` follows only with `auto_upgrade` on, and not always.**
Cloudpepper pulls the code and restarts Odoo on every push, and Python, view and
asset changes land on that restart. New models, menus, fields and migrations need
`-u pan_mail_pro`. Cloudpepper runs it when `auto_upgrade` is on and the manifest
version is higher than the database's (confirmed by Cloudpepper on 30-11-2026; it
ran on Juffermans prod on 26-11). It is not reliable yet (issue #134): a flag set
right after another can be lost, and on 27-11 four of ten instances got no `-u`
after three pulls, with nothing in the log. So after a merge that bumps the
version, check `ir_module_module` says the new version, and if not, open
Apps → Mail Pro → Upgrade. When it does run, it runs next to the live crons:
see *Crons keep running during -u* in
[docs/cloudpepper-deploy.md](docs/cloudpepper-deploy.md). Odoo only executes migration scripts
when that version is *higher* than what it records, so the bump the Odoo 19
checklist asks for is what makes the upgrade do anything.

**Odoo core and addons are two separate update tracks, and neither migrates the
database on its own.** Core first, addons second, `-u` third -- the order and the
white screens it prevents are in
[docs/cloudpepper-deploy.md](docs/cloudpepper-deploy.md).

## CI/CD (GitHub Actions)

Three workflows in `.github/workflows/`:

| Workflow | Trigger | What it does |
|----------|---------|--------------|
| `ci.yml` | every push + PR | lint (ruff), XML well-formedness, Odoo 19 checklist greps, manifest data-file check, version-bump check (PRs only), full test suite in a real Odoo (fresh install **and** upgrade from the last release, and fresh on 18 and 20 with the checkout cut for each), and the UI checks in a real browser |
| `gitleaks.yml` | every push + PR | secret scan |
| `release.yml` | push to `18.0`, `19.0` or `20.0` | tags the merge commit `v<manifest version>` if that tag does not exist yet |

### How tests run

The `test` job installs the module into the **official `odoo:<series>` community
image** and runs `--test-enable --test-tags=pan_mail_pro` against a Postgres
service container. No Enterprise source and no Azure credentials are needed:
`mail`, `base` and `crm` all ship in community, and the Helpdesk tests skip
themselves when `helpdesk.team` is absent.

`sale` and `mass_mailing` are installed alongside the module even though they
are not dependencies. Nine tests skip themselves without them, and a skip does
not show up in the summary — so those paths were passing by not running. A
follow-up step asserts both are actually installed, because a skip that comes
back is otherwise invisible. `helpdesk` is Enterprise, so
`test_route_to_helpdesk` remains a real CI gap covered only by `TESTPLAN.md`.

**A real mail server, not only a fake.** `tools/ci_odoo.sh` also starts a
GreenMail container on the same Docker network and passes its hostname to Odoo
as `PAN_TEST_IMAP_HOST`. `tests/test_imap_live.py` then sends a message over
SMTP and reads it back over IMAP, which is the one thing a faked `imaplib`
cannot prove: that a server accepts what the client says. Without the variable
the class skips itself, so a bare `--test-enable` outside this script stays
green. GreenMail forwards nothing to the outside world, so "does the mail reach
a real recipient" is still a question only a real hoster answers.

Both test jobs end in `tools/ci_assert_tests.sh`, which fails the build when
Odoo reports no summary, any failure, **or zero tests** — the last one because
`0 failed, 0 error(s) of 0 tests` is otherwise a green build that verified
nothing.

The series is **derived from `__manifest__.py`**, not hardcoded: `19.0.1.3.0`
→ `odoo:19.0`. An addon repo carries one Odoo version per branch, so a future
`18.0` branch tests against Odoo 18 without editing the workflow.

Run CI yourself — this is not an approximation, the workflow calls the same
scripts:

```bash
tools/ci.sh lint                  # ruff, XML, the Odoo 19 checklist, boundaries (seconds)
tools/ci.sh test                  # fresh install + full suite in a real Odoo (~4 min)
tools/ci.sh module-only           # the same with only pan_mail_pro/ deployed, as on Odoo.sh
tools/ci.sh upgrade               # install last release, upgrade, run the suite
tools/ci.sh series                # the suite on 18 and 20, the checkout cut for each (~8 min)
tools/ci.sh ui                    # the browser checks against a seeded instance
tools/ci.sh pan-apps-main         # the suite against pan_apps' main, before it is released
tools/ci.sh                       # all four, in CI's order

BASE_REF=origin/main tools/ci_lint.sh   # + the diff-shape and version-bump checks
```

Docker and Docker Hub access are the only requirements. `tools/ci_odoo.sh`
starts its own Postgres container, so there is nothing to set up and nothing
left running afterwards. No Enterprise source, no Azure credentials, no local
Odoo — which is why it also works unchanged inside a Claude Code cloud session.

Every check lives in `tools/`, never inline in the YAML. A check that only
exists in a workflow file is a check nobody can run before pushing.

| Script | What it is |
|--------|------------|
| `tools/ci.sh` | Entry point. `lint`, `test`, `upgrade` or all three |
| `tools/ci_lint.sh` | Every static check the lint job runs, including that every `tests/test_*.py` is imported by `tests/__init__.py` — a file that is not on that list never runs, and nothing else can see that |
| `tools/ci_version_bump.sh` | The manifest version bump, against a base ref |
| `tools/port_series.sh` | Bring 18.0 and 20.0 level with `main`: a merge commit per series with main cut for it as its tree; `--pr` pushes them and opens the PRs |
| `tools/ci_series_level.sh` | Fails a release PR to 19.0 while 18.0 or 20.0 carries a lower version |
| `tools/check_owl_seam.py` | Every component and template on the Owl seam (`static propsSchema` + `useProps`, the hooks from `compat/owl`, `this.` on every name a template reads): what Owl 3 refuses and the suite cannot see. Run by `tools/ci_lint.sh` |
| `tools/ci_odoo.sh` | Postgres + Odoo in Docker; `--mode=fresh`, `--mode=module-only` (only `pan_mail_pro/` on the addons path, the way Odoo.sh and the Apps store deploy it) or `--mode=upgrade`; `--series=18.0` or `20.0` runs fresh or module-only on the checkout cut for that series (`tools/cut_series.sh`) against `odoo:<series>`, the `series` CI job |
| `tools/ci_assert_tests.sh` | Reads the Odoo summary: no failures, not zero tests, and no `bad query` / `ReadOnlySqlTransaction` line in the log |
| `tools/cloudpepper_upgrade.sh` | A release on Cloudpepper, run on the server: wait for the pulled code and Cloudpepper's restart, stop the service, `-u pan_mail_pro,pan_apps`, start, print the versions. docs/cloudpepper-deploy.md says why |
| `tools/fleet_versions.sh` | Which Cloudpepper instance is behind on Mail Pro or pan_apps, database and disk against the release branch. Read-only. A release is done when it exits 0 |
| `tools/ci_rename_rehearsal.sh` | The pre-rename customer path: install `pan_outlook_pro` at an old tag (or restore a customer backup with `BASE_DUMP=`), run the rename SQL, upgrade to HEAD across every migration. Not in CI — run it before a rollout |
| `tools/ci_pan_apps_migration.sh` | The move onto pan_apps on a database paired the old way: install `FROM_TAG` (default v19.0.54.0.0) and pair it through its own Connect, `-u` to HEAD with pan_apps, pair pan_apps, and HEAD without pan_apps on the path. Against a stand-in platform that signs with its own key (`tools/pan_apps_migration/`). Not in CI, a rollout rehearsal like the rename one |
| `tools/ci_ui.sh` | The UI job: boots that instance, runs `ui_check.py` against it, keeps the screenshots |
| `tools/ui_check.py` | The browser assertions — the card's width, its rows and their red counts, the Email Provider level, no selection codes on screen, every menu opens, and the Inbox: four filled panes, everything clickable a real button, Reply opening the composer in the pane and not in a dialog, one open message in a collapsed thread, the record pane stepping aside at 1280px and sliding in from the strip on its divider, the four tabs opening without a traceback, no chatter left in the record pane, the dividers dragging, folding and surviving a reload, the record taking the whole screen and giving it back, the phone showing one pane at a time with a way back from each, linking a conversation from the suggestion so the correction actually reaches the database, the sync level slider on the mailbox form and on My Preferences (every stop clicked and the Odoo column read back, the arrows, each row's info dot opening and closing its line, the slider at 3:1 in dark mode) and its save as a plain user beside the address they are connected as, the Help improve Mail Pro switch: absent until the workspace says yes, last on the page once it has, and its off saving the refusal, and the Inbox in dark mode: every pane dark and no line of text below 3:1 (dark mode is Enterprise; `tools/ci_addons/pan_mail_pro_ci_dark` stands it in on the community image), and the Inbox's gate connecting and landing back in an open Inbox, on a copy too, where the start call says `staging` (the platform's pairing start stood in, and recorded, by `tools/ci_addons/pan_mail_pro_ci_platform`) |
| `tools/ui_preview.sh` | A running Odoo with the module installed and seeded, at http://localhost:8069. Not a check — the thing you look at |
| `tools/ci_addons_stage.sh` | Copies the CI-only addons in `tools/ci_addons/` into a folder outside the repository and gives their manifest its real name there. In the repository it is `__manifest__.ci`, so Odoo.sh never offers them in a customer's Apps (#395); `tools/ci_lint.sh` fails on any `__manifest__.py` but the module's. Point a no-Docker run's addons path at the folder it fills, never at `tools/ci_addons` |
| `tools/ui_shot.py` | Screenshots a settings tab of that instance with Playwright |
| `tools/docs_to_knowledge.py` | Renders `docs/` into the knowledge-base article bodies. Not a check: the docs live in two places and this is what keeps the published copy honest |

**Fresh install vs. upgraded database.** The `test` job installs fresh; the
`upgrade` job installs the newest `v<series>.*` tag that is not HEAD and then
runs `-u pan_mail_pro --test-enable` on that database. So the suite runs twice,
against both shapes, and the scripts in `migrations/` finally execute somewhere
other than a customer's database. Tests that touch columns of unstored fields
must still create those columns themselves — see
`tests/test_account_migration.py::_ensure_legacy_columns`.

The `pan_outlook_pro` → `pan_mail_pro` rename is *not* covered by that job: it
happens outside Odoo (`tools/rename_to_mail_pro.sql`), before the registry
loads, so no module upgrade can drive it. It stays a manual runbook —
`tools/ci_rename_rehearsal.sh` walks it end to end (old tag → rename SQL →
upgrade to HEAD → full suite), which is the only thing that exercises more than
one migration folder at a time. Run it before a rollout; it is not in CI
because it takes a second Odoo install.

**The upgrade job hops one version.** A customer sitting on 19.0.1.x crosses
eight migration folders in a single `-u`, and nothing in CI does that. The
rehearsal does, but from a *fresh* baseline, so every data-moving migration
logs "0 rows". `BASE_DUMP=/path/to/backup tools/ci_rename_rehearsal.sh` closes
that last gap: it restores a customer backup into the throwaway database
(neutralized, so it cannot mail anyone), takes the same rename-and-upgrade
path, and prints real row counts and a masked parameter report. Customer data
means it can never run in CI; it is part of the rollout runbook
(`docs/migration-mail-pro.md`).

## Looking at the UI

The suite asserts that a view *renders*. Nobody was asserting that it *reads*:
the setup checklist ran the full width of the window, so on a wide monitor the
arrow sat a screen away from the step it belonged to, and the provider line
showed `outlook` where its own form says "Microsoft 365". Both were plainly
visible and invisible to 456 passing tests.

`tools/ci_ui.sh` is now a CI job. It boots a seeded Odoo, walks every menu the
module declares and asserts the shapes that broke before — the settings card's width at a
2000px window, its rows and their red counts, nothing but rows (no button or
link beside a chevron), no selection code where a label belongs, the version and the licence line in About, and that every menu entry
opens without a traceback. The screenshots it takes are uploaded as the
`ui-screenshots` artifact, so a layout change is reviewable from the PR.

```bash
pip install playwright           # once — the browser is already on the image
tools/ci.sh ui                   # the CI job, locally

tools/ui_preview.sh              # or boot it yourself: localhost:8069, admin/admin
tools/ui_shot.py before.png --width=2000
# ... edit a view or the scss ...
tools/ui_preview.sh --update     # re-apply views and assets
tools/ui_shot.py after.png --width=2000
tools/ui_preview.sh --stop
```

Same Docker-only requirement as the rest of `tools/ci.sh`, so it works in a
cloud session where there is no browser and no laptop. Take screenshots at
2000px as well as 1440: a layout bug that only a wide monitor shows is still a
layout bug, and that is the width the complaint arrives from.

## Working from Claude Code (mobile, web, cloud sessions)

**Branches:** `main` is the source; `19.0` is a release branch. Every PR goes
to `main`. A release is a PR from `main` into `19.0`, which Cloudpepper and
Odoo.sh deploy from and `release.yml` tags. Nobody commits to `19.0` directly.
`18.0` and `20.0` are the same kind of branch for the other series.
**18, 19 and 20 are released together, on the same version:** `tools/port_series.sh --pr`,
merge both ports with a merge commit, then the PR to `19.0`, whose CI fails while
one of them is behind. `pan_apps` follows the same rule. What may differ between
the series and how they are ported is [docs/plans/multi-version.md](docs/plans/multi-version.md).
The full loop without a desktop:

```bash
git checkout -b feature/<name>
# ... changes ...
tools/ci.sh                     # the same checks CI will run, before pushing
git commit -am "..."            # bump __manifest__.py version if code changed
git push -u origin HEAD
```

Then open the PR and let GitHub merge it when CI turns green. Two ways,
depending on where the session runs:

- **Terminal with `gh`:** `gh pr create --fill --base main` then
  `gh pr merge --auto --squash --delete-branch`. Check back with
  `gh pr checks` or `gh run watch`.
- **Cloud session (claude.ai/code):** there is no `gh` CLI. Use the GitHub MCP
  tools instead — `create_pull_request`, then `enable_pr_auto_merge`, and
  `pull_request_read` or `actions_list` for status.

`--auto` / auto-merge is the part that makes this work unattended: GitHub
merges the moment CI is green, so there is nothing to come back to.

Agents squash-merge their own UI PRs to `main` once CI is green (Rutger, 2026-11-25).
The release branches `18.0`, `19.0` and `20.0` are never touched without him.

**Running the suite before you push is the whole point in a cloud session.** A
push-and-wait loop costs four minutes per round trip and burns a CI run per
typo; `tools/ci.sh` gives the same verdict locally in the same container.

## Conventions

- The Odoo UI skill is the default, not a law: where Odoo's standard UI cannot do the job, build the better control (the sync level slider with its checkmarks is one).
  An existing control that works is presumed deliberate: keep it, and ask Rutger before replacing it.
- `x_` prefix only on fields added to Odoo's own models (Odoo.sh requirement); a
  `pan.mail.*` model has plain field names
- Log tags name the flow or the vendor: `[Outgoing Mail]`, `[Incoming Mail]`,
  `[Mail Matcher]`, `[OAuth]`, `[License]`, and `[Graph API]` / `[Gmail API]` / `[IMAP]` /
  `[SMTP]` inside the matching client only
- Use `invisible` instead of `attrs` in views (Odoo 19)
- Stored computed fields need `@api.depends` decorator

## Common Tasks

### Adding a new Graph API method
1. Add it to `models/providers/microsoft/graph_client.py` — nowhere else may
   build a Graph URL or read a Graph payload
2. Use `get_valid_token(account)` for authentication
3. Handle errors with `_extract_graph_error()`
4. Return the normalized shape from `mail_provider_client.py`, not Graph's

### Debugging email issues
1. Open Settings → Technical → Email → Mail Pro → Issues: every failure the
   module caught, thirty days, open ones first with their fix, traceback on the issue. Then
   the Odoo log for `[Outgoing Mail]` and `[Incoming Mail]` tags
2. Verify credentials: `user.x_pan_mail_connected`, or ask the mailbox itself
   with `mailbox._has_working_credentials()`
3. Check mailbox state: should be 'active'
4. A mail that did not go out carries its own reason in `failure_reason`

## Traps that cost a release

Design rationale is in [ARCHITECTURE.md](ARCHITECTURE.md). These are the two
things people get wrong *while typing*, so they are repeated here on purpose.

**Use `message_new()` for incoming mail, never `create()` + `message_post()`.**
The manual version sends follower notifications, so the sender receives a copy
of their own email back. See ARCHITECTURE.md §9.3.

```python
# CORRECT — uses Odoo's native flow
record = Model.message_new(msg_dict, custom_values=custom_values)

# WRONG — triggers unwanted notifications
record = Model.create(vals)
record.message_post(body=body, ...)  # Sends follower notifications!
```

**Pass `date=` on every `message_post()` in the incoming path.** Odoo defaults it
to `now()`, which dates a historical import to the day it ran and destroys the
timeline. The normalized message carries the provider's own date.

## Odoo Settings Page Layout (res.config.settings)

The Mail Pro settings page itself does not use the two-column pattern below:
the setup card is a single `col-12` column of rows drawn by `mailpro_rows`,
capped at 46rem, on purpose, and DESIGN_SYSTEM.md (*The setup page is one
card of rows*) says why. The pattern here is for when two equal blocks of fields have to sit
side by side.

### Two-column layout in settings - WHAT WORKS

For custom two-column layouts in Odoo 19 settings pages, **don't use** nested `<group>` elements inside `<setting>` - they don't render side-by-side.

**Working pattern** (Bootstrap grid + Odoo CSS classes):

```xml
<h2>Section Title</h2>
<div class="row mt-4 mb-4 o_settings_container">
    <!-- LEFT COLUMN -->
    <div class="col-12 col-lg-6 o_setting_box">
        <div class="o_setting_left_pane"/>
        <div class="o_setting_right_pane">
            <span class="o_form_label">Column Title</span>
            <div class="text-muted mb-3">Description</div>
            <div class="content-group">
                <div class="row mt-2">
                    <label class="col-lg-3 o_light_label" for="field_name">Label</label>
                    <field name="field_name"/>
                </div>
            </div>
        </div>
    </div>
    <!-- RIGHT COLUMN -->
    <div class="col-12 col-lg-6 o_setting_box">
        <div class="o_setting_left_pane"/>
        <div class="o_setting_right_pane">
            <span class="o_form_label">Column Title</span>
            <div class="content-group">
                <!-- content here -->
            </div>
        </div>
    </div>
</div>
```

### What does NOT work for two-column layouts

1. **Nested `<group>` inside `<setting>`** - groups stack vertically, not side-by-side
2. **`<group><group/><group/></group>` pattern** - works in forms, NOT in settings
3. **Bootstrap `row`/`col-6` inside `<setting>`** - gets overridden by settings CSS
4. **`<block>` with custom grid** - block has its own layout constraints

### Standard settings pattern (single items)

For standard label-on-left, content-on-right settings, use the normal pattern:

```xml
<block title="Section">
    <setting string="Label" help="Tooltip text">
        <field name="field_name"/>
    </setting>
</block>
```

## OWL Frontend (Odoo 17+)

Custom list view buttons require JavaScript. Pattern:

1. **Controller** (`static/src/js/my_list_controller.js`):
```javascript
/** @odoo-module */
import { ListController } from "@web/views/list/list_controller";
import { listView } from "@web/views/list/list_view";
import { registry } from "@web/core/registry";

export class MyListController extends ListController {
    onCustomAction() {
        this.actionService.doAction({ type: "ir.actions.act_url", url: "/my/url" });
    }
}

export const myListView = { ...listView, Controller: MyListController, buttonTemplate: "my_module.MyListButtons" };
registry.category("views").add("my_list", myListView);
```

2. **Template** (`static/src/xml/my_list_view.xml`):
```xml
<t t-name="my_module.MyListButtons">
    <button class="btn btn-secondary" t-on-click="() => this.onCustomAction()">Button</button>
</t>
```

3. **Manifest**: Add to `web.assets_backend`
4. **View**: Use `js_class="my_list"`

## Context Management

After every `/compact`, update the **Lessons Learned** section below with new insights from the session (gotchas, errors, solutions). This ensures continuity across context compactions.

## Lessons Learned

### A copy shows production, not its own absence (19.0.52.0.0)

- **Archiving at neutralization hid the thing a tester came to see.**
  `neutralize.sql` archived every mailbox and account, so staging's
  Settings said "Set Up" on a database production had set up long ago,
  and every mailbox read red for a sign-in the copy was never going to
  have. The credentials are what must not survive; the configuration is
  what the copy is for. Drop the tokens, keep the rows, and let each
  screen ask `database_is_copy` before it counts a missing sign-in.

### A setting in its row, and the name it was read without (19.0.49.0.0)

- **An `invisible="1"` many2one is read without its display name.** The
  rows widget draws Odoo's own field in a row (`control` + `field`), and the
  view declares that field so the record carries it. Declared invisible, the
  Owner level read "Unnamed" for a mailbox the page beside it called
  Administrator. Hide it with `class="d-none"`; `tests/
  test_personal_notification_mailbox.py` reads the class and
  `tools/ui_check.py` fails on "Unnamed".
- **An orm call's action is not a button's.** `action_open_row` returns the
  action through `orm.call`, so nobody turns its `help` into markup and the
  Mail Log's empty page showed `<p>` as text. The widget does it, once.
- **An onchange record is a NewId with an origin.** A compute that asked
  `isinstance(record.id, int)` to tell a new mailbox from a saved one showed
  a saved mailbox as new on every onchange. `record._origin.id` is the
  question.

### The row that keeps a copy quiet also hides its catcher (19.0.45.0.0)

- **Odoo's neutralization beats the host's catcher.** Base's `neutralize.sql`
  inserts an active server on host `invalid`, and an active row wins over
  odoo.conf, so Cloudpepper's `smtp_port = 1025` (MailHog) was never asked
  and every staging mail failed unseen. Under the copy-send context key that
  row steps aside when odoo.conf names a catcher, and Odoo's own fallback to
  odoo.conf does the rest (`models/ir_mail_server.py`). No model, no field:
  one decision in the server choice.
- **A catcher is told from a relay by the login.** odoo.conf on a copy may be
  production's own; a port of its own and no `smtp_user` is the shape of
  MailHog and Mailpit, and not of a relay that delivers to the world.
- **Test the socket, not the session.** `let_smtp_send` stands in for
  `_connect__` and `send_email`, so it could see neither which host Odoo
  opens nor that `_prepare_email_message__` rewrites the From to the
  session's `smtp_from` (the record's From) after our builder set the
  mailbox. Every copy test was green on a From no catcher ever showed. The
  catcher tests patch `smtplib.SMTP` in base's module and let Odoo choose,
  open and prepare.

### A check that hides behind the switch it is meant to precede (19.0.45.0.0)

- **The hourly access check lived inside the sync loop**, so it asked only
  about mailboxes whose sync was on. A team mailbox is named in Odoo before
  its sync goes on, which made it the one mailbox nobody had seen exist:
  `administratie@` at Juffermans had no access row after weeks.
  `_verify_unsynced_mailboxes` reaches the rest, once an hour each.
- **A positive answer stored as "unknown" reads as no answer.** Without the
  inspection scope the inbox probe still answered 200, and the form said
  "Kind: Not checked yet" on a mailbox checked that hour. A 200 proves a
  mailbox exists; `mailbox` says that and nothing more, and never overwrites
  a `shared` a wider grant found. Say what the evidence proves, not what it
  fails to prove.
- **Research a scope-free call before asking for a scope.** getMailTips
  needs only `Mail.Read` but tells a list from a recipient, never shared
  from user; the research is in `docs/research/provider-probes.md`.

### A trust question is not a feature (19.0.44.2.0)

- **"How do we trust the sync before it goes on" got a Test Run**: a button,
  a run kind, a model and a page, 354 lines, built and closed unmerged (#497).
  The question was "what happens to a mail that comes in, and one I send".
  A sentence per step on the page that already exists answers that; the ramp
  of sync levels and the Mail Log are the proof. Before proposing a mechanism,
  write down the user's question in their words and try the smallest screen
  change first; state a proposal's size (files, lines, models) so a yes is
  informed. Vault: `_meta/AI agents design the step before they build a feature`.
- **Copy a reference product's principle, not its biggest part.** Connector
  Pro has no Check button: its check runs by itself and a preview sits in the
  row you configure.
- **Check at Save, behind the form's context.** `_verify_access` asked the
  provider only at sign-in, at Run Now and hourly, so a new team mailbox read
  "nothing wrong" until the hour came round. The Mailboxes action now carries
  `pan_mail_verify_on_save`; a create without it (the cron, the callback, the
  suite's fixtures) asks nothing, which keeps every test off the network.

### A component green in the suite and blank on 20 (19.0.34.1.1)

- **The seam has to be a check, or the next component steps off it.** The
  up-and-running line (#400) shipped `static props`, `useState` from
  `@odoo/owl` and a template reading `state.open`: the Owl 2 way, the way
  every Odoo example is written. 1422 tests green on 18, 19 and 20; on 20
  the widget drew nothing, on 18 the checklist had no dots. Only the
  browser saw it, and only on the series branches' port.
  `tools/check_owl_seam.py` now fails the lint job on any of the three,
  and it reads the overlays too. A rule that lives in a comment in
  `compat/owl.js` is read once; a rule in `tools/ci.sh lint` is read on
  every push.
- **A settings compute with no `@api.depends` is empty on 18.** Same trap
  as `_compute_is_copy` (19.0.34.0.0), one release later, on
  `_compute_step_dots`: 18's first onchange computes only what depends on
  a field that had a default. `tests/test_up_and_running.py` sends that
  onchange now, the way `tests/test_copy.py` does.
- **A port is the first browser run on a series.** The series job runs
  the suite on 18 and 20 from every push to main; the browser checks run
  there only on 19. `tools/ui_local.sh --series=` before pushing a series
  branch is what caught both.

### A folder with a manifest is a module to every host (19.0.33.2.2)

- **Odoo.sh offered our CI addons in a customer's Apps.** It puts every folder
  of a submodule that holds a module on the addons path, so
  `tools/ci_addons/` came along with the module, and `pan_mail_pro_ci_platform`
  (which answers the pairing start in place of the platform) was one click
  from installed. Nothing in the repository looked wrong, because every run
  here put that folder on the path on purpose. In the repository the manifest
  is `__manifest__.ci`; `tools/ci_addons_stage.sh` copies the addons out and
  renames it, and `tools/ci_lint.sh` fails on any other `__manifest__.py`.
  The check reads the files, not a list of known folders, so the next helper
  addon cannot repeat it.

### A copy connects, and its answer keeps it a copy (19.0.33.2.0)

- **A gate that is the module's off switch needed one exception, and it is
  a function, not a flag.** The Pantalytics key and the device token are
  Fernet like every credential, so `decrypt_value` refused them on a copy
  and a copy could never pair. An `on_copy=True` keyword would be one
  argument away from reading a refresh token on staging.
  `decrypt_link_secret` is its own name, and `tests/test_staging.py` fails
  when anything but the license calls it (it greps for the call, not the
  name: a docstring that mentions it is not a caller).
- **What the platform answers is a second way to be a copy.** A staging
  entitlement is unbilled, so it must not send through a provider on a
  database whose host forgot to neutralize it. `database_is_copy` reads the
  verified `entitlement_json` with SQL: every decryption and every page load
  asks, the ORM would load the whole row, and a database from before the
  link has no table, so the query asks `to_regclass` first.
- **Report what you see, act on what you are told.** The `staging` the
  module sends is the neutralization flag; the copy behaviour also follows
  the answer. Sending `database_is_copy` would echo the platform's own
  staging back to it, and a database once answered as staging would stay
  staging after the platform moved it.
- **A new key goes out only where it means something.** Production's start
  call and heartbeat carry no `staging` at all, not `false`: what a
  production sends is byte for byte what it sent before, whatever the
  platform deployed.
- **The cron's early return was in front of the license's retries.** The
  fetch cron stopped on a copy before `_retry_if_stuck`; harmless while a
  copy could not connect, and a lapsed staging answer forever once it could.
  The copy check sits after the three license calls now.
- **Whether a copy keeps production's `database.uuid` depends on how it was
  made**, and no host says. Odoo's own duplicate and a restore marked as a
  copy mint a new one (`ir.config_parameter.init(force=True)`);
  `odoo-bin neutralize` on a dump restored as is keeps it. Cloudpepper's log
  and API do not show it, and PostHog had no `wrong_database` refusal for
  either app in three weeks. The module handles both: a new uuid is
  `wrong_database` and Connect again, the same uuid is a heartbeat that
  says `staging`.

### A button that sends you to another button (19.0.33.1.2)

- **The gate's Connect opened Settings, and Settings had its own Connect.**
  The click worked, and the screen it landed on said "Not connected" under a
  second button with the same words: it read as a click that failed. A
  button does what it says on the screen it is on, or it says where it goes.
  The gate starts the pairing itself now (`action_connect_open`, the same
  call Settings' button makes) and opens the approval page in this tab.
- **Read the other side before planning a fallback.** The plan had a poll
  loop for "if the platform cannot send the browser back yet". It already
  did: `link_page.approve` 303s to `RETURN_PATHS['mail_pro']` on the host
  the Odoo gave, and that route already collected the key. What was missing
  was one session key saying where Connect was pressed, the same shape as
  #370's Microsoft way back. No platform change, no timer.
- **A path the platform fixes is a place the session remembers.** The
  return URL is scheme, host and one fixed path, so nothing the Odoo puts in
  the start call survives the trip. `CONNECT_BACK_KEY` holds the screen,
  `_safe_back` checks it on the way out, and it is popped, so a second visit
  to the return route lands on Settings again.
- **A new pairing is not the fix for every closed gate.** The gate shows on
  any instance whose answer is not yes, including a workspace with no plan.
  Connect there would pair again and get the same no; `inbox_gate()` says
  `pairs: false` and the button opens Settings, which names the fix.
- **The server half of a browser flow needs its own stand-in.** `page.route`
  stands in the approval page; the pairing start is a call from the Odoo
  server, which no browser route sees. `tools/ci_addons/pan_mail_pro_ci_platform`
  answers it while `pan_mail_pro_ci.platform_stub` is set and refuses every
  other platform call meanwhile, so nothing from the check reaches a real
  server.
- **A TestCase imported by name runs twice.** The loader collects every
  TestCase on a test module, imported ones included. Borrow helpers through
  the module (`test_license.TestLicense.server`), not `from ... import
  TestLicense`.

### A shortcut is a second route, and it gets the second-best test (19.0.33.1.1)

- **The checklist reports; the row opens the page that acts.** "Use
  Microsoft 365" and "Add <domain>" on the overview were one-click
  shortcuts beside an arrow to the same step, and both were wrong on the
  first real database (Odoo.sh, 3 Nov): one ended on a provider form with
  nothing to press once its dialog was closed, the other offered the
  database's own `*.odoo.com` host as the company's mail domain. Nobody had
  walked them because the arrow was the tested route. One route, and
  `tools/ui_check.py`'s `rows_only_report` fails on any button or link
  beside an arrow. A whole-row hit area is the chevron's `::after`, so
  Playwright's `click()` on the name refuses ("intercepts pointer events");
  click by mouse at the point, which is what a person does.
- **Make the record before opening its form.** An arrow onto `/new`
  shows an unsaved record's icons and asks "did this save?". A row with one
  sensible default is created and saved by the method the arrow calls.

### A copy shows mail and sends none (19.0.33.1.0)

- **Check what is already there before building what the issue asks for.**
  #379 read as "a copy cannot show outgoing mail", and #338 had been handing
  a copy's mail to Odoo's SMTP since 19.0.30.1.0. What was missing was the
  route: the catcher showed Odoo's From, so a test on staging could not tell
  which mailbox would have sent. The gap was one decision, not a feature.
- **Route on a copy the way production routes, minus only what a copy cannot
  have.** `_resolve_route(on_copy=True)` is the same ladder with archived
  mailboxes allowed and no account looked for. A copy that sends a mail
  production would refuse tests nothing, so the refusals and their
  sentences stay.
- **`email_from` on a `mail.mail` is the `mail.message`'s.** `_inherits`
  delegates it, and a notification shares its message with the person who
  wrote it, so writing the copy's From there would rewrite the chatter for
  every recipient. Odoo's `_send` reads the From off the record and every
  other value off `_prepare_outgoing_list`'s dicts; the From travels as a
  header and `ir.mail_server._build_email__` puts it in place.
- **`EmailMessage` refuses a second From.** `msg['From'] = x` on a message
  that has one raises "There may be at most 1 From headers", so a From in
  Odoo's `headers` dict is not an override, it is a crash at send.
- **A copy that may read is a copy that may write.** One grant reads, marks
  read, moves and sends on every provider. The only promise that holds is no
  usable credential, which three layers already make true; the test puts the
  credentials back and watches every transport instead of trusting their
  absence.

### The module ships alone (19.0.33.0.5)

- **Odoo.sh tests what it deployed, and the store deploys one folder.**
  "Deploy on Odoo.sh" copies `pan_mail_pro/` into a fresh project and runs
  `--test-enable` there. Six tests opened `../ARCHITECTURE.md`, four
  `../tools/rename_to_mail_pro.sql`, and the build stopped at five
  FileNotFoundErrors. Every run here had the repository around the module,
  so none of them could see it. A check on the repository's files is
  `tools/ci_lint.sh`'s; one that needs a database goes through
  `tests/common.py`'s `repo_file`, which skips without the repository and
  fails where `PAN_TEST_REPO_REQUIRED` says it is there, so CI cannot go
  green on a check it quietly stopped running.
- **A symlinked module is not a module-only checkout.** `Path(__file__)
  .resolve()` follows the link back into the repository, so a test that
  climbs out of the module passes. `tools/ci_odoo.sh --mode=module-only`
  copies the folder.
- **`get_session_info` is a read-only request in 19.0.** The Help improve
  pseudonym minted the encryption key there, and every fresh database
  logged `cannot execute INSERT in a read-only transaction` before Odoo
  retried on a read/write cursor. It worked, and it read as broken to
  anyone who opens the log. A read never mints the key now
  (`generate=False`): a link that can say yes to improving was connected,
  and connecting encrypts the device token, so the key is already there.
  No hook, no migration, no state for an env-var key to disagree with.
- **An ERROR in the log is not in the summary.** The retry made the test
  pass, so the summary said 0 errors. `tools/ci_assert_tests.sh` now fails
  on `bad query` and `ReadOnlySqlTransaction`; the two tests that run a bad
  query on purpose catch it with `assertLogs('odoo.sql_db', 'ERROR')`.

### An Odoo session is not a person (19.0.30.0.0)

- **"Only the owner may read it" was checked against `env.user`, and
  `env.user` is whoever holds a session as the owner.** Cloudpepper's "log
  in as" opens one, and so does an administrator who resets the password.
  Ownership was the right rule and the wrong proof. The live read now also
  wants the provider's word, per session: a sign-in round compared on the
  stable id, or an IMAP login with a typed password.
- **Put the proof where an ACL cannot reach it.** The first draft was a
  `pan.mail.device` table with hashed tokens and a revoke screen. A table is
  a row an administrator with Technical mode can make, after widening the
  ACL they also administer. `request.session` is a file in the filestore,
  Odoo's own `check_identity` keeps its proof there too, and a fresh session
  is exactly what every impersonation is. No model, no cookie, no screen.
- **Do not detect the impersonation; it is invisible from inside Odoo** and
  host-specific, and it misses the reset password. Require the thing an
  impersonator does not have.
- **Compare on the id, not the address.** `provider_user_id` was already
  stored at consent for the identity tests; an address can be reassigned in
  a directory, an object id cannot. The address is the fallback for a grant
  that predates the id, and the test says so.
- **A test that proves "refused without a request" has to run without one.**
  `TransactionCase` has no request, which is the right answer for the gate
  and the wrong one for every existing live test. `tests/common.py`'s
  `proven_session` pushes a request with just a session onto
  `odoo.http._request_stack`; it is the one thing the gate reads.
- **The browser check cannot do OAuth, and should not pretend to.** It
  asserts the fresh session is asked and makes no live read, that the button
  reaches Microsoft with `login_hint` and `prompt=none` (stood in for at the
  network), and then stands the proof in at the browser for the checks that
  need a live folder. The server's refusal is the test file's.

### Docker
- **`data_dir` must match volume mount**: `data_dir = /var/lib/odoo` in odoo.conf must match `odoo-data:/var/lib/odoo` in docker-compose.yml. Mismatch = filestore lost on restart.
- **Stale asset attachments after volume reset**: If assets 404, run: `docker-compose exec -T db psql -U odoo -d test_db -c "DELETE FROM ir_attachment WHERE url LIKE '/web/assets/%';"` then restart. Odoo regenerates them.
- **`--dev=reload` crashes on macOS Docker**: watchdog inotify doesn't work reliably in Docker on macOS. Use `dev_mode = xml` only in odoo.conf.
- **Don't duplicate dev_mode**: Set `dev_mode` in odoo.conf only, not also `--dev=all` in docker-compose command.
- **`.dockerignore` at build context root**: Build context is `../../` (GitHub parent). Without `.dockerignore`, all repos are sent to Docker daemon. Add `*` + `!odoo-enterprise/`.
- **`addons_path` needs 3 entries**: `/opt/odoo/odoo-enterprise` (enterprise addons like account), `/opt/odoo/odoo-enterprise/odoo/addons` (core addons like base, web), `/mnt/extra-addons` (custom addons).
- **Never `docker-compose down -v`**: The `-v` flag deletes volumes including filestore. Use `docker-compose down` without `-v`.

### OAuth / Graph API
- **OAuth tokens only contain requested scopes**: Adding permissions in Azure Portal is not enough - the scopes must also be listed in the authorization URL in `providers/microsoft/graph_client.py`. Users need to re-authenticate after scope changes.
- **Google only hands back a refresh token with `access_type=offline` + `prompt=consent`**: without both, a re-authorizing user gets an access token only and the account silently stops working an hour later. Google also omits the refresh token on *refresh*, so never overwrite a stored one with an empty value.

### Settings UI
- **A settings page that shows every provider at once reads as broken in every direction.** Azure asks for a tenant, Google does not; side by side, each form looks like it is missing fields the other has. Ask "where is your mail?" first and show one provider's steps.
- **Odoo 19's default selection widget is already a searchable dropdown.** `web.SelectionField` renders a `SelectMenu` with `searchable="!isBottomSheet"`, so a plain `<field name="x"/>` on a Selection gives the search box for free - no custom OWL widget, no `widget=` attribute.
- **`res.config.settings.get_values()` runs *after* `default_get()` read the config parameters**, and the base implementation returns `{}`. So `if not res.get(field)` is always true there and silently clobbers a stored value; check the `ir.config_parameter` itself before filling a gap.

### Migrations
- **A new field with a default is a full-table UPDATE during `-u`, and the crons are still running.** On 26-11-2026 the fill of `pan_mail_mailbox.sync_enabled` met the fetch cron's write, PostgreSQL refused it (repeatable read), the upgrade rolled back and Cloudpepper restarted on the new code: five hours of `column does not exist` at Juffermans. A pre-migrate that calls `upgrade.add_column` makes the column without touching a row and Odoo skips the fill; `tools/ci_upgrade_columns.py` enforces it and `tests/test_upgrade_columns.py` replays the race on two connections.
- **A migration folder below the installed version never runs.** Odoo only runs scripts whose version is *higher* than what is installed. A long-lived branch that pins `migrations/19.0.1.2.0/` while mainline moves to 19.0.2.0.1 ships a migration that is dead on arrival - and silently so, because nothing errors. When merging a branch forward, re-check the migration folder name against the new manifest version, not the old one.
- **Copy Fernet ciphertext, never decrypt and re-encrypt.** Same key, same DB: moving the encrypted string is lossless and cannot fail halfway. A decrypt/re-encrypt cycle produces garbage you only discover at the next send.

### IMAP / SMTP
- **A provider without OAuth is the test of whether the contract is really provider-neutral.** Every place that asked "does this account have a refresh token" was an OAuth assumption wearing a neutral name. `account_is_connected()` moved that answer into the client, and `mail.mail` stopped gating sends on an access token an IMAP account will never have.
- **An IMAP UID is not a message id.** It is folder-scoped and dies with `UIDVALIDITY`. Store `folder:uidvalidity:uid` and refuse the fetch when the server renumbered — a bare UID silently fetches a *different* message.
- **`SEARCH SINCE` is date-granular and evaluated in the server's timezone.** Ask a day wide and narrow it in Python; the processor dedups on Message-ID, so overlap costs nothing and a too-narrow window loses mail.
- **Take the OLDEST N of a backlog, not the newest.** The cursor advances to the last message of the batch, so fetching the newest N steps over everything older and never comes back for it.
- **SMTP files nothing in Sent.** Graph and Gmail do it for you; here the client APPENDs the copy itself, best-effort — the mail is already delivered, so a failed copy must not be reported as a failed send.
- **`imaplib.Internaldate2tuple` returns *local* time and `%b` is locale-dependent.** Parse INTERNALDATE with an explicit month table into naive UTC, which is what the sync cursor compares against.

### Provider neutrality
- **A provider-aware *dropdown* is not a provider-aware *feature*.** Phase 3 made the mailbox owner domain accept Google-connected users, which made Gmail look supported. Every behavioural check underneath still asked `x_microsoft_oauth_connected`, so a Gmail mailbox listed a valid owner and then reported `error`, never synced, and fell back to the notification mailbox on send. Grep the *checks*, not just the fields.
- **"Is this user connected" is the wrong question. "Does this mailbox have usable credentials" is the right one.** The first hardcodes a provider; the second is `mailbox._has_working_credentials()`, which asks the client. It is also the only phrasing that works for a Gmail shared mailbox, which has credentials but no owner at all.
- **A stored compute cannot depend on a searched relation.** `x_incoming_enabled` tracked `x_owner_user_id.x_pan_mail_account_ids.connected`, but a service account is found by address, so authorizing one later never retriggered it. It was patched from the write side (`pan.mail.account.create/write` recomputing the mailboxes holding that address) and then deleted in 19.0.5.0.0: the cron asks `_has_working_credentials()` at the moment it needs the answer, which is always right and needs no machinery at all. **A cache whose invalidation you have to hand-write is usually not worth having.**
- **A cron filtered on `x_owner_user_id != False` silently excluded every shared mailbox that has no owner** — which on Gmail and IMAP is all of them. Filter on usable credentials (`_has_working_credentials()`), which is the question the filter meant to ask.

### CI
- **A passing suite is not the same as a suite that ran.** `0 failed, 0 error(s) of 0 tests` is green. So is a run where nine tests skipped themselves because an optional module was absent. Both mean "we verified nothing" and both looked identical to "everything passed" until the assert step started reading the count and printing the skips.
- **What CI never runs is where the bugs live.** `migrations/` was excluded from ruff *and* never executed by CI, because CI only ever installed fresh. Two blind spots stacked on the one directory that only ever runs on a customer's database, unattended.
- **Test the provider you ship, not just the one you just wrote.** The Gmail client had 36 tests including the whole token lifecycle; the Graph client — 1100 lines, in production at every customer — had none for refresh, rotation or revocation. New code attracts tests; the code that already works quietly stops earning them.

### Testing against a real server
- **A fake proves the call, not the protocol.** `test_imap_provider.py` fakes
  imaplib and smtplib, which proves the client makes the right calls and cannot
  prove a server accepts them. GreenMail caught three things the fake never
  would: the login is the local part rather than the address, the server
  advertises no `\Sent` special-use flag so the fallback is what actually runs,
  and `Sent` does not exist until something creates it.
- **A test that polls beats a test that sleeps.** SMTP delivery is asynchronous
  on every server. A bare fetch after the send is the classic test that passes
  on a laptop and fails on a loaded runner.
- **Skip on a missing environment, do not fail.** The live class is gated on
  `PAN_TEST_IMAP_HOST`, so it runs where the container exists and is invisible
  where it does not — and `tools/ci_assert_tests.sh` still prints the skip, so
  it cannot go quiet unnoticed.

### Fail-open configuration
- **An empty setting must not mean "no restriction" when the restriction is the safety.** `_is_internal_domain` returned False when no domain was configured, so the databases that never set it up were exactly the ones that filtered nothing. The bug is invisible from the code — it reads like a normal guard clause — and only shows up as confidential mail appearing in Odoo. Ask what an unanswered question resolves to.
- **Gate the configuration, not just the runtime.** Blocking the sync run tells you *after* someone tried; blocking the save tells you before. Both are needed: the constraint stops the mistake being made, the runtime check stops it being un-made later by emptying the list.
- **Don't infer a security setting from a field that means something else.** `mail.alias.domain` is Odoo's *inbound* alias domain, auto-created at install and not necessarily the company's sending domains. Reusing it made the filter look configured when it was not.

### Onboarding order
- **Check mainline before building a picker.** This branch grew its own `x_setup_provider` while `19.0` merged a `x_mail_provider` reading `PROVIDER_SELECTION` from the registry. Both stored the same config parameter, so the merge produced two pickers over one value — and mine hardcoded outlook/gmail and would have silently omitted the IMAP provider that landed in between. The registry-driven one won; the checklist steps that are *not* about the provider (domains, notification mailbox, users) were ported on top and read `x_provider_credentials_set` / `x_provider_connected` instead of asking per provider.
- **A module that takes over a channel must not take it over before it can serve it.** The install hook disabled every SMTP server, but Mail Pro cannot send until an app registration, an OAuth grant and a notification mailbox exist — and the admin needs to email their users to get the OAuth grants. Take over at the moment you can actually deliver (first mailbox created), not at install.
- **Cancelling mail during setup destroys the evidence and the mail.** Internal notifications in the not-configured-yet window are queued with a readable `failure_reason` instead; the mail queue delivers them once setup finishes. Cancel only what you would never be able to send.

### Merging long-lived branches
- **Two branches solving the same problem is a design decision, not a merge conflict.** `19.0` and `refactor/provider-abstraction` both built a provider abstraction. Git merged them into a codebase with *both*, which compiles and is wrong. Pick one contract deliberately, migrate the other onto it, and delete the loser - do not let `git merge`'s "keep both" default make the architectural choice.
- **Prefer the abstraction the mainline already proved.** `mail.provider.client` won because Microsoft was already fully migrated onto it with tests and green CI, and because it is one layer (the client *is* the implementation) rather than two. The refactor's `pan.mail.provider.*` adapters only renamed dict keys.
- **Losing a branch's abstraction is not losing its substance.** `pan.mail.account`, the token migration, the `pan_mail_fetcher` rename and the whole Gmail client all survived - they were ported onto the winning contract, not discarded with the adapter layer.
- **A rename plus an edit on the same file is the merge's real trap.** `microsoft_incoming_mail.py -> pan_mail_fetcher.py` on one side, savepoint isolation added on the other. Git resolves the rename but the content conflicts read as pure noise; take the edited side's content wholesale at the renamed path instead of hand-merging hunk by hunk.
- **Unify selection *values* across models that name the same thing.** The mailbox shipped `x_provider='outlook'` while the branch used `provider='microsoft'`. Both now read `PROVIDER_SELECTION` from the registry, so an account and its mailbox cannot disagree - and no data migration was needed, because the shipped value won.

### Removing a feature (19.0.7.0.0)
- **A well-shaped seam with no caller is still dead code.** The AI seam was
  built right: a contract, a registry, a null backend that is a real
  implementation, a CI grep on the vendor import. It had exactly one caller,
  the triage queue's classification cron. Removing the queue removed the
  feature; the seam just took a release to notice. Count the callers before
  admiring the shape.
- **A queue nobody works is a copy of the data with none of the protection.**
  `pan.mail.item` held somebody's correspondence outside every document ACL, so
  it needed a rule of its own and could only ever be shown to mailbox managers.
  The refusal it existed to make reversible is reversible anyway, by widening
  the mailbox's sync mode, which re-reads the mail from the provider.
- **An app tile is a promise about how often a screen is opened.** The module
  had a "Communication" application on the home screen holding one read-only
  lens and a queue. Both are diagnostics. They are back under Settings →
  Technical → Email, next to the rest of the module.
- **Keep the grep after you delete the thing it guarded.** `anthropic` is now
  banned from the whole module rather than confined to `models/ai/`. A removal
  that leaves no check behind is a removal that comes back.

### Triage and correcting a match (19.0.12.0.0)
- **A `mail.message` with no `model` is visible to its author and almost nobody
  else.** Odoo's `mail.message._search` filters every row down to "you wrote
  it, you are a recipient, or you can read its document", and a message with
  no document has none of those for anyone else — not even an administrator,
  because the check is a rule the ORM applies rather than an ACL `sudo` would
  lift. The Inbox's "Linked to nothing" folder is therefore empty for everybody
  but the sender, which is invisible from the code and from every Python test
  that reads as the author. The real fallback state is `model = 'res.partner'`,
  the "On a contact only" folder, and that is the one triage works from.
- **Ask what a rule is worth before making it cheap.** `record_reference` earns
  its place above the guesses by *refusing*: the moment a subject names two
  documents, every hit drops below the routing threshold. A rule that always
  answers is a guess wearing a lookup's confidence.
- **A suggestion belongs where the mail is read, not in the audit table.**
  Settings → Technical is where you go to ask why; the screen where mail is
  read is where it gets fixed. The queue removed in 19.0.7.0.0 was the same
  mistake in another shape.
- **The correction is the feature, not the model.** Linking a conversation by
  hand writes a `pan.mail.thread.link`, so the rest of that conversation
  matches at rule 3 from then on — exactly, for free. That is the only part of
  triage that compounds, and it needs no AI at all.
- **"Filed on" was the one place the vocabulary drifted.** The mailbox list already
  said "Linked to nothing" and the report is called link coverage; the chip
  row said "Filed on" and the method was `refile`. One idea, two words, and
  the technical one had reached the screen. It is **linked** now, in the copy
  and in the code.
- **`--` is illegal inside an XML comment**, and Odoo's own loader will not
  tell you which file: `tools/ci_lint.sh`'s XML check does, in a second.

### A scope in the request is a change at every customer (19.0.28.1.0)

- **Adding a delegated scope to the consent request is not free, even when
  Microsoft says it needs no admin consent.** Most business tenants turn
  user consent off, so a scope the app registration does not carry turns
  every connect into a *needs admin approval* screen: a per-customer Azure
  change, admin consent again, and every user reconnecting. 19.0.28.0.0
  asked for `MailboxSettings.Read` and `User.ReadBasic.All` by default and
  wrote "Reconnect" on every mailbox of every upgraded database. They are
  behind `pan_mail_pro.graph_inspect_scopes` now, and the rungs that need
  them are silent without it. The rung that catches the Emovr case (can
  the sign-in read the mailbox) and the send outcomes need nothing a
  sending grant lacks, which is the test for whether a scope is worth its
  rollout: what does the check lose without it?

### A setup the module can verify (19.0.28.0.0)

- **"Find out at the send" is the customer finding out.** The module refused
  to probe a sign-in's rights on a mailbox because Graph cannot list Send As,
  and a check button was built and removed in one release on that argument.
  At Emovr seventeen quotations failed on a missing Full Access while every
  mailbox read healthy, for six months. Full Access *is* probeable (one GET
  on the inbox), Send As is learned from the first real send, and a table
  that remembers either is worth more than a philosophy about what cannot be
  known. The plan is `docs/plans/verified-setup.md`.
- **A 404 is not always "not found".** Exchange answers a draft in a mailbox
  the sign-in may not open with `ErrorItemNotFound`, "The specified object
  was not found in the store": the same missing right `ErrorAccessDenied`
  names, phrased by the store. It was not in `_DELEGATION_ERRORS`, so the raw
  Graph line reached `failure_reason` and sent the admin looking for a
  missing mailbox. Every cell of the probe matrix carries its status
  (documented, observed, unverified) in `docs/research/provider-probes.md`,
  because a ladder built on a guessed code is the same bug with better
  wording.
- **An unanswered question is `unknown`, never a guess.** Microsoft cannot
  say whether a sign-in may send as an address without a send, and an SMTP
  server's 250 to MAIL FROM proves nothing. The access row says `unknown`
  until a delivered mail or a refusal says otherwise, and the check never
  overwrites a `yes` a real send wrote with an `unknown` it found.
- **A probe that needs a scope the grant lacks is not made.** A 403 for want
  of consent cannot be told from one of rights, so the check reads
  `granted_scopes` first and the row says "reconnect" when the permission
  is not there. An older grant answers the question that matters (can it
  read) and is asked to reconnect for the one that explains it.
- **The dot waits; the phase does not.** Step 4 turns green only once the
  owner's sign-in has been seen to read and send from the notification
  mailbox. The phase (`is_ready`) keeps reading the credentials, because a
  phase that waited for a probe and a send would stop every existing
  database's sync at the upgrade until both had happened.
- **Two words for one address.** `mailbox_type` is Odoo's policy (who may
  send, with whose token); `address_kind` is the provider's fact (what is
  there). A `user` kind on a `shared` type is the Emovr shape, and it is a
  warning naming both ways out, not an error: Daniëlle, connected as the
  address itself, sends fine from it while Robert cannot.
- **A recordset is falsy when empty, and an AbstractModel recordset is
  always empty.** `client = self._get_client()`, then `if client and
  client.supports_shared_mailbox` skipped every rung that needed the
  receiving sign-in, on every mailbox, and six health tests read healthy
  where the table said no. The connect route fell into the same hole in
  19.0.6 (its comment is still there). Test a client with `is not None`.
- **A probe retries into a hang.** Odoo's test runner blocks external HTTP
  with a `ConnectionError` subclass, which `http_utils.request_with_retry`
  backs off on three times; the consent callback's access check then held
  the HttpCase past its timeout. A probe that runs inside a request is one
  `requests.get`, no retry loop: the cron asks again within the hour.
- **The suite runs without Docker in a cloud session.** PostgreSQL 16 is on
  the image (`pg_createcluster 16 main && pg_ctlcluster 16 main start`, a
  superuser role `odoo`), `git clone --depth 1 --branch 19.0 odoo/odoo`,
  the requirements installed unpinned one by one (skip `rl-renderPM`,
  `pypiwin32`, `python-ldap`; `num2words` with `--no-deps`), then
  `odoo-bin -d x --addons-path=odoo-src/addons,<parent of the module> -i
  pan_mail_pro,sale,mass_mailing --test-enable --test-tags pan_mail_pro
  --stop-after-init`. Twenty minutes to set up, 80 seconds per full run,
  and `odoo-bin shell` for the case the assertion message does not explain.
  CI took eleven minutes per round and said "healthy != warning".
- **The heartbeat takes no key the server does not know.** `access_ok` was
  in the plan and is not in the body: mail-pro-admin refuses an unknown
  field, and a refused heartbeat at every customer is worse than a missing
  boolean. The `access.*` codes ride the error list it already accepts.

### Unlink, New, and a slot that read a getter (19.0.21.0.0)

- **A slot is rendered by the child, later than the parent's `t-if`.** The
  Followers button was the toggle slot of a `Dropdown`, guarded by
  `t-if="recordThread"` on the `Dropdown` and reading `recordThread` again
  inside. The guard runs when the Inbox renders; the slot runs when the
  `Dropdown` renders, after its own `willUpdateProps`, and `linkTo()` had
  emptied the record in between. `Cannot read properties of null (reading
  'selfFollower')`, reported as an Owl lifecycle error because the render
  that failed was the child's. `t-set` the value once and let the slots
  read the variable: a `t-set` is captured with the slot when the parent
  renders, so the child cannot see a value the parent never rendered with.
- **"Unlink" cannot mean nothing.** A `mail.message` with no model is
  readable by its author and nobody else, so unlinking to nothing makes the
  conversation vanish for everyone but the person who did it. The contact is
  where the fetcher lands unmatched mail, and the state the folder, the
  report and the suggestion already call unlinked. So unlink is `link_to`
  with the contact: one row in step one, no new backend, no new state.
- **Turn a control's own button on before building one.** Create was off in
  the picker on the argument that a record invented to hold mail is a
  different decision. For triage it is the same decision: a mail from a new
  customer with no lead is the reason to make the lead. `noCreate: false`
  plus a `context` of defaults, and Odoo's `SelectCreateDialog` already
  hands the saved record to `onSelected`.
- **Measure before adding a shortcut.** Whether a correction mostly stays in
  one kind of record decides whether step one should be skipped, and nobody
  knows. The current kind is the top row, and `conversation_linked` carries
  a `same_model` boolean: a boolean says nothing about the customer's Odoo,
  which is the rule the event's `via` was already written under.

### The record picker is Odoo's (19.0.21.0.0)

- **A picker with one search box is a worse copy of a control the reader
  already knows.** Step two of the link picker was a `name_search` over twelve
  rows: no filters, no columns, no paging, and a search that could not tell
  a company from its contact person. `SelectCreateDialog` is one import and
  five props, and it arrives with the model's own list view, search bar and
  filter menu -- the dialog every many2one on the database already opens.
  Same lesson as the Inbox's search bar: ask what Odoo's control consumes
  before building an imitation of it.
- **A head start is a facet, not a domain.** Passing the correspondent's
  records as `domain` makes it a wall; passing them as `dynamicFilters`
  makes it a chip the reader takes off with one click. Same data, and only
  one of the two keeps the promise that the seeding never has to be escaped.
- **A service call from a destroyed component never answers.** `useService`
  hands a component a protected handle: a call made after the component is
  destroyed throws, and one made just before resolves into a promise that
  never settles. `choose()` closed its own dialog and then awaited
  `link_scope`, so the await hung and Odoo's picker never opened -- no
  error, no log line, two red browser assertions. Fetch what the next
  screen needs before closing this one, and hand a callback that outlives
  the component the service itself (`env.services.orm`), not the handle.
- **The tile a model wears was already computed for the chips.**
  `_model_icon` answered "which app opens this model" for the Linked-to
  chips; step one of the picker asked the same question and had no icon.
  Reuse the answer before resolving it a second way.

### A bar on a phone, and the class it borrowed (19.0.20.2.0)

- **A `display: none` an addon can outrank is not a decision, it is a
  request.** The phone dropped the systray with a rule in our own stylesheet;
  `pan_style_pro` writes `.o_main_navbar { display: flex !important }`, so on
  the instance that runs the theme the phone kept a systray, the search box
  got 55px of a 393px bar, and Odoo's `input-group` put the filter caret on a
  second line out of a 52px bar. What is not rendered cannot be un-hidden:
  the zone is a `t-if` on `panes.state.small` now.
- **Borrowing a class borrows everything written for it.** The zone wears
  `o_main_navbar` to get web's systray styling, which also hands it a theme's
  idea of a *bar*: height, padding, border and shadow, all `!important`. A
  zone inside a 52px bar was 56px tall with a border of its own. What it gives
  back has to be `!important` too, or it is not given back.
- **CI runs the module, not the customer's database.** No theme, no
  `!important`, so the browser check was green on a bar that was broken in
  production. Assert the shape the reader sees -- the search box's width, that
  it fits the bar -- rather than the rule that was supposed to produce it.
- **A flex line that does not wrap takes the squeeze out of the items.** A
  span of text takes it by breaking, so "5 messages" became two lines and
  every row in the conversation list grew one. `white-space: nowrap` on what
  may not break, `min-width: 0` on what may shrink.
- **The production CSS bundle is readable from outside.** `ir.attachment` has
  the `/web/assets/...` url, the file is public, and a real mobile screenshot
  plus that file is enough to find the losing declaration in a static harness
  -- no Odoo, no Docker, no device.
### One control, never on the line (19.0.20.1.0)

- **A control centred on a divider is over two panes, and neither of them is
  empty.** The round fold button sat at `left: 50%` of a 5px strip, so half of
  it covered the conversation list's scrollbar and half the first line of the
  conversation's header: a timestamp behind a circle, a subject starting under
  it, a scrollbar thumb sliding out from underneath. Every assertion passed --
  the button was visible, clickable, correctly labelled and pointed the right
  way. Only a screenshot showed it.
- **Put it inside the pane that stays, and the choice makes itself.** Both
  dividers that carry a button now put it in the conversation, which is the one
  pane that never folds, at the end nearest the pane each folds. So neither
  button can vanish with what it controls, and the two land in one header at
  one height -- alignment that falls out of the rule rather than being measured.
  Only the tablet's column swap, where the conversation itself folds, moves a
  button to its other side.
- **A sticky header inside a scrolling pane still has the pane's scrollbar
  behind it.** `position: sticky` keeps the header drawn; it does not stop the
  scrollbar running the full height of the edge the header shares with the
  divider. A header row above a body that scrolls (`o_mailpro_conversation_list_body`)
  is the version where nothing crosses that boundary.
- **A gutter that is only there when a neighbour is folded is a title that
  jumps.** The `lead` / `trail` padding used to appear with the fold. It is
  kept whenever the button is there at all now, which is whenever the pane row
  has dividers.
- **One shape in five places beats five that are nearly the same.** The
  mailboxes button, the two on the dividers, the phone's way back and its way
  through to the record were four sizes, two radii and three hover rules. One
  `mailpro-control` mixin, two finishes -- flat in a bar or header, raised over
  a pane -- and the vocabulary is enforceable instead of remembered. Same for
  the chevron: the mailbox rows unfolded with a caret while the conversation
  rows beside them used a chevron, one gesture drawn two ways.
- **Borrowing an icon rule borrows its assumptions.** The phone's way through
  to the record read `toggleIcon('odoo_record')`, which is the divider's rule:
  "the record is folded, so the boundary moves left to bring it back". On a
  phone there is no divider and no boundary -- the record arrives over the
  screen from the right -- so it drew a left chevron identical to the back
  chevron at the other end of the same row, two identical arrows doing
  opposite things. Each chevron points at the pane it asks for, and the
  browser check now reads both ends of that row.
- **The `ui-screenshots` artifact is readable from a cloud session.**
  `curl -H "Authorization: Bearer $GITHUB_TOKEN" .../actions/runs/<id>/artifacts`,
  then the same header on `/actions/artifacts/<id>/zip`, unzip, crop with
  Pillow and open the PNG. Without Docker that is the only way to see the
  screen, and it is what caught the two identical chevrons that every
  assertion was happy with.
- **No Docker in a cloud session means no `tools/ci.sh test|ui`.** What still
  runs: `tools/ci.sh lint`, `BASE_REF=origin/main tools/ci_lint.sh`,
  `pip install libsass` + `sass.compile(filename=...)` on the stylesheet, and
  the static assertions of `tests/test_inbox_panes.py` re-run by hand as a
  script. That is enough to keep a bundle from failing to compile; it is not
  enough to see the screen, so the browser job on the PR is the first real
  look.

### All mailboxes (19.0.18.4.0)

- **The unified inbox was a row and a label over a query that already
  existed.** `_base_domain(mailbox_id=None)`, `folder_counts` keyed on mailbox
  `0`, `mailboxKey()` returning `0` for "no mailbox" -- all of it shipped in
  19.0.10 meaning "no mailbox is configured yet". With mailboxes it means all
  of them, and the same key carries the counts and the folds. A feature that
  needs no read path is a feature to check for before designing one.
- **"No mailbox" meant two opposite things, and reusing the key hid it.**
  `_base_domain(mailbox_id=None)` was door 1's question -- one record's mail
  *wherever it arrived*, chatter mail included -- and All mailboxes borrowed
  it. But a row labelled All mailboxes that lists mail no mailbox owns is
  false to its own label, and on a database that used the chatter before Mail
  Pro it buries the real mail. `in_a_mailbox` is the difference, off by
  default so door 1 keeps what it needs. The seeded instance found it: Odoo's
  own "Welcome to Odoo!" on a discuss channel became the conversation the
  Inbox opened on.
- **The reply's sender was the silent half.** The composer defaulted
  `x_send_from_mailbox_id` to the folder's mailbox, which under All mailboxes
  is null: the reply then fell through to `_resolve_route()` and could answer
  from an address the customer never wrote to. Nothing errors, nothing logs.
  The row carries `mailbox_id` now and the reply reads the row, never the
  screen's state -- the mailbox of the *conversation*, not of the folder.
- **A UI check that seeds one mailbox cannot see a bug about two.** Every
  seeded mail was in one mailbox, so All mailboxes rendered identically to the
  mailbox under it and would have passed with the tag code deleted. The seed
  grew a thread in the second mailbox before the assertion was worth writing.
- **The failure landed three steps away from its cause.** Changing where the
  Inbox opens changed which conversation every later step works on, so the
  draft and divider checks went red while the All mailboxes step passed. A
  check that starts from "whatever is selected" inherits every earlier
  decision about what that is.

### A user's own setting over somebody else's model (19.0.18.2.0)

- **An unstored many2one cannot carry a `@api.depends` path.** `res.users
  .x_pan_mail_personal_mailbox_id` is searched, not related, so
  `@api.depends('x_pan_mail_personal_mailbox_id.sync_level')` makes the ORM
  answer "whose value do I invalidate" with
  `res.users.search([('x_pan_mail_personal_mailbox_id', 'in', ids)])` -- and an
  unstored field cannot go in a WHERE clause. Every write to any mailbox then
  raises `Cannot convert ... to SQL because it is not stored`, nowhere near
  the field that caused it. Depend on the unstored field itself (same model,
  no reverse search) and on whatever stored field marks the moment the row
  appears.
- **A user may have one account per provider, so the seeded admin cannot get a
  second address.** A browser check that needs a personal mailbox needs a user
  of its own -- which is the better check anyway: the save only proves the
  inverse's `sudo()` when the person saving is not a mailbox manager.
- **Widening the ACL is not the way to give a user one field.** `base.group_user`
  with write on `pan.mail.mailbox` reaches every shared mailbox too, because the
  record rule that hides personal mailboxes deliberately shows the shared ones.
  One inverse under `sudo()`, guarded by "is this record mine", is the narrow
  version of the same permission.

### Borrowing a control instead of imitating it (19.0.18.0.0)

- **"There is no table behind this screen" is not a reason to build your own
  search.** Every folder, every filter and every typed word in the Inbox was
  already a domain over `mail.message` -- the RPC methods take clauses and
  group what is left. So the seam Odoo's `SearchModel` needs was there the
  whole time, and what was missing was a search *view*, not a table. Ask what
  the component actually consumes (a domain) before concluding it does not fit.
- **An imitation costs more the better it looks.** The hand-built bar was a
  facet, a cross, a debounce, a dropdown, ~150 lines of SCSS and eight browser
  assertions, and it still had one filter at a time, no autocomplete, no date
  filter and no way for a customer to add one. Odoo's own is `<SearchBar/>`
  plus a `<search>` view, and it arrives with all four.
- **`SearchModel` is instantiable on its own.** `new SearchModel(env, {orm,
  view, field, name, dialog, treeProcessor})`, `useSubEnv({searchModel})`,
  `useBus(searchModel, "update", ...)` -- that is the whole mount, and
  `WithSearch` is only needed when the search state has to survive a
  breadcrumb. It wants `env.config`, which a client action has.
- **A filter can carry what a domain cannot.** "Linked to nothing" also means
  "stop grouping", and a domain has no way to say that. `context="{...}"` on
  the `<filter>` reaches the client as `searchModel.context`, so the rule stays
  declared in the view instead of becoming a special case in the read method.

### Reading a mailbox live (19.0.16.0.0)

- **A subset of a mailbox is not something anybody can work in.** The imported
  list is replies plus whatever rung of `sync_level` was chosen, by design, so
  the real mail client stays open next to it. Importing everything is the
  wrong fix -- the fallback home for an unfiled mail is the sender's own
  contact chatter, so it publishes internal mail to every internal user. Read
  the mailbox where it already is and store nothing.
- **"Not even an admin can read it" is only true of what is not in the
  database.** A private model with a record rule is still a table `sudo()`
  reads, and encryption whose key is in the same database protects a stolen
  dump and nothing else. The version with no copy is the only one that keeps
  that promise -- and it is also the one with no sync, no cursor and no second
  custodian of somebody else's correspondence.
- **A Message-ID lives in two places and the index is the wrong one to ask.**
  `_index_message` writes a `pan.mail.message.ref` row only when Odoo's own
  `message_id` differs from the provider's, which on an ordinary import it
  does not. A linked-or-not lookup that reads the index alone reports every
  imported mail as missing -- the whole feature backwards, and green until
  something asserts a real import.
- **Authorising and executing are two questions.** A person reading their own
  mailbox has no right to create a contact, post on a record or write a
  routing log, so filing runs as the system the way the cron does. What makes
  that safe is the ownership check in front of it, not the absence of `sudo`.
- **Every other body on this screen was sanitized on write.** `message_post`
  puts it through the Html field; a body read straight off a provider and
  rendered in an Odoo session did not. One `html_sanitize` before it leaves
  the server, and a test that a `<script>` does not survive.
- **Waiting for a skeleton to *go* is the browser check that passes by
  accident.** Owl has not drawn it when the click returns, so "it is not
  there" is true before it is true again -- and every other DOM condition is
  still true of the folder you just left. Wait on the request
  (`page.expect_response`), then on the render.
- **A user holds one account per provider.** Making a seeded mailbox personal
  with a second account fails a constraint; `mailbox_type` is computed from
  the addresses the owner signed in with *or the one on their user record*,
  and the latter is the seam a fixture has.

### Which pane takes the slack (19.0.15.2.0)

- **The elastic pane is the one whose divider stops doing anything.** Capping
  the conversation at its prose measure and giving the record `flex-grow`
  looks right and breaks the drag: once the capped pane freezes, flexbox
  hands the remainder to the grower, so its size is `total - others - cap`
  whatever basis the drag stored. The number is still written, still restored,
  and nothing reads it. Invert instead -- the pane with a natural ceiling keeps
  the stored width, the pane that reads better wider becomes the leftover.
- **A divider is named after a pane, not after the width it sets.** The record's
  divider now sizes the conversation, so `dragged()` is that mapping and
  everything the splitter reads goes through it -- including `aria-valuemin` /
  `aria-valuemax`. Miss one and `PANES[divider]` is `undefined`: Owl says
  "Cannot read properties of undefined (reading 'min')" with a template line
  number and nothing else, and the whole screen is an error dialog.
- **A ceiling reserves a neighbour's floor, not its width, when that neighbour
  shrinks.** Counting the conversation's full stored width made the list's
  ceiling smaller than the list already was, so the first drag snapped it to
  its minimum before moving.

### Naming the panes (19.0.14.1.0)

- **One idea, two words, and the loaded one reaches the code.** Pane 3 was
  `thread` in the code and "the conversation pane" in every sentence about it,
  while "thread" already meant the matcher's key (`pan.mail.thread.index`, the
  References root, Odoo's own `Thread` store). The pane is `conversation` now
  and the screen's root class is `o_mailpro_inbox`, which is what freed the
  name. Same mistake as "Filed on" vs "linked", one release later.
- **Rename the root before the child that wants its name.** Doing it the other
  way round makes `.o_mailpro_conversation` mean two things for one sed, and
  every rule nested under the old root silently changes scope.
- **A pane name is four strings, not one.** The code key, the CSS class, the
  label and the prose. `tests/test_inbox_panes.py` reads all four and asserts
  they agree, because a vocabulary nobody can run lasts one release.
- **Name a pane after what is in it, not where it sits.** `rail` said "the
  narrow one on the left", which describes the layout and survives no
  redesign; `list` and `record` said too little to tell apart from the things
  they hold. They are `mailbox_list`, `conversation_list`, `conversation` and
  `odoo_record`, and each one now answers "what is in that pane" on its own.
- **A module inside Odoo still has to say Odoo.** This screen puts mail on
  documents, so a bare `record` reads as either side of that sentence. The
  pane is the **Odoo record**; `selectedRecord` and the record chips keep the
  short word, because there the document is the only thing it can mean.
- **The lint job's diff-shape checks only run with `BASE_REF`.** A bare
  `tools/ci.sh lint` passes while CI fails on "changes models/ but no test" --
  run `BASE_REF=origin/main tools/ci_lint.sh` before pushing.

### Small screens (19.0.13.4.0)
- **Odoo compiles SCSS with libsass, and libsass reads `min()` / `max()` as
  Sass's own functions.** `width: min(80%, 20rem)` fails on the mixed units,
  and a stylesheet that fails to compile takes the whole `web.assets_backend`
  CSS bundle down with it: every UI assertion went red at once, including the
  setup checklist's, which the change never touched. Two properties (`width`
  + `max-width`) say the same thing. `pip install libsass` and
  `sass.compile(string=...)` on the file is the ten-second local check.

### Reusing Odoo's own menus (19.0.13.0.0)
- **A dropdown renders in the overlay container, not inside the screen that
  opened it.** Nest its SCSS under the screen's root (`.o_mailpro_inbox`) and not one
  rule applies -- the menu is a sibling of the whole web client by the time it is
  drawn. `menuClass` plus a top-level block is the way.
- **The filter menu was `Dropdown` + `CheckboxItem`**, the same two components
  `web.SearchBarMenu` builds Odoo's own filter menu from. The argument for
  building it was that a full `SearchModel` would not fit, because the Inbox
  reads through `pan.mail.conversation`'s own RPC methods rather than a
  `search_read` over a table, so there was no domain for a facet to become.
  That was wrong, and 19.0.18.0.0 replaced the whole thing with Odoo's own
  `SearchBar` -- see the lesson under *Borrowing a control instead of
  imitating it*.
- **A composer opened in a dialog does not close on Escape when it has a
  draft in it**, so a browser check that presses Escape leaves a modal over
  everything it asserts next. Click the dialog's own close button.
- **The module that defines a model is not the app that shows it.** The
  Linked-to chip resolved its tile from `_original_module`, so a contact wore
  `base`'s icon: a teal cube nobody recognises, and a browser check that only
  asserts "the image loaded" is happy with it. The tile the reader knows is
  the root menu's `web_icon` of the app that opens the model (Contacts for a
  contact, `sale_management` for a sale order, which `sale` itself never is).

### Mounting Odoo's own views inside your own screen (19.0.10.0.0)
- **Bootstrap's display utilities carry `!important`, and Odoo's own markup wears them.** The form renderer is `d-flex flex-nowrap` in its wide layout and the statusbar's button row is `d-flex`; a plain `display: block` / `display: none` from an addon loses both times. The form then renders a chatter with no record above it, and the record's "Convert to Opportunity" stays as the loudest button on a screen whose one job is replying. Both cost a round trip in the browser to find, because nothing errors.
- **A group on a menu is not an access rule, and in 19.0 an action cannot carry one either.** `ir.actions.actions` has no group field, so a client action opens by URL for anyone who knows it, and every `@api.model` method on the model behind it answers `call_kw` from any session. The check belongs in the methods.
- **`limit` arrives over RPC.** A read method that passes the caller's `limit` into a search hands anybody a way to materialise the table. Clamp it where it enters.
- **Odoo 19 renamed `groups_id` to `group_ids`** on the models that still have it, and refuses `default_res_id` on the composer in favour of `default_res_ids`. Both fail loudly, but only in the browser.
- **A form view renders its `<footer>` only inside a dialog.** `FormController` cuts every footer out of the arch, and `web.FormView` draws it under `t-if="env.inDialog"`, portalled into the modal's footer. Mount the composer in a pane and Send, the paperclip and the template selector are simply not there -- no error, no log line. A primary view moves the widgets into the body; the buttons belong to whatever closes, which is the pane.
- **Driving a form from outside it needs the controller, not the DOM.** `View` passes unknown props straight to the controller and `FormController.props` is a strict schema, so there is no prop to hang "give me your record" on. A `js_class` of our own whose controller writes itself into the env is the seam; the arch's own `js_class` wins over the `jsClass` prop, so swapping it is an inherited-view attribute, not a JS argument.
- **A thread index that is unique on (provider, mailbox, thread) maps a thread to one record per mailbox.** A conversation that reaches two records is the cross-mailbox case, and the key that may cross a mailbox is the References root, never the provider's own handle: a Graph `conversationId` means something else in another mailbox.

### Enterprise vs community (19.0.7.7.1)
- **A `components` dict is a snapshot, and the edition you do not run takes it first.** `patch(WebClient, {components: ...})` works on community and white-screens Enterprise: `WebClientEnterprise` spreads `WebClient.components` in its class body, `web_enterprise` is bundled before this module, so the patch lands after the copy and Owl cannot resolve the tag. Bind the class to an instance attribute in a patched `setup()` and use `t-component`, which is read at render time.
- **A white screen with an empty server log is a frontend resolution failure.** Nothing on the Python side can see it, and it is invisible to a suite that only asserts views render.
- **CI runs the community image, so every Enterprise-only path is untested by construction.** The cheapest cover is a static check on the shape that breaks (a component tag in a borrowed template), not a test that needs an edition CI does not have.

### Boundaries (19.0.6.3.0)
- **A passthrough is a decision nobody made.** The contract documented `headers`
  as a faithful copy of the message's headers, so all three clients handed over
  `bcc` from the Sent folder. Nothing read it, so nothing broke — an open door
  with nothing behind it yet. Graph was clean only because
  `internetMessageHeaders` was missing from one `$select`, which a "more
  complete sync" would have quietly reopened.
- **Allow-list in the contract, not a strip call per client.** A strip call
  protects the providers that exist; a list on the seam protects the ones
  nobody has written. `normalize_headers()` is one method, three call sites and
  one test that fails when a new provider forgets it.
- **A field that exists leaks eventually**, through an export, the API, a report
  or a template. So the value never enters, rather than entering and being
  hidden behind a group.
- **Pin what is correct by accident.** The send path has no BCC because
  `mail.mail` has no field for one. That is absence, not a decision, so it now
  has a test: a future "add BCC support" argues with a failing assertion
  instead of landing quietly.

### Nomenclature (19.0.6.0.0)
- **An orphaned xml id on a field drops the column.** `ir.model.data._process_end` unlinks every record whose xml id the module no longer declares, with the uninstall flag set — and `ir.model.fields.unlink` under that flag calls `_drop_column()`. Rename a field in Python alone and the upgrade creates a new field row, orphans the old xml id, and drops the *renamed* column if it still carries the old name. Rename `ir_model_fields.name` and the xml id in pre-migrate, so the ORM finds its field already in place.
- **Renaming in pre-migrate means every older migration runs after the rename.** A database jumping from 19.0.3 to 19.0.6 runs *all* pre-migrates, then loads, then *all* post-migrates — so 19.0.4.0.0's post-migrate met a column 19.0.6.0.0's pre-migrate had already renamed. Older scripts have to tolerate both names; check the ones that touch a renamed table before shipping the rename.
- **Rename the parameter that *is* the key with a fallback in code.** A deploy that runs the new code without the version bump (Cloudpepper auto-upgrade does exactly that) would generate a fresh encryption key and orphan every stored credential. `get_encryption_key` adopts the old parameter before minting a new one.
- **Every rename is metadata-only in PostgreSQL.** `RENAME COLUMN` and `ALTER INDEX ... RENAME` rewrite nothing; keeping the ORM's index names is what stops it rebuilding a partial index on `mail_message` under a lock.
- **Three copies of a wire id is two too many.** The provider's Message-ID lived on `mail.mail` (deleted after send), on `mail.message`, and in the ref index. Only the index is read first by every lookup; the others were backfilled into it and dropped.

### Simplification (19.0.5.0.0)
- **Five fields computed from one field are five things that can disagree with it.** The mailbox had `x_sync_mode` plus `x_incoming_sync`, `x_sync_unknown_contacts`, `x_sync_inbox`, `x_sync_sent` and `x_incoming_enabled` — one three-way choice wearing six hats, each with its own compute, inverse and depends. The mode alone says everything; the rest was UI convenience that outlived the UI it was built for.
- **Check what mainline did with a field before deleting it as dead.** `x_routing_smart` and `x_queue_unknown_contacts` both looked like the same thing: a boolean whose only behaviour was a `ValidationError` refusing to let it be switched on. Both were deleted on the first pass. In between, 19.0.4.0.0 gave `x_queue_unknown_contacts` a triage queue to feed and named `x_routing_smart` as the explicit interlock the AI seam may not open yet. A field with no behaviour today is not automatically a field with no decision behind it — read the code that documents it, not just the code that uses it. (19.0.7.0.0 deleted both again, this time with the features behind them.)
- **A compatibility shim outlives its callers silently.** The five `res.users.x_microsoft_*` token proxies existed so pre-account callers kept working. Every one of those callers had since been rewritten; nothing but tests read them. Nothing fails when a shim goes stale, so nothing tells you — grep the callers before assuming a shim is still load-bearing.
- **Two controllers doing the same thing drift in ways one cannot.** The Microsoft and Google OAuth callbacks were 90 near-identical lines each. Only Microsoft logged the connected identity; only Google preserved a missing refresh token. Neither difference was a decision.
- **Reconstructing "why did this fail" after the fact is a second implementation of the decision.** `_get_missing_mailbox_error()` re-walked the whole routing tree to explain a failure the router had already diagnosed, and the two could disagree. Resolve once, raise with the reason.
- **Raising and recording are mutually exclusive in one transaction.** `mail.mail.send()` wanted to both tell the sender and leave the reason on the mail; the raise rolls the write back. Odoo's `assertRaises` makes this visible in tests (it opens a savepoint), production makes it visible as a mail that is still `outgoing` after an error dialog. Pick which one the caller gets, and say where the other one comes from — here, the cron's `auto_commit` pass a minute later.
- **A knob nobody should turn is a way to break the product from the settings page.** The Microsoft auth/token URLs were config parameters. They are the same for every tenant, and a wrong value is unrecoverable from the UI. Constants.

## Documentation

| File | What it is for |
|------|----------------|
| [ARCHITECTURE.md](ARCHITECTURE.md) | **The design.** Models, seams, flows, and why. Single source of truth |
| [docs/product-brief.md](docs/product-brief.md) | **The product, high over.** Which problem, whose problem, who it is not for, and what we refuse to build. No field names. Start here |
| [README.md](README.md) | Setup and usage for the person installing the module |
| [DESIGN_SYSTEM.md](DESIGN_SYSTEM.md) | UI conventions. Read before adding a field to a settings or mailbox screen |
| [TESTPLAN.md](TESTPLAN.md) | Manual test plan for what CI cannot reach |
| [docs/cloudpepper-deploy.md](docs/cloudpepper-deploy.md) | Deploying on Cloudpepper: the two update tracks, the order, and the white screens |
| `docs/` | End-user documentation, per provider. The source. Customers read the copy in the Pantalytics knowledge base (`pantalytics.odoo.com/knowledge/article/116`); `tools/docs_to_knowledge.py` renders these pages into it, so refresh the article when you change one |
| `docs/plans/` | Designs that are agreed but not built, and the half-shipped ones. [mvp.md](docs/plans/mvp.md) is the status review of 2026-09-18: what ships, what the MVP still needs, in what order. [conversation-view.md](docs/plans/conversation-view.md) is the current one, with [how it gets built](docs/plans/conversation-view-build.md) beside it. A plan carries a status line naming which parts ship; what has shipped moves into ARCHITECTURE.md, and the file leaves `docs/plans/` when the last step lands |
| `docs/research/` | The evidence behind those designs: customer surveys, what the platform already does, [the market](docs/research/competition.md), and [how other products show a customer](docs/research/customer-360.md) |
| CLAUDE.md (this file) | Workflow: environments, commands, CI, Odoo traps |

The split is enforced, not just intended: CI fails if a model in `models/` is
not named in ARCHITECTURE.md. When you add a model, document it there — not
here, and not in both.

## Upgrades run next to live crons

CloudPepper runs `-u` while the old service and its crons keep running, and
crons cannot be paused (confirmed by CloudPepper, 30-11-2026). Odoo upgrades in
repeatable read, so a cron writing the same rows makes PostgreSQL abort the
upgrade. The host restarts on the new code anyway, over the old schema:
`column ... does not exist` on every request (Juffermans prod, 26-11-2026).

- Bump `version` in `__manifest__.py` on every change to a module. Without a
  higher version no host runs `-u`.
- New stored field with a default on a table a cron writes: create the column
  in a pre-migrate, `ALTER TABLE t ADD COLUMN IF NOT EXISTS c <type> DEFAULT <value>`.
  PostgreSQL does that without touching rows, and Odoo then skips its own fill.
- Rewriting rows of such a table (data migration, rename, new stored compute):
  deactivate the cron first, release, check the installed version, reactivate.
- Keep per-run cron state (last run, cursors) in its own table, not on the
  business table. Make crons idempotent: jobs that came due during the restart
  run once afterwards.
- After a release with a schema change, compare `latest_version` per instance
  with the manifest. A failed upgrade also shows in CloudPepper's notification
  center.

Full rule: vault `💻 Product/Odoo/Technical/Custom module conventies.md`.

## Branches and environments

Release route decided 1-12-2026 (vault `💻 Product/Infra/Release route per kind of project`):

- `main` is **staging**. Work in feature branches and open PRs against `main`. CloudPepper
  staging instances follow `main` and update on every push (auto-update and auto-upgrade on).
- Version branches (`19.0`, and `18.0`/`20.0` where they exist) are **production**. Update
  them only by promoting `main` into them; never commit to a version branch directly.
  Production instances do not auto-update.
- A customer in a freeze before go-live (Juffermans until 4-1-2027) gets a version-branch
  change on production only through a deliberate deploy.
- CloudPepper stores the branch and the deploy flags per instance, even though the addon
  has one id. A restore or refresh of staging turns the flags off: check them in the
  dashboard afterwards, one flag per call.
