# Architecture

Technical documentation for developers working on the Mail Pro module.

This file is the single source of truth for **design**: what the models are,
why the seams sit where they sit, and which decisions are load-bearing.
[CLAUDE.md](CLAUDE.md) covers the *workflow* — commands, environments, CI, and
the gotchas of working in Odoo — and deliberately does not repeat any of this.

---

## 1. Overview

### Purpose

Complete Microsoft 365, Google Workspace and IMAP/SMTP email integration for
Odoo — send and receive via the Graph API, the Gmail API or the mail protocols
themselves, with proper threading, partner matching and visibility into where
mail actually landed.

### Vocabulary

Two worlds and one bridge. Every word below has exactly one meaning, and the
code, the views and the documentation use the same one.

| Term | Meaning | In code |
|------|---------|---------|
| **Chatter** | Odoo's side: a `mail.message` on a record | `mail.message`, `message_post()`, `message_new()` |
| **Email** | The provider's side: a message in a mailbox folder | the normalized message in `mail.provider.client` |
| **Mailbox** | An address Mail Pro sends from and, when its sync mode says so, reads | `pan.mail.mailbox` |
| **Account** | Credentials for one address on one provider | `pan.mail.account` |
| **Provider** | Where the mail lives: `outlook`, `gmail` or `imap` | `mail.provider.client`, `PROVIDER_SELECTION` |
| **Outgoing** | Chatter → email. Odoo composes, the provider sends | `mail.mail` (`_resolve_route`, `send_message`) |
| **Incoming** | Email → chatter. The provider is read, the matcher decides, Odoo posts | `pan.mail.fetcher`, `pan.mail.matcher` |
| **Sync** | The user's word for reading a mailbox and its settings | `sync_level`, "Try again" |
| **Cursor** | How far a folder has been read: the date of the newest message taken from it | `last_sync_date`, `last_sent_sync_date` |
| **Heartbeat** | That a run finished, whether or not it read anything | `last_check_date` |
| **Send From** | The mailbox a mail leaves through | `x_send_from_mailbox_id`, `x_default_mailbox_id` |
| **Direction** | Which way an *email* went for its mailbox, whichever flow carried it | `mail.message.x_direction` |

Direction and flow are different axes, and the Sent folder is where they part.
Mail a user sent from Outlook itself reaches Odoo through the *incoming* flow
(it is fetched), but its direction is `outgoing` (the mailbox sent it). The
lens asks about direction; code paths are named after flow. Four quadrants:

| | Email side (the mailbox) | Chatter side (the record) |
|---|---|---|
| **Outgoing** | Sent by the mailbox — from Odoo (send flow) or from a mail client (Sent folder, fetch flow) | A message composed in Odoo that goes out as email |
| **Incoming** | Received by the mailbox (Inbox, fetch flow) | A message Mail Pro posts on a record from an email |

Naming rules that follow:

- A model of ours is `pan.mail.<thing>` with plain field names. `x_` is
  reserved for fields added to Odoo's own models (`mail.message.x_direction`,
  `res.users.x_default_mailbox_id`), which is what Odoo.sh asks for.
- Nothing outside `models/providers/<vendor>/` carries a vendor's name.
  `microsoft.graph.client` is Microsoft's; `pan.mail.mailbox` is nobody's.
- Configuration parameters live under `pan_mail_pro.`. There is no vendor-specific
  one any more — the application credentials that used to be
  `pan_mail_pro.microsoft_client_id` and its siblings are `pan.mail.provider`
  rows since 19.0.6.5.0, keyed by the `provider` field instead of the key name.
- Log tags name the flow or the vendor, never both: `[Outgoing Mail]`,
  `[Incoming Mail]`, `[Mail Matcher]`, `[OAuth]`, `[Graph API]`,
  `[Gmail API]`, `[IMAP]`, `[SMTP]`, `[Encryption]`, and
  `[Mail Pro]` for setup and housekeeping.

The names read `microsoft.*` and `x_microsoft_*` until 19.0.6.0.0, from the
time the module was an Outlook-only add-on. The rename was deliberately one
mechanical release rather than a series of partial ones, so every stored id
migrated once; `migrations/19.0.6.0.0/` is the record of what moved where.

### The Inbox and its panes

The screen is the **Inbox**: one client action, root class `o_mailpro_inbox`.
It holds four panes, left to right. Each one is named after what is in it, and
that name is the same word in the code, the CSS class, the label and the prose.

| # | Pane | Code key | CSS class | Label | What is in it |
|---|------|----------|-----------|-------|----------------|
| 1 | **mailbox list** | `mailbox_list` | `o_mailpro_mailbox_list` | Mailboxes | **All mailboxes**, then the mailboxes, and under each its folders |
| 2 | **conversation list** | `conversation_list` | `o_mailpro_conversation_list` | Conversations | the conversations in the chosen folder, one row each |
| 3 | **conversation** | `conversation` | `o_mailpro_conversation` | Conversation | the open conversation: its messages, the tab strip, the composer |
| 4 | **Odoo record** | `odoo_record` | `o_mailpro_odoo_record` | Odoo record | the record the conversation is linked to, as its own form view |

**All mailboxes** is the row above them, drawn only where there is more than
one mailbox. It is not a read path of its own: the mailbox key `0` already
meant "no mailbox", and `_base_domain(mailbox_id=None)` is that query, with
counts and folds under the same key. It asks for it with `in_a_mailbox`,
which adds `x_mailbox_id != False`: the row promises the mailboxes, and mail
no mailbox owns -- what the chatter sent before this module was installed --
is in none of them. The flag is off by default because door 1 wants the
opposite from the same key: one record's correspondence *wherever it
arrived*, that mail included. Which mailbox a conversation is in
is drawn only where it can be more than one: its local part in the list row's
meta line while the list spans more than one mailbox, its full address in the
conversation head, always. There is no colour per mailbox and no way to pick a
subset -- all or one, and the search box is what narrows the rest.

A reply sends from the mailbox of the **conversation**, which
`_conversation_row` carries as `mailbox_id`, never from the mailbox of the
folder on screen: under All mailboxes the folder has none, and letting
`mail.mail._resolve_route()` choose then answers a customer from an address
they never wrote to.

The names are keys, not just labels: `ICONS`, `PANES`, `COLLAPSIBLE`,
`paneLabel()`, `folded(name)`, `togglePane(name)` and `stage` in
`use_panes.js` all take one of these four words, the divider left of a pane
is `o_mailpro_split_<pane>`, and everything inside a pane keeps the pane's
own prefix: `o_mailpro_conversation_head` is part of pane 3,
`o_mailpro_odoo_record_zoom` part of pane 4.

Three panes have a stored width; the Odoo record is what the other three leave
over, so it has a floor and no width of its own. The conversation is the pane
that stops rather than stretches -- mail is prose and prose has a comfortable
measure -- so on a wide monitor the room in the middle goes to the form, which
is the one pane that reads better for it. With the record folded away, or open
with no document in it yet, the conversation takes that room back. The
conversation is also the one pane that never folds -- a screen with no mail on
it is not this screen. Pane 4 has a state that is not a width: zoom, the record
on the whole screen, which it takes by sliding over the other three rather than
replacing them.

Two words are deliberately not pane names:

