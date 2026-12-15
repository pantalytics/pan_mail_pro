# The setup flow: one card of rows

Status: **shipped, 19.0.49.0.0** (#508): the settings card, the Email
Provider level, the Google level and the mailbox page as grouped rows with
levels (Owner, Access, Sync, Runs, Mail Log). Design: canvas "Mail Pro
screens", approved by Rutger on 2026-12-09.

## Goal

Settings > Mail Pro reads like Apple's Settings: one card of rows, the whole
row is the click, and the row says nothing more than its value. During the
first set-up the next step says "Set Up"; once set up, only what broke is red.

## Done when

- The Mail Pro tab is one card: Pantalytics Account, Email Provider, Internal
  Domains, Mailboxes. The Notification Mailbox step is gone from it.
- A row is label, grey value, chevron. No buttons, links, sub-lines, dots or
  ticks inside a row.
- After set-up, a broken row shows Odoo's red count pill in place of its value
  and nothing under the label; the detail is on the level the row opens.
- During the first set-up nothing is red: the first row not done says "Set Up"
  in the link colour, and rows appear one step at a time (Account; then
  Email Provider; then Internal Domains and Mailboxes). Rows never hide again
  once their step was reached.
- Pantalytics Account not connected: the row starts the pairing. Connected:
  "Connected", and the row opens the account page (Disconnect is there).
- Email Provider opens a level (crumb Settings / Email Provider):
  - nothing signed in: Microsoft 365, Google Workspace, Other (IMAP/SMTP),
    each a row with a logo tile. Microsoft starts the sign-in at once; Google
    opens a level with Client ID, Client Secret, Create in Google Cloud and a
    primary Sign In with Google; Other opens the IMAP account form.
  - signed in: titled with the provider. Signed In As, My Mailbox, Internal
    Domains; Notification Mailbox ("Set Up" until a shared mailbox carries it,
    with the footer "Notifications go out from <address> for now."); a red
    Disconnect row on its own at the bottom.
- The first sign-in claims the person's own mailbox and, while the list is
  empty, adds the address's domain to Internal Domains (both already in the
  OAuth callback: `_claim_personal_mailbox`, `propose_internal_domain`).

## The steps of a new mailbox

Added in 19.0.58.2.0 (#527). The page of a mailbox whose sync was never on
(`sync_starts_on_send`), not only the administrator's first one, is its
address and sync level and then one card: Send Test Mail, Reply, Start Sync.
All three show from the start, grey until it is their turn, no reason beside
them. Check Now, Open Record, Open Gmail, No Reply Yet and Send Again come and
go as before. Once the sync is on, by Start Sync or by the first mail somebody
sends from it, the page is the ordinary one. A mailbox without a working
sign-in, or one only a colleague may send from, has the ordinary page
throughout; a copy keeps its own rows.

A mailbox made with New (19.0.58.3.0) keeps its sync on from Save, so nothing
that comes in is missed. Its page is the ordinary one plus a card above
Advanced with Send Test Mail and Reply (`first_steps`), no Start Sync. The card
is gone once Open Record is pressed on the reply, or once any other mail came
in through the mailbox. Mailboxes from before this version have no mark and
never show it.

## Decisions

- One rows widget (`mailpro_rows`, a field widget over a JSON Text compute),
  used by the settings card and the provider level, as
  `pantalytics-odoo-ui/reference/15-drill-down.md` shows. A row click calls
  `action_open_row(key)` on the record's model.
- The rows are decided in Python (`res.config.settings._compute_setup_rows`,
  `pan.mail.provider._compute_level`), from the computes the checklist already
  had, so the tests read the same answers the screen draws.
- The up-and-running line and its confetti go: the card is the whole page. The
  heartbeat's `setup.done` (`pan.mail.setup.up_and_running`) stays.
- No new stored field, so no migration.
