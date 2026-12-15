# Design System

Design guidelines for Pantalytics Odoo modules. Combines Apple's user experience with Odoo's framework.

The brand guide at [brand.pantalytics.com/product-ui](https://brand.pantalytics.com/product-ui)
is the source: the five page types, the element rules, the writing standards.
This file is what applies inside Odoo, where a settings page is a `<group
string>` with rows rather than a card, and a danger zone is a red link with a
confirm. Capitalize only the first letter of a label, a button or a heading;
a button is verb plus object; no explanatory text under a title; stay silent
when it works.

## Philosophy

### From Apple we learn:

1. **Clarity** - Every screen has one clear purpose
2. **Deference** - Content is the star, not the interface
3. **Depth** - Hierarchy through whitespace and typography, not color

### From Odoo we keep:

1. Standard components and colors
2. Existing navigation patterns
3. Technical conventions (field names, XML structure)

---

## Principles

### 1. One primary action per screen

```xml
<!-- Good: One clear main action -->
<header>
    <button name="action_connect" type="object" class="btn-primary">
        Connect
    </button>
</header>

<!-- Avoid: Multiple primary buttons -->
<header>
    <button class="btn-primary">Save</button>
    <button class="btn-primary">Connect</button>
    <button class="btn-primary">Sync</button>
</header>
```

### 2. Progressive disclosure

Show only what's relevant now. Hide complexity until the user asks for it.

```xml
<!-- Basic fields always visible -->
<field name="name"/>
<field name="email"/>

<!-- Advanced only when needed -->
<group string="Advanced" invisible="not show_advanced">
    <field name="technical_setting"/>
</group>
```

### 3. Human language

| Avoid | Use |
|-------|-----|
| `x_pan_mail_connected` | "Mailbox connected" |
| `sync_interval_minutes` | "Sync every..." |
| `is_active` | "Active" |
| `Error: Invalid token` | "Session expired. Please sign in again." |

### 4. Smart defaults

Choose the most common option as default. Users only need to act on exceptions.

```python
# Good: Sensible defaults
sync_enabled = fields.Boolean(default=True)
sync_interval = fields.Selection(default='15')  # Most chosen option

# Avoid: User must always choose
sync_interval = fields.Selection(required=True)  # No default
```

### 5. Prevention over correction

Prevent errors instead of reporting them afterwards.

```xml
<!-- Good: Button disabled when action not possible -->
<button name="action_sync"
        invisible="state != 'active'"
        string="Sync"/>

<!-- Avoid: Button always visible, error message on click -->
```

---

## Components

### Forms

**Structure:**
```xml
<form>
    <!-- Status indicator at top -->
    <field name="state" widget="statusbar"/>

    <sheet>
        <!-- Main info: no group label needed -->
        <group>
            <field name="name"/>
            <field name="email"/>
        </group>

        <!-- Secondary info: with label -->
        <group string="Settings">
            <field name="setting_1"/>
            <field name="setting_2"/>
        </group>

        <!-- Tabs for related data -->
        <notebook>
            <page string="History">
                <field name="log_ids"/>
            </page>
        </notebook>
    </sheet>
</form>
```

**Guidelines:**
- Max 6-8 visible fields without scrolling
- Group logically related fields
- Use `placeholder` for examples, not instructions

### Lists

```xml
<list>
    <!-- Primary identifier always first -->
    <field name="name"/>

    <!-- Max 5-6 columns -->
    <field name="email"/>
    <field name="state" widget="badge"/>

    <!-- Date on the right -->
    <field name="last_sync"/>
</list>
```

**Guidelines:**
- Fewer columns = easier to scan
- Use badges for status
- Avoid technical IDs in lists

### Buttons

| Type | Use | Class |
|------|-----|-------|
| Primary | Main action of the screen | `btn-primary` |
| Secondary | Alternative actions | `btn-secondary` |
| Link | Navigation, cancel | `btn-link` |
| Danger | Destructive actions | `btn-danger` (sparingly) |

### Icon buttons that move a boundary

One shape, one size, one place. Every control that folds a pane, opens a
drawer or steps between two panes is the same circle -- `$mailpro-control` in
`conversation_view.scss`, with the `mailpro-control` mixin -- whether it sits
in the top bar, in a pane header or on a divider. Two finishes and no third:
flat where it is in a bar or a header, raised where it floats over a pane.

It never sits on the line it moves. A circle centred on a divider is half over
each neighbour, and what is under those halves is a scrollbar on one side and
a header's first line on the other. It sits wholly inside one pane, and the
header it lands in keeps the room for it (`$mailpro-band-gutter`) whenever it
is there -- not only when a neighbour is folded, because a gutter that comes
and goes is a title that jumps.

Everything in a pane header sits on one band (`$mailpro-band`), so a folder
name, a subject and a fold button line up across the screen.

One chevron family. `fa-chevron-*` is unfold, fold and "move the boundary this
way", in the mailbox list, in the conversation list, on the dividers and on a
phone. A caret for the same gesture in one list and a chevron in the next is
the drift this rule exists to stop.

Motion is two lengths and no more: `$mailpro-fold` for a pane or a drawer
moving, `$mailpro-tap` for a pointer being answered. Both are off under
`prefers-reduced-motion`. The tap is the brand's 150ms ease; the fold is
longer on purpose, because it is the only motion that travels, and a pane
crossing 400px in 150ms reads as a jump.

Waiting is a skeleton, never a spinner: the shape of the answer, drawn after
`$mailpro-wait` (150ms) so a fast answer shows none, breathing so a slow one
reads as busy, and one sentence after `$mailpro-slow` (8s). A list being
replaced stays on screen dimmed rather than blanked. Every delay is in the
stylesheet, so there is no timer to clear when the answer lands.

### Messages

```python
# Success: short and positive
self.env.user.notify_success("Connected")

# Warning: explain what to do
self.env.user.notify_warning("No mailbox selected. Choose a mailbox to sync.")

# Error: be specific, offer solution
raise UserError("Cannot connect to Microsoft. Check your internet connection and try again.")
```

---

## Patterns

### Wizard flow for complex tasks

Use a wizard when:
- More than 3 steps are needed
- Steps depend on each other
- User needs guidance

```
Step 1: Choose account    →    Step 2: Configure    →    Step 3: Confirm
     [Next]                        [Back] [Next]           [Back] [Finish]
```

### Confirmation for destructive actions

```python
# Always ask confirmation for:
# - Deleting data
# - Undoing configuration
# - Bulk operations

def action_disconnect(self):
    return {
        'type': 'ir.actions.act_window',
        'name': 'Disconnect?',
        'res_model': 'pan.mail.disconnect.wizard',
        'view_mode': 'form',
        'target': 'new',
    }
```

### Empty states

When a list is empty, show a helpful message:

```xml
<list>
    <field name="name"/>
    <!-- Odoo shows "No records found" automatically -->
    <!-- Consider adding a help action -->
</list>
```

### The setup page is one card of rows

Settings > Mail Pro is one card (#508, `docs/plans/setup-flow.md`): Pantalytics
Account, Email Provider, Internal Domains, Mailboxes. Each row is drawn by the
`mailpro_rows` field widget (`static/src/js/setup_rows.js`) from a JSON list
`res.config.settings._setup_rows()` computes; the view holds one field and no
logic. The same widget draws the Email Provider level, from
`pan.mail.provider.level_rows`.

- **A row is a label, a grey value and a chevron, and the whole row is the
  click.** No button or link inside a row, no sub-line, no dot, no tick. A
  row is a `<button>` in a Bootstrap `list-group`, so there is no hit area to
  stretch over the row: it is the row. `tools/ui_check.py`
  (`rows_only_report`) fails on a control inside a row and on a label that
  does not land on its row.
- **Red only for what broke after set-up.** Odoo's `badge rounded-pill
  text-bg-danger` with a count takes the value's place, and nothing under
  the label: what broke is on the level the row opens, and a row that
  rolls a level up carries that level's counts added (the Email Provider
  row counts its Sign In Again and an app of the customer's own that needs
  attention). After
  set-up means a mailbox exists: a Pantalytics link lost or an emptied
  domain list then is red, not "Set Up". A setup page that opens in red
  reads as a product that is already failing, so the first set-up has no
  red at all.
- **A copy shows production, not its own absence** (docs/plans/staging.md).
  On a staging copy no sign-in works and nothing is read, on purpose, so red
  there would be the copy's and not a fault. The rows show what production
  configured with no count (except the Pantalytics Account and Internal
  Domains, which are fixed on the copy itself), every row a copy refuses is
  left out (Run Now, Check Now, Sign In, Disconnect), and one line at the
  top says "This is a copy. Mail goes to the test inbox, not to anyone." It
  is the only sentence a screen carries for it.
- **One "Set Up" at a time, and nothing after it.** During the first
  set-up the card shows the rows up to and including the first one not
  done, which reads "Set Up" in the link colour. A row that would read
  "None" is not drawn (19.0.53.0.0): it says nothing but "not yet".
- **Rows appear as the work reaches them, and never leave.** The account
  alone at the start; Email Provider once connected; Mailboxes once a
  provider is signed in and the internal domains are answered. A row whose
  step was reached stays when its answer goes: it shows the reason, in red,
  rather than hiding.
- **A new mailbox's page shows all its steps at once** (#527). Address and
  Sync, then Send Test Mail, Reply and Start Sync in one card, until its sync
  starts. The step whose turn it is has the link colour; one that has to wait
  is grey (`disabled`), without a reason. A step that is done is a fact: Test
  Mail and the address it went to. The list is short and the end is worth
  seeing, which is where it differs from the settings card above. A mailbox
  made with New syncs from Save, so it keeps its ordinary rows and has Send
  Test Mail and Reply in a card of their own above Advanced, without Start
  Sync. The card leaves once mail is seen to come in.
- **The card is three rows**: Pantalytics Account, Email Provider,
  Mailboxes. Internal Domains is a row of the Email Provider level: which
  addresses are the company's own is a question about where its mail is.
- **The value is one word or one number, never a list.** `Connected`,
  `Microsoft 365`, the one domain or `3 domains`, `4 mailboxes`. The list is
  one click away.
- **The overview reports, the level behind the row acts** (#369, #382). The
  account row starts the pairing when there is none and opens the account
  page, where Disconnect lives, when there is. The provider row opens the
  Email Provider level: a choice of Microsoft 365, Google Workspace and Other
  (IMAP/SMTP), each with its logo drawn inline in one colour, while nobody
  is signed in, and once signed in the provider's name as the title, then
  what is the company's: Provider (it opens the reader's own Signed In As),
  Your Google App or Your Azure App when the app is the customer's own
  (value: the end of its client id), Internal Domains, and Disconnect in red
  in a group of its own, which signs everybody out. Who is signed in and
  their own mailbox are each person's, on My Preferences; the notification
  mailbox is a switch on the mailbox's page.
- **Help is an icon, not a row.** Where a value is made elsewhere (the
  Google OAuth client), a (?) after its label opens the guide in a new tab,
  with an `aria-label` that says what it explains.
- **No top-bar buttons and no status pills on a level.** Its title and its
  rows say it all; a pill beside the title is a second opinion of the rows.
- **Copy is Title Case, as short as possible, no em-dash, no helper
  sentence.**
- **The card is one column, capped at 46rem**
  (`static/src/scss/setup_status.scss`): a label on the left and a chevron on
  the far right of a 2000px window are two things, not one row. That was a
  shipped bug, and `tools/ui_check.py` asserts the cap at 2000px.
- **Never a colour with one side.** Odoo compiles each stylesheet once per
  colour scheme. A colour is a `$mailpro-*` token that picks light or dark from
  `$o-webclient-color-scheme`, never a literal; `tests/test_dark_mode.py`
  fails on one, and `tools/ui_check.py` opens the Inbox in dark mode and
  fails on a light pane or a line of text below 3:1.
- **A fix lives only while it is a fix.** The Internal domains list offers
  the domains it can read off the database, and only while it is empty.

The up-and-running line and its confetti (#391) went with the dots: a card
with no red and no "Set Up" is the end of the line. `setup.done` in the
heartbeat still comes from `pan.mail.setup.up_and_running`.

### The mailbox screens are the same rows (19.0.49.0.0)

The Mailboxes list, the mailbox page and its levels (Owner, Sync, Access,
Sync Level), a run and My Preferences → Signed In As use the one
`mailpro_rows` widget and the one `o_mailpro_level` sheet rule as the setup
page, so every rule above holds there too. Every style of the widget lives in
`static/src/scss/setup_status.scss`; there is no second file and no look-alike
markup in a view.

- **A setting is a row of the widget.** A switch, a date or a many2one
  (Owner, Routing, Sync, Import From, Notification Mailbox, Default Mailbox)
  is a row with `control` (`toggle`, `date`, `many2one`) and `field`; the
  widget draws Odoo's own field in it and saves the record when it changes.
  The view only declares the field, invisible. The switch is the theme's
  colour, never green.
- **One way to say broken.** The red count (#d93025, lighter in dark mode,
  with a visually hidden "to fix") is on the row that opens the level, on the
  list's last column and on a failed run. On the level, the reason is a red
  row of one to three words (Sign-In Expired, No Access, Could Not Connect),
  and the fix sits under it as action rows. Never a red line under a label,
  never a sentence; what the provider said is in Issues (`pan.mail.error`)
  and the chatter.
- **Issues is a list, the fix a link in it.** Severity, Mailbox, Problem,
  How to Fix, When, Run; open ones by default. How to Fix is the same words
  as the fix row on the mailbox's page, in the link colour, and a click on
  it runs the fix rather than opening the row. A resolved issue has none.
- **My Preferences says what is the person's own.** Signed In As, My
  Mailbox, Sync, Last Run. When their own sync stopped, the reason in red
  on top with Sign In Again under it.
- **An action is a row in Odoo's link colour** (`$link-color`, #017e84 on
  17-20): Sign In, Edit Server Login, Check Now, Open Admin Center, Run Now,
  Catch Up, Skip Missed Mail, Unarchive. While it runs, a spinner takes its
  value. No buttons in a header or a row.
- **Destroying is a red row alone in the last card**, behind a confirm:
  Archive, Disconnect.
- **A row that opens nothing is not a button**: a `div`, out of the tab
  order (Signed In As, Last Run, a run's facts).
- **What only some need is folded.** Advanced (Notification Mailbox,
  Access ›, Errors ›) is a closed `<details>` and opens by itself, with the
  count on its title, when something in it is wrong.
- **A group may have a title** (`title` in the JSON, uppercase and muted):
  a run's Mails.

### Explanation is one muted line, never a tooltip

A `title` attribute never shows on touch and is unreliable for keyboard and
screen-reader users, so a setting explained only there is explained to nobody
(`tools/ci_lint.sh` refuses the pairing). One short sentence under the control,
in `text-muted`, while the step is open; once it is answered the answer beside
the name explains it better than any sentence, and the line goes away.

- **On screen**: the label, the field, the button, and that one line.
- **The one exception is a switch whose label already says what it does.**
  Help improve Mail Pro is a toggle at the bottom of the page: the label is
  the explanation, and what it does *not* collect sits behind an info icon
  with a `title`, the way Odoo's own settings mark a company-specific field
  (Odoo forbids its `data-tooltip` attributes in an arch, so `title` is the
  only tooltip a view can carry). It does not show on touch, and that is
  acceptable only because the switch is answerable from its label alone.
  Never for a control the reader has to understand before answering; the
  lint exempts this one switch by its label.
- **A row in a picture may fold its line away.** The sync level grid
  (#390) has five rows under a slider; five sentences under them would be
  the paragraph the picture replaces. Each row carries an info dot, a real
  button with `aria-expanded`, that unfolds its one muted line under the
  label and folds it again. Click, not hover, so it works on touch.
- **Still on screen, in `text-warning`**: a consequence somebody is about to
  walk into — a confidential-mail warning, a step that is blocking. One short
  line, not an `alert` box.

---

## Checklist

Use for every module review:

- [ ] Does each screen have one clear primary action?
- [ ] Are labels human-readable (no technical field names)?
- [ ] Are smart defaults configured?
- [ ] Is complexity hidden until needed (progressive disclosure)?
- [ ] Are error messages helpful and actionable?
- [ ] Does the flow work logically without reading documentation?
- [ ] Are destructive actions protected with confirmation?

---

## References

- [Apple Human Interface Guidelines](https://developer.apple.com/design/human-interface-guidelines)
- [Odoo UI Guidelines](https://www.odoo.com/documentation/17.0/developer/reference/user_interface.html)