- **thread** is the mail thread the matcher keys on -- `pan.mail.thread.index`,
  `pan.mail.thread.link`, the `References` root, and Odoo's own `Thread` store
  model (`recordThread` is the record's chatter thread). Pane 3 was called
  `thread` until 19.0.14.1.0, which is why the prose and the code disagreed
  about it.
- **rail** was pane 1 until 19.0.14.1.0. It described where the pane sits
  rather than what is in it, which is what made the other three hard to name
  next to it.

**Record** on its own is not one either: this module puts mail on Odoo
documents, so "record" without a qualifier reads as either side. Pane 4 is the
**Odoo record**, and `selectedRecord`, the record chips and
`pan.mail.thread.link`'s record still mean the document itself.

Sizing, folding and the three window shapes are in
`static/src/js/conversation_view/use_panes.js`.

#### A row in the conversation list, and what unfolds under it

One row per conversation, not per mail: who it is with, the subject, one line
of the newest mail, the record it is linked to, and how many mails are in it.
The snippet is `pan.mail.conversation._preview()`, and it stops where the
quoted history starts -- the same markers the conversation pane folds -- so a
two-line answer on top of last week's thread previews as the answer.

A row of more than one mail carries a **chevron**. Unfolding it asks
`conversation_messages()` and draws one line per mail underneath: sender, date,
snippet. Three things it deliberately is not:

- **Not a second read of the conversation.** `read_conversation()` carries a
  body per message because the pane renders them; a list needs three fields,
  so the rows come from `_thread_row()` and a thread's worth of HTML does not
  cross the wire to draw ten lines of text.
- **Not a second way to open a conversation.** The chevron unfolds and nothing
  else, so asking "how many of these are from her" never costs the reader the
  conversation they had open. It is the only way to look without opening: the
  click that opens a conversation unfolds it as well, the way Outlook does, and
  folds back whichever one stood open before it. One thread at a time, and it
  is the one being read.
- **Not another tab.** The unfolded rows are correspondence, the same set the
  row's own count counted. A note is not a mail the conversation had, and the
  tab strip over the open conversation is where that reading lives.

Clicking one opens the conversation on **that** mail: the id is seeded into
`state.open` before the read, and `readConversation()` only falls back to the
newest message when nothing is open.

The unfolded mails start where the sender's name starts on the row above --
past the chevron's column and past the picture -- so a thread reads as one
column under the conversation it belongs to rather than as a second list
shifted left. The indent is those widths added up in
`static/src/scss/conversation_view.scss`, which is why the row's own padding is
written there instead of left to the browser's button default.

### Remote images wait for the reader

A remote image is fetched the moment a body is drawn, and a tracking pixel is
that fetch: the sender learns who opened the mail, when, and from which
address (#316). So every body the Inbox hands out, imported (`_message_row`,
the conversation and the customer timeline) or live (`read_live_message`,
after the sanitizer and after `cid:` became `data:`), goes through
`hold_remote_images`: a remote `src`, `background` or `poster` (http, https
or `//`) moves to `data-pan-<name>`, a `srcset` with a remote candidate and a
`style` with a remote `url()` move whole (the style keeps `none` in each
place), and the row's `blocked_images` says how many elements were held.
`cid:` and `data:` images are the mail's own parts and show at once. The
pane draws one line over such a body, "External images were not loaded.",
with **Show images**, which moves the attributes back in the browser for that
message only; the next read holds them again. No allow list per sender and no
setting: the issue asked for exactly this much.

The Odoo record pane mounts the record's form without its chatter
(`RecordPaneChatter`, #549). Until 19.0.60.0.3 the chatter was there and
hidden by the stylesheet, and an image in a message that is not displayed is
fetched all the same. The form's own fields are the record and not the mail:
an image in a description is drawn the way the form draws it anywhere.

### The search bar

The bar over the list is Odoo's own `SearchBar`, on a `SearchModel` this screen
instantiates over **`mail.message`**: the same box, the same autocomplete, the
same facets, the same filter menu the rest of the web client has. 19.0.13.0.0
built one of ours in that shape; 19.0.18.0.0 stopped imitating and mounted the
real one.

The seam is a domain. Every conversation in pane 2 is a group of `mail.message`
rows, so what the bar produces -- a typed word, a facet, a filter -- is exactly
what `search_conversations(domain=...)` and `folder_counts(domain=...)` want,
and the list and the numbers beside Inbox and Sent narrow together.

Drafts are the exception, because they are a table of their own
(`pan.mail.draft`) and a domain over `mail.message` means nothing there. What
does carry across is the words somebody typed, so the client sends those as
`search=` beside the domain and the drafts table narrows on them alone.

What the reader may ask for lives in a search view,
`view_pan_mail_inbox_search`, so a customer adds a filter with an inherited
view rather than a patched component:

| | What it asks |
|---|---|
| Subject or sender | the first field, so Enter searches it: `subject` or `email_from` |
| Contact, From | `author_id`, `email_from`, each with Odoo's own autocomplete |
| Unread | `x_is_read = False`, the mailbox's own read state (§9.18) |
| Linked to a contact | `model = res.partner` |
| Date | Odoo's standard month / quarter / year filter |

Group By and Favourites are off (`searchMenuTypes: ["filter"]`): the grouping
is the conversation, and a favourite would be a saved search per model rather
than per screen.

There is no filter for mail on no document at all (`model = False`). The
module never writes that state: the fetcher's fallback is the sender's contact,
so unplaced mail is `Linked to a contact`. And `mail.message._search` shows a
message with no document to its author alone, which on a real database is the
customer, so such a filter would be empty for every reader (#149).

The mailbox and the folder are not filters. They are pane 1, and a filter
saying the same thing twice is two controls that can disagree.

### The tour

Four sentences on how mail and Odoo records are linked (#393), in Odoo's own
tour framework rather than an overlay of ours: a tour in the
`web_tour.tours` registry (`conversation_view/inbox_tour.js`), run by
`tour_service` in its interactive mode, and a `web_tour.tour` row
(`data/web_tour_tour.xml`) whose `user_consumed_ids` is "once per user".

| Step | Points at | Says |
|---|---|---|
| 1 | The Odoo record pane's head | Every conversation sits on an Odoo record. Your reply lands in its chatter. |
| 2 | Change link, beside the Linked-to chip | Wrong record? Link it to another one. The rest of the conversation follows. |
| 3 | The filter menu on the search bar | Mail that matched no other record is linked to the sender's contact. Find it under **Linked to a contact**. |
| 4 | The search box | Search this folder by sender, subject or a word in the mail. |

Each sentence was checked against the code it describes. The reply is a
`message_post` on the conversation's record. `link_to` moves the whole
conversation and repoints its thread link, so the next mail follows; it is for
mailbox managers, and so is step 2. Mail the matcher could not place is linked
to the sender's contact (§3), which is a filter in the search view and not a
folder. The search view searches sender, subject, contact and body within the
open folder, and never the record.

What 19.0's framework is decides the rest:

- **A step moves on when the reader does what it points at.** There is no
  Next; a step with nothing to run is skipped. So every step points at a
  control whose click is harmless and on topic. The pointer's own Stop Tour
  is the skip, and the last step's click is done.
- **When it runs.** The first time the list holds mail in Odoo (a live row is
  on no record), and recorded as seen when it starts, so a skip stays a skip.
  The "?" beside the search starts it again.
- **Only on the Inbox.** `tour_service` starts tours by itself too: it resumes
  the running one on every page load for somebody with Onboarding on, and it
  starts the next of Odoo's own when one ends. Both happen before the Inbox is
  mounted or on another screen, where every step's `isActive` fails, and a
  tour that skips every step counts as done. So `steps()` returns none until
  the Inbox is on screen; `tour_service` then leaves the tour current and does
  nothing, and the Inbox starts it when it mounts.
- **Onboarding stays the person's.** A tour started by hand switches the
  user's Onboarding on, and one that ends starts the next of Odoo's own
  (`consume` returns it). `start()` switches it back off for somebody who had
  it off, so the Inbox does not enrol everyone in the CRM and Sales tours. For
  somebody who has it on, the row is last in the order (`sequence` 3000).
- **The shape of the screen picks the steps** (`isActive` on the root's
  classes). A tablet has the record pane folded behind the conversation, so
  step 1 points at the divider button that swaps it in, and the same button
  is the way back to the conversation before step 2. A phone opens on the list, where the
  bar is: steps 4 and 3 first (tapping the search box opens Odoo's filter
  menu on a phone, so the filter step follows with its filter in sight), then
  the row's record, the way over to it, and step 2 on the record screen,
  where the link lives on a phone.

### Provider abstraction

Everything wire-specific — how a mail is sent, how remote messages are listed
and read, which credentials to use — lives behind one contract,
`mail.provider.client`. Everything else — mailbox routing, partner matching,
threading, chatter posting — is provider-neutral and never touches a Graph or
Gmail JSON key. A mailbox names its provider with `provider` and dispatches
via `mailbox._get_client()`, which resolves the code through the registry in
`models/mail_provider_client.py`.

That neutrality is what made the third provider cheap. IMAP/SMTP has no OAuth,
no server-side message id and no thread id, and none of that reaches a caller:
credentials answer `account_is_connected()` instead of "has a refresh token", a
message id is the folder-scoped `folder:uidvalidity:uid` triple, and the thread
key is the root of the References chain.

There is exactly one layer: the client *is* the contract implementation, and it
lives in `models/providers/<vendor>/`. Credentials are a `pan.mail.account`, and
the client is what decides which account applies — `resolve_sending_account()`
and `resolve_receiving_account()` — because that is where providers genuinely
diverge.

What the clients share, they share through two helper modules beside them
rather than through copies: `providers/mime_utils.py` builds the outgoing
message (recipients, the X-Odoo-* headers and the database marker, the MIME
itself) for every sender, Graph included, which maps the same pairs onto its
JSON; `providers/http_utils.py` is the one retry-and-throttle loop both HTTP
clients call, so a `Retry-After` is read the same way whichever provider sent
it. That loop, and the IMAP connection, ask the contract's `interactive()`
whether a person is waiting on the answer: the Inbox's live reads and marks run
inside it, and get one attempt with a 10-second timeout instead of the cron's
three retries at 30 seconds each. The cron retries; the person does not wait
for it. Two optional seams on the contract keep a sync run cheap without changing
a caller: `receiving_session(account)` is a context the fetcher enters once
per mailbox run (a no-op for Graph and Gmail; one IMAP login and one SELECT
per folder instead of one per message), and `get_message_attachments(...,
full_message=...)` lets a client read the attachments off the payload
`get_message` already fetched, kept under a private `_source` key the
fetcher drops before anything is stored.

An incoming file over `MAX_INCOMING_ATTACHMENT_BYTES` (10 MB) is not
imported. Graph and Gmail say a file's size before its bytes, so the client
lists it with `content: None` and never downloads it; IMAP already read the
whole message, and the fetcher holds it to the same line. The mail lands with
one line in its body naming each file left out, which stays in the mailbox.
A worker holds every file of a message in memory, base64 on top, and one large
scan was a worker killed for its memory limit every minute on the same mail.

### Capability differences

Providers disagree about sending as somebody else, which is why
`resolve_sending_account()` is the client's job and not the caller's:

| | Microsoft 365 (`outlook`) | Gmail (`gmail`) | IMAP/SMTP (`imap`) |
|---|---|---|---|
| Auth | OAuth 2.0 | OAuth 2.0 | server + login + password |
| Identity | `/me` + id_token (`oid`, `tid`) | id_token (`sub`, `email`, `hd`) + Gmail profile | the login; nothing else exists |
| Kind of an address | `mailboxSettings/userPurpose` + a directory lookup | the send-as list: primary, verified alias, or nothing | `account`: a login that opens a mailbox is one |
| Can read / can send | inbox probe per sign-in / only a send proves it | own profile / `sendAs.list` proves it before a send | `SELECT INBOX` / only a send proves it; `MAIL FROM` proves a refusal |
| Shared mailbox | Yes (SendAs + author's own token) | Its own Workspace account (`user_id` null) | Its own login (`user_id` null) |
| Delegation | — | Delegated account / Google Group | — |
| Folders | `Inbox` / `SentItems` | `INBOX` / `SENT` labels | `INBOX` / `\Sent` special-use |
| Thread key | `conversationId` (drifts on send) | `threadId` | root of the `References` chain |
| Message id | Graph id | Gmail id | `folder:uidvalidity:uid` |
| Send flow | draft → send | RFC822 MIME | SMTP + IMAP APPEND to Sent |
| Message-ID | returned by the API | set by us on the MIME | set by us on the MIME |
| Archive | its own well-known folder | the *absence* of `INBOX` | `\Archive` special-use |
| Id after a move | a new one | unchanged (a relabel) | a new one (UID is folder-scoped) |
| Removing the source copy | server-side | server-side | `UID MOVE`, else `UID COPY` + `UID EXPUNGE` |

### The mailbox actions

Sending and syncing are what Odoo needs to *run* on a mailbox. Working a
mailbox — filing, marking, drafting — is a second surface, added in
19.0.13.0.0, and it is deliberately the same one
[Squirrel](https://github.com/pantalytics/squirrel-mcp) exposes as MCP tools:
one vocabulary for "what can be done to a mailbox" across both products, so
the two cannot drift into meaning different things by the same word.

| Squirrel tool | `mail.provider.client` |
|---|---|
| `mail_list_folders` | `list_folders` |
| `mail_search` | `search_messages` |
| `mail_read` | `get_message` |
| `mail_get_attachment` | `get_message_attachments` |
| `mail_send` | `send_message` |
| `mail_create_draft` | `save_draft` |
| `mail_edit_draft` | `update_draft` |
| `mail_send_draft` | `send_draft` |
| `mail_move` | `move_messages` |
| `mail_delete` | `delete_messages` |
| `mail_flag` | `set_flagged` |
| `mail_mark_read` | `set_seen` |
| `mail_create_folder` | `create_folder` |
| `mail_rename_folder` | `rename_folder` |
| `mail_delete_folder` | `delete_folder` |

`mail_list_accounts` and `mail_read_chunk` have no counterpart on purpose: the
first is `pan.mail.account` here, and the second is a transport's answer to a
token budget, which Odoo does not have. `tests/test_mailbox_actions.py` holds
the table above, so a rename on either side fails a build rather than a
customer's integration.

Four rules hold the surface up, and an implementation may not trade any of
them for a provider's convenience:

- **A folder's name is not knowable; its role is.** Every folder argument is a
  role (`inbox`, `sent`, `drafts`, `trash`, `archive`, `junk`) or an id
  `list_folders()` handed back, never a name somebody typed: the name is
  localized ("Prullenbak"), sometimes sits under INBOX, and "Sent Items" and
  "Sent Messages" are both common. IMAP reads the SPECIAL-USE attribute
  (RFC 6154); Graph and Gmail have well-known names and system labels.
- **Delete is a move to Trash, and nothing more.** No expunge, no `\Deleted`
  flag, and never Graph's `DELETE` or Gmail's permanent delete. The question is
  never "is this a write", it is "could the user not get this back". Deleting
  *out of* Trash is refused by name rather than quietly becoming an erase.
- **Marking may not remove anybody's mail.** `set_seen` and `set_flagged`
  issue their own `UID STORE` on IMAP rather than a helper that expunges after
  it — another client's pending deletions are not ours to hand to the next
  expunge, and the `\Seen` sweep is where that bites hardest, because marking
  an inbox read touches every message in it.
- **Deleting a folder is the one irreversible thing here**, so it refuses a
  folder that still holds mail or sub-folders and says how many. Gmail's label
  delete is harmless, and it refuses anyway: a caller has to be able to rely on
  "delete_folder never loses mail" without knowing which provider is
  underneath, and the safe rule is the one IMAP needs.

A draft is a `mail.mail`, exactly as a send is — modelling it as a second dict
shape would be a second implementation of "what is an outgoing message", and
the two would disagree about inline images within a release. `send_draft` sends
the stored message rather than rebuilding it from Odoo's fields, so what was
reviewed is what leaves.

### The account actions

The mailbox actions are what can be done *to a mailbox*. A sign-in is a
`pan.mail.account`, and two things can be asked *of one*. They sit on the
contract for the same reason the mailbox actions do: the question is the same
at every provider and only the call behind it differs, so a caller that asked
the provider directly would be the second copy of that difference.

| Action | Asks | Microsoft 365 | Gmail | IMAP/SMTP |
|---|---|---|---|---|
| `read_user_info(token)` | who is this sign-in | `/me`: `mail` or `userPrincipalName`, `displayName` | `users/me/profile`: `emailAddress`, no name | nobody: the address is configuration |
| `test_connection(account)` | does it still work | a token, and `/me` answering to it | a token, and the profile answering to it | an IMAP login and an SMTP login, each named when it fails |

Every answer is one shape: the normalized identity `{'email', 'name'}`, with
`success` and `error` in front of it for `test_connection`, and `None` for
each field a provider cannot fill rather than a key it invented. The consent
callback stores what `read_user_info` reports, which is what *Connected as*
shows (§2), and the account form's Test Connection reads the same two fields.
`tests/test_provider_contract.py::TestAccountActions` holds the shape.

### Model map

**The contract and its implementations**

| Model | Purpose |
|-------|---------|
| `mail.provider.client` | The contract (abstract): resolve credentials, send, fetch, normalize |
| `microsoft.graph.client` | Microsoft 365 implementation — all Graph API calls |
| `google.gmail.client` | Google Workspace implementation — all Gmail API calls |
| `imap.smtp.client` | IMAP/SMTP implementation — `imaplib` + `smtplib`, no OAuth |

**Configuration and credentials**

| Model | Purpose |
|-------|---------|
| `pan.mail.mailbox` | Mailbox configuration (email, type, sync mode, routing, `provider` — inherited from `pan.mail.provider.current_code()`, never asked on the form) |
| `pan.mail.account` | Credentials for one address on one provider (nullable `user_id`), and the identity behind them as the provider reported it at consent: its stable id, the principal name, the display name, the tenant, the scope line of the grant. `registration` is the app that issued the tokens (`pantalytics` / `own`), and the one every refresh goes through (§9.20) |
| `pan.mail.mailbox.access` | What one sign-in may do with one mailbox, as the provider last said: `can_read`, `can_send`, each yes / no / unknown, and the provider's own sentence for a refusal. One row per (mailbox, account), written by the access check and by the send path; read by health, the settings card and the heartbeat (§2 *Verified access*) |
| `pan.mail.mailbox.cursor` | Where the fetch cron got to on one mailbox: the inbox and Sent cursors and the heartbeat (`last_check_date`). One row per mailbox, written by the cron through `pan.mail.mailbox._write_sync_state`, so the cron never writes the mailbox row and an upgrade that touches `pan_mail_mailbox` has nothing to race (#473). The mailbox shows the three as its own fields, with an inverse onto this row |
| `pan.mail.provider` | The application registration of the provider this database runs on. One row, and the default every new mailbox and account takes; has its own list under Settings → Technical → Email → Mail Pro, and its form is the Email Provider level (`level_rows`, #508). For Microsoft, `registration` says whose app: the Pantalytics app (default, nothing to register, §9.20) or the customer's own |
| `pan.mail.domain` | One row per internal domain; the one definition of "is this address ours?". Has its own list under Settings → Technical → Email → Mail Pro |
| `pan.mail.setup` | Setup steps 2 to 5 and the phase three of them add up to (abstract). Step 1, the Pantalytics account, is `pan.mail.license` |
| `pan.mail.license` | This database's link to a Pantalytics account: the pairing, the encrypted key, who connected and when, and the last signed entitlement, from its own heartbeat or from pan_apps' (`carried()`, §9.17). One row, created on the first Connect or on pan_apps' first answer for Mail Pro. `sync_allowed()` gates incoming sync and new accounts, `incoming_paused()` pauses incoming over the month's mails without a card (§9.17) |
| `res.config.settings` | The setup card: three rows (the account, the provider, the mailboxes), computed by `_setup_rows()` and opened by `action_open_row()`. During the first setup only the rows up to the next step show. Holds no credentials of its own |
| `res.users` | Default mailbox + OAuth state; **no** token fields since 19.0.5.0.0 |
| `res.partner` | Contact block list field (`x_email_sync_blocked`) |

**Moving mail**

| Model | Purpose |
|-------|---------|
| `pan.mail.fetcher` | Incoming flow (cron): fetch, filter, match, post. Provider-neutral |
| `mail.mail` | Outgoing override — resolves a route, then hands to the provider |
| `mail.compose.message` | Composer "Send From" dropdown + setup warning |
| `mail.message` | The communication lens fields, plus one legacy thread column |
| `mail.alias` | Small extension so an alias can name a mailbox |

**Deciding where mail belongs**

| Model | Purpose |
|-------|---------|
| `pan.mail.matcher` | The thread-matching rule ladder. No provider, no HTTP, no mailbox needed |
| `pan.mail.message.ref` | Every Message-ID under which one `mail.message` may be referenced |
| `pan.mail.thread.link` | Thread handle → Odoo record, **scoped to the mailbox**. One row per key |

**Seeing what happened**

| Model | Purpose |
|-------|---------|
| `pan.mail.routing.log` | One row per delivered mail: rule, confidence, rejected candidates, and the run that read it |
| `pan.mail.sync.run` | One pass of the sync over one mailbox (the fetch cron, Run Now, the access check): how much it read, linked, left out and failed. The mailbox's Sync page lists them as Runs; a run's mails are the routing log rows with its `run_id`. A day for an empty run, thirty for the rest |
| `pan.mail.coverage` | Transient report: how much mail actually lands on a document |
| `pan.mail.error` | One row per failure the module caught: a code from a fixed list, the flow, the mailbox, the run it happened in (`run_ref`), the exception and its traceback. Written on its own cursor so a rolled-back transaction keeps its row; thirty days. Read as **Issues**: open or resolved, the problem in plain words and the row that fixes it. The codes of the last 24 hours ride the heartbeat (§7, §9.17) |

**Reading it**

| Model | Purpose |
|-------|---------|
| `pan.mail.conversation` | AbstractModel, no table. The queries behind the Inbox screen: folders, conversations, one thread with its files and follow-ups, and what the chatter's door needs |
| `pan.mail.draft` | One saved composer: an unsent mail on the record it will be sent from. The only thing the Inbox stores, and private to its author |

Every configuration and diagnostic screen lives under Settings → Technical →
Email → **Mail Pro**. 19.0.4.0.0 gave the module a "Communication" application
of its own on the home screen; 19.0.7.0.0 took it back, because what it held
was one read-only lens and a queue, and a tile invites daily use of a
diagnostic view. 19.0.10.0.0 gives the tile back to the Inbox, by that same
test: a tile is a promise about how often a screen is opened, and this is where
somebody answers customer mail all day. The diagnostics stayed where they were.
Since 19.0.53.0.0 that menu shows four entries to the mailbox managers:
Mailboxes, Runs, Issues and Mail Log (the Mail Pro canvas, B2). Internal
Domains left the menu for the Email Provider level, and Errors is Issues.
Providers, Email Accounts, Mailbox Access, Link Coverage and All
Communication are in developer mode only (`base.group_no_one`); each stays
reachable from the screen that leads to it (Access from its Advanced
group), and the ACL on each model is unchanged. A menu's groups are
added to on upgrade and only lose one named with a minus, so Runs and Mail
Log name `-base.group_no_one` (and Mail Log `-base.group_system`) beside
the manager group.

`pan.mail.conversation` is every internal user's, since 19.0.27.0.0. Until
then it was the Mailbox Manager group's, which made the Inbox a screen for the
people who configure mail rather than the people who answer it. Opening it
cost no new rule, because the screen never had a rule of its own to begin
with: every read searches `mail.message` as the caller, the mailbox list is
the mailbox rule's (shared ones, and the personal one you own), a reply
offers what `_is_sendable_by` allows and a link goes only to a record the
reader may write. The menu carries `base.group_user`, Odoo 19's
`ir.actions.actions` cannot, and every method refuses a portal user before it
answers. It also reaches two tables whose ACL is manager-only
(`pan.mail.thread.link`, `pan.mail.routing.log`) with `sudo()`, after the
message search that fences the result -- the sudo buys the lookup, never the
answer.

**The one exception is a draft.** `pan.mail.draft` is a table, because an
unsent mail is the only thing on that screen that exists nowhere else: the
chatter has no row for it, `mail.message` has none either -- a message people
can read is a message that went out -- and the composer is a transient wizard
that is gone the moment the pane closes. Four decisions keep it from becoming
a second inbox to empty:

- **Private, with no manager exception.** One rule on `user_id`, all four
  operations, every group. The mailbox managers who may read every mail in a
  shared mailbox may not read what a colleague has not sent.
- **Filed before it is written.** `model` and `res_id` are required, which is
  the same question Reply and New Email already answer before the composer
  opens. So sending a draft is a non-event: it goes out on the record it was
  saved on, through the parent message it was saved with, and the link the
  conversation had is the link it keeps.
- **It never sends itself.** No state, no cron, no queue. A draft leaves the
  table when it is sent or when it is deleted.
- **It is stored from the wizard, and reopened as one.** `save_from_composer`
  takes the saved `mail.compose.message` and reads it, so a draft is the
  record that would have been posted rather than a second reading of the form
  in JavaScript. `open_composer` goes the other way and *creates* the wizard,
  because the composer recomputes its own body and subject while a form
  mounts: `_compute_body` resets the body whenever no template is chosen and
  `_compute_subject` reaches for the parent's. A form opened empty on
  `default_` values therefore recomputes a draft away before anybody sees it,
  with nothing in the server log -- which is what the browser check caught.
  Values passed to `create()` are protected from their own compute, so the
  pane mounts its form on a record that already holds what was typed.

**It is written on leaving, never on a timer.** Save draft stores one; so
does leaving a composer that was typed in -- another conversation, the step
back on a phone -- which is where an answer used to be lost. `isDirty()` is
what separates "typed in" from "opened and thought better of", and it is the
asynchronous one on purpose: it flushes the field changes the form has not
notified yet, which on a composer is the body. An autosave on a timer was
refused twice over: it writes a row for every Reply anybody ever opened, at
the rate a person types. **Discard still discards.**

It is **not** the provider's draft. `mail.provider.client.save_draft` puts a
complete MIME message in the mailbox's own Drafts folder for another client to
finish; this row is an Odoo composer somebody closed. Storing it in both
places would leave two half-written copies of one answer and nothing to settle
which is newer, so the Inbox's Drafts folder lists this table and Outlook's own
Drafts stays Outlook's. What the Inbox drops with it: no autosave (Save draft
is a button, and closing the pane without it loses the words, as it always
did), and no drafts of internal notes.

Beyond that it is a namespace, not storage. Two rules hold it together: every query starts at `mail.message` so the ORM applies the record
rules before anything is grouped (the thread index is not access controlled, so
reading it first would let a thread key betray a record somebody cannot open),
and it reads only. Replying, marking read and scheduling a follow-up are Odoo's
own methods called on the record itself, unwrapped, so the reply path cannot
drift from the chatter. The screen it serves is designed in
`docs/plans/conversation-view.md`.

### Your own mailbox, read live

One set of methods on `pan.mail.conversation` does not start at `mail.message`
at all: `live_mailboxes`, `live_messages`, `read_live_message` and
`import_live_message` read a mailbox straight from the provider through the
client contract. They exist because the imported list is by design a subset of
a mailbox -- replies plus whatever rung of `sync_level` was chosen -- and a
subset is not something anybody can work in. Importing everything instead is
the wrong fix: the fallback home for an unfiled mail is the sender's own
contact chatter, so a full import would publish internal mail to every
internal user.

So nothing is stored. There is no mirror table, no flag of ours on a provider
message and no cursor; a read is a read, and the privacy boundary does not
move because no mail crosses it. Two consequences are the whole design:

- **Ownership is the access rule.** `_own_mailbox` requires a `personal`
  mailbox whose `owner_user_id` is the caller. A shared mailbox has no owner
  and is refused outright, and the manager group is necessary but not
  sufficient -- a colleague with every Mail Pro right still cannot read your
  mail this way. This is the one place in the module where a group would have
  been the wrong check.
- **Reading is private, filing is public.** Each row carries `linked`, looked
  up in the Message-ID ref index, which is what "in Odoo / not in Odoo"
  filters on. The lookup is a sudo read, so it can answer for a record the
  reader may not open: it then says *that* Odoo holds the mail and never what
  it is filed on. `import_live_message` is the explicit act that turns a
  private read into ordinary Odoo data, under ordinary Odoo rules; it runs the
  same fetcher with `pan_mail_force_import`, which lifts the sync-level and
  internal-domain filters and lifts neither the duplicate guard nor the
  contact block list.

On screen it is no folder of its own: under your own mailbox, **Inbox** and
**Sent** are read from the provider, so they list what the mail client next to
this screen lists (19.0.28.9.0; it was a separate **All email** folder beside
an imported Inbox, and two folders called Inbox that list different mail read
as a bug). **Archive** and **Deleted** follow them, under your own mailbox
only: Odoo imports neither, and a mail you archived is the one you otherwise
go back to the mail client for. Drafts stays ours, every other mailbox and
All mailboxes read what Odoo imported, and a live folder carries no number,
because the one Odoo can count is not what the folder lists. `LIVE_FOLDERS`
names the four, once on each side of the RPC. Over it, a filter asks the one question it
exists for: in Odoo, or not. **Not in Odoo** and **In Odoo** sit in the search
bar's own filter menu (19.0.29.1.0; they were two pills in the list header),
right under Unread and Read since 19.0.29.6.0: the two everyday questions first.
The live read takes them from the context keys they carry, because no domain
over `mail.message` reaches a provider's rows; in an imported folder their
domains say the same thing, all of it in Odoo and none of it not.
**Unread**, **Read** and **Flagged** reach the live read the same way
(19.0.29.4.0): unread and flagged become the provider's own search terms, read
narrows the page. Odoo keeps no copy of the flag, so over an imported folder
Flagged is empty: the one case dropped, rather than a second mirror. A row that is in Odoo opens the conversation that exists; one that is
not opens read-only with **Add to Odoo** under it. The button opens the
link picker first (a kind of record, then the record, the same two steps as
linking and New Email), checks the reader may write the pick, and hands it to
the matcher as rule 0, so the mail lands there and its conversation is linked
there for the next reply. It never defaults to the sender's contact: that is
the unlinked state, and the reader just said where the mail belongs.

What Outlook does to a message you open, this does to the same message
(19.0.29.0.0): `live_mark` marks it read at the provider once a pick has put
it on screen (never the row the list opens by itself, never on a read that
failed), and the row menu and the pane head carry **Mark unread**, **Flag**
and **Archive**, done with `set_seen`, `set_flagged` and `move_messages` to
`FOLDER_ARCHIVE`. `read_live_message` itself still changes nothing. An
imported copy with the same handle follows: its read mirror is written under
`READ_MIRROR_CTX`, and an archive hands it the new handle the move minted.
Live rows only: a row there is one provider message in a mailbox you own,
where an imported conversation is many, in mailboxes that may not be yours.
Delete is not offered; Deleted is a folder this screen reads, not a button.

**And ownership is not enough** (19.0.30.0.0). An Odoo session as the owner
is minted by a hoster's "log in as", by an administrator who resets the
password, and by the owner, and Odoo cannot tell them apart. So `_own_mailbox`
also wants the provider to have said, in *this* session, that the person at
the keyboard is the sign-in behind the mailbox. For Microsoft and Google that
is one round trip through the consent screen with `login_hint` and
`prompt=none` first (a browser already signed in there comes straight back;
a refusal is sent again with a screen), compared on the way back by the
stable id the account stored at consent (`provider_user_id`; the address
when a grant predates it) and never by the address alone, and with the
round's own tokens dropped. For IMAP it is one `LOGIN` with a password typed
in a dialog, never the stored one (`verify_password` on the contract). The
proof is `request.session['pan_mail_verified']`, keyed on the account and the
uid: a session is a file in the filestore, not a row, so there is no table to
widen an ACL to, and a fresh session (which is what every impersonation is)
starts without it. It lives as long as the session. `live_mailboxes` reports
`verified` per mailbox, and before it the four live folders draw the brand's
one-line empty state over whatever Odoo imported (Inbox, Sent) or over
nothing (Archive, Deleted); the imported mail itself is not behind the gate,
because it was readable to the same people before. What this does not stop,
on purpose: somebody at the owner's unlocked laptop (the same as the mail
client beside it), and a server administrator with the database and the key.
The round trip's nonce lives in the session too (`pan_mail_verify`), so the
proof is bound to the browser that asked for it, and the two flows are told
apart at the callback by which nonce came back.

The reasoning, including what it deliberately does not do (no reply to a mail
Odoo does not have, no paging past the first page, no shared mailboxes), is in
`docs/research/personal-mailbox.md`.

**The list asks about a mailbox, the pane asks about a record.** The mailbox is
a clause on every list query (the folders, the counts, the rows) and not on
`read_conversation` for a record. A thread two colleagues are on is synced by
both mailboxes and the Message-ID dedup leaves each message in whichever one
fetched it first, so a pane filtered by mailbox cut it along a line the reader
cannot see (#206). Nothing is widened: the pane runs without `sudo()` and
`_whose_domain` still applies. A thread that spans more than one mailbox says
so per message, and the reply leaves from the mailbox of the newest incoming
message. Marking read keeps the mailbox, because a provider's read state
belongs to one mailbox and opening a thread must not mark a colleague's mail
read.

Replying happens in the conversation pane, not in a dialog over the screen: a
dialog hides the list, the record and the mail being answered, which are the
three things somebody looks at while writing. It is still `mail.compose.message`
-- 19.0.10.5.0 only changed where the form is mounted. Two things had to move
for it to live outside a dialog, and both are in
`static/src/js/conversation_view/use_composer.js`: the arch's `<footer>` is
rendered by a dialog and nowhere else, so
`pan_mail_pro.mail_compose_message_inline_form` puts the paperclip and the
template selector back in the body, and Send saves the composer and calls
`action_send_mail` itself, from the pane, because the pane is what closes when
the mail is out.

19.0.15.3.0 opens door 1: **Open in Inbox** (then named Open in mail), in every chatter on a record that
carries an emailed message. The chatter shows what is filed on one record and
the conversation may be larger, so the button is the way across. It is drawn by
inheriting Odoo's own `mail.Chatter` template
(`static/src/js/chatter_door.js`), asks
`pan.mail.conversation.record_conversations()` how many threads the record
carries, and opens the Inbox with the record in the action's context. One
thread and that conversation opens; more than one and the Inbox lists the
record's mail with nothing selected, because newest is a guess. The list
narrowed that way spans every mailbox the reader may see -- they arrived from a
record, not from a mailbox -- and the × next to the record's name gives the
mailbox back. Whether the button asks at all is `session_info`'s
`pan_mail_connected`, not an RPC per record: on an Odoo that is not linked to
Pantalytics every read is refused, and an AccessError per form open is not a
way to find that out. The per-message "messages elsewhere" line of the same
door is not built.

19.0.11.0.0 took the chatter out of the Inbox's fourth pane and put what it
carried into a four-position strip over the third: Mail, Mail + notes (the notes
and the record's own events, interleaved), Files, Activities. The screen had
offered two composers a divider apart, and they were not the same composer --
pane 3's reply threads under the message it answers and addresses the people
who were on it, the chatter's does neither -- so the chatter is the one that
lost. `read_conversation` grew a `scope` for the two readings of the thread;
the files and the follow-ups ride along with every read, because a count on a
tab that moves when you open another tab reads as a bug.

Log note is the same composer in the same pane, with the note subtype instead
of the comment one and no recipients, so the screen still writes in exactly
one place. The strip steps aside while somebody is writing: the pane has one
job then, and a tab click would drop the draft.

19.0.15.5.0 leaves the conversation *under* the composer instead of in its
place. Outlook's shape: what is being written on top, the mail it answers
below it, one scrollbar over both (`.o_mailpro_composing`). The stack is the
same one the Mail tab draws -- `pan_mail_pro.ConversationMessages`, one
template and two call sites -- so a message further down still opens where it
is while the draft stays put. Replacing the thread with the composer had put
the sentence somebody was answering behind a Discard.

19.0.13.1.0 gives each tab one writing action instead of both: Reply on Mail,
Log note on Mail + notes, and neither on Files or Activities, which are lists.
Each action sits on the tab that shows what it produces, so nothing has to be
moved after saving -- a note used to be written in Mail, where a note is not
shown, and the screen answered by switching tabs under the reader. The same
release stopped emptying the pane when the tab changes: Mail and Mail + notes
are one conversation read two ways, so the read happens in place and what was
open stays open, rather than the header collapsing and the thread being drawn
again.

19.0.13.2.0 puts New Email in the same pane. It opened Odoo's composer in its
own window, which was a second composer to keep in step with the one the pane
already has; now the two-step record dialog hands the record to the pane
composer, and the head names that record where a subject would go. One place
on the screen writes mail. 19.0.13.3.1 fills its "To": the composer fills
nothing on its own, so `new_mail_recipients` asks the record for its default
recipients the way a mail template does -- the contact itself, a `partner_id`,
or an `email_from` made into a contact -- and a reply and a new mail open
addressed to somebody alike.

19.0.12.1.0 adds the one pane state that is not a width: the record on the
whole screen. Reading a lead is not the same job as reading mail, and a pane
sized for the fourth column is a two-column form squeezed into one. The
control sits in the record pane's own header and doubles as the way back, a
double-click on that header does the same, and nothing is collapsed -- the
other panes are hidden, so the widths are where you left them when you return.
It is the one pane state the browser does not remember: a reading mode you
have to notice you left on is a screen that lost its mail.

19.0.13.4.0 makes the screen fit a tablet and a phone. Two breakpoints in
`use_panes.js`, read from the browser's own media queries. Below 1400px the
record pane steps aside, as it already did, and the thread head grows a
Record button that gives the record the whole screen -- the zoom above, with
its own "Back to the Inbox" -- so the record is one tap away instead of
unreachable; the top bar grows a button that folds the mailbox list, because the
chevron on a 5px divider is not something a finger can hit. Below 768px, the
width Odoo itself calls small, the panes stop sitting side by side: the list
or the conversation has the screen, an arrow in the thread head steps back
to the list without deselecting anything, the record takes the screen over
either, and the mailbox list is a drawer over whichever pane is open that closes on
the folder you pick. Every pane is still the same template; the width only
decides which of them are let through, so nothing is drawn twice for two
kinds of screen. A phone lands on the list rather than in the first
conversation, the way every mail client does.

19.0.13.5.0 makes the fold a motion and gives the tablet its record back
without a button. A folded pane is no longer removed: it stays in the DOM at
no width, inert and invisible, so `flex-basis` and `flex-grow` are numbers
the stylesheet can interpolate and the mailbox list, the record and the phone's
drawer slide instead of blinking out. Below 1400px the Record button in the
thread head is gone; the conversation and the record share the third column
and take turns in it, and the divider between them is a strip wide enough
for a finger that names the pane it brings back. A tap slides the record
into the column and folds the conversation to the strip, a second tap gives
the conversation back, and picking another conversation from the list does
the same, because the mail just picked is the thing to look at. Which of
the two has the column is a step, like the phone's, not a preference: it
is the same `stage` word and the browser does not remember it.

19.0.13.8.0 replaces the strip with the shape every sidebar toggle has in
the apps people already use: a round button floating on the divider. Beside
an open pane it is a chevron and folds it; beside a folded one it is that
pane's icon (the menu for the mailboxes, the list, the envelope, the cube
the record chips wear) and slides it back. It sits centred on the line
between two open panes and wholly inside the open neighbour of a folded
one, whose header leaves it room; when two neighbouring panes are folded
their buttons stand side by side rather than on one spot. A strip had a
name on it and cost 2.5rem of every folded pane; a button costs nothing
until you look for it, and its icon is the name.

19.0.19.0.0 makes that bar the only one. The Inbox was drawn under Odoo's
navbar, so a mail had two rows of chrome over it saying "Mail Pro" and
"Inbox" -- which the screen says itself -- before the header that actually
carries the subject and the Linked-to chip. The action is `target="fullscreen"`
now, which is the one line that stops `web.WebClient` drawing its navbar, and
the two things that navbar was for moved into the Inbox's own bar: the module
icon on the far left, linking to `/odoo`, and Odoo's own systray components on
the far right, read out of `registry.category("systray")` exactly the way the
navbar reads them and wrapped in the same `ErrorHandler`, so a counter that
throws costs one icon rather than the screen. The zone wears `o_main_navbar`
because every rule web's scss writes for a systray item is nested under that
class. A phone drops the systray and keeps the icon: at 390px there is room
for the mail or for the chrome, and one door out is not optional -- fullscreen
took the breadcrumb with the navbar. `tests/test_menus.py` pins the target and
the door together, because either half alone is a bug: the target without the
icon is a screen nobody can leave, the icon without the target is a second way
home nobody needed.

19.0.13.10.0 takes those buttons off the dividers and puts them in the top
bar, left of New Email: one round button per pane that folds, in the order
the panes sit, pressed while its pane is showing. Floating them on the
divider meant that folding the mailbox list and the conversation list put
two buttons beside the
conversation's own header, which already carries a subject, a Linked-to chip
and a tab strip -- a second row of controls stacked on the screen's first,
which is what it read as. In the top bar there is one row, always in the
same place whatever is folded, where every mail client has kept the
mailboxes since there were mail clients. The divider goes back to being the
one thing it looks like, a width to drag, and is not drawn at all beside a
folded pane, which has no width to offer. The phone's mailbox-list button is no
longer a special case: it is this row, with the two panes that take turns
there left out of it. Gone with the buttons: the header padding that made
room for them (`lead()`), the inline offset that stopped two of them
stacking, and the second meaning Enter had on a divider.

19.0.15.1.0 splits that row in two, by what each button folds. The mailbox
list keeps its place in the top bar: it is top left in every mail client, and
on a phone the mailbox list is a drawer with no divider to hang anything on,
so that button has to be there anyway. The conversation list and the Odoo
record go back to a round button on their own divider, because a control for a
pane belongs at the edge that pane went behind, not across the screen from it.
It wears the chevron pointing where the divider is about to go and nothing
else: which pane it folds you read off where the button is, which way it goes
you cannot, and the cube the record chips wear said the first and not the
second.
A divider beside a folded pane is drawn again, with no width to drag and the
button on it as the one way back; the mailbox list's, which carries no button,
still goes with its pane. What 19.0.13.10.0 was right about survives: only one
button ever floats into a header, from one side, and `o_mailpro_lead_*` /
`o_mailpro_trail_*` on the pane row is the room that header leaves for it, so
a title starts beside the button rather than under it.

19.0.20.1.0 takes that button off the line. Centred on a 5px divider it was
half over each neighbour, and neither half was over nothing: on the left the
scrollbar the conversation list runs down its own edge, on the right the first
line of the conversation's header. So the round control everybody liked read
as debris dropped between two panes -- a timestamp half covered, a subject
starting under it, a scrollbar thumb sliding out from behind it.

It sits inside a pane now, never on the boundary, and both of the two sit in
the same one: the conversation, at the end nearest the pane each folds. That
is the pane that never folds, so neither button can vanish with what it
controls, and the two share a header, a height and a horizontal line across
the screen. Only on a tablet, where the conversation and the record take
turns in one column, does a button step into the neighbour on its other
side -- `toggleSide()` is that one choice, `null` on a phone where there are
no dividers to carry anything.

Three things follow. The header gutter is kept whenever the button is there
rather than only when a neighbour is folded, because a gutter that comes and
goes is a title that jumps. The conversation list's header stops being a
sticky block inside a pane that scrolls as one and becomes a row above a body
that scrolls (`o_mailpro_conversation_list_body`), so the scrollbar starts
below the header instead of running the full height of the edge the button is
on. And every pane header keeps the same band at its top (`$mailpro-band`), so
a folder name, a subject and a fold button line up across the screen rather
than each starting wherever its own padding left off.

The control itself is one thing in five places: the mailboxes button in the
top bar, the two on the dividers, the phone's way back to the list and its way
through to the record. One diameter, one icon size, one focus ring, one press,
and two finishes with no third -- flat where it sits in a bar or a header,
raised where it floats over a pane. The chevron is one family too: the mailbox
rows unfolded with a caret while the conversation rows beside them used a
chevron, which is one gesture drawn two ways.

19.0.17.2.0 makes Expand a movement. The record used to take the screen by
the other three panes leaving it: they were dropped from the screen, the
record grew into the space in the same frame, and the way back rebuilt the
Inbox from nothing. Nothing said where the record had come from or where the
mail had gone, which is the whole job of the animation every pane fold on
this screen already has.

It slides now. The record leaves the flex line for as long as it has the
screen -- an overlay the size of the pane row -- and travels from the left
edge its own pane had to the row's, over the three panes it covers. They stay
exactly where they were, at the widths the reader dragged, inert and
answering no pointer, so the way back is the same slide in reverse revealing
a screen rather than assembling one. Three things make it work:

- **The starting edge is measured, not computed.** Three dragged widths, two
  folds and up to three dividers decide where pane 4 begins; the screen reads
  it off the DOM at the press and hands it to the stylesheet as
  `--mailpro-zoom-from`. The way back reuses the number the way in came from,
  because a slide that returns somewhere else is two animations.
- **Keyframes, not a transition.** The class that takes the record out of the
  flex line arrives in the same frame as the class that moves it home, so
  there is no first frame to transition from. An animation does not need one.
- **The overlay outlives the state.** `zoomLeaving` holds it for exactly one
  slide after zoom is off, because a class that is gone is a class that does
  not animate.

Under it, zoom stopped touching the layout at all: it no longer unfolds what
was folded, no longer removes the dividers, no longer decides which panes
exist. What was open or folded before Expand is what is underneath it and
what comes back, which is what 19.0.14.2.0 promised and did by rebuilding.

19.0.17.1.0 gives the phone the same sentence and the mail the room the head
was taking. The one place the cube survived was the phone's way to the Odoo
record, in the conversation head, where the record has no divider to hang a
button on -- so it is the chevron that divider wears when the record is off
screen, pointing the way the boundary moves to bring it in, and unlabelled
like the back arrow at the other end of the same row. `isFolded()` now says
what was already true, that a phone's record is folded until it is zoomed,
which is what the chevron reads to know its direction. The two words it
dropped are half the fix: the head ran to three lines of subject, two of
correspondent and two of Linked-to on a 390px screen, leaving the mail a
third of the phone. Each of those is one line now -- the subject truncated
rather than wrapped, because it is in the list above and the mail below, and
the Linked-to label dropped, because the chip says what it is. The browser
check pins what the head may take, so the next thing added to it argues with
a failing assertion.

19.0.29.2.0 makes the phone read the way a phone mail app does. The panes
are three screens side by side -- the list, the conversation, the Odoo
record -- and a finger moves between them: right is back, left is the
record, and the pane follows the finger before it commits or springs back
(`swipe.js`). The edge of the glass stays the browser's, because iOS Safari
keeps its own back gesture there, and a mail that scrolls sideways keeps its
own scroll. Whichever pane arrives slides in from its side. What made the
mail start halfway down the screen is gone from above it: the top bar is the
list's and hides while a mail is open, Reply floats over the bottom of the
mail where a thumb is, and what the conversation is linked to -- the chips,
the suggestion, the followers -- is the top of the record pane, one swipe
to the right. The record button in the head says when something waits there
with a dot, and it is there on an unlinked conversation too, because linking
one is then the reason to go. The tabs stay over the mail: they decide what
the conversation pane shows, so they belong to it.

19.0.14.2.0 finishes that row. Expand was the one control on the screen
still wearing a label and a grey Bootstrap button, in a header whose whole
job is to stay quiet, and it does the same thing to the same panes as the
buttons in the top bar: it is the same round icon button now, the two arrows
out and the two arrows in, with the label it carried as its tooltip and its
accessible name. Beside it, once the record has the screen, the way out of
the Inbox is a link with the external arrow on it rather than a second
button -- because that is what it is: another URL, another breadcrumb, and
an arrow says so without a word of explanation. What Expand does is
unchanged: the other panes are hidden rather than folded, so whatever was
open or folded before is what comes back. 19.0.17.2.0 makes that literal --
they stay on the screen, under the record, while it slides over them.

19.0.13.7.0 puts the followers back on the screen. The chatter left the
record pane in 19.0.10.0.0 and took the follower list with it, so nothing on
the Inbox said who Odoo notifies about this record. A Followers button now
sits at the right end of the tab strip, beside Activities, and opens the
chatter's own dropdown: `FollowerList` over the record's thread in the mail
store, with Follow, Unfollow, Add Followers and the subtype edit exactly as
the chatter has them. It is not a fifth tab, because the tabs are readings of
the conversation and three names are not a reading. The count on the button
comes from the same `followers` request the chatter makes, so the module adds
a button and a fetch and no list of its own.

19.0.13.6.0 makes that strip the one way a pane comes back, and the chevron
on the divider the one way it goes: the mailbox list, the list and the record fold
alike, and each leaves its divider as a strip named after it. The list folds
now too, because on a tablet a long mail is worth more than the list beside
it and the strip is a tap away; the conversation is still the one pane that
never folds on its own. The chevron grew to a finger's size, so the top bar's
mailbox-list button is the phone's drawer only, where the mailbox list is not a pane with a
divider. Two controls for one fold was the inconsistency this removes.

19.0.12.3.0 did the same to Files. `read_conversation` hands back the
attachments in the shape the web client's attachment store reads, the tab
mounts `AttachmentList`, and a file there behaves the way it does in the
chatter: the same card, the same viewer on a click, the same download and
delete on hover, and an "Attach files" that lands the file on the
conversation's record. The list is the chatter's too -- the record's own
attachments plus the ones that arrived on the mail -- because reading only the
messages would have made an upload from this screen disappear on the next read.
Our own rows were a link and a size: they looked fine, could do none of that,
and were a second implementation of something Odoo maintains.

19.0.12.2.0 stopped drawing the Activities tab itself. It is Odoo's own
`mail.Activity` component now -- the same card the chatter draws -- so the
activity type's icon, the three state colours and Mark Done / Edit / Cancel are
the platform's and cannot drift from it. The card reads its activity out of the
mail store rather than out of a dict, so the tab makes the second call Odoo's
own activity popover makes (`activity_format` on the ids `read_conversation`
already returned) and inserts the answer. The one thing this screen adds is the
question the chatter never has to ask: which record the follow-up sits on,
drawn only when the conversation touched more than one.

19.0.7.7.0 put the seven screens under one submenu instead of hanging each off
`base.menu_email` directly. Interleaved with Odoo's own Emails / Templates /
Aliases entries they read as seven unrelated features rather than one module,
and two of them shared a sequence, so their order was whatever the loader
happened to do. The section header is declared once in `views/pan_mail_menus.xml`
— listed first in the manifest, because every other view file hangs a menu off
it — and `tests/test_menus.py` fails if a new screen goes back to the old habit.

`pan.mail.account` holds the credentials that used to live on `res.users`. An
account with a `user_id` is a person's own connection; an account with none is a
service account — how a Gmail shared mailbox works, where the address is a real
Workspace account with no Odoo user behind it. A mailbox manager signs it in
from the mailbox form (`action_sign_in_as_address`, 19.0.40.0.0): the round
carries its nonce in the session (`ADDRESS_SIGN_IN_KEY`), forces Google's
account chooser, and the callback stores the tokens on the account with no
user only when Google names exactly the mailbox's address. Before that the
only round stored a sign-in on the person who pressed it, so the guide's "sign
in as sales@" could not be done without disconnecting yourself first.
On Gmail a token reaches `users/me` and nothing else, so the owner's sign-in
serves a mailbox only when it is signed in as that address
(`GoogleGmailClient.resolve_receiving_account`, 19.0.40.2.2). Every other
address, the notification mailbox included, is its own service account, and
the screens call it shared: Google types it a `user`, but no person's sign-in
is behind it. Lending the owner's token read the owner's inbox under the other
address's name and sent as the owner (Dorset, 19 Nov 2026).

### Module structure

```
pan_mail_pro/
├── models/
│   ├── mail_provider_client.py    # mail.provider.client -- the contract + registry
│   ├── providers/                 # The only place provider payloads are understood
│   │   ├── microsoft/graph_client.py
│   │   ├── google/gmail_client.py
│   │   ├── imap_smtp/imap_client.py
│   │   ├── mime_utils.py          # Outgoing message build, shared by every sender
│   │   └── http_utils.py          # One retry-and-throttle loop for the two HTTP clients
│   ├── pan_mail_mailbox.py        # Mailbox config + routing + provider dispatch
│   ├── pan_mail_account.py        # Per-address credentials, and the identity behind them
│   ├── pan_mail_mailbox_access.py # What one sign-in may do with one mailbox, as the provider last said
│   ├── pan_mail_provider.py       # The application registration: one row, no toggle (§9.13)
│   ├── pan_mail_license.py        # The link to a Pantalytics account, the heartbeat, sync_allowed()
│   ├── pan_apps.py                # Mail Pro's section on pan_apps' heartbeat, and its answer onto the license
│   ├── pan_mail_domain.py         # Internal domains + the fail-closed gate
│   ├── pan_mail_setup.py          # Setup vs syncing: the setup answers 2 to 5
│   ├── pan_mail_fetcher.py        # Incoming processor (provider-neutral) + the gate ladder
│   ├── pan_mail_matcher.py        # Thread matching rule ladder
│   ├── pan_mail_thread_index.py   # pan.mail.message.ref + pan.mail.thread.link
│   ├── pan_mail_routing_log.py    # Where each incoming mail landed and why
│   ├── pan_mail_coverage.py       # Coverage report (TransientModel)
│   ├── pan_mail_conversation.py   # Read side of the Inbox screen (AbstractModel)
│   ├── pan_mail_draft.py          # The saved composer, private to its author
│   ├── pan_mail_error.py          # One row per failure the module caught (§7)
│   ├── neutralization.py          # Is this database a copy?
│   ├── hosting.py                 # Where this Odoo runs: sh, cloudpepper or self_hosted, off the environment
│   ├── ir_mail_server.py          # A copy's outgoing From, put in place where Odoo builds the message (§9.9)
│   ├── mail_mail.py               # Outgoing override + route resolution
│   ├── mail_message.py            # Threading keys + communication lens
│   ├── mail_thread.py             # A message the sync imported notifies nobody
│   ├── mail_compose_message.py    # Send From dropdown + setup warning
│   ├── mail_alias.py              # Alias display: name only, or name → target on the Routing row
│   ├── ir_http.py                 # The session flags the browser reads
│   ├── res_users.py / res_partner.py / res_config_settings.py
│   └── encryption_utils.py        # Fernet encryption
├── compat.py                      # The Odoo series seam: every name 18, 19 or 20 spells
│                                  # differently, resolved once against the running Odoo
│                                  # (docs/plans/multi-version.md). Model files import from here
├── controllers/main.py            # /mail_pro/connect, the two OAuth callbacks (one handler),
│                                  # /mail_pro/microsoft/return -- see §12, The routes
├── migrations/                    # One folder per schema-changing release -- see migrations/
├── views/  data/  security/  static/
├── tests/                         # see §12
└── tools/                         # CI helpers
```

There is no `wizard/` directory. Connecting an account is a controller redirect,
not a wizard.

### Two phases: setup, then syncing

The module is either being **set up** or **syncing**. `pan.mail.setup` owns the
difference, and everything that carries mail asks it rather than checking a
condition of its own.

| # | Step | Answered by |
|---|------|-------------|
| 1 | Pantalytics account | `pan.mail.license.sync_allowed()` — a gate of its own, not in `pan.mail.setup`, because its refusal names the state the link is in (§9.17). The card shows the provider row once it is answered, and keeps it after |
| 2 | Email provider | the in-use `pan.mail.provider` row, with its application registration complete — or, for IMAP, its accounts |
| 3 | Internal domains | at least one `pan.mail.domain` row |
| 4 | Mailboxes | a row, not a gate: one mailbox that is not stopped and has working credentials (`_has_working_credentials`) |
| 5 | Notification mailbox | a mailbox with `is_notification_mailbox` ticked that can send, or while none is ticked, an administrator's own mailbox that can (#509) |

Steps 1, 2, 3 and 5 are mandatory; step 4 is a row on the card and not in the
phase (#415), so sync starts on the same answers as before. There is no partial service: while the phase is `setup`
the incoming cron returns without fetching, "Try again" refuses with the step
that is missing, and internal notifications queue with a readable reason instead
of being cancelled. Nothing here has an opinion once the phase is `syncing`.
One answer may come undone without taking the phase back: the sign-in of the
mailbox that sends the system email expiring after the first run
(`_sender_signed_out_since`, read by `blocking_step`). The other mailboxes keep
syncing, that one does not and is red with its fix, and the mail it should send
fails with its own reason. An empty domain list, a provider without its
registration, or no mailbox for system email at all still stop everything.
`answers()` is unchanged, so the heartbeat's `setup` still says it is down.

Three properties are worth naming, because each was a bug first:

- **The card is the status (#508).** There is no banner at the top of the
  settings page. One card of rows (`res.config.settings._setup_rows()`, drawn
  by the `mailpro_rows` widget): Pantalytics Account, Email Provider,
  Mailboxes, each a label, a grey value and a chevron, the whole row
  the click. Red is a count badge in place of the value, nothing under the
  label, and only for what broke after set-up (a stopped mailbox is a red 1
  on the mailboxes row; why is on the page the row opens). During the first set-up there is no red: rows appear one step at a
  time, the first one not done reads "Set Up", and a row once reached never
  hides again. The Notification Mailbox is not on the card; it is a row of
  the Email Provider level (`pan.mail.provider.level_rows`), with one grey
  footer naming the mailbox that sends while none is ticked (#509).
  `docs/plans/setup-flow.md` is the design.
- **The first run is proved, not configured (Setup v3, 19.0.54.0.0).**
  Until the first run is over (`pan.mail.setup.first_run_done`: Start Sync
  was pressed, the parameter `pan_mail_pro.first_run_done`, or a mailbox
  already syncs) the card's group carries "N of 3 · Mail on your records",
  N the rows reached, and the Mailboxes row stays its step whatever the
  mailbox says. The steps, each a state of a screen that exists:
  the Email Provider level asks the Provider as a pop-up in its row and
  offers that provider's sign-in; a sign-in Microsoft held for an
  administrator's approval comes back as a red row on that level with Copy
  Approval Link (`SIGN_IN_OUTCOME_KEY`, the session's). So does one that
  never came back: Microsoft's "Admin approval required" page has no way
  back to Odoo, so a sign-in through the Pantalytics app still unanswered
  `SIGN_IN_UNANSWERED_AFTER` (five minutes) after its start reads as the
  same approval, there and on the reader's own My Preferences rows (#519).
  Any answer spends the round, a new start restarts the clock. One made as an
  address other than the admin's own as a red Other Account with Sign In
  Again. Signed in, the callback **proposes** the internal domains (the
  address's own and the tenant's verified ones, `tenant_domains` on the
  contract, Graph's `/organization` under `User.Read`) into the parameter
  `pan_mail_pro.proposed_domains`, and saves nothing: the gate stays shut
  until the admin ticks them on the Internal Domains level and presses Save
  Domains, which makes their own mailbox with its sync off
  (`claim_first_mailbox`). That mailbox's page is then the test mail
  (`pan.mail.mailbox._first_run_groups`): Send Test Mail to an outside
  address, posted on that address's contact through this mailbox; the
  reply is the next emailed message on the same contact from somebody else
  (Check Now runs the mailbox once); after `REPLY_WAIT` it reads No Reply
  Yet. On a copy the mail goes to the catcher (§9.9) and the run carries on.
  The later steps show from the start, grey until their turn, and any other
  mailbox whose sync was never on has the same page (`_shows_first_steps`).
  A mailbox made with New syncs from Save and has the test mail and the reply
  as a card on its ordinary page, until mail came in (`_shows_mail_steps`).
  No model: the address and the message are two columns on the mailbox,
  and the reply is found, not stored.
  **Writing from the mailbox ends it too** (19.0.58.2.0). Somebody who skips
  the test mail and mails a customer from the chatter expects the answer, so
  the first mail a person sends from a mailbox the first run made switches
  its sync on, at the level it has, as Start Sync does, and leaves one line
  in the mailbox's chatter (`_start_sync_after_send`). Not for the test mail,
  Odoo's own mail or a copy. `sync_starts_on_send` marks such a mailbox: set
  where the first run makes one, cleared by any write to `sync_enabled`. So a
  sync somebody switched off stays off, and mailboxes from before this
  version, which have no mark, are left alone. It runs after the mail is out,
  in its own savepoint, and skips when a row it needs is locked.
- **Half a provider is no provider.** Choosing one and filling in its
  application registration were two steps; a provider without its registration
  cannot do anything, so they are one answer. Two steps that can never be
  usefully half-done are one step wearing a costume.
- **"Has anybody connected yet" is not a step.** It was one, and it asked the
  question in the abstract before there was anything to send. It is a property
  of the notification mailbox instead: on a consent-screen provider that
  mailbox's owner must have signed in, enforced where the box is ticked. On
  IMAP the credentials belong to the address rather than to a person, so the
  owner's own connection says nothing and the constraint does not ask. An admin
  connects their own mailbox from their profile like every other user; there is
  no second door on the settings card; the first sign-in also creates the
  signer's personal mailbox and, while the list is empty, their internal domain.
- **The answers are about the database, not about the reader.** "Connected"
  means *some* account on the provider is connected. A second admin opening the
  settings page must not be told the product is unconfigured because they
  personally have not signed in. The Connect button keeps its own user-scoped
  question; the phase does not.
- **Order is the contract.** Domains come before mailboxes even though a
  reader would name them the other way round: a mailbox refuses to be created
  while the domains are unanswered, and meeting that as a validation error
  after the fact is worse than being asked in order. The provider comes first
  because it is the one every mailbox needs — you cannot create a mailbox on a
  provider nobody has chosen.
- **Inviting the team is not a step.** Mail flows with one connected
  account, so a colleague who has not signed in is a rollout task, not a gate,
  and the invite button lives on the user list, where the users are. A second
  copy in Settings was a second front door to one action.
- **Done is configuration only (#391, #415).** Five answers done
  (`pan.mail.setup.up_and_running`, read off `step_dots`) is the heartbeat's
  `setup.done`, and the Pantalytics app walks the person to their first mail
  from it. The settings page drew this as an up-and-running line with
  confetti until #508; a card with no red and no "Set Up" says the same.

---

## 2. Mailbox types

| Type | Who sees it? | Whose credentials? | Use case |
|------|--------------|--------------------|----------|
| **Personal** | Only owner | Owner's | User's own mailbox (john@company.com) |
| **Shared** | Everyone | Sender's own on Microsoft 365; the address's own on Gmail and IMAP | Team mailbox (sales@company.com) |

**Notification** is not a type. Exactly one mailbox has `is_notification_mailbox`
ticked, and system email goes out from it with its owner's credentials. The tick
box is editable straight from the mailbox list: ticking one unticks the other
(`_hand_over_notifications`), and unticking, archiving or deleting the last
one is refused with "Pick another mailbox for notifications first."
(`_refuse_losing_notifications`), so there is never zero and never two. Only
deleting every mailbox at once is allowed: that is a database back before
setup. The settings page has no form of its own
for it, it reports which mailbox carries it. It used
to be a third Type value, which forced "personal or shared?" to be answerable
with "neither" and made every rule about types carry an exception. As a tick box
it is a property of one mailbox, and the one exception left is explicit: the
notification mailbox is personal but sendable by any author, because that is the
job it exists to do.

**Until one is ticked, an administrator's own mailbox does the job** (#509,
`mail.mail._admin_notification_mailbox`). A dedicated `notifications@` has to
exist at Microsoft or Google first, and that was the step customers could not
take alone: Qubic named one their tenant did not have, setup stood on step 5
and the fetch cron failed every minute. So `_notification_mailbox()` answers
the ticked mailbox, and while none is, the oldest personal mailbox of an
active, internal `base.group_system` user. One answer, never "the first whose
credentials work": an expired token must not move everybody's system mail to
another person's mailbox, and a copy (no credentials) must name the sender
production would. A broken one fails with its reason. Every reader asks that
one method (the route, the phase, step 5, the sync constraint), so the
fallback finishes setup and sync starts. It sends only system email that stays
inside the company (`_fits_admin_fallback`): every recipient partner and every
address an internal user's. Mail to a customer, a portal user's password reset
or an auto-reply to an outside sender would leave from a person's Sent Items,
so it waits for a ticked mailbox as before #509. Step 5 is amber, done with a
recommendation: the address, and "We recommend a dedicated notifications
mailbox". Ticking a mailbox later is the whole switch. Only while *nothing* is
ticked: a ticked mailbox that cannot send fails saying so and is never quietly
replaced, and a copy routes to the same fallback among its archived mailboxes.
A colleague's mailbox is never the fallback: a plain user's sign-in does not
decide where everybody's password resets come from.

Which credentials a mailbox runs on is asked of the provider
(`resolve_sending_account` / `resolve_receiving_account`), never assumed by the
caller: only Microsoft 365 lets one person send as another with their own token.
On Gmail and IMAP/SMTP a sign-in opens its own mailbox and no other, so the
owner's serves only an address it is signed in as. Any other mailbox is not
signed in until its own account exists, for reading, sending, the live folder
and every health mark alike.

**The table above is the sending policy, not what the screen calls Type**
(#371). `mailbox_type` (string "Sending policy", stored, never on screen) is
the rule below, and every reader that asks who may send from a mailbox or
with whose token reads it: the record rule, the composer's domain,
`_is_sendable_by`, the clients. The **Type** column and the
form show `provider_type` instead, unstored: what Microsoft 365 or Google
says the mailbox is, through `ADDRESS_KIND_TYPES` in
`mail_provider_client.py` (user and alias are Personal, shared and
room/equipment are Shared). While the kind is `unknown` (not checked yet,
or a grant without `MailboxSettings.Read`) the owner rule stands in; an IMAP
login (`account`) or no mailbox at all (`none`) leaves Type empty. The notification flag never
reaches it, which is how `notifications@` came to read Personal.

The policy is derived, not asked (`_compute_mailbox_type`, stored). No provider
answers "personal or shared?" well enough to build a form on: Graph exposes
`mailboxSettings.userPurpose`, but only to a token that already has rights on
the mailbox being created and a scope the module does not request; Gmail has no
shared mailboxes, only accounts and delegation; IMAP has a login. What the
module means by the word is a policy, who may send from here and with whose
credentials, and that follows from the owner. An owner on their own address
(one their grant or their user record carries, or one the provider listed as
the same mailbox: an alias or a second domain, `pan.mail.account.own_addresses`
from Graph's `/me` `proxyAddresses`, #506) is personal. No owner, or an owner
on some other address, is shared. The list is asked at consent and, for a
grant stored before that, once by the access check on the one shape it
changes (the owner's own sign-in on an address that reads as shared); the
string match is the fallback wherever the provider cannot say. The consent
callback claims a mailbox at another of the sign-in's addresses instead of
creating a second one for the same mail: the person's own row, as sudo, so a
plain user connecting their own alias meets no manager check (#507). An
unowned row or somebody else's at an alias is left alone and logged, and the
mailbox at the signed-in address is created as usual. An unowned row at
the signed-in address itself becomes the person's when it is the address on
their user record (`_is_waiting_for`): somebody made the mailbox before its
person signed in. It then starts at Replies, from that day. Addresses match whole,
lower case. The hourly check never turns a shared mailbox that a colleague
has as default personal: the alias is held out of `own_addresses` and the
mailbox's chatter says so (`_hold_shared_in_use`). `own_addresses` is a
mailbox manager's field. The notification mailbox is personal
whatever its address. 19.0.7.18.0 removed the radio button and recomputed the
rows that predate the rule.

**Personal** — auto-created when a user connects (if the admin setting allows).
`owner_user_id` links it to its owner, and only the owner sees it in the
composer dropdown.

**Shared** — on Microsoft 365 each user sends with their **own** OAuth token, so
they need `Mail.ReadWrite.Shared` in Azure and SendAs rights in Exchange. On
Gmail and IMAP/SMTP the address is its own account with its own credentials and
no owner; nothing is borrowed from the sender.

**Notification** — for system mail (activity reminders, mentions). Uses the
owner's token, and only one may be active. **Required before any mailbox can
enable incoming sync**, because mail triggered by an external author has to go
out from somewhere; an administrator's own mailbox counts while none is ticked.

### Connected as

The address the provider reported at consent is the account's `email`, and it
is not necessarily the user's own: a person who signs in to Odoo as a
colleague connects whichever identity they consent with. Since 19.0.25.0.0
that address is what "connected" shows, rather than a tick --
`res.users.x_pan_mail_connected_as` on My Preferences, on the user form and
as the Users list column, where the administrator reads at a glance that one
user sends as somebody else. Nothing refuses it: `_store_tokens` already refuses the one
case that breaks things, switching identity while the old one still works.

Since 19.0.28.0.0 the account keeps the rest of what the provider said about
the sign-in, beside the address: its stable id (`provider_user_id`: the Entra
object id, Google's `sub`), the principal name an administrator sees in the
directory, the display name, the tenant (`tid`, or the Workspace domain `hd`)
and the scope line of the grant. All of it comes off `/me` and the id_token
in the consent callback (`read_user_info`), none of it is typed, and the
tenant is checked there: a sign-in from another directory than the
registration's, or a consumer Google account, is refused with the reason
(`identity_refusal`, `oauth.tenant_mismatch`) rather than failing at the
first send with a 404 that reads like a missing right.

The mailbox form is one page (#420). On a personal mailbox, the owner rule
(`owner_is_address`, the address is the owner's own) hides Owner: whoever
connected it owns it, and changing that is archiving the mailbox and
connecting again. On any other address Owner is a plain field. The test is
the owner rule, not `mailbox_type` (which the notification flag turns
personal) nor `provider_type` (which calls the Emovr shape personal).

### Verified access

Until 19.0.28.0.0 the module did not ask the provider whether a sign-in could
reach a mailbox: a check button was built and taken out again in one release,
on the argument that a person who cannot send from a shared mailbox finds out
at the send. At Emovr the person who found out was the customer, seventeen
quotations later, while every mailbox read healthy (#266). So the question is
asked now, and the answer is kept where every screen reads it.

**Two words for one address.** `mailbox_type` stays Odoo's policy question --
who may send from here, with whose credentials, derived from the owner, and
not on screen. `address_kind` is the provider's factual one -- what is at
this address, and what the Type column reads (`provider_type`) --
and is written by the check, never typed: `user`, `shared`, `alias`,
`resource`, `none`, `account` (IMAP: a login that opens a mailbox is one),
`mailbox` (Microsoft without the inspection scope: the inbox answered, so a
mailbox exists, and which kind was not asked), or `unknown` until asked.
`mailbox` never overwrites a more specific kind an earlier check found, and
does replace `none` once the address has been created. Read together they name the Emovr shape: a `user`
kind on a `shared` type is a person's mailbox owned in Odoo by a sign-in on
another address, which Exchange will not let near it without rights admins
rarely grant on a user mailbox, and the status line says so with both ways
out.

**The table.** `pan.mail.mailbox.access` holds one row per (mailbox, sign-in):
`can_read`, `can_send`, each yes / no / unknown, and the provider's own
sentence for a refusal. Two writers and nothing else: the check
(`pan.mail.mailbox._verify_access`, which calls the contract's
`inspect_mailbox`) and the send path (`mail.mail`, which writes what a real
send met: `yes` on delivery, `no` on a refusal the client tagged
`ERROR_ACCESS_DENIED`). `unknown` is the honest default. Microsoft cannot say
whether a sign-in may send as an address without a send ("It's not currently
possible to use Microsoft Graph to query which mailboxes the authenticated
user has permissions for"), and an SMTP server's 250 to MAIL FROM proves
nothing; Gmail is the one provider where Send As is a lookup
(`sendAs.list`), so there the row is complete after the check alone.

**When it runs.** Never in a constraint and never on opening a form; both
would put an HTTP call where the ORM expects none. At the consent callback,
for every mailbox the new sign-in serves, so the person who just consented
sees the answer on the screen they land on. Once an hour per mailbox under
the sync cron, in a savepoint of its own, and before the sync when Try again
is pressed. The hourly check covers every active mailbox, sync on or off
(`pan.mail.fetcher._verify_unsynced_mailboxes` for the ones the sync loop
does not read): a team mailbox is usually named before its sync goes on,
and it is the one nobody has seen exist yet. The form asks nobody to check anything (#420): a refusal reaches
the status line with what to do about it (`_access_sentence`).

**The probes, per provider.** Microsoft: `GET /users/{address}/mailFolders/inbox`
with the sign-in's token is the Full Access probe; `mailboxSettings/userPurpose`
is the kind; `GET /users/{address}` in the directory tells a mailbox's own
address from an alias on it, since Exchange resolves any proxy address and
the directory only principals. The last two need `MailboxSettings.Read` and
`User.ReadBasic.All`, which the consent request carries only when the system
parameter `pan_mail_pro.graph_inspect_scopes` is set (19.0.28.1.0): a scope
the customer's registration does not hold turns every reconnect into an
admin-approval screen, so by default the request is the sending grant and
nothing more. The check reads `granted_scopes` and does not make a call that
would 403 for want of consent, because that refusal cannot be told from one
of rights; without the scope (an empty `granted_scopes`, a grant older than
the field, included) the two rungs are skipped in silence and the kind stays
`mailbox`, which no screen colours: the Type falls back to the owner rule and
the Verified badge says the rest. Nothing a sending grant holds tells shared
from user (getMailTips was checked; provider-probes.md). Gmail: the profile call is
the read (a mailbox is read by its own sign-in or not at all), `sendAs.list`
is the kind and the send answer. IMAP: `SELECT INBOX` read-only, then `MAIL
FROM` and `RSET`: a 5xx is a refusal with the server's line. The response
matrix, with every cell's status (documented, observed, unverified), is
`docs/research/provider-probes.md`.

**An outage is not a refusal.** A 5xx, a 429, a name that does not resolve or
a dropped connection leaves the question unanswered (`outage` on the answer,
every provider): the row keeps what it last said, the ledger gets
`access.check_failed`, and the next hour asks again. Only a refusal the
provider spoke writes a no.

**Who reads it.** `health_status` (`_access_problem`: a `none`, `resource`
or `alias` kind, a reader refused, a system or personal sender refused, are
errors; a refused sender on a shared mailbox, the Emovr shape, a grant to
reconnect, are warnings), `status_message`, the mailbox's Access level,
step 4 of `pan.mail.setup.step_dots` (done only once the owner's sign-in has
been seen to read *and* send from the notification mailbox; the phase keeps reading the credentials so no
database stops syncing at the upgrade), the red count on the Mailboxes row, and
the heartbeat through the `access.*` error codes. The Mailbox access list
under Settings → Technical is the raw table.

A send Exchange refuses on delegation (`ErrorAccessDenied` on the draft,
`ErrorSendAsDenied` on the send, and `ErrorItemNotFound`, the store's
phrasing of the same missing Full Access) lands in `failure_reason` as a
sentence naming the **account's** address, the identity Exchange refused,
rather than the Odoo user, who may be somebody else, and the two rights to
grant.

---

## 3. Sync modes and filtering

> **Shipped, with two exceptions.** The counterpart rule and the gate ladder
> below are the current code; so is the boundary in §9.10. Still design rather
> than code: the BCC allow-list, the "no follower from CC" limit and the
> inbound half of the takeover (§10), tracked in
> [#37](https://github.com/pantalytics/pan_mail_pro/issues/37) and
> [#38](https://github.com/pantalytics/pan_mail_pro/issues/38).


### Replies need no setting; the rest is one ladder

The mailbox form asks one question, and it is not "should this mailbox be
read". Every mailbox that can be read is read, because a reply to something Odoo
sent belongs on the record it continues. A chatter thread showing the question
and not the answer is the failure this module exists to prevent, so it is not a
preference. Sending is not asked either: whether an address is used is decided
per message, in the composer's Send From.

The question is `sync_level`: how much of this mailbox does Odoo read back? Four
answers, and each keeps strictly more than the one above it:

| `sync_level` | Stop | Label | Adds |
|---|---|---|---|
| `replies` | Replies | Replies | nothing; the inbox is read for replies and that is all |
| `both` | + sent replies | Received and sent replies | the Sent folder, for the owner's own replies to threads Odoo already has |
| `contacts` | + existing contacts | Replies and existing contacts | conversations started by an existing contact |
| `everyone` | + new contacts | Replies, existing and new contacts | conversations started by a new contact, who becomes one |

The control is a slider with four stops (`static/src/js/sync_level_field.js`,
the `mailpro_sync_level` field widget). Above it one line says what Mail Pro
does (it links each conversation to one record, a contact being one) and that
the mail app keeps every email; it is the field's explanation, so the field has
no `help`. Under it one grid shows which emails reach Odoo (#419): five rows in
two groups, Receiving (Replies, New conversation from an existing contact, New
conversation from a new contact) and Sending (Replies from your mail app, New
conversation from your mail app), against one In Odoo column that follows the
slider. Replies are in at every stop, a new conversation started in the mail
app at none, and each stop above the first turns on exactly one more row, which
is what makes it a ladder rather than a menu. An empty mark is a row a higher
stop brings in, so the top stop leaves none empty; the row no stop brings in
says Never instead of drawing a mark that waits for a stop that does not come
(#513). One line under
the grid names what no stop lets in (internal domains, Block Email Sync). The
grid is a claim about the gates, so `tests/test_sync_level_slider.py` holds the
widget's rows to `_reads_sent_folder`, `_syncs_new_conversations` and
`_syncs_strangers`, and the sent row that is never in to `_gate_wanted`'s
refusal in `tests/test_incoming_gates.py`.

#257 removed an earlier five-row table under the radio as repeating the labels.
It did not: the labels say which rung, only the picture says where the mail
ends up, and #390 brought it back in two columns instead of three.

**Why one field.** 19.0.7.6.0 split a three-way `sync_mode` into two switches
and a scope, so that asking to receive mail no longer silently copied everything
the owner wrote in Outlook. Right fix, wrong shape: three independent answers
made eight combinations, and two of them were nonsense. Reading Sent Items
without reading the inbox, or syncing new mail while the owner's own answers
stayed out, both leave half a conversation on the record, the very thing the
reply rule exists to prevent. 19.0.8.0.0 folded the three into one ladder with
no such rungs. `_folders_to_sync()` is still the only place that maps a setting
to a folder, and `_gate_wanted` the only place that decides what may enter; the
mailbox answers `_reads_sent_folder()`, `_syncs_new_conversations()` and
`_syncs_strangers()`, three names for the rungs of one field.

**Sending has no rung of its own.** A sent item enters on one door: it answers
something Odoo already holds. Mail the owner wrote in their own client that
starts something new stays out at every level, even to a contact Odoo already
has. Where such a mail belongs -- the contact, a lead, an opportunity -- is a
question the module cannot answer yet, and guessing it wrong scatters chatter
across records nobody asked for. Answering something Odoo already holds has one
obvious home, so that is the case that syncs.

A sent item the matcher cannot place lands on the correspondent as a
`sent_item`, with the owner as its author, in either routing mode. It never
creates a lead or ticket through the alias: that path builds the record from
the mail's From, which for a sent item is us -- so a reply our user wrote
became a ticket opened by the customer, showing the customer as the sender of
our own words. The case is real in team mode, where the matcher is told to
keep `res.partner` out of its answers and a reply to a conversation held on a
contact therefore matches nothing.

**The Sent folder is opt-in and the Inbox is not**, because nothing in Sent is
ever waiting for Odoo: every sent item is either mail Odoo itself sent (dropped
by the loop guard) or a copy of correspondence Odoo was never part of. The Inbox
holds replies, which are.

### What each level needs from the provider (#512)

The ladder reads at most two folders, and only two rungs change what is read:
`both` adds the Sent folder (`_folders_to_sync`), and `contacts` / `everyone`
change what `_gate_wanted` lets in from an Inbox that is read at every level.
So the provider's side of the ladder has two steps, not four. The sync is
read-only on every provider: Graph and Gmail list and GET, IMAP selects
read-only and fetches `BODY.PEEK`; the read state is mirrored into Odoo, never
written back by the sync. The calls and their answers are in
`docs/research/provider-probes.md` (*What each sync level reads*).

| `sync_level` | Mail Pro reads | Microsoft 365 | Google Workspace | IMAP/SMTP |
|---|---|---|---|---|
| `replies` | Inbox since the cursor: list, then headers, body and attachments of each mail the ladder has not refused | the default grant (`Mail.ReadWrite`, `Mail.ReadWrite.Shared` for a mailbox not the sign-in's own). On a shared mailbox, **Full Access** for the owner's sign-in; without it rung 2 says 403 and nothing is read, so replies never arrive | `gmail.modify`, signed in **as the address**: a token reads `users/me` only, so a shared address is its own account (`_service_account`); Gmail delegation does not help | the login may `SELECT INBOX` |
| `both` | + the Sent folder, same calls, its own cursor | the same grant on the same mailbox's Sent Items. A person replying in Outlook *as* a shared mailbox leaves the copy in the shared mailbox's Sent Items only when Exchange is told to (`MessageCopyForSentAsEnabled`); otherwise it sits in the person's own Sent Items and the rung reads nothing | the same: the `SENT` label of that account | the login may `SELECT` the folder flagged `\Sent` (RFC 6154), else the admin's override, else `Sent` |
| `contacts` | nothing more from the provider; `_gate_wanted` also lets in a new conversation from a contact Odoo has | as `both` | as `both` | as `both` |
| `everyone` | nothing more from the provider; the sender becomes a contact in Odoo | as `both` | as `both` | as `both` |

Three requirements sit beside the table, not in it. Every level above `replies`
needs a notification mailbox (`_check_notification_mailbox_for_sync`) and, on a
Microsoft shared mailbox, an owner whose sign-in reads it
(`_check_owner_required`). **Send As** is never a sync requirement: the sync
sends nothing, and a reply from Odoo needs Send As at every level alike. And
none of the four needs a scope the sending grant lacks; `MailboxSettings.Read`
and `User.ReadBasic.All` only explain a refusal (rungs 3 and 4).

What `pan.mail.mailbox.access` can check today: `can_read` is rung 2 on the
Inbox, which covers `replies`, `contacts` and `everyone`. `both` also needs the
Sent folder, and no probe reads it yet: a Full Access grant covers both folders
on Microsoft and the account's own labels on Gmail, so the gap is real only on
IMAP, where a server may refuse one folder and not the other.

`mailbox._syncs_more_than_replies()` is the question the health status, the
credentials check and the constraints ask: did somebody climb above the bottom
rung? A Microsoft shared mailbox that only sends has no credentials of its own,
and reply sync being best-effort on top is what keeps it from turning red. A
NULL level counts as the bottom rung, so the unanswered question falls the safe
way.

`routing_smart` (the interlock that kept AI auto-routing off) and
`queue_unknown_contacts` (hold unknown senders in the triage queue) went with
the features they guarded in 19.0.7.0.0.

### Internal domains are a gate, not a preference

`pan.mail.domain` is the only place that answers "is this address one of ours?",
and it is a table: one row per domain, cleaned on the way in so a pasted address
or a stray `@` lands as a bare domain. **No mailbox can exist while the table is
empty**, and a sync run aborts if it is emptied later.

The gate sits on the mailbox rather than on the sync switch, because a mailbox
is the moment Mail Pro takes over the company's mail: the SMTP takeover fires
there and sending starts there. Gating only the switch left the setting reading
as an option belonging to sync — which is exactly how it read right up until it
mattered. Not at install, though: an empty database has no domains to derive
and nobody to protect.

**Empty is the only refusal.** What the list contains after that is the
admin's call: a mailbox on a domain they left off is treated as external, which
is the setting doing its job. `suggest_domains()` reads the domains this
database can demonstrate belong to the company — its mailboxes and its internal
users' own addresses — and offers them as one button beside New on the
Internal domains list while it is still empty (`action_add_suggested`;
settings step 3 only reports, #382), so nobody has to type them on day one. The users are the source that
matters: a company that acquired another has colleagues on its domain long
before it has mailboxes on it.

Two exclusions, both load-bearing. Portal users, since a customer with a login
is not the company. And public mail providers, since a colleague whose Odoo
login is a personal address would otherwise put `gmail.com` on the internal
list — and an internal domain stops mail being synced, so that one setting
silently stops logging every customer who uses the same provider. The dropped
case is a company that genuinely runs on a public domain: it gets no help from
the suggestion and types its domain in by hand, which is rare, loud, and
recoverable in one field. The reverse error is none of those.

This used to read `mail.alias.domain`, where "no domains configured" meant
"nothing is internal" — so a database that never set it up synced every
internal email into Odoo. Fail-closed, because the failure mode is a data leak.
Alias domains still feed `suggest_domains()`; they no longer decide anything,
and neither the Odoo host (`web.base.url`) nor anything under `odoo.com` is
ever suggested (`_is_hosting_domain`): Odoo.sh puts the alias domain on
`<database>.odoo.com`, and a fresh database offered exactly that as the
company's domain (3 Nov, #382).

**One domain is added without asking.** The list outlives a change of provider,
so a move from Microsoft to Google left it with the old tenant's domains only.
A manager's first sign-in adds its own domain when no sign-in on the current
provider is on a listed one, and the sign-in notice says so
(`pan.mail.setup.add_new_provider_domain`). It never removes one, and it leaves
a list that fits the provider alone.

**The filter has no off switch.** Not globally and not per mailbox -- see
§9.12. The one exception is not a switch: the mailbox owner may add a single
internal mail by hand, from the live read of their own mailbox (§1,
`import_live_message`). The sync itself never imports internal mail.

### The gate ladder

Whether a message may enter Odoo is decided by an ordered list of named gates,
the same shape the matcher uses to decide where it goes (§4). Order is the
contract: a gate may assume every gate before it passed, and may leave what it
resolved in the context for the ones after it.

| # | Gate | Refuses | Leaves a trace | Quiet |
|---|------|---------|----------------|-------|
| 1 | `_gate_odoo_originated` | our own `X-Odoo-*` headers came back, and `X-Odoo-Db` says they are ours | no | no |
| 2 | `_gate_duplicate` | Message-ID already in `mail.message` | no | **yes** |
| 3 | `_gate_counterpart` | a sent item with no recipient | no | no |
| 4 | `_gate_internal_domain` | every party to the mail is ours | no | no |
| 5 | `_gate_blocked_contact` | `x_email_sync_blocked` | no, deliberately | no |
| 6 | `_gate_wanted` | not a reply, and not what the mailbox asked for | no | no |

A `Skip` carries a reason, a detail and `quiet`. Every refusal is one log line
naming the mailbox, the Message-ID, the gate and the reason, and nothing else.
`quiet` drops that line to DEBUG: only the duplicate gate sets it, because an
overlapping fetch window is normal on IMAP and a refusal there is the system
working. At INFO it would drown the log.

Gate 3 is where direction lives: the inbox reads the `From`, Sent Items reads
the `To`. It collects the candidates and gate 4 chooses among them, so the whole
internal decision sits in one place rather than being split by direction — which
is how gate 4 came to guard one folder and not the other.

19.0.7.0.0 removed the queue a gate could file into, which had made "does this
refusal leave a trace?" a per-gate choice; the property that choice protected
is unconditional now, and `Skip` has no `record` field any more.
Gate 5 in particular must leave no trace at all, since a block list is an
objection to processing and any row naming the person would be processing.
A mail refused for its sender comes in later by widening the mailbox's sync
mode, which re-reads it from the provider.

Adding a rule means adding a method and a line to `_gate_rules()`. Before this
existed the decisions were bare `return False` statements strewn through a
two-hundred-line method, which is how gate 4 came to guard one folder and not
the other.

Gate 2 is broader than its name: "already in Odoo" is answered by
`pan.mail.matcher._resolve_message_id()`, which reads the ref index — including
the id the provider minted when *we* sent the mail — as well as
`mail.message.message_id`. So a mail Odoo sent, filed in Sent by the provider
and read back on the next run, is refused there rather than needing a rule of
its own.

Gate 1 reads `X-Odoo-Db` (§11) before it believes the other four headers.
Every Odoo running this module writes the same `X-Odoo-Model` and
`X-Odoo-Message-Id`, and every Odoo numbers its rows from one, so a customer
who also runs Mail Pro writes to us with headers that name *our* rows by
coincidence. Before the marker existed the gate refused that mail as our own
sent copy and, before refusing, re-indexed their ids onto our message and
record, after which the rest of that conversation threaded onto the wrong
record at 1.0. A marker that is not ours makes the mail ordinary incoming
mail: it goes on down the ladder and nothing reads its ids. A mail with no
marker is foreign in the inbox and ours in the Sent folder -- that folder
holds only what this account sent, so our headers there without a marker are
a copy from before the marker existed, the one pre-marker case the re-index
still has to see. Our own pre-marker mail that comes back to the inbox by Cc
is refused one gate later, by its Message-ID.

### The counterpart rule

One question decides whether a mail is logged: **is the counterpart external?**

The counterpart is the other side of the correspondence, and which field holds
it depends on the folder.

| Folder | Counterpart | Logged when |
|--------|-------------|-------------|
| Inbox | the `From` | the sender is external |
| Sent Items | the `To` | any To address is external |

With several recipients the first external one becomes the counterpart and the
mail is logged on them. Only when every recipient is ours is it internal
traffic, and then nothing enters.

An earlier version checked the *sender* in both folders and, noticing that the
sender of a sent item is always us, concluded that Sent Items needed no
internal check at all. The observation was right and the conclusion was wrong:
the answer is to check the counterpart, not to stop checking. That gap is how a
company's own internal mail reached Odoo and was mailed back out. See §9.10.

Three consequences, each dropping a case on purpose.

**An internal user and an internal address are the same thing here.** A
colleague with an Odoo account and a bare `planning@company.com` with no user
are both simply not-external. The domain gate is the one that settles it, which
is what makes a shared or functional address behave like the colleague it
belongs to; asking `partner.user_ids` is precisely what let `planning@` through
for months. A second gate that asked `partner.user_ids` anyway shipped until
19.0.7.11.2 and was deleted: a portal user is a customer, so it threw away the
mail of exactly the contacts a customer had given portal access to. The case it
covered -- a colleague writing from a private address -- is dropped on purpose.
A colleague in the chatter is better than customer mail in nobody's inbox.

**CC does not enter the decision.** A mail to `planning@` with a customer in Cc
is not logged, so a real customer mail goes missing. That is a completeness
loss; the reverse error, logging internal mail, is a confidentiality loss. A
rule this blunt errs somewhere, and it errs toward silence.

**A mail with no external counterpart leaves a log line and nothing else.**
Internal mail is the one refusal that must never be reversible: an Import
button for it would be a button for leaking. The refusal the ladder logs
carries the mailbox, the Message-ID, the reason and the time — enough to answer
why a mail is missing from Odoo, and as much as may be kept about a mail we
declined to read.

### The four paths

Mail crosses between the mailbox and Odoo in four ways. The counterpart rule is
an *ingestion* control, so it governs two of them.

| | Sending | Receiving |
|---|---|---|
| **Mailbox** | user writes in Outlook; sync reads Sent Items *from `sync_level` `both` on*. **Replies to conversations Odoo already holds only**; a new conversation stays out. | mail lands in the inbox; sync always reads it. Replies pass; anything else is **filtered on the From**. |
| **Odoo** | chatter or notification; `mail.mail.send()` routes it out. **No filter.** | nothing. A Mail Pro database does not receive through `mail.alias`. |

**Sending from Odoo is never filtered.** A person clicked send, or a colleague
was legitimately notified about a task; suppressing internal mail here would
break ordinary Odoo behaviour. What this path needs instead is dedup, because
the provider files a copy in Sent Items and the next sync run reads it back.
That is what the Odoo-originated pre-filters above are for, which makes them
load-bearing rather than an optimisation.

**Receiving into Odoo is supposed to be empty.** Mail Pro replaces the inbound
gateway with mailboxes, so `mail.alias` is no longer an address that receives.
Keeping that path empty is an act rather than a fact — see §10.

`mail.alias` records are still in use, in a different job: `alias_id` on the
mailbox is read for `alias_model_id` and `alias_defaults`, so the fetcher knows
that mail for this mailbox becomes a `crm.lead`. The address is unused; the
record is not. Deleting "unused" aliases breaks routing.

### What CC and BCC do

**CC is stored as text and acted on by nothing.** The sync writes To and CC to
`mail.message.x_email_to` / `x_email_cc`, two plain chars holding the addresses
the header held, and `mail.mail._record_sent()` writes the same two for a mail
that went out from here (19.0.13.3.0). Everyone on the mail already saw them,
so keeping them costs no confidentiality, and they are what the Inbox's To/Cc
line reads and what a future reply-all would read.

Text rather than a relation, and that is the whole decision. A recipient
never creates a `res.partner` and never creates a follower: the first would
build a contact database out of other companies' colleagues, the second is the
mechanism behind §9.10. `partner_ids` stays what Odoo means by it -- who was
notified -- which for an imported mail is nobody, and the Inbox falls back to
it only for messages that carry no columns (mail written in the chatter, and
everything older than 19.0.12.2.0). An incoming mail with neither shows the
mailbox it arrived on, which is the one To that is always true of it.

**BCC must not cross the provider boundary.** A received message carries no BCC
list, so an inbox sync is safe by construction. The sender's own copy in Sent
Items does carry it, and Sent Items is exactly what this module reads. What
leaks there is the recipient list rather than the content, which is the whole
point of BCC.

So the normalized message has no `bcc` key, and `headers` is an allow-list
rather than a copy of the message's headers. It lives in the contract as
`HEADER_ALLOWLIST`, applied by `normalize_headers()`, which every client calls
on its way out of `_normalize_message`. An allow-list in the contract also
covers providers nobody has written yet; a strip call in each client does not.

The list carries only what something actually reads:

| Header | Read by |
|---|---|
| `in-reply-to`, `references` | `pan.mail.matcher`, to walk a reply back to its record |
| `x-odoo-model`, `x-odoo-record-id` | `pan.mail.matcher`, for our own mail coming back to us |
| `x-odoo-mail-id` | the fetcher's loop guard |

Everything else a message needs — sender, To, CC, subject, date, Message-ID —
is already a normalized field of its own and does not come from here. Adding a
name to the list is a decision; leaving one off costs nothing until something
tries to read it, and then fails loudly in a test rather than quietly in
production.

Outgoing has no BCC at all: `mail.mail` has no field for one, so nothing can
put one on the wire. That is pinned by a test asserting the built MIME carries
no `Bcc` header and that the SMTP envelope equals To + CC, so a future "add BCC
support" argues with a failing test instead of landing quietly. The
recommendation on that ticket, in advance: don't. Someone who needs to blind-
copy sends from Outlook.

### Block list

`res.partner.x_email_sync_blocked` excludes a contact from all mailbox sync,
regardless of routing settings. It holds for the address: one blocked contact
at it, archived or not, is enough, and an unblocked duplicate does not lift it. It is treated as an objection to processing:
blocked mail is skipped and leaves no record anywhere.

---

## 4. Thread matching

"Where does this reply belong?" is a separate model from the fetcher —
`pan.mail.matcher` — because it is the decision that goes wrong most visibly and
the one worth testing without a provider, an HTTP mock or a mailbox.

Rules run strongest first; the first one at or above `AUTO_ROUTE_CONFIDENCE`
(0.8) wins and the ladder stops:

| # | Rule | Conf. | Basis |
|---|------|-------|-------|
| 0 | `chosen` | 1.0 | the record picked in **Add to Odoo**, passed as `pan_mail_link_target`. Never set by the cron |
| 1 | `odoo_headers` | 1.0 | `X-Odoo-Model` / `X-Odoo-Record-Id` |
| 2 | `references` | 1.0 | `In-Reply-To` + the full `References` chain |
| 3 | `thread_link` | 0.9 | (provider, **mailbox**, thread key) — every key from `thread_keys()` |
|   | `thread_link_legacy` | 0.85 | unscoped `mail.message.x_provider_thread_id`, read-only since 19.0.6.0.0 |
| 4 | `record_reference` | 0.85 | a document number quoted in the subject, resolving to exactly one record. Ambiguous: 0.5, proposal. On a mailbox routed through an alias, a record of another kind than the alias creates is a 0.5 proposal too (#494): the alias decides a new conversation |
| 5 | `only_open_record` | 0.6 | the sender's single open record in the mailbox's routing target — proposal only |
| 6 | `subject_participants` | 0.5 | normalised subject + same partner — proposal only |

Rule 1 answers only when `X-Odoo-Db` carries this database's marker (§11):
without it the model and record id are some other Odoo's rows, and a rule that
answers at 1.0 gets no benefit of the doubt. Rules 1 and 2 are RFC 5322, so
they behave identically on Microsoft 365, Gmail and IMAP. Rule 3 is the only
provider concept, and it is treated as *a hint valid only inside one mailbox*
— which is what a `conversationId` or `threadId` actually is. Below the
threshold `match()` returns candidates but leaves `model` empty, so a caller
can branch on `model` alone and never route on a guess.

No rung is trusted alone. Rule 2 resolves a Message-ID through the ref index
*and* through Odoo's own `message_id`; rule 3 tries every key the conversation
carries. Threading is the feature that fails silently — the mail still arrives,
just on a 0.50 guess in a review queue — so a second lookup is cheaper
insurance than a better single one.

### Rules 4 and 5: the mail nobody replied to

Rules 1 to 3 all need a thread. They are silent on the case that arrives most
often from a customer who is not thinking about threads: a fresh mail about an
order, a new question to `support@`. Two rungs answer it, and the difference
between them is the whole point.

**Rule 4 is a lookup.** `SUBJECT_REFERENCE_FIELDS` maps a model to the field
holding a reference people paste into a subject line — `sale.order.name`,
`account.move.name`, `helpdesk.ticket.ticket_ref` — and a token is matched on
equality, never `ilike`. The field has to be a *reference*: `crm.lead.name`
and `project.task.name` are titles somebody typed, so an exact match on them
would be a coincidence, and they are left off. Every entry is checked against
the registry before it is searched, so an uninstalled module or a renamed
field drops out instead of raising.

It stops being a lookup the moment it is ambiguous. A subject naming two
documents, or a token two models both claim, drops every hit to 0.5 and routes
nothing. That refusal is the rule's whole claim to sitting above everything
that scores on resemblance.

It runs *after* rule 3 on purpose. A conversation that began on an order and
moved to a ticket quotes the order number in every subject line thereafter,
and it belongs on the ticket.

**Rule 5 is a proposal, and never becomes anything else.** A mailbox with
`route_to_team` says what its mail is about; when the sender has exactly one
open record in that model, that is the only record it can sensibly be. "There
is exactly one candidate" is arithmetic, but "this mail is about it" is still
a guess — the customer with one open printer ticket who writes in about an
invoice is not a rare case. So it scores 0.6 and never routes.

What it earns instead is the suggestion on the inbox screen. Somebody confirms
it in one click, that click writes a `pan.mail.thread.link`, and the rest of
the conversation is matched by rule 3 from then on: exactly, and without
anyone being asked again. A correction is the only part of triage that
compounds, which is why the cheap rungs feed it rather than trying to be right
on their own.

Four things this changed, each a silent misroute before:

- **The chain, not one hop.** Only `In-Reply-To` was read; a client that sets
  just `References` fell through to the conversation-id lookup.
- **Newest, not oldest.** The conversation lookup ordered `id asc`, so replies
  threaded onto whatever record *first* touched the conversation — usually an
  old contact chatter post rather than the open ticket.
- **Scoped, not global.** A thread id was matched across every mailbox at once.
- **Two keys, not one.** 19.0.7.11.0. Microsoft reports the *draft's*
  `conversationId` on send, and the reply arrives under a different one, so a
  thread keyed on the provider's handle alone was silent on the commonest case
  there is — someone answering mail we sent. See `thread_keys()` below.

### Two thread keys, because neither one holds

`pan.mail.matcher.thread_keys()` returns the handles a conversation may be
keyed under, strongest first, and both the writers and the lookup use all of
them:

1. **The provider's own handle** — Graph's `conversationId`, Gmail's `threadId`.
   Exact where it holds, and on Microsoft it does not always hold: the send path
   only ever sees what the draft reported.
2. **The root of the `References` chain.** RFC 5322 rather than a vendor
   concept, identical for every participant in the thread, and it cannot be
   reassigned. It is the only handle IMAP has, and the one that still matches
   when the provider's has moved. A message that starts a thread is its own root.

`pan.mail.thread.link.key_type` records which of the two a row is. It is not
cosmetic: `_find_for_record()` hands the stored value straight back to the
provider on the next send, and Gmail rejects a `threadId` it did not mint, so
only a `provider` row may be used for sending. On IMAP the two keys are the same
value and collapse into one row.

Three more places back this up, all provider-neutral except the last:

- **The sent copy re-indexes the send.** The loop guard
  (`_gate_odoo_originated`) reads the Sent Items copy before refusing it: that
  is the message *as it left*, so its real Message-ID and real thread handle
  replace whatever the draft promised. `X-Odoo-Message-Id` is what links it
  back, which is why that header is on `HEADER_ALLOWLIST`. It is the *first*
  gate for that reason: the sent copy is a duplicate by construction, because
  the send path indexed the Message-ID Graph minted for the draft and the sent
  mail keeps it, so behind the duplicate gate this correction never ran. It
  still pays no round-trip for the mail that gate refuses — `_may_be_own_copy`
  answers from the index.
- **The routing log says what the matcher had.** `reference_count` and
  `thread_id` on every row, so "the headers arrived empty" is distinguishable
  from "no rule matched". Those two used to look identical and telling them
  apart took four other tables.
- **Graph's threading headers have a second source.** `internetMessageHeaders`
  is optional and sometimes simply absent; the MAPI properties
  `PidTagInReplyToId`, `PidTagInternetReferences` and `PidTagInternetMessageId`
  are on the item itself, are requested alongside it, and fill the gaps.

### One conversation, one thread

A conversation in the mailbox maps to exactly one record in Odoo, whatever the
recipient list. A mail addressed to two customers is logged once, on the record
the ladder picks, with both people in that one chatter — not once per
recipient.

`UNIQUE(provider, mailbox_id, thread_id)` on `pan.mail.thread.link` already
enforces this, so the rule costs nothing to keep. Logging per recipient instead
would need the record added to that key, a matcher returning a set rather than
one record, and dedup keyed per record instead of globally.

What it gives up: the second customer has no copy in their own file, and a
conversation that opens as a question on a lead and ends as an order stays on
the lead while the order's chatter is empty. Both match what Odoo itself does
with a mail thread, so neither is a surprise to a user.

### The two indexes

Neither of these could be a Char field on `mail.message`.

`pan.mail.message.ref` maps an RFC 5322 Message-ID onto the `mail.message` it
belongs to. One Odoo message legitimately has *several* Message-IDs: the one
Odoo generated, the one the provider assigned on the wire (Graph mints its own
`internetMessageId` and gives no way to override it), and any id a forwarding
client re-used. A single Char holds one of those; a `References` chain has to
resolve all of them.

`pan.mail.thread.link` maps a thread handle onto an Odoo record, *scoped to the
mailbox that saw it*. Provider thread ids are not global: Microsoft's
`conversationId` is mailbox-local and derived from the conversation topic,
Gmail's `threadId` is account-local, and two mailboxes syncing the same exchange
see two different ids for it. One conversation gets a row per key it carries
(see "Two thread keys" above), tagged by `key_type`.

Neither model is provider-specific.

These two are the *only* places a wire id is stored. `mail.mail` used to keep
the provider's Message-ID and thread handle as well, and `mail.message` the
Message-ID: three copies of one fact, one of them on a row Odoo deletes after
sending. 19.0.6.0.0 moved the surviving values into the ref index and dropped
the columns. One column stays, `mail.message.x_provider_thread_id`, because
its rows carry no mailbox and cannot be moved into the scoped link; nothing
writes it any more and the legacy rule reads it until those threads pass the
age limit.

---

## 5. Email flows

### Outgoing

```
User clicks "Send"
      │
      ▼
mail.compose.message — x_send_from_mailbox_id = selected mailbox
      │
      ▼
mail.mail._resolve_route()
  One answer, in this order:
    1. the composer's choice
    2. system notification → notifications@ (the admin's own
       mailbox while none is ticked)
       (account mail: a password reset, an invitation, a portal
        access grant — or mail to one of our own employees: a
        recipient partner who is one, or, with no partner, an email_to
        and email_cc that are all theirs, as Odoo's account alerts are)
    3. no author at all → notifications@ (same)
    4. the sender's default mailbox, or without one the only
       mailbox of their own that can send (never a shared one)
  The sender is whoever made the message (`create_uid`, which
  no caller can set), not its `author_id`, which any poster
  can. Only on mail Odoo made itself (the superuser: a cron, a
  shop order) is the author the sender. A mailbox named in 1
  has to be one the sender may use, too.
  Anything unanswerable raises RoutingError and the mail FAILS.
  It is never rerouted to a different sender.
      │
      ▼
mailbox._get_client().send_message(mail, mailbox, account, reply_context)
      │
      ├── microsoft.graph.client → draft → send (see below)
      ├── google.gmail.client    → MIME via mime_utils → users.messages.send
      └── imap.smtp.client       → MIME via mime_utils → SMTP, then APPEND to Sent
```

**Why Graph uses draft → send and not `sendMail`.** `sendMail` returns nothing.
The two ids we need only exist on a created draft:

1. `POST /users/{email}/messages` → returns `internetMessageId` and `conversationId`
2. `POST /users/{email}/messages/{id}/send`

**Accepted is final (#279).** Once `send_message` reports success the mail
is on the wire, and a rollback cannot call it back: a mail left `outgoing`
is one the queue sends again a minute later. So `_after_acceptance` writes
`sent` first, as the system, and runs everything after it (`_record_sent`,
the access row, the caller's callback) as the system and behind a savepoint.
What still raises there is logged and recorded as
`outgoing.after_send_failed`; it never reaches the mail's state. At Emovr an
AccessError on the chatter write after the send rolled `sent` back and the
customer got two copies.

**An outage waits on the queue; a doubt does not.** A client answers
`ERROR_UNAVAILABLE` only for a mail that cannot have left: Microsoft before
`/send`, Gmail when the connection never opened (its send is one call), SMTP
when the server could not be reached or logged in to, or answered 4xx. The
mail stays `outgoing`, is tried again after 5 minutes, 10, 20, 40 and then
every hour (`_keep_for_later` triggers Odoo's hourly queue for it), and fails
after `OUTAGE_GIVE_UP`, four hours. A connection lost once the mail was handed
over is a failure: the customer reading it twice is worse than a Retry. A
refused password or a failing certificate fails at once, because waiting does
not fix it. Where the server could not be reached at all (`unreachable`), the
other mails of the batch on that account wait without knocking again, and
while a person waits reaching it takes 10 seconds at most (`person_sends`).

`internetMessageId` prevents the Sent Items sync from re-importing our own mail,
and `conversationId` is the thread handle. For a reply, step 1 becomes
`createReply` on the parent's provider id, then a PATCH — see §6.

Both steps are separately permissioned, which is why §10 lists two pairs:
creating the draft is `Mail.ReadWrite`, sending it is `Mail.Send`.

| Mailbox type | Draft endpoint | Required permissions |
|------|----------------|----------------------|
| Personal | `/users/{email}/messages` | `Mail.ReadWrite` + `Mail.Send` |
| Shared | `/users/{email}/messages` | `Mail.ReadWrite.Shared` + `Mail.Send.Shared` + SendAs in Exchange |
| Notification | `/users/{email}/messages` | `Mail.ReadWrite.Shared` + `Mail.Send.Shared` + SendAs in Exchange |

### Incoming (polling)

```
Cron (every 1 min) → _process_mailbox(mailbox)
      │
      ▼
client.fetch_messages(folder, since_datetime, limit)
  ascending by date, up to 200 per folder
      │
      ▼
Pre-filters: duplicate, Odoo-originated, internal domain, block list, sync mode
  (a refusal is one log line naming the gate; nothing is stored — see §3)
      │
      ▼
pan.mail.matcher._match(message, mailbox, partner)
      │
      ├── model set  → message_post onto that record          → outcome 'threaded'
      ├── sent item  → message_post onto the correspondent    → outcome 'sent_item'
      └── otherwise  → _route_email_via_alias()
                         ├── alias configured → message_new() → outcome 'created'
                         └── no alias → contact chatter       → outcome 'fallback'
      │
      ▼
pan.mail.routing.log row written; cursor advanced
```

Every `message_post` carries the provider's own `date`, so a historical import
keeps the timeline instead of collapsing onto the day the import ran.

**A failed run is not a broken mailbox.** The cron reads every mailbox in
`draft`, `active` *or* `error` that still has usable credentials, and a failure
raises `sync_failure_count` rather than parking the mailbox. Only the fifth
consecutive failure writes `error`, so `error` means "we tried, somebody has to
look" instead of "the last minute went badly". The reason is written on the
mailbox every time, so the form always says what happened, and the first run
that succeeds clears both.

Two things make this safe. Credentials, not state, are what keeps a genuinely
broken mailbox out of the loop: revoked consent and a deleted account fail
`_has_working_credentials()` and are never called again. And a *stall* -- a
message this mailbox cannot process -- still goes straight to `error`, because
retrying it is retrying the same message, not calling a provider back later.

**A throttle is neither.** When the provider asks for a wait longer than a run
may sleep (`ThrottledError`), the wait is written on the mailbox, a warning
lands in the ledger and no failure is counted. Refused on the listing, nothing
had landed yet. Refused mid-batch, on one message's body or attachments, the
batch stops there: what landed before it is kept, the cursor sits on the last
message that did, and the next run continues from there. Rolling the batch
back instead was simpler and wrong -- a backlog that meets the same wait at
the same point every run would never get past it.

**A concurrent update is not a failure either.** PostgreSQL's
`could not serialize access due to concurrent update` (and a deadlock or a
lock timeout, `CONCURRENCY_ERRORS`) means another transaction wrote a row this
run writes too. The transaction's snapshot stays stale, so stepping over the
message would only meet the same row on the next write, and stalling on it
would put a healthy mailbox in `error`. The mailbox's savepoint takes the pass
back whole, cursor included, and nothing is counted or recorded: the next run
reads the same mail on a fresh snapshot. This one is rolled back where a
throttle is kept, because a conflict does not come back at the same message
the way a provider's wait does. Run Now raises it, so Odoo retries the click.

### Cursor

Ascending sort plus an incremental cursor, the pattern Odoo fetchmail and
Stripe webhooks use:

1. **One cursor per folder**: `last_sync_date` for the inbox,
   `last_sent_sync_date` for Sent. Empty means "no cursor of its own yet" and
   resumes from `last_sync_date`, which covers both the upgrade and a mailbox
   that has only ever synced its inbox
2. Fetch up to 200 messages per folder, oldest first, since that folder's cursor
3. A folder's progress is the last message that was actually **processed**,
   and it stops at the first one that raised — the rest of the batch is still
   read, but the cursor does not pass the failure
4. If a folder came back empty, *its* cursor moves up to
   `LATE_LISTING_MINUTES` (10) behind `now()` — caught up, with room for a mail
   the provider lists some time after the moment it stamped on it. Never
   backwards, and not when it stalled: that move is exactly the skip the stall
   prevents. And only once the cursor is `IDLE_WRITE_EVERY_MINUTES` (5) behind
   that point: the move is a
   write on the mailbox row, and a write on every mailbox every minute
   collided with Cloudpepper's `-u`, which runs next to the live Odoo, and
   rolled the upgrade back (#471). A cursor that did not move is not written

**A cursor is not a heartbeat.** Both cursors answer "when did mail last
arrive", and on a quiet mailbox both stand still for as long as nobody writes
in. Nothing on the model answered "when did we last look", so the form showed
`last_sync_date` under the label *Last synced* and read half an hour behind on
a mailbox syncing every minute. `last_check_date` is the run itself, written by
`_record_sync_success()` on a completed pass: at once when anything else on the
mailbox changes, and otherwise once in `IDLE_WRITE_EVERY_MINUTES` (#471), well
inside the fifteen minutes after which it reads as stale. It is the only field that can tell a quiet mailbox from a
stopped one, which is the failure the module could not see before: Odoo
deactivates a cron that keeps hitting its time limit, and until then that
showed up as mail not arriving, on a form whose every indicator still read OK.
Past `STALE_AFTER_MINUTES` it makes `health_status` a warning. An empty
heartbeat is never stale -- a mailbox that has never completed a run is either
in setup or freshly upgraded, and neither earns a mark the next cron minute
clears.

**Status is absence, and the sentence is written once.** `status_message` is
empty on a healthy mailbox and carries the one sentence otherwise -- no
credentials, the last error, the stale heartbeat, setup not finished. Both
surfaces render on a truthy value and nothing at all on a falsy one, so neither
gets to decide for itself what healthy looks like: the mailbox form draws an
alert with **Try again** beside it, and the Inbox's mailbox list draws a mark
against the mailbox's name. The Inbox is the important one. That is where mail
is read, so that is where its absence is noticed; the mailbox form is plumbing
somebody visits once. What the form keeps that the Inbox does not is the plain
`last_check_date` line, for the admin configuring an address whose mail they
will never read themselves.

There is no manual sync on a working mailbox, and no countdown to the next one.
The cron runs every minute, so a countdown never reaches sixty seconds: motion
on a screen whose whole job is to be uneventful. `action_sync_now` survives as
the **Try again** inside the alert -- a recovery action, in the only state that
has anything to recover from.

The two cursors used to be one, advanced to the **minimum** of both folders so
the quieter folder could never be skipped. That made the quietest folder the
pace of the whole mailbox: an address that received mail but sent none through
that account stood still at its last sent item, re-read every message since
then on every run, and — once more than one batch had accumulated in the gap —
stopped reaching the newest mail at all (issue #116). A cursor per folder gives
the same guarantee without the coupling.

Turning Sent syncing off and on again clears its cursor rather than resuming
where it stood, so the switch cannot import months of old sent mail.

`sync_start_date` is user-configurable (default: now). Moving it earlier
resets the cursor, which is how a historical import is started. Duplicates are
skipped on Message-ID, so a re-run is safe.

**A message that fails to process stalls its mailbox** rather than being
stepped over. The two answers conflict and only one of them is recoverable:
skipping keeps the mail flowing and loses that mail silently, forever;
stalling blocks everything behind it until somebody looks. Dedup on
Message-ID makes the retry free, so the stall is the one that costs nothing
if the failure was transient — and it is loud on purpose. `_process_mailbox`
returns the reason instead of raising it (a raise would roll back the mail
that *did* land in that run) and the caller puts the mailbox in `error` with
the subject and provider id of the message that blocked it.

**The Sent folder fails on its own.** The inbox is read first, and what it
brought in and its cursor stand whatever the Sent folder answers
(`_sent_folder_failed`). A Sent folder the server does not have is said on the
mailbox with Set Sent Folder as its fix, which opens the account the name is
set on; its cursor holds, no failure is counted and nothing backs off, because
that would slow an inbox that is fine. An outage on the second folder is left
to the next read of the first.

---

## 6. Outgoing threading

Threading is half a *send* problem. `mail.mail._build_reply_context()` builds a
provider-neutral hint from Odoo data — `in_reply_to`, `references` (root first),
`thread_id`, `provider_message_id` — and each client uses what it can honour:

| | Microsoft 365 | Gmail | IMAP/SMTP |
|---|---|---|---|
| Standard headers | refused (`internetMessageHeaders` takes `x-` only) | set on the MIME | set on the MIME |
| How it threads | `createReply` on `provider_message_id`, then PATCH | `In-Reply-To` + `References` + `threadId` | `In-Reply-To` + `References` |
| When it can't | plain draft, unthreaded | plain send, unthreaded | plain send, unthreaded |

The two MIME senders share `providers/mime_utils.build_message()`, so the
headers are written once. It prefers `reply_context` over `mail.mail.references`
on purpose: Odoo's field holds the ids *Odoo* generated, while the id that went
on the wire is the one `new_message_id()` minted. A chain built from Odoo's ids
names messages the recipient never saw.

The Message-ID we emit is the one the *recipient saw* — Graph mints its own
`internetMessageId` on send, so `pan.mail.message.ref` is consulted first.
Gmail does the same to the id we set on the MIME: the mail leaves as
`<...@mail.gmail.com>`, so `_sent_message_id()` reads it back after every send
and that is what gets indexed. Until 19.0.58.2.0 ours was indexed instead.
Replies still matched, on the thread and on older ancestors, but a second mail
from Odoo in a row answered an id nobody had received. A failed read falls
back to our id; the mail is out either way.
Gmail refuses a `threadId` whose message is not a valid RFC reply, so the handle
is only claimed when `In-Reply-To` is there to justify it.

**Providers with no thread concept.** IMAP/SMTP supply no thread handle, so both
sides synthesise one from the root of the `References` chain — the matcher on
receive, `mime_utils.thread_key()` on send. Every participant in a thread
carries the same root, so rule 3 keeps working without the provider offering
anything.

That root is also why a long chain is trimmed from the *middle*: past
`REPLY_CHAIN_LIMIT`, `_build_reply_context()` keeps the root plus the nearest
ancestors. Capping the walk instead would drop the root — and hand the same
conversation a new thread id partway through, exactly the drift rule 3 exists
to prevent. (RFC 5322 recommends the same shape for a truncated References.)

---

## 7. Visibility

Better matching does not tell anyone where mail landed — it only makes the
answer right more often. Three models answer three different questions.

### `pan.mail.routing.log` — where did this mail go?

One row per delivered mail (Settings → Technical → Email → Mail Pro → Mail Routing) with
the rule, the confidence, every candidate the ladder rejected, and what the
matcher had to work with — `reference_count`, `reference_ids` and the
`thread_id` it keyed on.

A row also carries `suggested_model` / `suggested_res_id` / `suggested_reason`:
the single best candidate the ladder found without reaching the threshold,
recorded only when the mail went somewhere else. One, not a list — a screen
offering five possibilities hands the matching back to the reader, while one
asks them to confirm or ignore. The full candidate set stays in `candidates`
for whoever is debugging.

`outcome` separates three things that look identical from inside Odoo:
`threaded` onto something that existed, `created` something new, `fallback` to
contact chatter. `needs_review` flags exactly two of them:

- **fallback** — delivered, but to a place nobody is looking.
- **created *with* candidates** — the expensive, silent one: we may have opened
  a duplicate ticket for a conversation that was already running.

A `threaded` mail and our own `sent_item` never flag. A queue that cries wolf on
every routed mail gets ignored, and then it may as well not exist.

Deliberately a record of what happened, **not** a queue that holds mail back.
Delivery is unchanged. A log that is wrong costs a confusing row; a queue that
is wrong costs a customer an answer. A daily cron drops rows past
`pan_mail_pro.routing_log_retention_days` (default 90) unless still flagged.

### `pan.mail.sync.run` and the Sync page — is this mailbox being read?

The mailbox form (A2, 19.0.48.0.0, settings in rows 19.0.49.0.0) is a grouped list on the drill-down
pattern of the setup page (`docs/design/15-drill-down.md`): the address as the
title, then Owner ›, Sync (On or Off) and Routing; Mail Log › with today's
count; a folded Advanced group with the Notification Mailbox switch and
Access ›; and a red Archive row on its own. The chatter stays beside it as the
mailbox's history (`mail.thread`, tracking on the settings a person changes).
No header buttons and no buttons inside rows. Rows that open a level are JSON
groups drawn by the `mailpro_rows` widget: the whole page is one field
(`rows_main`), each level one more (`rows_owner`, `rows_access`,
`rows_sync`); a click comes back as `action_open_row(key)`, which only maps a
key to a method that already existed. A row that is a setting (Owner,
Routing, Notification Mailbox, Sync, Import From) carries `control` and
`field`, and the widget draws Odoo's own field in it.

The status (`sync_status`) is never a green word. A working mailbox reads
Sync On and counts nothing. A broken one carries the red count badge
(#d93025) on the row whose level holds the problem: `owner_count`
(`sign_in_problem`) on Owner, `sync_count` (Failing or Stopped, plus a
routing problem) on Sync, `access_count` on the Advanced summary, which then
opens by itself. On the level the problem is a red reason of one to three
words (`_stop_words`, `_access_words`, `sign_in_problem`) with the fix as
action rows under it; the provider's sentence is in the error ledger. The
Mailboxes list is Mailbox, Owner, Sync, and the same count
(`attention_count`, a cheap compute: the last runs come from one
`_read_group`) when anything is wrong.

Owner › opens the owner level (`view_pan_mail_mailbox_owner_form`,
`action_open_owner`): the owner, Signed In As, and while the sign-in is
missing the red problem with Sign In (and Edit Server Login on IMAP) as rows; `action_sign_in` picks whose
(the address's own on Gmail, `signs_in_as_itself`, the owner's otherwise).
Access › opens the access level (`view_pan_mail_mailbox_access_form`,
`action_open_access`): Access, Kind and Checked, and when the provider said
no the kind of no in red with Open Admin Center and Check Now as rows.

The Sync row opens the Sync page (A3): the same record in its second form
(`view_pan_mail_mailbox_sync_form`, opened by `action_open_sync` with
`pan_mail_sync_page` in the context, which makes its breadcrumb read Sync).
One group of settings: the switch (`sync_enabled`), Sync Level ›, Import
From. One group of runs: Last Run, Runs › and Run Now, the only run button,
drawn as an action row in link colour; a failed Run Now is a failed run, a
counted failure and an `incoming.mailbox_failed` row, and the person reads
one sentence ("Could not reach Microsoft 365."). When the sync stopped, a
group above both says why in red with Catch Up and Skip Missed Mail as rows.

Routing is a row of the mailbox page itself (19.0.44.1.0), under Sync: the
alias a new conversation goes through (`alias_id`; `route_to_team` follows it
on write), shown with where it leads ("facturen → Document (Facturen)",
`pan_mail_alias_target` on `mail.alias`'s display name), or empty for the
sender's contact. It used to sit on the Sync page and appear only from Known
Contacts on, which is where nobody looking for "connect this shared mailbox
to a team" found it. Below Known Contacts no new conversation comes in, so a
picked alias would route nothing: the Sync row and the Sync Level row count
it in red (`routing_problem`), rather than refusing the pick.

Every pass writes a `pan.mail.sync.run` outside the savepoint it runs in, so
a pass that raised still leaves its row, failed. The counts are written
through the run on the context (`RUN_CTX`); linked is the routing log rows
the pass wrote, left out is what was read and neither linked nor failed.
A failed run sets `sync_retry_at`, and the cron leaves the mailbox alone
until then: 1, 2, 4, 8 ... minutes after each failure in a row, at most
`SYNC_RETRY_MAX_MINUTES` (an hour). Run Now does not wait. The switch stays
on: the first run that works clears the wait and catches up from the cursor.
At `SYNC_FAILURE_LIMIT` failed runs in a row the state goes to Error and the
chatter says so once to the owner and every Mailbox Manager, which mails them
through the notification mailbox; the run that works again says so too.
From 19.0.41 to 19.0.57 that limit turned the switch off instead (Stopped),
until a person turned it on: on 14 Dec 2026 an hour of 503s from Microsoft
left four mailboxes at two customers off. 19.0.58.0.0's migration turns those
back on; Stopped stays a status only a database from then can show.

A mailbox has a life (19.0.44.2.0), which the Sync row's value names.
**Catching Up** while more mail waits than
one run reads: the last run read a full batch (`FETCH_BATCH_SIZE`), oldest
first, so the first sync from Import From and the way back after a stop both
show how far they got. **On** otherwise. Stopped or Off with a cursor
offers the way back (`can_resume`): **Catch Up** turns the switch on where it
stopped; **Skip Missed Mail** moves the cursors to now first, so what arrived
meanwhile stays in the mailbox. Both say in the chatter who chose which.

A mailbox saved on its form is checked with the provider at once
(`_verify_on_save`, set by the Mailboxes action's context, so the cron, the
consent callback and every other create keep deciding when to ask). The page
answers on Access › (`access_state`: Read, Send As, No Access or Not
Checked), with Open Admin Center where the fix is made
(`admin_console_url`, a constant on each provider's client: Exchange admin
center, Google Admin, none for IMAP) and Check Now (`action_check_access`)
as rows; no screen keeps header buttons. The same save refuses a team
mailbox outside the internal domains (`_check_team_address_is_internal`). Catch Up and Skip Missed Mail are rows of the Sync page's
stop group after a stop. Brand rule:
Odoo's own badge, alert and header, Title Case labels, no hand-made controls. That is the team mailbox flow: the address is named
in Odoo first, created at the provider when the alert says so, and checked
again. A new team mailbox starts at Everyone on the form (a team address
exists for new conversations, and its routing receives nothing below that);
a personal one at Replies. Proposed by an onchange, so a saved level is never
moved.

### Correcting a match

`pan.mail.routing.log.link_to(message_ids, model, res_id)` moves a conversation
onto another record. It is the one write in the whole reading path, and it is
not really about the move.

**The move is the small half.** What it writes is the thread link, so the next
mail in that conversation matches at rule 3 — exactly, for free, and without
anyone being asked again. One click buys permanent correctness for a thread,
which is the only part of triage that compounds. The inbox says so in those
words when it confirms.

The word is **linked**, everywhere: the chip row reads `Linked to`, the search
bar's own filter says `Linked to a contact`, and the report in §7 is called
link coverage.

**A contact is a record** (#422). A conversation on one is linked, to it: the
chip row says `Linked to <contact>` the same way it says `Linked to <quote>`,
and only a conversation on no record at all reads `Linked to nothing yet`. The
coverage report still counts mail on a contact apart from mail linked to a
document, because that number is the matcher's and not the screen's; the code
names (`link_to`, `contact_only`) stay as they are.
"Filed" was the technical word for the same idea and it was the only place the
vocabulary drifted.

The surface is the inbox, not this log. Settings → Technical is where you go
to ask why; the screen where mail is read is where it gets fixed. A thread
that is linked carries a quiet `Change link` next to its chips; one that is
linked to its contact can also carry the suggestion (rule 5, or the best
proposal any rule made), worded as a choice: `Link it to <record> instead?`
and `Link it there`. One linked to nothing has a `Link to a record`. Both open the same picker, in two
steps: a short list of the kinds of record, then Odoo's own record picker.

**Step one, the kind of record.** `link_targets(search, current_model,
partner_id)` starts from what this database already links mail to — the
mailboxes' routing targets and the models the log has seen — so the list is
short and grows with use rather than being a dropdown of four hundred technical
names on day one. A search widens it to every model with a chatter, the
already-linked ones first, which is the way out for the model nobody has filed
mail on yet. Each row wears the tile of the app that opens the model, the same
one the Linked-to chips carry.

Two rows above that are about *this* conversation. Its current kind of record
comes first, marked *where it is now*: a correction from a real record is
mostly "the other quote of the same customer", and that row costs one click.
Whether it is mostly that is not known yet, so `conversation_linked` carries a
`same_model` boolean (never the model) and the answer decides later whether
step one should be skipped. Then, on a conversation that is on something other
than its contact, **Unlink, back to <contact>**. It skips step two and calls
`link_to` with the contact, because "this belongs on no record" cannot mean
*nothing* — a message with no model is readable by its author and nobody else
— and the contact is where the fetcher puts mail it could not place, the mail
the Linked to a contact filter shows. The thread link follows, the same as any
other link. On a contact there is nothing to unlink to and the row is absent;
so is it without a contact to go back to.

**Step two, the record.** Odoo's own `SelectCreateDialog` over the model's list
view: the search bar, the filters, the columns and the paging every many2one
on the database already opens, so a quote is found here the way quotes are
found everywhere else. `link_scope(model, partner_id)` adds the head start: a
domain for the correspondent's own records, which the client hands the dialog
as a filter facet, on by default and one click to remove. Mail from
`bart@vandermolen.test`, on a quote, opens on Vandermolen's quotes. Two
relations count and only two — a `partner_id` at a contact, or an `email_from`
— read against the *commercial* partner, because mail from one employee is
about the company's records. A model relating to a contact through anything
else opens on the plain list; a third guess would be a rule nobody could
predict from the screen. The dialog's own **New** is on where the reader may
create on the model (`can_create`), and never on the contact, because the
fetcher already made one for every sender. The form opens on the
correspondent (`defaults`: a `partner_id`, or an `email_from` and a
`contact_name`, the same two relations the facet reads), and the record saved
is the record linked, through the same `onSelected` a picked row goes through.
A mail from a new customer with no lead is the reason to make the lead, and
the CRM app and back was the round trip the Inbox exists to remove.

Both steps take the model from the caller, so both check it the same way:
a chatter to carry the mail, and `write` on the model, because putting
somebody's correspondence on a record is a change to that record.

Three things it deliberately does not do:

- **It subscribes nobody.** A message arriving on a ticket is not a reason to
  put its author on that ticket's follower list, for the same reason CC never
  creates one (§3). Linking mail must not become a way to start notifying
  people.
- **It posts nothing.** A correction is bookkeeping; a chatter note about it
  would be a second copy of a fact the message itself now carries.
- **It moves the conversation, not one message.** "This is linked to the wrong
  thing" is never about a single mail in a thread, and leaving the rest behind
  splits a conversation across two records.

Access is checked twice, and neither check is the ACL on `mail.message`: the
caller must be a mailbox manager, and must be allowed to *write* the
destination — putting somebody's correspondence on a record is a change to
that record. The write itself is `sudo`, because `mail.message.model` and
`res_id` are not fields an ordinary user may set, which is exactly why this
lives in one method instead of at a dozen call sites.

### No queue for what landed nowhere

19.0.4.0.0 answered "what reached Odoo but landed nowhere?" with
`pan.mail.item`, a queue of refused mail a person could review and import.
19.0.7.0.0 removed it. Two things it could not get past:

**It was a copy of somebody's correspondence outside every document ACL.** A
triage row inherits no document's access rules, because it has no document —
so the table needed a rule of its own, and the only arrangement that could not
leak was mailbox managers and nobody else. That is not a queue a team works.

**Nobody worked it.** The refusals worth reversing are the ones a mailbox on
`known_partners` turned away, and the fix a customer actually wants there is
"import from anyone", which is one field on the mailbox and re-reads the mail
from the provider. A backlog is the long way round to the same answer.

What remains is the log line the gate ladder writes, which carries the mailbox,
the Message-ID, the gate and the reason (§3). That answers "why is this mail
not in Odoo" without keeping a copy of a mail we declined to read.

### `pan.mail.coverage` — is any of this working?

The number that says whether the "two separate worlds" problem is being solved,
and the gate on building more triage: if almost everything files itself
correctly, a queue solves nothing and the effort belongs elsewhere.

Measured inside Odoo, and the last 24 hours of it ride the daily heartbeat
(§9.17) as the same four counts the screen shows, because it is the one number
the product is steered by across the installed base. A `TransientModel`
rather than a stored report: this is a question you ask, not a history you keep,
so nothing is written and the answer cannot go stale.

It reads the **communication lens** fields on `mail.message` (`x_direction`,
`x_mailbox_id`, and the document pointer made groupable). Odoo links a message
to its document through `model` (a char) and `res_id` (an int) — a pointer with
no foreign key, which cannot be grouped or clicked through — and `mail.message`
is one table for notes, emails, system logs and chats. "Where did this email end
up?" has no answer in standard Odoo. These fields give it one, with partial
indexes so the index stays off the note and log rows that are the vast majority.

### `pan.mail.error` — why did it not work?

The routing log says where a mail went and the coverage report says how often
that was somewhere useful. Neither says anything about the mail that did not
arrive, the reply that did not leave, or the Inbox that drew an error instead
of a conversation. Those were lines in the server log: on Cloudpepper and
odoo.sh a file nobody opens, rotated away within days, and the one place a
customer cannot look while telling us "mail stopped on Tuesday".

So every failure the module catches is also **recorded**, as one row with a
**code** from a fixed list (`pan_mail_error.CODES`: `incoming.mailbox_failed`,
`outgoing.send_failed`, `oauth.token_revoked`, `inbox.rpc_failed`, ...), the
flow, the mailbox or account it concerned, the exception's first line and its
traceback. Five codes name a failure the sync or the send survived, so the
mail is in Odoo or on the wire and the row is the only sign something was
lost:

- `incoming.rule_failed`: a matching rule raised and was skipped; the mail may
  have landed lower on the ladder than it should
- `incoming.index_failed`: the Message-ID or thread index could not be
  written; later replies may not thread
- `incoming.attachments_failed`: the attachments could not be fetched; the
  mail was imported without them
- `outgoing.sent_copy_failed`: the mail went out but its copy could not be
  filed in the Sent folder, a NO to the APPEND included. The next copy that is
  filed resolves it, not the next delivered mail
- `outgoing.after_send_failed`: the provider accepted the mail but the
  bookkeeping after it (the lens fields, the thread index, the notification
  rows) raised; the mail stays `sent` and is never sent again (#279)

One code is never recorded: `incoming.sync_stale` is counted when the
heartbeat is built, one per `active` mailbox that has not finished a sync run
in 15 minutes, because the cron that would record it is the one not getting
through. The same count turns `sync_ok` false.

`_record()` is private: a Python call site inside the module, never RPC.
Adding a failure to catch is adding a code to `CODES` and one `_record()` call
at the catch site. The list is under Settings → Technical → Email → Mail Pro →
**Issues**. The server log line stays; this is the copy that survives the
week and can be read from a screen by the person who runs the database.

**A row is an Issue** (19.0.53.0.0, Connector Pro's model): a warning or an
error that always says how to fix it. The list's columns are Severity
(`level`), Mailbox, Problem, How to Fix, When and Run, open ones by default,
filters for errors and warnings, grouped by mailbox or severity. Problem and
fix are computed from the code, and for the codes whose problem is the
provider's answer (`KIND_CODES`) from the message by `failure_kind`, the
same reading the mailbox's red row uses: `_problem_and_fix()` gives a short
sentence and a fix key, `fix_label()` the words (the mailbox's own
`_fix_row` where it has one, so a fix reads the same on both screens) and
`open_fix()` the existing action behind it. Nothing new to fix with.

`run_ref` is the run the failure happened in, an integer and not a
Many2one: `_record` writes on its own cursor, and a foreign key to a run
row the other transaction has not committed would refuse the insert. The
run is passed in (`run=`) or read off the fetch's context (`RUN_CTX`).
`state` is `open` until something says otherwise: a run that goes through
resolves its mailbox's open `incoming`, `access` and `oauth` issues
(`pan.mail.sync.run._finish`, an access run only `access`), and the
autovacuum settles whatever is still open after a week (`OPEN_DAYS`).

**An issue about a mail is over when that mail is** (`mail_ref`, an integer
like `run_ref`). It is resolved when the mail is sent, cancelled or deleted,
or when its author dismisses the failure in Odoo's bell menu, and not because
another mail left the same mailbox or a week went by (`_resolve_mails`,
`_answered`); the thirty days' retention still ends it. What is
open about sending and names no mail is still resolved by the next delivered
one. The same mail failing with the same code within a day stays one row with
the newest reason (`_write_row`), so the heartbeat counts mails that failed,
not tries; a day later it is a new row, and in that day's count.
`migrations/53.0.0` adds the column without touching a row: every old
row starts resolved and the newest per mailbox and code of the last day
opens.

Three decisions:

- **Written on a cursor of its own.** The failures worth recording are the
  ones whose transaction is about to roll back: the cron that raised, the
  request that answered 500. A row written inside that transaction dies with
  it. `_record()` opens its own cursor and commits, the way Odoo's `ir.logging`
  handler does, and never raises: a failure to record a failure is a log
  line, not a second failure.
- **The code is the only part that leaves the database.** `codes_since()`
  groups the last 24 hours by code and the heartbeat carries that list as
  `errors` (§9.17); the server turns each into a `heartbeat_error` event in
  PostHog. A code is a fixed string: no address, subject, exception text or
  traceback travels, and `tests/test_errors.py` asserts the body carries no
  `@`. A code not seen in the last day is reported within the minute
  (`_report_errors_if_new`), because during a beta a new kind of failure is
  the thing to hear about today, not tomorrow; a code ageing out changes the
  set too, so the bound is a handful of heartbeats a day, never one per failure.
- **Requests are caught at the door.** `ir.http._handle_error` records an
  RPC call to one of this module's models (`pan.mail.*`, and the composer the
  Inbox sends with) whose traceback passes through this module's code as
  `inbox.rpc_failed`, except the ones a request may end in on purpose
  (`UserError` and its family, `AccessDenied`, HTTP redirects and 404s). That
  is how a broken Inbox method is seen without a `try` in every RPC method.
  Any other request is not ours: a scanner's `..` failing in Odoo's website
  error page put 23 rows in the ledger whose only frame of ours was the
  handler itself. A failure while the database is behind the code is the
  upgrade, so it is `schema.behind` once a day, never a row per request.

**Not OpenTelemetry.** Traces and metrics need a collector and a backend the
customer's Odoo would have to reach, a Python dependency the module cannot
install on Cloudpepper or odoo.sh, and a second system for a team with no one
to watch it. What a beta needs is the kind, the count and the traceback of
each failure, and a daily series per installation: a table, a heartbeat and
PostHog's error tracking cover that. The browser side is the same decision in
the other direction: PostHog's `$exception` (§9.17) rather than a second SDK.

---

## 8. No AI seam

19.0.4.0.0 shipped a second seam shaped like the provider seam: an abstract
`pan.mail.ai` contract, a registry, a null backend, and a Claude implementation
behind a CI grep that kept the vendor SDK inside `models/ai/`. It was good
shape. It had one caller, the triage queue's classification cron, and when that
queue went in 19.0.7.0.0 the seam had none.

A seam with no caller is not an extension point, it is code that compiles. It
carried four models, an API key in the database, a data-disclosure paragraph in
the manifest and a boolean on every mailbox whose only job was to stay False.
That is a standing cost against a feature nobody had asked to switch on.

**Where it would go back**, and what would have to be true first, is
[docs/plans/mail-triage.md](docs/plans/mail-triage.md). In short: in the
matcher, as one more rule at the bottom of `_match_rules()` — never in rules 1 to 3, where a `References` chain is exact,
free and reproducible and a language model would make a solved problem
probabilistic. The ambiguous residue is where it earns its place: a customer
who starts a fresh mail instead of replying, a known contact with three open
tickets. Running last means it is only ever asked about mail the deterministic
rules could not place, which is what would keep it affordable on a one-minute
cron.

Three properties any return has to keep, because they are why the seam was
shaped that way in the first place: an unconfigured database must behave as
though the feature were absent; AI must never be reachable from
`mail.mail.send()` or `_process_message()`, which run in a one-minute cron
inside a savepoint where a slow call stalls a mailbox and a failure rolls the
message back; and a suggestion naming anything outside a deterministically
built shortlist is discarded.

**What such a tier may read is decided ([#153](https://github.com/pantalytics/pan_mail_pro/issues/153)):
the mail itself, body included, plus the Odoo context the shortlist is built
from.** Envelope-only was the promise in this section until 19.0.12.0.0, and it
is withdrawn because it cannot be kept. A subject line does not separate "reply
to the quote" from "new problem with the same machine", which is the one case
the tier exists for, so a tier held to the envelope is weaker than the
deterministic rungs already shipped and not worth a key. The permission is
therefore a real one, and the module says so rather than implying less: with AI
triage switched on, the message's headers and its body with the quoted history
stripped go to the AI provider the customer configured, together with the
candidate records the deterministic rules shortlisted and the contact they
belong to. Attachments do not. That is a hard call, not a limit waiting to be
relaxed.

Widening the Odoo context later -- what else about a contact, a ticket or an
order helps the tier choose -- is this same permission doing its job, not a
second decision. What is off limits is a second *purpose*: this permission
covers deciding where a mail belongs, and nothing else.

Two things it does not touch. It is one switch, off by default, per database, so
an unconfigured database still behaves as though the feature were absent -- the
first of the three properties above. And it is the customer's own key, so the
content reaches their provider account and never Pantalytics: the heartbeat
stays counts and error codes (§9.17), and nothing here changes that boundary.

---

## 9. Design decisions

### 9.1 Token encryption

Fernet symmetric encryption, with the key in `ir.config_parameter`
(`pan_mail_pro.encryption_key`) by default so that Odoo.sh, which has no
custom environment variables, needs no configuration. That mode defends
against a read of the credential columns alone, not against a stolen backup:
key and ciphertext share the dump. `PAN_MAIL_ENCRYPTION_KEY` in the
environment is the way out for hosts that offer one. `docs/security.md` says
the same to customers; all encryption goes through `models/encryption_utils.py`.

A decrypted token never leaves the server (#352). `pan.mail.account`'s
`access_token`, `refresh_token` and the IMAP/SMTP `password` are
write-only: a write encrypts through the inverse, a read returns nothing, for
an administrator over RPC as for anyone. The provider clients read them
through `_get_access_token()`, `_get_refresh_token()` and `_get_password()`,
which RPC cannot call. A field is what `read`,
`search_read`, an export and every MCP server with an admin key can ask for,
and a refresh token is a long-lived key to somebody's mailbox.

### 9.2 Polling over webhooks

Works out of the box on Odoo.sh with no public endpoint, reuses the existing
OAuth infrastructure, and a one-minute delay is acceptable for email.

### 9.3 Native `message_new()` for incoming mail

This is exactly what Odoo's standard SMTP gateway uses. It handles record
creation plus the initial post correctly, triggers auto-replies properly, and —
critically — does **not** send duplicate follower notifications to the sender.

```python
# CORRECT — uses Odoo's native flow
record = self.env['helpdesk.ticket'].message_new(msg_dict, custom_values={'team_id': team.id})

# WRONG — triggers unwanted notifications
record = self.env['helpdesk.ticket'].create(vals)
record.message_post(body=body, ...)  # Sender gets notified!
```

### 9.4 Pre-create partners

Find or create the partner *before* posting. Odoo's own auto-creation sometimes
takes the partner name from the email subject; pre-creation gets it from the
`From` header.

### 9.5 No fallback between senders

A mail that cannot be sent from the mailbox it was addressed from **fails**,
with a reason, and waits in the queue. It is not quietly re-sent from
`notifications@`. Silent rerouting looks like success and puts the wrong address
in front of a customer. Other mails in the same batch are unaffected.

Corollary, learned the hard way: raising and recording are mutually exclusive in
one transaction — the raise rolls the write back. `mail.mail.send()` picks which
one the caller gets, and the cron's `auto_commit` pass supplies the other, up to
an hour later. A chatter post is the exception, because it sends after its own
commit on a cursor of its own (`AFTER_COMMIT`): there the failure is committed
first and raised after, so the envelope is there when the dialog is, and the
queue does not send a mail its author was told did not go.

Second corollary, learned harder: **that rollback is not selective.** It also
unwinds `state='sent'` on every mail in the batch the provider had already
delivered, so Odoo forgets it sent them and the queue sends them again. Telling
the sender is worth a lost `failure_reason`; it is not worth mailing a customer
twice. So `send()` raises only when a rollback costs nothing — the queue is
driving, or nothing in the batch went out — or when the caller passed
`raise_exception` and owns the trade-off.

That does not make a mixed batch silent. `_fail()` marks the `mail.notification`
rows through Odoo's own `_postprocess_sent_message`, which is what draws the red
"message not sent" marker in the chatter and counts it in the bell menu. The
author finds out on the record it failed on, which is a better place than a
dialog anyway — and it is Odoo's mechanism, not a second one of ours. Odoo 18
also has Resend behind the red envelope; 19 dropped that wizard, so on 19 and
20 its popover gets one button of ours, **Retry** (`static/src/js/retry_mail.js`,
a patch on whichever class `Message` draws its popover with, `snailmail`
puts its own there, and an xpath into Odoo's template). It puts only that
message's failed mails back on the queue, as Odoo's own Retry does under
Settings → Technical → Email → Emails, so the sender and the recipients are
the first send's and the route asks again whether the author may use that
mailbox. `mail.message.pan_mail_retry` checks on the server: the reader is
the author or an administrator, the mail failed and is not queued, sent,
cancelled or dismissed, and it **certainly did not leave** (`x_retry_safe`,
which `_fail` writes). A mail handed over and never answered for (a client's
`not_sent: False`), and one that failed before that field existed, has no
button: its text says it may have arrived, and a second send is for an
administrator who looked. The texts name the button where a mail has one
(`_retry_hint`).
Retry runs the queue at once (`mark_outgoing`), and the envelope clears when
the mail is sent (`_sync_notifications`). The marker's headline is
the closest of Odoo's own failure types for the code (`FAILURE_TYPES` in
`mail_mail.py`, never `unknown`, which Odoo draws as "(Exception)"), and the
sentence in `failure_reason` follows it in the popover. The Inbox's Mail tab
lists the failed reply too, marked Not sent with the same sentence: it never
got `x_direction`, so `_mail_domain` also takes a public post whose
notification failed (#189).

### 9.6 IMAP/SMTP: what the protocols make the contract absorb

Three protocol facts had to land somewhere, and all three land inside the client:

| Fact | Consequence |
|------|-------------|
| No OAuth | `account_is_connected()` is a provider question. For IMAP it means host + login + password; the OAuth-shaped contract methods refuse with an explanation instead of pretending. |
| UIDs are folder-scoped and invalidated by `UIDVALIDITY` | `provider_message_id` is `folder:uidvalidity:uid`. A renumbered folder is refused rather than misread — a bare UID would fetch a different message. |
| No thread id | The root of the `References` chain is the thread key, so every message in a conversation shares one handle. |

Two smaller ones: `SEARCH SINCE` is date-granular and server-local, so the
cursor is asked wide and narrowed in Python; and SMTP files nothing in Sent, so
the client APPENDs the sent copy itself — best-effort, because the mail is
already delivered and failing to file a copy is not a send failure. The APPEND
is conditional: the folder is probed for the Message-ID first, so a host that
files its own copy on submission gets one copy, not two (a failed probe counts
as absent — a duplicate beats no copy).

Outgoing size and time are the server's numbers, not ours: the SIZE extension
(RFC 1870) from the EHLO reply refuses an oversized mail *before* the upload
with a reason the sender can act on, and the SMTP timeout scales with the
payload — a flat timeout silently demands a fast uplink for a large attachment.
Both mirror the same decisions in `squirrel-mcp`'s SMTP client, which shares
this provider shape.

### 9.7 Graceful degradation: opt-in by data

As long as **no `pan.mail.mailbox` records exist**, `mail.mail.send()` falls
through to `super().send()` and Odoo's standard SMTP queue handles outbound
mail. Demo, QA and dev databases keep working before any provider is wired up.
Once an admin creates the first mailbox, provider routing activates and
unroutable mail is failed rather than leaked via SMTP.

Creating that first mailbox is also what disables SMTP
(`_activate_smtp_takeover`). It used to happen in the install hook, which
contradicted the paragraph above: a freshly installed database could not send at
all — not through Mail Pro, not configured yet, and not through SMTP either. The
one thing an admin needs to send at that moment is user invitations, and those
were exactly what died.

One window survives by design: the first mailbox exists (routing on, SMTP off)
but `notifications@` is not connected yet. System notifications -- invitations
and password resets included -- are **queued** in that window rather than
cancelled, and go out by themselves once the notification mailbox works. See
`_is_awaiting_notification_mailbox`.

### 9.8 Configuration that is not configuration

The Microsoft auth and token URLs were config parameters. They are the same for
every tenant, and a wrong value is unrecoverable from the UI. They are
constants. A knob nobody should turn is a way to break the product from the
settings page.

### 9.9 Neutralization: a staging copy must not mail customers

Odoo protects a database copy by *neutralizing* it: every installed module's
`data/neutralize.sql` runs, base deactivates every `ir_mail_server` and inserts
an invalid one, all crons stop, and `database.is_neutralized` is set.

That protection is SMTP-shaped, and Mail Pro is not. It calls the Graph API,
the Gmail API or its own SMTP host with credentials the dump still carries, so
a restored staging database would mail real customers from the real address —
and pass every check Odoo has, because it never asked `ir_mail_server` for
anything.

So the module neutralizes itself. `database_is_neutralized()` lives in
`models/neutralization.py`, below both encryption and the provider contract
because both depend on it, and it is asked in three places:

**Once, at rest.** `data/neutralize.sql` *removes* the OAuth tokens, the
mailbox passwords and the application secret. It leaves the mailboxes and
accounts active, as production had them, since 19.0.52.0.0: archived, a
copy's screens read as a first set-up and its mailbox list was empty, and the
archive was never what kept a copy from sending (the copy check and the
dropped credentials are; a mailbox put back always changed nothing). Same reasoning as base wiping
`smtp_pass`: a neutralized database gets copied around, and a dump carrying a
live refresh token can send from anywhere it lands. Odoo finds it by path, so it
is deliberately not listed in `__manifest__.py`.

**Always, at the credential funnel.** `encryption_utils.decrypt_value()` returns
empty. Every credential the module owns is read through that one function —
access tokens, refresh tokens, IMAP/SMTP passwords, both providers' client
secrets — so nothing can authenticate anywhere, including through call sites
nobody has written yet. It returns empty rather than raising because "no
credentials" is a state every caller already handles, and it leaves the account
form readable in staging.

**Always, before the network.** An empty credential fails at the *far* end: the
connection still opens and the provider still rejects it, once per attempt. So
each client also calls `_refuse_when_neutralized()` at the one point its
transport cannot avoid — `get_valid_token` and `_exchange_code_for_tokens` for
an OAuth provider, `_require_credentials` for a password one. Nothing leaves the
database at all, and re-authorizing in staging cannot write live credentials
back in. `tests/test_provider_contract.py` holds a new provider to the same
rule.

**Where a sentence is owed.** The outgoing send, the sync cron and "Try again"
each ask directly, so the refusal says *neutralized* instead of "account not
connected". Only a caller that knows what it was attempting can say why it
stopped.

**On a copy, mail is shown, not sent** (pan_mail_pro#379). Staging is where
the recommended install starts, and a person testing there wants to see what
Mail Pro would do before it touches the real database and the real mailboxes.

**Outgoing: routed as here, built and sent by Odoo.** `mail.mail.send()` hands
a copy's batch to `_send_on_staging`. Every mail is routed the way production
would route it, `_resolve_route(on_copy=True)`: the same rules in the same
order, with the two things a copy cannot have taken out. An archived mailbox
still answers (copies neutralized before 19.0.52.0.0 archived every one); no
credential survives, so no account is looked for. A mail production would refuse (no
default mailbox, a colleague's personal mailbox, no notification mailbox) is
refused here with the same sentence and never reaches the catcher, because a
copy that shows what production refuses tests nothing. The rest goes to Odoo's
own `ir_mail_server` path, exactly as before any mailbox exists. Neutralizing
leaves one active server, and each host already decides where that leads:
Odoo.sh shows staging mail on the build's Mails tab, Cloudpepper or your own
server catch it in whatever the copy's SMTP is (MailHog, Mailpit), and a bare
restore fails at the invalid host Odoo inserted. An earlier version recorded
the mail as sent and delivered it nowhere, which hid the one thing the tester
came to look at; the version after that sent it with Odoo's From, which showed
the mail but not the route.

What survives the handoff, header by header:

| Header | On a copy | Where it comes from |
|---|---|---|
| From | The mailbox it would have left from | `ir.mail_server._build_email__` reads it off `X-Mail-Pro-Mailbox` (see below) |
| Reply-To | The same address | Odoo writes the From when the mail has no Reply-To of its own; a provider send has none either |
| `X-Mail-Pro-Mailbox` | The mailbox | Only on a copy. Still names the route when a host's mail server rewrites the From to its own address (one with a from filter does) |
| In-Reply-To, References | The chain a provider send carries | `_build_reply_context`, from the database only. Odoo's own References when there is no chain, as `mime_utils.build_message` falls back |
| X-Odoo-Model, -Record-Id, -Mail-Id, -Message-Id, X-Odoo-Db | As on every provider send | `mime_utils.odoo_headers`, the list the incoming sync's loop guard reads |
| To, Cc, Subject, body, attachments | Odoo's | Odoo's own build |
| Message-ID | Odoo's, not one a provider minted | Nothing on a copy indexes the sent mail, so nothing needs the provider's id |

Two things do not survive, on purpose. **To**: Odoo sends one message per
recipient partner, where a provider send puts everyone the sender addressed in
one To line (`_one_mail_for_the_addressees`); the catcher shows the same
recipients, one message each. **The provider's ids**: no thread link or ref
row is written and `x_account_id` stays empty, because nothing carried the
mail. The lens is stamped, though (`_sent_lens`, since 19.0.52.0.0): a mail
the catcher took gets `x_direction = outgoing`, the mailbox it would have
left from and its recipients, so the Inbox's Sent shows it under that
mailbox. The route is what a tester came to see.

The From is put in place where the message is built rather than on the record.
Odoo reads the From off the `mail.mail`, which delegates it to the
`mail.message`, and a notification shares that message with the person who
wrote it: rewriting it there would change what the chatter says for every
other recipient. So `_prepare_outgoing_list` (under the `pan_mail_on_copy`
context key that `_send_on_staging` sets) carries the mailbox in a header, and
`ir.mail_server._build_email__` (`models/ir_mail_server.py`) swaps it in under
the same key. Every other mail Odoo builds is untouched.

**What a real Cloudpepper copy looks like**, measured on 2026-11-03 against
`staging-mailpro-dev.cloudpepper.site`, a clone of `mailpro-dev` on 19.0.33.0.5,
read-only through Cloudpepper's API (odoo.conf, the installed modules, the last
955 lines of `odoo-server.log`); nothing was deployed or changed there:

- `neutralization.py` sees a copy: the fetch cron logs `[Incoming Mail]
  Database is neutralized - skipping sync` on every run, so
  `database.is_neutralized` is set.
- Cloudpepper rewrites the copy's odoo.conf: `smtp_port = 1025` is added and
  no `smtp_server`, so Odoo's command-line fallback is `localhost:1025`, the
  MailHog convention. Production's odoo.conf has neither line.
- Odoo's own `neutralize.sql` also inserts an active `ir_mail_server` named
  "neutralization - disable emails" on host `invalid`, port 1025, and an
  active row wins over the command-line fallback. Cloudpepper leaves that
  row in place (measured 2026-12-09: id 2, host `invalid`, active, beside
  Mail Pro's own placeholder, archived), so a copy's mail failed at
  `invalid` and never reached MailHog: a tester saw nothing.

  So under `pan_mail_on_copy`, and only there, `ir.mail_server
  ._find_mail_server` lets that one row step aside when odoo.conf names a
  catcher (`_config_catcher`: an `smtp_port` other than Odoo's default 25,
  and no `smtp_user`). Odoo then takes its own step 5, "SMTP config in
  odoo-bin arguments": `_find_mail_server` returns no server and
  `_connect__` opens `tools.config`'s `smtp_server` (default `localhost`)
  and `smtp_port`, the copy's MailHog. Nothing else changes: a server the
  copy's admin switched on still wins, a bare restore with no catcher in
  odoo.conf still fails at `invalid`, a copy whose chosen server is any
  other row (Odoo.sh's Mails tab catches at its own) is not touched, and
  production never sets the context key. The login rule is the safety: a
  catcher takes mail from anyone, a relay that delivers to the world asks
  who you are, and odoo.conf on a copy can be production's own.

  A real session also showed what the stood-in one hid: Odoo's
  `_prepare_email_message__` rewrites the From to the session's
  `smtp_from`, which is the record's own From, so the mailbox
  `_build_email__` had put in was gone at send. Under the same key
  `ir.mail_server` puts it back after Odoo's last word, where the server's
  from filter takes it (`_keep_copy_from`).
- Crons are not all stopped. Mail Pro's fetch cron and Connector Pro's three
  run every minute; Odoo's mail queue does not appear once in 2h45m of log.
  That is what a later `-u` of a module does when its cron records are
  `noupdate="0"` with `active=True`, as `data/ir_cron_data.xml` is: the
  neutralization stopped them and the upgrade switched them back on. A
  stopped cron is therefore not something a copy can rely on, and every
  Mail Pro cron asks the flag itself.

Never a provider. `_send_on_staging` asks no account and no client, so Graph,
Gmail and the module's own IMAP/SMTP client are out of reach by construction,
and the three layers underneath still refuse on their own. The check sits
after the mailbox count, so switching a mailbox back on in staging changes
nothing. What it trusts is the database's `ir_mail_server` rows, which is
Odoo's own contract for a neutralized copy.

**Incoming: a copy reads nothing.** The sync cron returns before it opens a
mailbox, Sync Now refuses with a sentence, and the live read behind the Inbox
meets the same refusal in the client. Decided on 2026-11-03, against the
alternative of a copy that may read but not write: a credential that reads is
a credential that writes. Microsoft's `Mail.ReadWrite` and `Mail.Send` ride
one grant, Gmail's modify scope marks read and moves, an IMAP login can do
everything, and the module's own read path marks read and archives
(`pan.mail.conversation.live_mark`, `pan.mail.mailbox.push_read_state`). The
only promise that holds that a copy never marks mail read, moves it or files a
draft in somebody's real mailbox is that the copy holds no credential it may
use, which is what the three layers above already make true. Reading would
also put a second sync on the same mailbox, with its own cursor, filing the
same mail into a database nobody keeps. What a test wants to see of linking is
there anyway: the copy carries production's mail as it was synced, and linking
a conversation by hand (`pan.mail.thread.link`) is a database write that needs
no provider at all. `tests/test_copy.py` drives every write the contract has
(mark read, flag, move, delete, the folders, the drafts) on every provider
with live credentials put back, and asserts that none reaches a transport.

**One line says so**, on the settings page above the card
(`res.config.settings.x_is_copy`), at the top of a mailbox page and of the
Email Provider level (`is_copy` on each), and in the Inbox above
everything, the gate included (`session_info()['pan_mail_copy']`): "This is a
copy. Mail goes to the test inbox, not to anyone." (`neutralization.copy_line`).
No switch: the copy is detected the way `neutralization.py` detects it,
because the person who could flip a switch is the one who restored the dump.
My Preferences has no Mail Pro tab on a copy for somebody who is not signed in
(`res.users.x_pan_mail_tab_hidden`): Connect is refused there, so the tab would
be empty.

**The screens show production, and nothing red the copy caused**
(docs/plans/staging.md). On a copy no sign-in works and nothing is read or
checked, on purpose, so every health signal would be red for the copy's
sake: a mailbox's counts are 0 and its Sync row reads On or Off
(`_compute_counts`), it has no status sentence, and its levels drop the
reason rows and every action a copy refuses (Run Now, Catch Up, Skip Missed
Mail, Check Now, Open Admin Center, Sign In, Edit Server Login). The Email
Provider level shows the sign-ins production had, credential or not, with no
Set Up and no Disconnect (`_signed_in_groups(on_copy=True)`), and Settings'
Email Provider and Mailboxes rows read the provider and the count. A mailbox
that broke in production is not red on its copy either: nothing on the copy
can fix it. The Pantalytics Account and Internal Domains rows stay as they
are, because both are fixed on the copy itself. The Inbox offers no live
folder (`live_mailboxes` is empty): it would ask for a sign-in the copy
refuses. On a copy the Inbox's gate offers the same Connect button as anywhere,
and it pairs the copy as staging (below).

**A copy is connected as staging** (pan_mail_pro#384, the platform half in
`odoo-mcp-pro-admin` #594). pan_apps connects a copy as it connects
production, `pan.mail.license` runs the heartbeat, and both say what it is: on a
neutralized database, or an Odoo.sh staging or dev branch (below), the start
call and every heartbeat carry `"staging": true`, a boolean and nothing else. It is what the database sees,
never an echo of the last answer, which would keep a database staging for
as long as it asked after the platform had moved it.
A production sends neither key, so its calls are the ones it made before the
key existed. The platform's approval page then asks which Odoo instance this
is a copy of ("Copy of", one button, **Link**), files the copy in that
production's workspace as "staging of" it, and answers with `"staging": true`
in the signed entitlement, `mails_included` and `mails_used_month` at 0 and
no card cap. A copy never counts towards the month's mails and is never
billed.

Two things keep a connected copy a copy:

- **The answer is a second way to be one.** `neutralization.database_is_copy`
  is "Odoo neutralized it, or the last verified answer says staging"
  (`entitlement_says_staging`, one SQL read of `entitlement_json` that asks
  for the table first, so a database from before the link sends as it did).
  Every place that behaves differently on a copy asks it: the decryption
  gate, the outgoing handoff, the sync cron, Sync Now, the composer's Test
  inbox, the session's `pan_mail_copy`, Help improve. A database the
  platform bills nothing for must not send as production does, whatever its
  host left set, and a production answer gives production back.
- **The host is a third way.** Odoo.sh sets `ODOO_STAGE` on every branch
  (measured 2026-11-03 on a production branch: `ODOO_STAGE=production`), and
  a `staging` or `dev` branch runs on a copy of production's database.
  `hosting.host_says_copy` reads it, and `database_is_copy` answers yes on
  it whatever the neutralization left set (odoo-mcp-pro-admin#598, which
  #386 made the one place that asks). It is something the database sees, so
  `database_sees_a_copy` (neutralized, or the host says so) is what the start
  call and the heartbeat report as `staging`.
- **Only the link reads past the gate.** The Pantalytics key is
  Fernet-encrypted like everything else, and
  `decrypt_value` refuses on a copy. It is read through
  `encryption_utils.decrypt_link_secret` instead, which opens the way to
  Pantalytics and to no mailbox. `tests/test_staging.py` fails the day
  anything but `pan_mail_license.py` calls it. A Microsoft sign-in through
  the Pantalytics app (`microsoft_start`) still stops on a copy: that is a
  credential for a live mailbox.

The fetch cron asks the license's three questions (`_retry_if_stuck`, the
setup and error pushes) before it stops at the copy's return, so a copy's
answer is asked for again when it lapses, the same as production's.

A production key restored onto a copy depends on the copy's `database.uuid`.
Odoo's own duplicate (`exp_duplicate_database`) and a restore marked as a
copy call `ir.config_parameter.init(force=True)`, which mints a new uuid;
`odoo-bin neutralize` on a dump restored as is keeps it. With a new uuid the
first heartbeat meets `wrong_database`, the line says "A copy needs its own
connection", and Connect on the copy forgets the old key and pairs as
staging. With the same uuid the platform takes the heartbeat's `staging`
and answers as to a copy. Which of the two an Odoo.sh or Cloudpepper
staging copy does is not measured: neither host's logs or API show the
uuid, and no `wrong_database` refusal for either app reached PostHog in the
three weeks to 2026-11-03.

The composer says so, once. On a copy every mailbox is archived and every
credential gone, so the real Send From would be an empty list and the connect
warning would ask for something that cannot work. On `x_on_test_instance` both
are hidden, and a read-only Send From reading "Test inbox" takes the dropdown's
place, with one line under it saying why it cannot be changed. The mail then
leaves from the sender's default mailbox or the notification mailbox, by the
routing above.

---

### 9.10 An imported message notifies nobody

An imported mail has already reached its recipients through the provider. Odoo
sending it again is wrong in every variant and for every mix of recipients,
which is what makes this a boundary rather than a filter: there is no
legitimate exception to argue about.

The rule is one override. Every post the sync makes carries
`pan_mail_fetcher.IMPORT_CTX`, and `mail.thread._notify_thread()` returns no
recipients for anything holding its `pan_mail_imported` flag.

The discriminator is a context flag rather than a field, and that is a
deliberate correction. `x_mailbox_id` looks like the natural answer and is
wrong: `mail.mail._record_sent()` stamps the same field on mail Odoo itself
sent, so a boundary keyed on it would conflate the two directions of one
mailbox and eventually silence a message a person wrote from the chatter. The
flag says exactly what is being asked — is this post an import — and is set in
one place. Its cost is being invisible afterwards and easy to drop in a
refactor, which is what `tests/test_sync_sends_nothing.py` exists to catch.

A field could not have carried it in any case: Odoo 19's
`_raise_for_invalid_parameters()` rejects field names it does not recognise as
`message_post()` arguments, so the lens fields are still written just after the
post. They describe how the mail arrived; they do not gate anything.

Two earlier attempts at the same goal failed silently, and the override
replaces both. `incoming_email_to` and `incoming_email_cc` were handed to
`message_post()` as keyword arguments Odoo discards, so the suppression their
comment described never ran at all. And `mail_create_nosubscribe` was set on the
`message_new()` path but not on the three partner-chatter posts, so the sync
subscribed the author of every mail it imported — which on the sender's own
contact card means a contact following itself and receiving its own
correspondence back by mail.

The sync never creates a follower. A follower is a human act.

Ingestion filters (§3) shrink what enters; this rule makes safe what did enter.
Neither substitutes for the other, and a mail with an external counterpart —
most mail — is only reached by this one.

### 9.11 A terminal outcome is recorded in one story, not two

When a mail cannot go out, two tables record it: `mail.mail.state` and the
`mail.notification` rows pointing at the same message. They must agree, and the
one that has to be right is the notification, because `mail.mail` is
garbage-collected and `mail.notification` is not. The table still standing
later is the one anybody reading the database, or the chatter, believes.

The cancel path used to write `state = 'cancel'` and stop there, leaving the
notifications at `ready` — "queued, not sent yet" — permanently. At one
customer, seventeen rows from one sync run still read `ready` eleven days
after their mails were cancelled: the chatter showed mail as pending that no
longer existed. `mail.mail._sync_notifications()` closes that, taking the
value from Odoo's own `_get_notification_status()` so the two cannot drift.

Failures already worked this way, through `_postprocess_sent_message`. Cancels
were the one terminal outcome that did not.

### 9.12 The sync never imports internal mail

Mail between the company's own domains is never synced into Odoo. There is no
global setting and no per-mailbox toggle, and the two that existed --
`sync_internal_email` and `exclude_internal` -- were removed in 19.0.6.4.0
rather than defaulted off.

There is one exception, and it is a person, not a setting. The owner of a
personal mailbox reads it live in the Inbox (§1) and may press **Add to
Odoo** on one mail. That runs the fetcher with `pan_mail_force_import`, and
`_gate_internal_domain` passes the mail through; the duplicate guard and the
contact block list still hold. The mail then lands where any mail lands --
on the record the matcher finds, or on the sender's contact -- and is
readable by whoever may read that record. The screen says so at the moment
of the click. The cron never sets the flag, so nothing enters on its own.

A safety control with a switch is a safety control someone will flip. Both
switches were reachable from a settings page, neither was reversible in effect
(mail copied into a record stays there), and the failure they guard is a data
leak: a colleague's confidential thread readable by everyone with access to the
record. A default protects the databases nobody touched; removing the switch
protects all of them.

It also removed a question the product had no business asking. "Do you want
your internal email in Odoo?" reads like a preference and is not one — the
right answer is the same for every customer, and the customer cannot see the
consequence of the wrong one until it is in the database.

**The case being dropped**: a team mailbox where internal forwarding should be
logged, e.g. support@ receiving a colleague's forward of a customer complaint.
That thread now stops at the forward. The customer's own mail to support@ is
still logged, so the record is not empty, only shorter. One real workflow for
one setting that could quietly leak every internal thread in the database is
not a trade worth keeping.

### 9.13 The provider is a row, not a config parameter

Application credentials — the Azure app registration, the Google Cloud OAuth
client — were five loose `ir.config_parameter` entries plus a sixth naming
which provider was "the" one (`pan_mail_pro.setup_provider`). Since
19.0.6.5.0 they are a `pan.mail.provider` row.

**One row.** 19.0.6.5.0 shipped a row per provider with an `in_use` toggle
naming the chosen one, so that an admin who tried Microsoft, tested Google
and went back to Microsoft would not have to retype the Azure client secret.
19.0.7.2.0 dropped the toggle: nobody makes that round trip, and the table
was asking every reader a second question ("which of these is it?") that only
ever had one answer. A second row is refused, `current()` is the row, and
switching provider means editing it. The old client secret is gone at that
point; the provider's console issues a new one, and that is cheaper than a
toggle on every screen and in every domain that reads this table.

The field is not called `active` either, for a reason worth keeping written
down: Odoo silently excludes `active = False` records from every plain
`search()`. `_get_config_params()` on the Graph and Gmail clients found that
the hard way in review, back when there were several rows — a row that
existed but was not the chosen one was invisible to its own client's lookup.

IMAP gets a row too, with no credential fields — its "configured" already
meant "at least one account exists" before this model existed, and that
question moved onto `pan.mail.provider.credentials_set` unchanged rather than
staying a special case scattered across `pan_mail_setup.py` and the settings
page. The one behavioural change: choosing IMAP is now the same action as
choosing any other provider — add the row — rather than an implicit fallback
with no record of the choice at all.

**Verified on save, no buttons.** `status` reads "Not Connected" for a
correct registration nobody has signed in to yet and for three fields of
nonsense alike, so the form had no feedback until the consent screen -- where
an admin arrives after emailing their users to go and sign in. It then grew
two header buttons, Test Credentials and Sign In Myself, which stayed on the
form even once the provider was connected. Now the check runs when the fields
change. (Since #508 the registration's values sit one level down, Google
Workspace's or the own Azure app's, and the check is the level's Sign In
row, `action_sign_in`: it names a missing value, then signs in, the only
check that covers the Redirect URI, the granted permissions and whether the
tenant allows consent. The verify dialog and `verify_registration()` are
gone with the provider form they belonged to.) A
signed-in level ends in one red **Disconnect** row, shown to whoever is
signed in on it: their own sign-in, through `res.users.action_disconnect_mailbox`
like My Preferences, behind a confirm that says the mailboxes using it stop.
A colleague's sign-in has no row. A sign-in started on this level lands on
Settings > Mail Pro, where the next step is; every other place a sign-in
starts keeps landing where it was pressed. There is no New: there is one
row, made when the Email Provider row is first opened.

**One status, two screens.** The Email Provider row of the settings card
reads this row's `status` (`res.config.settings.x_provider_status`): the
provider's name once somebody signed in, "Set Up" before that during the
first setup, and a red count after it. The count is the sum of the level's
own red counts (`level_count()`): Sign In Again, or Your Google App / Your
Azure App when the app itself needs attention. It used to read
`credentials_set`, which through Mail Pro's Microsoft app is true the moment
the Odoo is paired, so the old checklist read green "Microsoft 365" over a
form that read Not Connected (3 Nov, 19.0.33.1.2). The phase does not
follow: `pan.mail.setup.answers()` keeps reading the credentials, because a
phase that waited for a sign-in would stop sync on every upgraded database.

Signed in, the level holds what is the company's (19.0.53.0.0, the Mail Pro
canvas S5 and G3): **Provider** (it opens the reader's own Signed In As),
the app it signs in through when that is the customer's own (**Your Google
App**, **Your Azure App**, with the end of the client id; none on Mail Pro's
own Microsoft app), **Internal Domains**, and **Disconnect** in red, alone,
behind a confirm (`action_disconnect_provider`): every sign-in on the
provider lets go of its credentials, everybody's, and the accounts stay.
Who is signed in and their own mailbox are each person's, on My
Preferences. The notification mailbox is a switch on the mailbox's own
page, not a row here (#387, #509).
The flag itself hides and skips nothing any more: the first mailbox
anyone adds is their own and carries the flag on its own, so its sync level,
its owner's sync level on My Preferences, its place in the Inbox and the
stale-sync check all follow `sync_level` like any other mailbox.

**The fields carry the console's own names.** Azure's Overview page says
Application (client) ID and Directory (tenant) ID, and Certificates & secrets
shows a Value next to a Secret ID; Google's console says Client ID and Client
secret and has no tenant at all. The form used one neutral set of names for
both, so an admin translated while copying -- which is how a client secret ends
up in the tenant box, silently, because every one of these is an opaque string.
The two OAuth providers therefore render the same two fields under different
labels, and `tools/ui_check.py` walks all three provider shapes.

`supports_credential_test` gates the first: Microsoft implements it, IMAP has
no registration to test, and Google offers no call that validates a client id
and secret without a grant to go with them. The button is hidden rather than
offering a test that cannot run, and `test_provider_contract.py` fails a client
that declares the capability without implementing it.

`credentials_set` / `connected` / `status` are the other trap the same
collision points at: for IMAP they read `pan.mail.account`, a different
model, so nothing tells Odoo to invalidate them when an account changes.
Fine for a view badge, which recomputes on every page load; wrong for a
caller that might run inside a longer transaction. `pan.mail.setup` calls
the row's `_credentials_present()` method directly rather than the field for
exactly that reason — the method is always fresh, the field is a
convenience for display.

The client secret is Fernet-encrypted on the row exactly as it was on the
config parameter (see §9.1), and the migration copies the ciphertext string
directly rather than decrypting and re-encrypting it — same key, same
database, so the string is portable as-is and a round trip only risks turning
it into garbage.

Note the asymmetry that makes this cheap: a mail with *any* outside recipient
is correspondence and is still logged. "Internal" means every party is ours.

### 9.14 One banner, and only where the button works

Connecting a mailbox is self-service: the user clicks, the provider asks for
consent, and `/microsoft_oauth/callback` creates their personal mailbox from
the address the provider just named (§2). Nothing about that flow tells a user
it exists. The invitation email does, but only for the people an administrator
remembers to invite.

So the client itself asks, once, above every screen, until the user connects.
Two decisions hold it in place.

**The server decides who sees it, and says so in `session_info`.**
`res.users._pan_mail_should_prompt_connect()` is the whole rule and
`models/ir_http.py` is four lines putting its answer in the session payload the
webclient already fetches. An RPC of the banner's own would draw it a beat
after the screen settled, which turns a nudge into a flicker; a client-side
rule would be a second copy of "can this person connect", drifting from the one
`action_connect_mailbox` enforces.

The rule refuses in every case where the button would fail: no provider chosen,
an incomplete application registration, a provider with no consent screen at
all (IMAP, whose password an administrator types in), a user who is not
internal or is already connected, and a neutralized copy, where connecting
would hand a staging database real credentials. It deliberately does *not* wait
for setup to finish — the first person to connect is usually the administrator
standing on step 3, who needs a connected owner before a notification mailbox
can send.

**The same banner asks a connected user to reconnect once** after Microsoft
365 moved off the customer's own app registration (§9.20):
`_pan_mail_should_prompt_reconnect()` is true for a user whose connected
account was issued by the own app while the row now signs in through ours,
and the session carries it as `pan_mail_reconnect_prompt`. Same button, same
`/mail_pro/connect`: connecting through the app again is what moves the
account. Their token keeps working meanwhile, so it is never a gate.

**Dismissal is per browser session, and is not stored.** A field for "not now"
is a preference nobody asked to express, and a banner dismissed forever is a
banner that stopped working for everyone who clicked the cross by reflex.
`sessionStorage` forgets at the next sign-in, which is the next moment the
question is worth asking again.

It renders inside `web.WebClient`, between the navbar and the action, rather
than through the `main_components` registry: that container is the client's
last child, so anything in it floats over the action instead of pushing the
page down.

**It is hung on the template, not on the component list.** The inherited block
is `<t t-component="MailProConnectBanner"/>` and the webclient carries that
class as an instance attribute, set in a patched `setup()`. A plain
`<MailProConnectBanner/>` tag would resolve against the `components` of the
class that is *mounted*, and on Enterprise that is `WebClientEnterprise`, which
copies `WebClient.components` in its own class body -- earlier in the bundle
than this module, so the copy never contains ours. Owl then cannot resolve the
tag and nothing mounts at all: a white screen on every screen, and no server
log to explain it. `tools/ci_lint.sh` refuses a component tag in any template
borrowed from another module, because CI runs community and cannot see this.

### 9.15 The mailbox form asks nothing

There was a test email on the mailbox form, and a Check step around it, until
19.0.36.0.0 (#420). The form asks nobody to verify anything now: the access
check runs on its own (§2 *Verified access*), and a send that fails carries its
own reason in `failure_reason`, saying what to do at the moment it matters.

### 9.16 Source-available, free in the Odoo Apps store, paid in the app

The licence is the Elastic License 2.0 (`LICENSE`), the same one Odoo MCP Pro
uses. It protects the thing being sold — offering Mail Pro to third parties as
a hosted or managed service — and leaves customers free to read the code and
modify it for their own use. That is the right trade for a module whose buyers
are Odoo integrators and IT departments who will read it either way.

Odoo's manifest has no value for a source-available licence, so
`__manifest__.py` reads `'license': 'Other proprietary'` and `LICENSE` carries
the real terms.

**The store listing is free; the money is in the app (decided 2026-10-20).**
apps.odoo.com requires `OPL-1` for a *paid* app, which is a stricter licence
than we want: it also forbids a customer from redistributing a modified copy,
which the Elastic License permits and which costs us nothing. A free listing
carries no such requirement, and the store's one-off price could not express
our pricing anyway: Free, Pro and Max are a Pantalytics subscription, bought
from the Billing page of the workspace the instance connects to (step 1). The
listing is a way to be found and installed, not a way to be paid.

The consequence for anyone changing this: **do not set the manifest licence to
`OPL-1` to "fix" a store listing, and do not put a price on it.** A paid
listing is a licence change and a business decision, not a manifest edit — take it deliberately, and re-check `LICENSE`, the About block
in `views/res_config_settings_views.xml` and the licence section of
`README.md` together, because all three state the terms and only one of them is
the terms.

Releases up to and including `v19.0.7.13.1` were published under LGPL-3 and
stay there; the relicence applies from `19.0.7.14.0` onwards.

**The module is the `pan_mail_pro/` folder, not the repository root.** Every
host reads a repository the same way: the checkout is an `addons_path` entry
and each folder in it holding a `__manifest__.py` is a module. Cloudpepper
names the checkout after the URL, Odoo.sh adds a submodule's folder, and the
Apps store refuses a repository with no module folder at all ("No module found
in repository"). Up to 19.0.30.2.0 the module sat at the root with a
`pan_mail_pro -> .` symlink standing in for the folder; Cloudpepper and
Odoo.sh followed it, the Apps store does not. A real folder is the one shape
all three read, so whether to list in the store stays the licence decision
above and never becomes a repository change. The repository around the module
(docs, `tools/`, CI, this file) stays at the root and does not ship with it.

That includes the suite's view of the world. Odoo.sh runs `--test-enable` on
whatever it deployed, and "Deploy on Odoo.sh" from the store deploys the
module folder alone, so a test that opens `../ARCHITECTURE.md` or `../tools/`
errors there and halts the build (19.0.33.0.5). A check on the repository's
own files is `tools/ci_lint.sh`'s; the one that has to stay in the suite (the
rename SQL against real jsonb columns) goes through `tests/common.py`'s
`repo_file`, which skips in a module-only checkout and fails where
`PAN_TEST_REPO_REQUIRED` says the repository is mounted. CI's `module-only`
job (`tools/ci_odoo.sh --mode=module-only`) runs the suite in that shape.

The same reading makes any other manifest in the checkout a module on the
customer's database. Odoo.sh adds every folder of a submodule that holds one,
so the two addons the browser check needs (`tools/ci_addons/`: dark mode on
the community image, and a stand-in for the platform's pairing start) were
offered in Apps (#395). They keep their manifest as `__manifest__.ci`, which
no Odoo reads; `tools/ci_addons_stage.sh` copies them to a folder outside the
repository with the name restored, and `tools/ui_preview.sh` mounts that.
`tools/ci_lint.sh` fails on any `__manifest__.py` but `pan_mail_pro/`'s.

The one file at the root a host does read is `requirements.txt`: Odoo.sh and
Cloudpepper ("Install Python requirements on update") install from it, Odoo
reads the manifest's `external_dependencies`. It lists the same two packages,
unpinned, and `tools/ci_lint.sh` fails when the two lists disagree.

### 9.17 Connecting to Pantalytics, and working only when connected

Settings → Mail Pro → Pantalytics Account. The admin presses **Connect to
Pantalytics**, which opens our site with the code already in the link; they
approve there with their Pantalytics account and press the button back to
their Odoo, which collects the key (**Check Approval** does the same by hand). The entitlement
carries `daily_send_limit`, the number the plan is metered on.
That is the device flow's shape: no redirect URI per customer database, so it
works the same on localhost, Cloudpepper, odoo.sh and behind a proxy. The
server half runs on the Pantalytics platform at mcp.pantalytics.com
(`pantalytics/odoo-mcp-pro-admin`); app.mailpro.pantalytics.com, the host
releases before 19.0.22.0.0 call, stays an alias of it.

- **Not connected, no Inbox.** `pan.mail.conversation._check_caller` refuses
  every read while `sync_allowed()` is false, and the Inbox draws one card
  with one button (Settings, Mail Pro, where connecting happens) instead of
  four panes over a refusal. The screen reads the answer off the session
  (`pan_mail_connected`) and asks once more when that says no, because the
  session is a page load old and an admin who has just connected has not
  reloaded anything.
- **Usage and billing are read there, not here.** The account page behind
  the Pantalytics Account row of the settings card carries one button (`dashboard_url()`, the
  workspace's Mail Pro page at mcp.pantalytics.com), and this module has no
  usage screen of its own: the
  number that decides an invoice is the one our server counted from the
  heartbeats, and a second copy in Odoo is a second number to keep true.

- **One heartbeat a day** (`Mail Pro: Pantalytics Heartbeat`). What it sends is
  `_heartbeat_body()` and nothing else: database id, module and Odoo version,
  connected accounts, whether sync is healthy, the setup answers
  (`_setup_report`: the phase's three booleans from `pan.mail.setup.answers()`,
  and `done`, the five setup answers done, the one the platform reads, #415;
  step 1 is the row the heartbeat is sent under), and for the last 24 hours how
  many mails were sent and received (`_mail_counts_since`: off
  `mail.message.x_direction`, so one message is one mail, counted on the day
  it reached Odoo by `create_date` whatever the routing outcome, threaded,
  created or left on a contact (#356), and leaving out a mailbox's first
  import, a mail dated before its mailbox existed; this is the meter the
  platform bills the month from), the
  four link coverage counts (`pan.mail.coverage.counts_since`), per matching
  rule how often it decided and how often a person overruled it
  (`pan.mail.routing.log.rule_counts_since`, off `corrected_at`, which
  `link_to` stamps), the number of hand-made links, and which kinds of
  failure happened how often (`pan.mail.error.codes_since`: a code from the
  fixed list in `pan_mail_error.CODES` and a count each, at most twenty, §7),
  where it runs (`hosting`: `sh`, `cloudpepper` or `self_hosted`, below),
  and on a copy only, `staging: true` (§9.9).
  Counts, rule names, error codes, that one word and that one flag. No
  address, subject, body, name, host name, path, exception text or
  traceback. The manifest's Data Disclosure says the same,
  and has to change with it.
- **Where it runs is read from inside, never probed** (odoo-mcp-pro-admin
  #598). The platform keeps one hosting per Odoo instance and trusts what
  the app reports above what it guessed from the domain or what the user
  corrected, because only the app stands on the machine.
  `models/hosting.py`'s `hosting()` says `sh` when Odoo.sh set
  `ODOO_STAGE`, `cloudpepper` when the config file in use
  (`odoo.tools.config['config']`) is `/var/odoo/<name>/odoo.conf`, the shape
  in mailpro-dev's log (no environment variable of Cloudpepper's own has
  been seen), and `self_hosted` otherwise. Those are the only three words
  the platform's heartbeat takes, and it refuses the heartbeat on any other,
  so the function can return no other. No request, no file read, no host
  name. `tests/test_hosting.py` drives each branch with a patched
  environment. The edition rides beside it: `hosting.edition(env)` says
  `enterprise` when `web_enterprise` is installed, `community` otherwise,
  on every heartbeat, so an Odoo that moved between the two is right at the
  platform the next day. Odoo's own `version_info` only carries the `e` on a
  packaged Enterprise build, not on source with the Enterprise addons on the
  path.
- **A kind of failure not seen in the last day does not wait for tomorrow
  either.** `_report_errors_if_new()` (same cron, same shape as the setup
  push) compares the set of codes of the last 24 hours with the set the last
  heartbeat carried (`errors_reported`) and reports when they differ. One
  attempt per change, stored before the call, like the setup answers.

- **A setup step answered does not wait for tomorrow.** Pantalytics draws the
  three answers as the Get started line the customer is standing in front of,
  so `_report_setup_if_changed()` (from the fetch cron, every minute) sends a
  heartbeat as soon as the answers differ from the last one reported. One
  attempt per change: the flag is stored before the call, so an unreachable
  server costs the line a day, not a heartbeat a minute.
- **The answer carries the workspace's "Help improve Mail Pro" switch**:
  `improve`, `improve_host` (our proxy, never PostHog) and `replay_sample`,
  stored on the row only when the signature checks out. `improve_active()`
  is the one question the browser side asks, and it is a no whenever the
  switch is off, the host is missing, the config parameter
  `pan_mail_pro.improve_refused` is set (Settings, "Not on this Odoo
  instance": an administrator here can refuse, never enable) or the database
  is a neutralized copy. The design and the phases are in mail-pro-admin's
  `docs/plans/analytics-flywheel.md`.
- **The browser side is `static/src/js/improve.js`**, and it is off unless
  `ir.http.session_info` carries `pan_mail_improve` (`improve_config()`: the
  host, the token, a `u:<hmac>` pseudonym under the encryption key, the
  sample; nothing while the database holds no key, because `session_info`
  is a read-only request in 19.0 and never mints one). Then the Inbox, and only the Inbox, loads posthog-js from the lazy
  bundle `pan_mail_pro.assets_improve`, sends five named events
  (`inbox_opened`, `conversation_opened`, `tab_opened`, `reply_sent`,
  `conversation_linked`, with a folder, a tab, a mode, a `via` or a
  `same_model` boolean, never content), reports the errors the Inbox meets
  as PostHog `$exception` events (what escaped every handler while the Inbox
  was open, and what its own `catch` blocks turned into a line on the
  screen, each with a fixed `where`: the exception's class and stack, and
  its message run through `scrubExceptionEvent` first, one line, every
  address and every quoted string gone, because an Odoo error message is
  written for its reader and may name a record or a sender), and records a
  wireframe: every text node, input and attribute
  masked, images blocked, no network bodies, `ip: false`, no person profile,
  nothing persisted in the browser. Recording starts when the Inbox mounts
  and stops when it unmounts. `tools/ui_check.py` points a seeded Inbox at a
  sink and reads every byte back, then throws an error on the page whose
  message is a seeded address and subject: a seeded subject or address on
  the wire is the failure, and the `$exception` has to arrive without them,
  which is the only way a masking promise stays true across
  posthog-js upgrades.
- **Only a signed answer is stored.** Ed25519 against `PUBLIC_KEY`, and its
  `db_uuid` must be this database's. An unreachable server keeps the cached
  answer until `valid_until` (14 days); a refused key drops it.
- **Neutralized copies do nothing**: no Connect, no heartbeat, and the key is
  unreadable anyway because it goes through `decrypt_value`.
- **Check Approval is a button, not a poll loop.** The admin knows when they
  approved. Dropped: the page does not refresh itself.
- **The account is the first row of the card, and until it is answered it
  is the only one** (#508). The provider row appears once the link is
  connected, and stays once it has: a link that broke later is a red count
  on the account row (the account page says `Disconnected`, `No Plan` or
  `Incoming Paused`), never rows hiding. The row is the one action: with no link
  or a refused or revoked key (`DEAD_STATUSES`) it starts the
  pairing (`action_connect_open`, the same call the Inbox's gate makes);
  while pending it collects the key if it was approved or reopens the
  approval page; connected, it opens the account page, where Choose a plan,
  Add a card, Check again and Disconnect are (`mail_paused`, `check_again`,
  #382). Step 1 is not in `pan.mail.setup`'s
  tuple: `sync_allowed()` is asked by the same callers with a refusal that
  names the exact state, which a generic "step 1 is open" would hide; the
  tuple only numbers its steps after it.
- **Who connected is on the line.** Collecting the key records the
  Pantalytics account that approved (`account_email` in the poll answer),
  the Odoo user who pressed the button, and the time. The first is the one
  shown: a consultant connecting a customer's Odoo is logged in there as the
  customer's admin, and the workspace is theirs, not the admin's. About stays, because the version and the documentation
  link are what a support mail and a first-time admin need before they can
  connect. `tools/ui_check.py` disconnects the seeded instance and asserts
  exactly that, because the gate is a view modifier no Python test can see.
- **Mail Pro works on a connected Odoo instance** (19.0.9.0.0, #126).
  `sync_allowed()` gates incoming sync (the cron, which marks the mailboxes
  with the reason, and Try again) and creating a **new** `pan.mail.account`.
  Outgoing mail is never gated: the module took over Odoo's SMTP, so stopping
  sends would hold all of the instance's email hostage. Reconnecting an
  existing account is a `write` and stays allowed.
- **Over the month's mails, incoming waits** (19.0.33.0.0, #363, the plan
  is odoo-mcp-pro-admin `docs/plans/mail-pro-billing.md`). The signed answer
  may carry `mails_included` (0 is no limit), `mails_used_month` and `card`,
  read off `entitlement_json` by `mail_usage()` rather than stored in columns
  of their own, so the code runs before `-u`. An answer without them, from
  an older platform, is no limit. `incoming_paused()` is true when the
  month's included mails are used and the workspace has no card; it is asked
  after `sync_allowed()` by the same two callers (the cron, which marks the
  mailboxes, and Try again) with its own sentence, and by nothing else: the
  Inbox, new accounts and sending carry on. Step 1 stays done, so steps 2 to
  5 stay on the page, and it reads Incoming paused with "500 mails this
  month. Add a card to keep receiving."; the row opens the account page,
  whose one primary button is Add a card to `dashboard_url()` (#382). The
  platform lifts it (a card, the 1st of the month),
  so while it lasts `_retry_if_stuck()` asks every `RETRY_MINUTES` and Check
  again asks at once. The 200-a-day send cap without a card is #128.
- **Step 1 names the workspace** (#418, the platform half is
  odoo-mcp-pro-admin#623). The signed answer may carry `workspace_name`,
  read off `entitlement_json` by `workspace_name()` like `mail_usage()` and
  cut to 255 characters; step 1 shows it in place of Connected, cut with an
  ellipsis on the line. No name, an empty one or one that is not a string
  reads Connected, as before.
- **No grace period.** A trial is the server's business (a plan or a Stripe
  status), so the module asks one question. Existing customers are upgraded
  and connected in one session; incoming sync pauses for those minutes and the
  per-folder cursor catches up, so nothing is lost (#126).
- The server treats a connected installation on plan `free` as `active` until
  billing exists.
- `PAN_MAIL_PRO_LICENSE_URL` and `PAN_MAIL_PRO_LICENSE_PUBLIC_KEY` point a
  deployment at a staging server. Environment only, never a settings field.
  Unset, Mail Pro takes pan_apps' `PAN_APPS_SERVER_URL` and
  `PAN_APPS_PUBLIC_KEY`, so a stack that names only pan_apps' stand-in does
  not send Mail Pro's own calls to production; both URLs set and different
  is refused (19.0.60.1.0).
- pan_apps' own connection refused or revoked (`pan.apps.link.write` to
  `invalid` / `revoked`) takes what it carried for Mail Pro with it at once
  (`_pan_apps_refused`), and every heartbeat Mail Pro asks of pan_apps waits
  RETRY_MINUTES after a failed one (`_pan_apps_failed_lately`).
- **Where the entitlement comes from: pan_apps first, the own key as the
  way back** (19.0.56.0.0, odoo-pantalytics-app-store
  `docs/plans/pan-apps-as-base.md`, step 3). `pan_apps` is the one module
  that connects an Odoo to Pantalytics, and Mail Pro depends on it. While
  pan_apps is connected, its daily heartbeat carries Mail Pro's own
  `_heartbeat_body()`, unchanged, as the `mail_pro` section
  (`models/pan_apps.py`, `pan.apps.carried._pan_apps_sections`); the
  platform runs Mail Pro's own heartbeat logic on it and answers with a
  signed Mail Pro entitlement, which pan_apps verifies against the same
  platform key and keeps. After each pan_apps heartbeat
  `_take_carried()` reads it (`pan.apps.link.entitlement('mail_pro')`, and
  `app_status` for a refusal) and stores it on this row through
  `_store_answer`, the same write the own heartbeat makes, so
  `is_entitled`, `sync_allowed`, `mail_usage`, `workspace_name`,
  `improve_*`, the account page and `database_is_copy` read one row
  whichever door the answer came through. A carried answer is stored with
  no `signature`; that is how `_drop_carried` (pan_apps disconnected) tells
  it from an own one. While pan_apps holds a current answer for Mail Pro
  (`carried()`) the own daily heartbeat is not sent, which the platform
  would answer `too_soon`, and the minute-pushes (`_retry_if_stuck`, the
  setup and error pushes, Check again) send pan_apps' heartbeat instead
  (`_report_in`). Without one (pan_apps not connected, refused, lapsed, or
  a platform that does not carry apps yet) the own key and heartbeat work
  exactly as before. A refusal through pan_apps is shown only on a row
  without a key of its own; a row with one goes back to its own heartbeat.
  A carried section answered with neither (too_soon, bad_request, an answer
  pan_apps could not verify) on a row without a key of its own is
  `_pan_apps_waiting()`: `_retry_if_stuck` asks pan_apps again every
  `RETRY_MINUTES` instead of a day later. Linked and not confirmed is one
  state, `checking()`, on either key: the Settings row, the account page and
  the Inbox's gate all read "Checking", the last two with Check Again
  (`action_check_again`) and the time of the next check.
  Once the last answer ended (`lapsed()`) nothing comes in, and the account
  page says so in one line above that same Check Again; Settings > Apps reads
  `checking()` too, so the two never disagree.
  **A database paired through Mail Pro keeps its key**: no migration moves
  it, nothing changes until pan_apps is connected, and the platform adopts
  the existing installation when pan_apps' heartbeat carries it. A copy is a
  copy on either source: the section carries `staging` like the own
  heartbeat, pan_apps marks its answer staging on a copy, and
  `neutralization.pan_apps_says_staging` reads pan_apps' own answer too.
  Signing a mailbox in through the Pantalytics app (`microsoft_start`) goes
  under Mail Pro's own key while it lives, else under pan_apps'
  (`_pan_apps_key`): the platform's start takes either and resolves
  pan_apps' to the Mail Pro installation it carries on this Odoo.
  `pan.mail.provider._pantalytics_connected` says yes on either
  (`_pan_apps_connects`: pan_apps holds a live key and has no refusal for
  Mail Pro).
- **The Pantalytics Account row is pan_apps' connection** (19.0.57.0.0,
  decision 2026-12-10). It reads connected when pan_apps is, or while a key
  Mail Pro paired itself still lives (the running path until pan_apps
  connects), with the workspace name as its value. Not connected, it opens
  pan_apps' Connect; pan_apps waiting, its key is collected or its approval
  page opens again; connected, the account page (plan, usage and billing),
  whose last row, Connection, opens pan_apps' block in Settings
  (`action_open_pan_apps`). Mail Pro's own Connect is gone
  (19.0.60.7.0). The Inbox's gate pairs through pan_apps too
  (`action_connect_open` calls `pan.apps.link.action_connect`): the screen
  Connect was pressed on rides as `pan_apps_back` (Settings while setup is
  unfinished), pan_apps keeps it in the session and its return route
  (`/pan_apps/pantalytics/return`) pops it once, and on a copy pan_apps'
  start says `staging`, which the platform accepts for pan_apps as for
  Mail Pro (`STAGING_PAIRED`). pan_apps already connected, the gate
  offers Check Again or the account page instead of pairing again.
  **Release order:** the platform, then pan_apps on every instance, then
  this version, then both `latest_version`s checked; a Mail Pro whose
  pan_apps is not installed is skipped from Odoo's module graph
  (docs/cloudpepper-deploy.md, *Release with pan_apps*).

### 9.18 Read state belongs to the mailbox, not to a user

Open a mailbox in Outlook, then open it in Mail Pro, and see the same thing.
That is the requirement, and it decides everything else: **the provider owns
read state and Odoo mirrors it.**

- `mail.message.x_is_read` is that mirror, and `x_provider_message_id` is the
  handle the mailbox knows the message by (a Graph id, a Gmail id, an
  `inbox:uidvalidity:uid` reference). Both are written at import, from the
  `is_read` every client already fills in the normalized message.
- The mirror exists because the conversation list has to **filter, sort and
  page** on read state. That is a SQL clause, and a set held in Python cannot
  be one. It is not a second opinion: on any disagreement the provider wins.
- `pan.mail.mailbox.refresh_read_state()` is one call per mailbox --
  `unread_message_ids()` on the contract, which is `$filter=isRead eq false`,
  `q=is:unread` and `UID SEARCH UNSEEN`. Handles only. Two bounded writes
  follow: the messages the provider calls unread that Odoo calls read, and the
  ones Odoo still calls unread that the provider no longer names. Both are the
  size of somebody's unread pile, never the size of the table.
- `pan.mail.mailbox.push_read_state()` is the other direction, through
  `set_seen()`. Best effort: the contract calls marking the one mail write
  that undoes itself, so a provider that is down costs a disagreement the next
  refresh settles, never a button that does not work.
- **Refreshed when the Inbox is opened, not on a schedule.** A mirror nobody
  is looking at does not need to be right, and the sync cron runs every
  minute. Throttled per mailbox by `READ_STATE_TTL`, so a reader clicking
  between folders costs one provider call a minute.
- **Per-user read state is dropped.** A mailbox has one `\Seen`. On a personal
  mailbox there is one person anyway; on a shared one, four private unread
  flags is four people answering the same mail.
- **The column is added with `default=True`**, so the upgrade that installs it
  writes every existing `mail_message` row once. That is the price of a
  filterable column on a table this size, paid once; calling an unmirrored
  message unread instead would light the whole database up on the first
  screen.
- **At most `UNREAD_CAP` handles per refresh.** A mailbox sitting on thousands
  of unread mails gets a truthful subset and the rest stays as it was: a
  capped answer skips the "no longer unread" sweep, because a mail missing
  from a full page is older, not read.
- **Every write to `x_is_read` is pushed, from `mail.message.write`.** The
  Inbox, `mark_read()` / `mark_unread()` over the API and a plain field write
  from an integration all pass there, grouped into one `set_seen()` per
  mailbox, so a bulk mark of forty mails is one provider call. A write that
  copies the provider in (the import, the refresh) carries `READ_MIRROR_CTX`
  and is not pushed back. Only a mailbox manager may write it, as only one may
  read the Inbox.

**A conversation and a message are marked differently**, the way Gmail and
Outlook do it. A conversation is unread while *any* of its messages is (both
clients draw it so, and it is what the Unread filter finds). Marking it read
marks every message; marking it unread marks only the newest incoming one --
Gmail's list behaviour, and the smaller write. Outlook marks the whole
conversation unread; that is the case dropped. A single message, or any set of
them, goes through `mail.message.mark_read()` / `mark_unread()`, which touch
exactly the ids named.

**Odoo's own `mail.notification` needaction row is a different fact**, and the
Inbox no longer reads it. It is per user and answers "does this Odoo
notification still want me", which has a screen of its own (Discuss, the
bell). The mailbox's read state answers "has this mailbox read this mail".
They can disagree on one message and neither is wrong.

**One button, and it says which state the conversation is in.** The Inbox's
read-state control is a toggle: Mark unread over a conversation you have read,
Mark read over one you have not. It used to be a single Mark unread, on the
argument that reading a mail is what reads a mail, so a second click did
nothing at all. The list says it too, with the cues Outlook uses, in our own
accent rather than Microsoft's blue: a dot in the gutter, sender and subject
bold, the subject and the time in the accent, the preview left muted. An
unread mail under an unfolded conversation gets the dot, the weight, the
accent time and a tint over its row. The open row is a fill; weight alone on
a filled row is a change nobody can see, which is what the dot is for.

**The row menu** is the same actions without opening the conversation: a
⋮ on each row (shown on hover, always on touch) and right-click on the row,
which opens that same menu, as in Outlook. Open, Mark read / unread, Link to.
Odoo's own `Dropdown`; there is no context-menu service in the web client, and
the pairing is the one Odoo's spreadsheet version history uses. Drafts and
live rows have none. No multi-select: bulk stays on the API. 19.0.17.1.0; the button was writing
the database and the provider correctly the whole time.

There is exactly one bridge, and it runs one way: **reading a conversation in
the Inbox clears the reader's own unread inbox rows for it**, through Odoo's
own `set_message_done()`, which sends the bus message that makes the bell
count down while you read. Never another user's -- a mention is addressed to a
person -- and never in reverse: marking a conversation unread puts the mailbox
back to unread and leaves the bell alone. Mail Pro clears notification rows
and never creates one; the import boundary of 9.10 does not move.

### 9.19 The sync level is the user's, the rest of the mailbox is not

A mailbox has one setting that is not a configuration decision: `sync_level`
says how much of somebody's correspondence lands in a database their whole
company can search. Everything else about the row -- the address, whose
credentials it carries, whether an alias routes it to a team, which mailbox
carries the system email -- is the workspace's, and stays under Settings with
the mailbox managers.

So the ladder appears twice and is stored once. On the mailbox's Sync page it
is the Sync Level row. On **My Preferences → Mail Pro** (B1) it is the Sync
row, with Signed In As, My Mailbox and Last Run beside it; Signed In As and
Sync each open their level over the dialog (`x_pan_mail_rows`,
`action_open_row`). Signed In As (B3) is the account, its provider, when it
signed in, and Disconnect. When the user's own sync stopped, the reason sits
on top in red with **Sign In Again** under it, and the owner was told once,
in their Odoo inbox, by the stop's own chatter message
(`_record_sync_failure`, once per stop, never per failed run). The Sync
level is the same slider and grid (§3):
`res.users.x_pan_mail_sync_level`, computed from the user's own personal
mailbox and written back to it. The selection comes from
`pan.mail.mailbox._fields['sync_level']`, so a rung added to the ladder cannot
be missing from the user's copy of it.

Stored once, and the mailbox form is the second way to it, open to every
mailbox manager on every row. So `pan.mail.mailbox.write` refuses a change of
`sync_level` on a mailbox that is somebody's own address (the owner rule, not
`mailbox_type`: a `notifications@` its owner merely owns stays the
workspace's) unless the owner writes it, an administrator does, or it runs
under `sudo()`, which is how My Preferences, the cron and the migrations write
(#258). The Sync Level page shows the slider read-only to everybody else
(`sync_level_editable`). A manager who wants a colleague's level lower
disconnects the mailbox.

The owner and the address decide whose level it is, so they carry the same
guard (`_check_ownership_is_mine`, 19.0.44.3.1): a manager may not change
`owner_user_id` or `email` of a colleague's own mailbox, nor make a mailbox a
colleague's own address, by write or by create. Otherwise the mailbox could be
shared for one write and its level set in between.

Three decisions hold it up.

**The mailbox is searched, not stored.** A personal mailbox is one whose owner
signed in with that very address, so the link runs from the mailbox to the user
and there is no field to follow the other way.
`x_pan_mail_personal_mailbox_id` is an unstored compute for the reason
19.0.5.0.0 deleted `x_incoming_enabled`: a stored compute over a searched
relation needs invalidation written by hand, and the hand-written half is what
goes stale.

**The write is `sudo()`, and `_check_mailbox_is_mine` is why that is safe.**
`pan.mail.mailbox` is read-only for `base.group_user` in the ACL, and widening
that would hand every internal user write access to every shared mailbox --
the record rule that keeps personal mailboxes private already lets everyone see
the shared ones. The inverse writes one field on one row instead, and refuses
when the record it is aimed at is not the caller's own. That guard is the same
one `action_connect_mailbox` and `action_disconnect_mailbox` use: self-writeable
fields and public methods on `res.users` are both reachable over RPC for any id
an internal user can browse, which is all of them.

**The notification mailbox is excluded**, even when an administrator owns it.
It carries the system email, and nothing about it is one person's
preference.

### 9.20 Microsoft 365 through the Pantalytics app

A Microsoft 365 customer used to register an Azure app of their own: three
values to copy, a secret that expires, a redirect URI to paste, permissions
to grant. Since 19.0.31.0.0 the default is **Pantalytics Mail Pro**, an app
Pantalytics registered once: multitenant (`organizations`, so work and school
accounts only, never outlook.com), verified publisher Pantalytics BV, and a
**public client**, so there is no secret anywhere. The own registration is
still there, one choice deeper on the provider form, and works exactly as
before.

`pan.mail.provider.registration` says whose app it is (`pantalytics` /
`own`, Microsoft only). A row created with any own-registration field is an
own row (`create()`), and `migrations/19.0.31.0.0` set every existing row
that had one to `own` before the ORM saw the field, so no upgraded database
moves. For the Pantalytics app `credentials_set` is "this Odoo is connected
to Pantalytics, or holds the app's id from an earlier sign-in": step 2 then
reads done once the row exists, and a lapsed connection never reads as a
missing registration, because the refresh needs nothing from us. With no
row yet, the Email Provider row makes one (`action_open_current`: Microsoft
365 through the app, saved) and opens the Email Provider level on it (#508):
Microsoft 365, Google Workspace and Other (IMAP/SMTP) as rows. Microsoft 365
starts the sign-in through the app directly; Google Workspace opens a level
with the OAuth client's two values and Sign In with Google; Other opens the
IMAP account form. On a row still on its own app, Microsoft 365 and Signed In
As both call `action_switch_to_pantalytics`. Nothing on the level edits an
own registration any more: it is read by the accounts still on it and
cleared by `_forget_unused_own_registration`.

One sign-in, in order:

1. `pan.mail.license.microsoft_start(return_url)` posts to our platform
   (`/api/v1/mail-pro/microsoft/start`, under the installation key the
   heartbeat uses). It answers a single-use state (15 minutes), the app's
   client id and the platform's redirect URI. No key, or a key the platform
   refuses, is a sentence pointing at step 1.
2. `pan.mail.provider._pantalytics_sign_in()` keeps the client id on the row
   (`pantalytics_client_id`, the refresh needs it), makes a PKCE pair
   (`mail_provider_client.pkce_pair`), and asks the Graph client for the
   authorization URL with the platform's redirect URI, the platform's state
   and the S256 challenge. The state, the verifier and the redirect URI go
   into `request.session[MS_APP_SESSION_KEY]`: the proof that this browser
   started the round, where an ACL cannot reach it (the lesson of
   19.0.30.0.0). Nothing goes on `res.users.x_pan_mail_oauth_state`.
3. The browser goes there in the **same tab** (`target: 'self'`): a tab
   opened after an awaited RPC is not the click any more, and Brave and
   Safari block it. The own registration's round goes in the same tab too.
   Every start keeps where it was pressed in
   `request.session[SIGN_IN_BACK_KEY]` (`res.users._pan_mail_remember_back`:
   the banner's `back`, else the RPC's Referer, with Settings named in full
   because a Referer has no fragment). A sign-in that works ends with **no
   page**: a redirect to that path, checked by `_safe_back` (local paths
   only), and a one-shot `pan_mail_notice` in the session that
   `ir.http.session_info` hands to the webclient as "Signed in as ..."
   (#370). One that fails keeps the result page with the reason, and its
   Back goes to the same path. With no path known it is Settings for an
   administrator and the Inbox for anyone else.
4. Microsoft answers on the platform's callback, which redirects to
   `/mail_pro/microsoft/return` with only `code`, `state`, `error`,
   `error_description`, `admin_consent` and `tenant`.
5. The return route refuses a state this session did not start, spends it
   once matched, and hands the rest to the one OAuth callback
   (`_handle_callback`) with the session's record: the code is redeemed at
   the platform's redirect URI with the verifier and no secret, and from
   there it is the same callback as every other sign-in. The confirm-it's-you
   round of the Inbox (`_start_verify`) takes the same road when the
   mailbox's provider row is the Pantalytics app.

The refresh is the client id alone. Measured 2026-10-31 on two real
tenants: a public client's code is redeemed and refreshed from a server with
only `client_id` and `code_verifier`, and the refresh token is not limited
to 24 hours.

**Scopes.** The app carries `MailboxSettings.Read` and `User.ReadBasic.All`
on its own registration, so the Pantalytics app always asks for them: the
rollout cost behind `pan_mail_pro.graph_inspect_scopes` (CLAUDE.md, *A scope
in the request is a change at every customer*) is a customer's own
registration, and there is none here. An own registration keeps the opt-in.

**A tenant that wants an administrator.** Most tenants let users consent;
a strict one answers `consent_required` or an AADSTS65001 / AADSTS90094
(`needs_admin_consent`). The result page then offers **Approve for the
organization**, which is `/mail_pro/connect?admin_consent=1`: a fresh
platform state and Microsoft's `adminconsent` URL, answered on the same
return route with `admin_consent=True&tenant=...` or an error.

**Whose directory.** A multitenant app names no tenant, so
`identity_refusal` compares against the tenant of the Microsoft sign-ins
already stored here (`_connected_tenant`), and the first one sets it. The
own single-tenant registration keeps comparing against its own tenant.

What leaves this database for Pantalytics is the start's `return_url`, this
Odoo's own address, and Microsoft's answer passes through the platform's
callback on its way back. The tokens are fetched by this Odoo and stored in
the encrypted account fields only; neither the code nor a token is logged.

**Moving an own registration to the app (19.0.32.0.0).** A refresh token is
bound to the client id that issued it, so a customer on their own Azure app
cannot be moved silently: every person signs in once more, through ours.
What the move guarantees is that nothing stops in between.

- *Each account names its app.* `pan.mail.account.registration` is written
  by the consent callback from the round that produced the tokens: `own`
  when it came back to `/microsoft_oauth/callback`, `pantalytics` when it
  came back through `/mail_pro/microsoft/return` (the controller's
  `_registration`, never the row, which may have switched while the round
  was out). The refresh, the code exchange and the tenant check take that
  app's client id, secret, tenant and redirect URI
  (`_get_config_params(registration)`, `_account_config(account)`), not the
  row's current choice. `migrations/19.0.32.0.0` sets every existing
  Microsoft and Google account to `own`, except on a database that already
  signed in through the app on 19.0.31.0.0.
- *The switch is one click.* **Use Mail Pro's Microsoft App**, the last
  row of the Your Azure App level (the row of that name on the Email Provider
level), while the row
  is on its own app (`pan.mail.provider.action_switch_to_pantalytics`). No confirm: it only
  sends the administrator to Microsoft. While the row is on its own app
  (`x_microsoft_on_own_app`) the level's Your Azure App row carries a red 1
  and opens the own app's values one level down, and the settings card's
  Email Provider row carries that count (#369). Accounts still refreshing
  through the old app do not keep the count: that is each mailbox's status
  and each person's own nudge. The Email Provider row opens the level
  itself (`pan.mail.provider.action_open_current`, by `res_id`), never a
  list that could land on a new, unsaved record. Neither screen names the
  Pantalytics app: Pantalytics is not an email provider, so the row
  answers Microsoft 365 (19.0.33.0.1, #366). The switch needs this Odoo
  connected to Pantalytics, else the form says so. It sets `registration`
  and keeps the own app's client id, secret and tenant on the row, because
  the accounts it signed in still refresh with them. The form offers no
  choice of app (#369): the "Sign in through" radio is gone, a new row is
  on Mail Pro's app, and an own registration is a legacy state, its three
  fields shown read-only. `registration` stays on the model; only the
  choice left the screen.
- *The administrator goes first.* The same click signs the administrator in
  through the app, in the same transaction: a platform that cannot start
  the round undoes the switch, and a tenant that wants an administrator to
  approve the app answers that first round with **Approve for the
  organization**, in front of the person most likely to be able to.
- *Everyone else reconnects once, gently.* The connect banner (§9.14) asks
  each user whose account is still `own`, with the address they are
  connected as as the login hint. Reconnecting replaces the account's
  tokens and flips it to `pantalytics`. The tenant check accepts the same
  directory the own app served: the tenant of the accounts already stored,
  or the own registration's Directory (tenant) ID when no account kept one
  (grants from before 19.0.28.0.0).
- *The confirm-it's-you round* of an account still on the own app goes
  through the own app, so reading the Inbox never sends somebody to a
  consent screen for ours.
- *Done, on its own.* When no connected account is `own` any more
  (`own_account_count` is zero: the last person signed in again, was
  disconnected or removed), the row's client id, secret and tenant are
  cleared (`_forget_unused_own_registration`), from `pan.mail.account`'s
  `write` and `unlink` and from the daily heartbeat cron as the net. No
  button and no count on any screen (#369); never before the last account
  has left.

### 9.21 Code ahead of the database

Cloudpepper and Odoo.sh restart on new code before `-u pan_mail_pro` has run,
or without it (#134), and Cloudpepper runs that `-u` next to the live Odoo.
Two consequences, and what the module does about each:

- *A write the cron did not need breaks the upgrade.* The fetch cron wrote
  every mailbox every minute; the upgrade's own UPDATE on `pan_mail_mailbox`
  failed to serialize, rolled back, and Cloudpepper restarted on the new code
  anyway (Juffermans, 26-11, #471). An idle mailbox is written once in
  `IDLE_WRITE_EVERY_MINUTES` now (§5 step 4, the heartbeat above).
- *A column the code has and the database has not.* Until `-u` runs, every
  read of a model with a new stored field raises `UndefinedColumn`. Where the
  module reads first, it asks first and waits: `ir_http.missing_columns()`
  compares this module's stored fields with the database in one query, and
  the fetch cron, the heartbeat cron (#280), `mail.mail.send` (#247) and
  every autovacuum and gc cron of this module (#477) log one warning naming
  `-u pan_mail_pro` and do nothing else; mail stays queued.
  The session flags catch the error in a savepoint instead (#256).
- *Nobody sees the wait.* A warning is not in a host's error scan, and the
  heartbeat's `module_version` is the manifest on disk, so on 30-11 a release
  reached 17 instances, none ran `-u`, and it looked healthy from everywhere
  (#479). The same three callers now also compare the database's
  `latest_version` with the code's: when either that or a missing column says
  the database is behind, the line is an ERROR once a day and a
  `schema.behind` row in `pan.mail.error`, so the heartbeat's `errors`
  carries it to Pantalytics. A version behind with every column in place
  does not pause anything. With a column or table missing the fetch cron
  waits, and the heartbeat still goes out unless the table behind is one it
  needs (`HEARTBEAT_TABLES`: the link and the ledger); it says
  `schema.behind` in that same body and leaves out each count whose tables
  are behind (`_heartbeat_counts`), which the platform reads as not
  reported.
- *Where Odoo reads first, nothing can wait.* Odoo reads every stored column
  of the logged-in `res.users` before any module code runs, and every column
  of `mail.message` and `res.partner` on every chatter. A new stored field
  there is a 500 until `-u`, and no code of ours can catch it (#255). So it
  is refused at the change: `PER_REQUEST_COLUMNS` in
  `tests/test_cron_schema_behind.py` lists the ones that exist, and a new one
  fails the suite. Per-user state goes in a model of its own, like
  `pan.mail.account`.

### 9.22 Only the mail's own images are embedded

The Graph sender turns `/web/image/<id>` in a body into an inline part. It does
so for three kinds of image only (`_may_embed`): an attachment of the mail
itself, a public file, and a link that carries the file's access token, which
Odoo writes on every non-public image it puts in a body. Anything else stays a
link, and Odoo's own route decides who opens it. The rule does not ask what the
sender may read, because a body also holds text somebody else wrote: a quoted
mail, a signature.

## 10. Security and permissions

All Microsoft permissions are **delegated** (user context, never application) —
this module has no admin-level access to a tenant.

| Permission | Purpose |
|------------|---------|
| `openid` / `profile` / `email` | OAuth login and the identity that just consented |
| `offline_access` | Refresh tokens |
| `User.Read` | Basic profile during OAuth |
| `Mail.ReadWrite` | Create drafts, read Sent Items |
| `Mail.Send` | Send from personal mailbox |
| `Mail.ReadWrite.Shared` | Create drafts in a shared mailbox |
| `Mail.Send.Shared` | Send from a shared mailbox |

The four Graph permissions are one list, requested in
`graph_client.get_authorization_url()` and repeated in the setup guide, the
manifest and `docs/security.md` — and they have to stay one list, which
`tests/test_microsoft_provider.py` now pins. A token carries the scopes that
were *requested*, so a permission granted in the Azure portal and left out of
the request simply is not there. The `Mail.Send` pair was missing from the
request until 19.0.5.1.0: sending worked wherever an admin had granted it
tenant-wide and 403'd where consent was incremental. **Accounts connected
before that version keep the old token and do not gain the scope**; they pick
it up the next time the user authorizes.

`openid`, `profile` and `email` are OIDC scopes rather than Graph permissions,
so they belong in the request and not in the Azure API-permissions list — which
is why the guides show four entries where this table shows seven.

For shared mailboxes users also need **SendAs** in the Exchange Admin Center.

| Aspect | Implementation |
|--------|----------------|
| Authentication | OAuth 2.0 (Microsoft Entra ID, Google) — or login + password on IMAP |
| Token storage | Encrypted at rest (Fernet) |
| Token refresh | Automatic |
| Data egress | Provider APIs, plus one daily heartbeat to Pantalytics: counts, versions, error codes from a fixed list and one word for where it runs (§9.17); the Inbox's events and errors to Pantalytics only on an opted-in workspace, messages scrubbed |

### Groups and rules

One group of our own, `pan_mail_pro.group_mail_mailbox_manager` (**Mailbox
Manager**), implied by `base.group_system`, so an administrator keeps every
right. It splits "may configure mailboxes, accounts and the domain list" off
from full system administration. Everything else is Odoo's own `base.group_user`
and `base.group_system`. `security/ir.model.access.csv` and
`security/pan_mail_pro_security.xml` are the source; this is the map.

| Group | Read | Read and write |
|-------|------|----------------|
| Internal user (`base.group_user`) | `pan.mail.mailbox`, `pan.mail.account`, `pan.mail.domain` | `pan.mail.draft` (create, write, delete), `pan.mail.coverage` (transient; no delete) |
| Mailbox Manager | everything above, plus `pan.mail.error` (read and delete) | `pan.mail.mailbox`, `pan.mail.account`, `pan.mail.domain`, `pan.mail.routing.log`, `pan.mail.sync.run`, `pan.mail.thread.link`, `pan.mail.message.ref` |
| Administrator (`base.group_system`) | everything above | `pan.mail.provider`, `pan.mail.license` |

The routing log and the two indexes have no internal-user row at all: they
carry the subject lines and correspondents of records the reader may not open,
and every caller inside the module goes through `sudo()`. `pan.mail.setup`,
`pan.mail.conversation`, `pan.mail.fetcher` and `pan.mail.matcher` have no
table, so no ACL; the conversation methods check what they return (§1).

Record rules narrow the rows a group may see:

| Rule | Model | Who | Rows |
|------|-------|-----|------|
| `rule_mailbox_personal_own` | `pan.mail.mailbox` | internal user | shared and notification mailboxes, plus personal mailboxes the user owns |
| `rule_mailbox_manager_all` | `pan.mail.mailbox` | Mailbox Manager | all |
| `rule_mail_account_own` | `pan.mail.account` | internal user | the user's own accounts, and service accounts with no user (a Gmail or IMAP shared mailbox) |
| `rule_mail_account_manager_all` | `pan.mail.account` | Mailbox Manager | all |
| `rule_mail_draft_own` | `pan.mail.draft` | internal user | the user's own, and nobody else's; no manager exception |

A rule is not an ACL and a group on a menu is neither: a client action opens
by URL and every public model method answers `call_kw`, so the Inbox's read
methods refuse a portal user and the live mailbox checks ownership itself (§1,
`tests/test_rpc_surface.py`). The Inbox itself is no group's: it is the
`mail.message` rule, applied to whoever is reading.

**Whose mailbox.** Odoo's own rule on `mail.message` decides whether a
reader may open the document a mail is on, and the Inbox adds one clause in
front of it (`pan.mail.conversation._whose_domain`, on every query the
screen makes): a colleague's **personal** mailbox shows only its *linked*
mail. The owner sees the whole of what the sync imported from their own
mailbox, the mail linked to its contact included; everyone else sees the mail
of it that is linked to a record, and then only on the records they may
open. Without that clause the fallback home of an unplaced mail, the
sender's contact, put every unlinked mail of every personal mailbox on
screen for every mailbox manager, because a contact is readable by every
internal user. A **shared** mailbox has no owner and is the team's: its
contact-only mail stays on screen for every reader, because that is the
pile somebody has to work through. Mail in no mailbox at all passes, for
door 1. So does mail that reached the reader: the dedup files a mail two
colleagues received in one mailbox, and the other's copy puts its owner on
`partner_ids` (`pan.mail.fetcher._note_copy`, #435), so a Cc is never hidden
from the person it was sent to.

**Which mailboxes the Inbox lists.** Your own personal mailbox and the
shared ones, for an administrator too (`_listed_mailbox_domain`, read by
`inbox_mailboxes` and by All mailboxes). The mailbox rule lets a Mailbox
Manager see every mailbox, which configuring them needs, so before
19.0.28.11.0 every colleague's address sat in an administrator's list. The
mail it held there was the linked mail, already on the record, so the row
added nothing but the feeling of reading someone else's inbox. It is a
screen decision, not an access rule: the record still shows that mail and
Settings still lists the mailbox.

**Reading a mail is not reading its mailbox.** A thread on a record holds the
half that reached a colleague's personal mailbox, whose row the mailbox rule
keeps from a plain user. The thread opens all the same
(`pan.mail.conversation._mailbox_on_row`): such a mail carries no mailbox id,
so a reply leaves from the reader's own sender, and the mailbox's address only
where the mail's own From, To or Cc says it. The tracked changes on Mail +
notes are read as Odoo's chatter reads them, as the system and filtered on the
fields the reader may see.

One case is left as Odoo has it: a mail in your own mailbox on a
record you may not open stays hidden here as it is in the chatter. Nothing
in the Inbox takes `sudo()` for an answer, and that case is not worth the
first one. `tests/test_conversation_api.py` pins all four sides.

One write is narrower than its ACL on purpose. A Mailbox Manager may write
every account, but not *whose* it is: `user_id` and `email` on
`pan.mail.account` change only as an administrator once they are set
(`write()` refuses with AccessError). Moving a colleague's account onto
yourself and then taking over their mailbox would have made it personal to
you, with their token behind it; the manager group was split off from
administration so that this exact door stays shut.

---

### The takeover is one-sided

`_activate_smtp_takeover()` disables every active `ir.mail_server` when the
first mailbox is created, which is the moment Mail Pro can actually deliver
rather than the moment it is installed. There is no counterpart for incoming:
the string `fetchmail` does not appear anywhere in the module.

An inbound server left enabled means Odoo fetches mail itself and routes it
through `mail.alias`, past every control in §3. Closing the outbound door and
leaving the inbound one open is not a smaller version of the same act; it is
the half that lets mail in.

**Except for Email Marketing (#445).** Mass mailings leave through Odoo's own
SMTP on purpose (`mail.mail.send`), so the takeover must not close that road.
It leaves the server Email Marketing names as its Dedicated Server switched on
(`ir.mail_server._marketing_server`), and a campaign is sent under the
`MARKETING` context key, under which `_find_mail_server` does not offer the
placeholder. Without that, the placeholder (sequence 0, no from filter) won
Odoo's choice over a Brevo server added later and every campaign went to
`invalid.mail-pro.disabled`. Every other mail still meets the placeholder.

**And it is undone on uninstall.** The takeover records the ids of the servers
it disabled (`pan_mail_pro.smtp_takeover_disabled_ids`); the module's
`uninstall_hook` (`_restore_smtp_servers`) re-enables exactly those, retires
the placeholder server and sets `base_setup.default_external_email_server`
back. A server somebody switched off on purpose stays off. Before this a
database that trialled Mail Pro and removed it was left with no outgoing mail
and no hint why.

## 11. Conventions

### Field naming

Fields added to *Odoo's own* models take the `x_` prefix per Odoo.sh guidelines
(`x_pan_mail_connected`, `x_send_from_mailbox_id`). Fields on the module's own
models do not — `pan.mail.account.connected` and `pan.mail.mailbox.provider`
are plain, because the model is ours. See the vocabulary in §1 for the rest of
the naming rules.

`res.users` carried `x_microsoft_access_token` and four siblings as proxies onto
`pan.mail.account` until **19.0.5.0.0 removed them**. Every caller had been
rewritten; only tests still read them. A compatibility shim outlives its callers
silently — nothing fails when one goes stale.

### Custom email headers

Added to outgoing mail, and read back by the loop guard and matcher rule 1:

| Header | Example | Purpose |
|--------|---------|---------|
| `X-Odoo-Model` | `sale.order` | Source model |
| `X-Odoo-Record-Id` | `123` | Source record id |
| `X-Odoo-Mail-Id` | `456` | `mail.mail` record id |
| `X-Odoo-Message-Id` | `789` | `mail.message` record id |
| `X-Odoo-Db` | `3f1a…` (32 hex) | Which database wrote the four above: a salted SHA-256 of `database.uuid`, `pan_mail_fetcher.odoo_db_marker()` |

The ids are only meaningful to the database that minted them, which is what
`X-Odoo-Db` says. It is identity, not authentication: the question it answers
is "did we send this", and a forged yes buys nobody anything, so the value is
not secret and the salt only keeps the uuid itself off the wire. Both MIME
senders and the Graph sender write it through the same helper; the loop guard
and matcher rule 1 read it, and `normalize_headers()` lets it past the
boundary. Every reader treats a header that fails the check as a header that
is not there.

### Log tags

| Tag | Purpose |
|-----|---------|
| `[Outgoing Mail]` | The send flow in `mail.mail`, any provider |
| `[Incoming Mail]` | The fetch flow in `pan.mail.fetcher`, any provider |
| `[Mail Matcher]` | Thread matching and the two indexes |
| `[OAuth]` | Authentication callbacks |
| `[Graph API]` / `[Gmail API]` / `[IMAP]` / `[SMTP]` | Inside one provider client only |
| `[Encryption]` | Credential encryption |
| `[Mail Pro]` | Setup, migrations, housekeeping |

---

## 12. Tests

Every `tests/test_*.py` is listed here, and `tools/ci_lint.sh` checks that
every one of them is imported by `tests/__init__.py`, because a file not on
that list never runs. The count is `ls tests/test_*.py | wc -l`; it is not
repeated here, where it would be wrong within a release. The files fall into
eight groups:

| Group | Files | What they hold |
|-------|-------|----------------|
| Contracts | `test_provider_contract.py` | Every provider answers the contract identically |
| Providers | `test_microsoft_provider.py`, `test_google_provider.py`, `test_imap_provider.py`, `test_imap_live.py`, `test_pan_mail_provider.py`, `test_mail_account.py` | Wire-level behaviour per vendor, the application registration, and the credential rows behind them |
| Pipeline | `test_incoming_sync.py`, `test_incoming_sync_gmail.py`, `test_incoming_mail.py`, `test_incoming_gates.py`, `test_internal_domains.py`, `test_mail_matcher.py`, `test_thread_drift.py`, `test_reply_sync.py`, `test_attachments.py`, `test_routing_log.py`, `test_mail_coverage.py`, `test_sync_sends_nothing.py` | Fetch → filter → match → post, the reply that comes back to its record, and the one invariant of the sync's outbound side |
| Sending | `test_outgoing_mail.py`, `test_outage.py`, `test_failed_mail.py`, `test_malformed_address.py`, `test_outgoing_threading.py`, `test_recipient_split.py`, `test_recipient_columns.py`, `test_no_mailbox_fallback.py`, `test_system_notifications.py`, `test_admin_notification_mailbox.py`, `test_internal_notes.py` | Routing, threading, one mail for the To line and one send per follower, what leaves when nothing is configured, the admin's own mailbox while no notification mailbox is ticked, and what a note never does |
| Screens | `test_compose_crm_lead.py`, `test_compose_res_partner.py`, `test_compose_sale_order.py`, `test_compose_signature.py`, `test_mailbox_actions.py`, `test_mailbox_permission.py`, `test_mailbox_routing.py`, `test_mailbox_type.py`, `test_mailbox_heartbeat.py`, `test_setup_flow.py`, `test_onboarding.py`, `test_up_and_running.py`, `test_setup_rows.py`, `test_menus.py`, `test_field_labels.py`, `test_mail_lens.py`, `test_user_sync_level.py`, `test_sync_level_slider.py`, `test_connected_as.py` | The composer, the mailbox form and its rules, onboarding and its end, where the screens live, the one mailbox setting a user owns, and the slider that sets it, held to the gates |
| The Inbox | `test_conversation_api.py`, `test_rpc_surface.py`, `test_read_state.py`, `test_drafts.py`, `test_linking.py`, `test_failed_reply.py`, `test_live_mailbox.py`, `test_remote_images.py`, `test_inbox_panes.py`, `test_inbox_tour.py`, `test_dark_mode.py` | What the Inbox may show and to whom, every public method over RPC, read state, drafts, correcting a match and who may, a reply that failed and why, the live mailbox, remote images held until asked for, the four pane names, the tour's row and its sentences, and that no colour lacks a dark side |
| The outside | `test_oauth_routes.py`, `test_pantalytics_app.py`, `test_pantalytics_switch.py`, `test_connect_banner.py`, `test_license.py`, `test_pan_apps_carried.py`, `test_platform_contract.py`, `test_inbox_gate.py`, `test_mail_limit.py`, `test_neutralized.py`, `test_copy.py`, `test_staging.py`, `test_hosting.py`, `test_errors.py`, `test_improve.py` | Every route this module opens and who may call it, signing in with Microsoft through the Pantalytics app and moving an own registration to it, the Pantalytics link, the same link carried by pan_apps and its body against the platform's golden file, and the Inbox's gate that connects it, the month's mails it counts and what it pauses over them, a copied database that must not talk to a provider and shows its outgoing mail in the host's catcher instead, and connects as staging of its production, where the Odoo runs and that an Odoo.sh staging branch is a copy, the error ledger, and what leaves for PostHog |
| Migrations | `test_account_migration.py`, `test_rename_migration.py`, `test_provider_migration.py`, `test_sync_level_migration.py`, `test_session_schema_behind.py`, `test_cron_schema_behind.py`, `test_upgrade_columns.py`, `test_sync_cursor.py` | The scripts in `migrations/`, run against real rows, and the page load between a pull and the `-u` |

`tests/common.py` provides the shared fixture -- a notification mailbox, a
shared mailbox, a personal mailbox, connected users, an external partner, and a
`mock_graph` context manager that patches every outbound HTTP call.
`tests/connected.py` and `tests/ledger.py` are helpers, not test files.

The widest useful seam for pipeline tests is `_process_mailbox(mailbox)` with
only HTTP mocked: its signature survived the provider refactor, so the same
tests prove the refactor preserved behaviour rather than merely not crashing.

New tests use `@tagged('pan_mail_pro', 'post_install', '-at_install')` and
extend `TransactionCase`. See [CLAUDE.md](CLAUDE.md) for how to run them and
what CI enforces.

### The routes

Five, and no more. `tests/test_oauth_routes.py` holds the same list and fails
when a sixth arrives, because the question a new route raises is who may call
it, and the answer belongs somewhere a reviewer reads.

| Route | Auth | What it does |
|-------|------|--------------|
| `/mail_pro/connect` | `user` | The button in the invitation mail. Sends the user straight to their provider's consent screen, or to the settings page when the provider has none (IMAP). `?admin_consent=1` sends a Microsoft 365 administrator to approve the Pantalytics app for the organization |
| `/microsoft_oauth/callback` | `user` | Where Microsoft returns. Validates the nonce, exchanges the code, stores the account, claims the personal mailbox |
| `/google_oauth/callback` | `user` | The same, for Google. One implementation, two routes |
| `/mail_pro/microsoft/return` | `user` | Where our platform sends a sign-in through the Pantalytics app back to (§9.20). Matches the state against this session's, then is the Microsoft callback with the platform's redirect URI and the PKCE verifier; also answers an administrator's approval for the organization |

None of them is public. The callback writes credentials, the connect route
reads the user's provider and the return route takes an approval key, so none
of the three has an anonymous version. The nonce on the callback is good once:
`x_pan_mail_oauth_state` is cleared the moment it matches, so a callback URL
out of a browser history or a log is not a second grant.

---

## 13. Known limitations

**Send As cannot be queried on Microsoft 365 or SMTP.** Microsoft Graph offers
no endpoint to ask which mailboxes a sign-in may send as
([known limitation](https://learn.microsoft.com/en-us/answers/questions/1168052/)),
and an SMTP server's 250 to MAIL FROM proves nothing. Whether a sign-in can
*read* a mailbox is probed (§2 *Verified access*); whether it may send as the
address is learned from the first real send. Gmail answers both before a
send.

**IMAP `SEARCH SINCE` is date-granular**, so the cursor is asked wide and
narrowed in Python — see §9.6.

---

## References

- [Microsoft Graph: send mail from another user](https://learn.microsoft.com/en-us/graph/outlook-send-mail-from-other-user)
- [Odoo.sh environment variables FAQ](https://www.odoo.sh/faq#what-are-the-default-environment-variables)
- [Fernet encryption](https://cryptography.io/en/latest/fernet/)
