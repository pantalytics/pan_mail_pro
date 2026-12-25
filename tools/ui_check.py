#!/usr/bin/env python3
"""What the test suite cannot see: whether the pages actually read.

Run against the instance `tools/ui_preview.sh` boots, seeded as that script
seeds it. Every assertion here is a bug this module has actually shipped:

  * the setup checklist ran the full width of the window, so on a wide screen
    the arrow sat a screen away from the step it belongs to
  * the provider line read `outlook` where its own form says "Microsoft 365"
  * a mailbox that had stopped drew two status dots at once
  * every menu the module declares opens; a broken view is a traceback, not
    a red test
  * a brand new provider opened carrying IMAP's explanation, because "has no
    OAuth" and "nothing chosen yet" were one condition
  * the connect banner is drawn by patching Odoo's own webclient template, so
    a wrong xpath breaks every screen and nothing server-side can see it
  * the same banner was registered in `WebClient.components`, which Enterprise
    has already copied by then -- every Enterprise screen went white
  * the checklist carried shortcuts on its rows ("Use Microsoft 365", "Add
    <the Odoo.sh host>") beside the arrow, two routes to one step, and the
    first one left the provider form stuck on "Not Connected" (#382)
  * a staging copy showed outgoing mail and said nothing about it (#379)
  * onboarding had no end: the done steps now fold into "Mail Pro is up and
    running", with confetti once (#391); five of them, configuration only (#415)
  * step 1 said "Connected" where the other rows name a fact; it names the
    Pantalytics workspace now, and a long name stays on one line (#418)

    tools/ui_check.py                     # assert, and write screenshots
    tools/ui_check.py --out=ui-screenshots

Exit code 1 with the failures listed is the whole interface; CI reads that.
"""
import argparse
import ast
import base64
import datetime
import gzip
import http.server
import json
import xml.etree.ElementTree as ET
import os
import sys
import threading
import time
import urllib.parse
import xmlrpc.client

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sys.exit('playwright is not installed — pip install playwright')

CHROME = os.environ.get('PAN_UI_CHROME', '/opt/pw-browsers/chromium')
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The width a real desk monitor has. The layout bug that started all this was
# invisible at 1440 and obvious here.
WIDE = 2000
# Odoo's own record picker (`SelectCreateDialog`), which step two of the
# link picker and New Email open: the modal that holds its list.
# Odoo's own record picker: 19 and 20 mark its content, 18 does not, and a
# list with rows inside a dialog is the picker on all three.
ODOO_PICKER = ':is(.modal:has(.o_select_create_dialog_content), .modal:has(.o_list_view))'
# A step is a name, an answer and the way to change it. Wider than this and it
# stops being one line the eye can cross.
MAX_STEP_WIDTH = 800

# Selection *values* — none of these may ever be what a user reads.
PROVIDER_CODES = ('outlook', 'gmail', 'imap')


# The tree the instance runs: the repository, or a copy cut for another
# series (tools/ui_local.sh --series=), whose manifest says what About shows.
TREE = os.environ.get('PAN_UI_TREE', REPO)


def manifest_version():
    manifest = ast.literal_eval(open(f'{TREE}/pan_mail_pro/__manifest__.py').read())
    return manifest['version']


class Checks:
    def __init__(self, page, out, browser=None):
        self.page = page
        self.out = out
        self.browser = browser
        self.failures = []
        # Uncaught JS, which is how every failure of a mounted Odoo view
        # arrives: nothing on the Python side sees it and the server log is
        # empty. Printed with the failures, so the next person reads the
        # error instead of guessing from a Playwright timeout.
        self.js_errors = []

    def fail(self, message):
        # Printed as it happens, not only in the summary: a Playwright click
        # that times out takes the process down with it, and the failures
        # collected before that are the ones that say why.
        print(f'  - {message}', flush=True)
        self.failures.append(message)
        # The screen as it was when the assertion failed, beside the ones the
        # steps take on purpose: a failure read from the artifact needs it.
        if self.out and getattr(self, 'page', None):
            try:
                self.page.screenshot(
                    path=os.path.join(self.out, f'fail-{len(self.failures):02d}.png'), full_page=True)
            except Exception:
                pass

    def dialog_in_the_way(self):
        """The text of an Odoo error dialog over the screen, and close it.

        A view that fails to mount leaves the pane looking fine with a modal
        on top of it, and the next click times out thirty seconds later
        somewhere unrelated. Read it where it happened, then get it out of
        the way so the checks after this one still run.
        """
        modal = self.page.query_selector('.modal.o_technical_modal, .o_dialog_container .modal')
        if not modal or not modal.is_visible():
            return ''
        # Odoo's error dialog says "Oops!" and keeps the stack behind a link.
        # The stack is the whole message: without it this reads as "something
        # went wrong somewhere in the web client".
        details = modal.query_selector('a:has-text("technical details"), '
                                       'button:has-text("technical details")')
        if details:
            details.click()
            self.page.wait_for_timeout(300)
        text = ' '.join(modal.inner_text().split())[:1200]
        for selector in ('button:has-text("Close")', 'button:has-text("Ok")', '.btn-close'):
            button = modal.query_selector(selector)
            if button:
                button.click()
                break
        self.page.wait_for_timeout(400)
        return text

    def groups_field(self):
        """The groups field on res.users: group_ids on 19 and 20, groups_id on 18."""
        if not hasattr(self, '_groups_field'):
            fields = self.call('res.users', 'fields_get', [], attributes=['type'])
            self._groups_field = 'group_ids' if 'group_ids' in fields else 'groups_id'
        return self._groups_field

    def shot(self, name):
        if self.out:
            self.page.screenshot(path=os.path.join(self.out, name), full_page=True)

    # -- Settings → Mail Pro --------------------------------------------------
    # One card of rows (#508, docs/plans/setup-flow.md): a label, a grey
    # value or a red count, a chevron, and the whole row is the click.

    CARD_ROW = '.o_mailpro_setup .o_mailpro_row'
    CARD_ORDER = ['account', 'provider', 'mailboxes']
    CARD_LABELS = {'account': 'Pantalytics Account', 'provider': 'Email Provider',
                   'mailboxes': 'Mailboxes'}

    def open_card(self, wait=True):
        """The Mail Pro tab of Settings; its rows, as elements."""
        page = self.page
        page.goto(f'{self.base}/odoo/settings', wait_until='domcontentloaded')
        page.wait_for_selector('a.tab[data-key=pan_mail_pro]', timeout=60000)
        page.click('a.tab[data-key=pan_mail_pro]')
        if wait:
            page.wait_for_selector(self.CARD_ROW, timeout=30000)
        page.wait_for_timeout(800)
        return [r for r in page.query_selector_all(self.CARD_ROW) if r.is_visible()]

    def sheet_buttons(self):
        """The buttons on a form sheet that are not part of a field's own
        widget (the copy button beside a redirect URI is the field's)."""
        return self.page.evaluate("""() => [...document.querySelectorAll(
            '.o_form_view .o_form_sheet button.btn')]
            .filter(b => !b.closest('.o_field_widget') && b.offsetParent)
            .map(b => b.innerText.trim() || b.className)""")

    def read_row(self, row):
        """What a row says: its key, label, value and red count, whether
        the value is in the link colour, and any line under the label (there
        must be none: one way to say broken is the count)."""
        def text(selector):
            node = row.query_selector(selector)
            return ' '.join(node.inner_text().split()) if node and node.is_visible() else ''
        value = row.query_selector('.o_mailpro_row_value')
        badge = row.query_selector('.o_mailpro_row_count')
        count = text('.o_mailpro_row_count')
        if count and not (badge and badge.query_selector('.visually-hidden')):
            self.fail(f'the count on the {row.get_attribute("data-key")} row says '
                      'nothing to a screen reader')
        return {
            'key': row.get_attribute('data-key'),
            'label': text('.o_mailpro_row_label'),
            'value': text('.o_mailpro_row_value'),
            'count': count.split()[0] if count else '',
            'line': text('.o_mailpro_row_line, .o_mailpro_row_text .small, '
                         '.o_mailpro_row_text .text-danger'),
            'link': bool(value and 'o_mailpro_row_link' in (value.get_attribute('class') or '')),
            'chevron': bool(row.query_selector('.o_mailpro_row_chevron')),
            'role': row.get_attribute('role'),
            'tag': row.evaluate('el => el.tagName.toLowerCase()'),
        }

    def card(self):
        return [self.read_row(r) for r in self.open_card()]

    def settings(self):
        page = self.page
        rows = self.open_card()
        self.shot('settings-mail-pro.png')

        # No grey block title: the tab already names the app.
        titles = page.eval_on_selector_all(
            '.app_settings_block[data-key=pan_mail_pro] h2',
            'els => els.map(e => e.textContent.trim())')
        if 'Setup' in titles:
            self.fail('the Mail Pro settings still show a "Setup" block title')

        card = [self.read_row(r) for r in rows]
        keys = [r['key'] for r in card]
        if keys != self.CARD_ORDER:
            self.fail(f'the card has rows {keys}, expected {self.CARD_ORDER}')
            return
        labels = [r['label'] for r in card]
        if labels != [self.CARD_LABELS[k] for k in keys]:
            self.fail(f'the rows read {labels}')
        group = page.query_selector('.o_mailpro_setup .list-group')
        width = group.bounding_box()['width']
        if width > MAX_STEP_WIDTH:
            self.fail(f'the card is {width:.0f}px wide at a {WIDE}px window '
                      f'(max {MAX_STEP_WIDTH}): the chevron ends up a screen away')
        for row in card:
            if not row['chevron']:
                self.fail(f'the {row["key"]} row has no chevron')
        block = page.query_selector('div.app_settings_block[data-key=pan_mail_pro]')
        if block.query_selector('.o_mailpro_dot, .o_mailpro_setup .fa-check, '
                                '.o_mailpro_setup .fa-check-circle'):
            self.fail('the card still draws a dot or a tick')
        text = block.inner_text()
        for code in PROVIDER_CODES:
            if any(line.strip() == code for line in text.splitlines()):
                self.fail(f'the page shows the selection code "{code}" instead of its label')
        if 'Pantalytics B.V.' in text or 'Elastic License' in text:
            self.fail('the Mail Pro settings still carry the About block')
        if 'Notification Mailbox' in text or 'Internal Domains' in text:
            self.fail('the overview still names the Notification Mailbox or Internal Domains')
        if '—' in text:
            self.fail('the settings page carries an em dash')
        if 'Pantalytics app' in text:
            self.fail('the settings page names the "Pantalytics app"')

        by = {r['key']: r for r in card}
        # Set up, so no Set Up anywhere; red only where something broke.
        if any(r['value'] == 'Set Up' or r['link'] for r in card):
            self.fail(f'a set-up database still shows Set Up: {card}')
        if by['account']['value'] != 'Connected' or by['account']['count']:
            self.fail(f'the account row reads {by["account"]}, not "Connected"')
        # The seed signs in through its own Azure app (#369), which works:
        # no fault, so the provider's name and no red. A sign-in through it
        # that ran out is red (`provider_level_own_app`).
        if (by['provider']['count'] or by['provider']['line']
                or by['provider']['value'] != 'Microsoft 365'):
            self.fail(f'the provider row on a working own app reads {by["provider"]}')
        # The seed has two stopped mailboxes: the count, no red line.
        if (by['mailboxes']['count'], by['mailboxes']['line']) != ('2', ''):
            self.fail(f'the mailboxes row with two stopped reads {by["mailboxes"]}')
        if block.query_selector('.o_mailpro_row_line'):
            self.fail('a row of the card still carries a red line under its label')
        badge = rows[2].query_selector('.o_mailpro_row_count')
        if badge and not {'badge', 'rounded-pill', 'text-bg-danger'} <= set(
                (badge.get_attribute('class') or '').split()):
            self.fail('the count is not Odoo\'s red pill badge')

        self.rows_only_report(rows, 'a connected database')

        # Help improve Mail Pro is the workspace's yes; the seed says no.
        if self.improve_toggle(block):
            self.fail('Help improve Mail Pro is off for the workspace, yet the page shows its switch')

        # Last, because it leaves the settings page.
        self.settings_account(rows[0])

    def rows_only_report(self, rows, where):
        """A row is the click (#382, #508): it holds no button and no link
        of its own, and a click on its label lands on the row."""
        for row in rows:
            key = row.get_attribute('data-key')
            tag = row.evaluate('el => el.tagName.toLowerCase()')
            if tag == 'button' and row.get_attribute('role'):
                self.fail(f'{where}: the {key} row is a button with role '
                          f'"{row.get_attribute("role")}"; a button is a button')
            if tag != 'button' and (row.get_attribute('tabindex') or '') not in ('', '-1'):
                self.fail(f'{where}: the {key} row opens nothing and is in the tab order')
            inner = [' '.join((c.inner_text() or c.get_attribute('title') or '').split())
                     for c in row.query_selector_all('button, a') if c.is_visible()]
            if inner:
                self.fail(f'{where}: the {key} row carries {inner}; the row is the click')
            box = row.query_selector('.o_mailpro_row_label').bounding_box()
            hit = self.page.evaluate(
                '([x, y, key]) => document.elementFromPoint(x, y)'
                '?.closest(".o_mailpro_row")?.dataset.key === key',
                [box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, key])
            if not hit:
                self.fail(f'{where}: a click on the {key} row\'s label does not land on the row')

    def click_row(self, row):
        """Click a row on its label, the way a person does: by the mouse at
        that point, so what answers is whatever covers it."""
        box = row.query_selector('.o_mailpro_row_label').bounding_box()
        self.page.mouse.click(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)

    def settings_account(self, row):
        """The account row, connected: the account page. Who connected it,
        when it runs out, usage and billing, and last the Connection row,
        which is pan_apps'."""
        page = self.page
        self.click_row(row)
        try:
            page.wait_for_selector(self.ACCOUNT_PAGE_ROW, timeout=30000)
        except Exception:
            self.fail('the connected account row does not open the account page: '
                      + (self.dialog_in_the_way() or page.url))
            return
        page.wait_for_timeout(800)
        self.shot('settings-account.png')
        form = page.query_selector('.o_form_view')
        text = form.inner_text()
        for wanted in ('Connected By', 'seed@pantalytics.test', 'Valid Until'):
            if wanted not in text:
                self.fail(f'the account page does not show "{wanted}"')
        # Rows, not buttons: the actions in the link colour, Disconnect red
        # and alone in the last card.
        if [b for b in form.query_selector_all('.o_form_sheet button:not(.o_mailpro_row)')
                if b.is_visible()] or form.query_selector('.o_statusbar_buttons button'):
            self.fail('the account page still carries a button outside its rows')
        actions = self.account_actions(form)
        if 'Usage and Billing' not in actions:
            self.fail(f'the account page offers {actions}, no "Usage and Billing"')
        # The connection is pan_apps' (2026-12-10): the last card is one
        # Connection row out to it, and Mail Pro disconnects nothing itself.
        groups = form.query_selector_all('.o_mailpro_rows_group')
        last = groups[-1].query_selector_all('.o_mailpro_row') if groups else []
        if len(last) != 1 or last[0].get_attribute('data-key') != 'connection' \
                or 'text-danger' in (last[0].get_attribute('class') or ''):
            self.fail('the last card of the account page is not the Connection row alone')
        if form.query_selector('.o_mailpro_row[data-key=disconnect]'):
            self.fail('the account page still offers Mail Pro\'s own Disconnect')
        if form.query_selector('.o_form_editable'):
            self.fail('the account page opened editable')
        self.error_free('the Pantalytics account page')

    ACCOUNT_PAGE_ROW = '.o_mailpro_license .o_mailpro_row[data-key=connected_by]'

    @staticmethod
    def account_actions(form):
        """The labels of the account page's action rows, as shown."""
        return [r.inner_text().strip() for r in form.query_selector_all(
            '.o_mailpro_row.o_mailpro_row_action') if r.is_visible()]

    def improve_toggle(self, block):
        """The Help improve Mail Pro switch, or None while it is not on the page."""
        toggle = block.query_selector('.o_field_widget[name=x_improve] input')
        return toggle if toggle and toggle.is_visible() else None

    def settings_improve(self):
        """The switch, once the workspace said yes: last on the page, on, and its
        off saves the refusal. Called from improve(), which is what switches
        the workspace on."""
        page = self.page
        page.goto(f'{self.base}/odoo/settings', wait_until='domcontentloaded')
        page.wait_for_selector('a.tab[data-key=pan_mail_pro]', timeout=60000)
        page.click('a.tab[data-key=pan_mail_pro]')
        page.wait_for_selector(self.CARD_ROW, timeout=30000)
        page.wait_for_timeout(800)
        self.shot('settings-improve.png')
        block = page.query_selector('div.app_settings_block[data-key=pan_mail_pro]')
        toggle = self.improve_toggle(block)
        if not toggle:
            self.fail('Help improve Mail Pro is on for the workspace, yet the page shows no switch')
            return
        if not toggle.is_checked():
            self.fail('the Help improve Mail Pro switch is off on an instance that has not refused it')
        boxes = block.query_selector_all('.o_setting_box')
        if not boxes or not boxes[-1].query_selector('.o_field_widget[name=x_improve]'):
            self.fail('the Help improve Mail Pro switch is not the last block on the page')
        icon = block.query_selector('.o_field_widget[name=x_improve] ~ .fa-info-circle')
        if not icon or len(icon.get_attribute('title') or '') < 40:
            self.fail('the info icon beside the switch carries no explanation')
        text = block.inner_text()
        if 'records the session' in text:
            self.fail('the explanation is on the page, not behind the icon')
        # Off, saved, is the refusal, and the refusal is a config parameter.
        toggle.click()
        page.wait_for_timeout(300)
        page.click('.o_form_button_save')
        page.wait_for_timeout(2500)
        refused = self.call('ir.config_parameter', 'get_param', 'pan_mail_pro.improve_refused')
        if refused != 'True':
            self.fail(f'switching Help improve Mail Pro off saved {refused!r}, not the refusal')
        self.call('ir.config_parameter', 'set_param', 'pan_mail_pro.improve_refused', False)

    def settings_not_connected(self):
        """Nothing done yet: the card is the account row and nothing else,
        "Set Up" in the link colour and no red (#508). The instance is
        seeded connected and set up, so this takes the link, the provider
        and every mailbox away, looks, and puts them back."""
        page = self.page
        link = self.call('pan.mail.license', 'search_read', [],
                         fields=['status', 'key_encrypted', 'connected_account', 'connected_on', 'valid_until'])
        fields = ['provider', 'client_id', 'client_secret_encrypted', 'tenant_id',
                  'registration']
        providers = self.call('pan.mail.provider', 'search_read', [], fields=fields)
        mailboxes = self.call('pan.mail.mailbox', 'search', [('active', '=', True)])
        domains = self.call('pan.mail.domain', 'get_domains')
        self.call('pan.mail.license', 'unlink', [r['id'] for r in link])
        self.call('pan.mail.provider', 'unlink', [r['id'] for r in providers])
        self.call('pan.mail.mailbox', 'write', mailboxes, {'active': False})
        self.call('pan.mail.domain', 'unlink', self.call('pan.mail.domain', 'search', []))
        try:
            card = self.card()
            self.shot('settings-not-connected.png')
            if [r['key'] for r in card] != ['account']:
                self.fail(f'a database with nothing done shows rows {card}, expected the account only')
            elif (card[0]['value'], card[0]['link']) != ('Set Up', True):
                self.fail(f'the account row at the start reads {card[0]}, '
                          'not "Set Up" in the link colour')
            if any(r['count'] or r['line'] for r in card):
                self.fail(f'the first set-up shows red: {card}')
            block = page.query_selector('div.app_settings_block[data-key=pan_mail_pro]')
            if block.query_selector('.o_mailpro_setup button:not(.o_mailpro_row)'):
                self.fail('the start shows a button beside the row')
            self.error_free('Settings without a Pantalytics account')
        finally:
            self.call('pan.mail.domain', 'create', [{'name': name} for name in domains])
            self.call('pan.mail.mailbox', 'write', mailboxes, {'active': True})
            for row in providers:
                self.call('pan.mail.provider', 'create', {name: row[name] for name in fields})
            for row in link:
                self.call('pan.mail.license', 'create', {
                    name: row[name] for name in ('status', 'key_encrypted', 'connected_account',
                                                 'connected_on', 'valid_until')})

    def settings_key_refused(self):
        """A key Pantalytics refused broke after set-up: a red count and
        "Disconnected" on the account row, and the rows reached before stay
        (#508). The row starts the pairing again; that call is the server's
        (test_setup_rows.py)."""
        link = self.call('pan.mail.license', 'search', [])
        self.call('pan.mail.license', 'write', link, {'status': 'invalid', 'valid_until': False})
        try:
            card = self.card()
            self.shot('settings-key-refused.png')
            by = {r['key']: r for r in card}
            if [r['key'] for r in card] != self.CARD_ORDER:
                self.fail(f'a refused key hides rows that were reached: {[r["key"] for r in card]}')
            account = by.get('account', {})
            if (account.get('count'), account.get('line')) != ('1', ''):
                self.fail(f'a refused key reads {account} on the account row')
            text = self.page.inner_text('div.app_settings_block[data-key=pan_mail_pro]')
            for leaked in ('Key Refused', 'recognises', 'Pantalytics app'):
                if leaked in text:
                    self.fail(f'a refused key still shows "{leaked}"')
            self.error_free('Settings with a refused key')
        finally:
            self.call('pan.mail.license', 'write', link, {
                'status': 'active',
                'valid_until': (datetime.datetime.now(datetime.UTC)
                                + datetime.timedelta(days=14)
                                ).strftime('%Y-%m-%d %H:%M:%S')})

    def settings_mail_limit(self):
        """Over the month's included mails with no card on the workspace:
        the account row is a red count and nothing more, every other
        row stays, and the row opens the account page whose one primary
        button is Add a Card. The signature is the test file's
        (test_mail_limit.py)."""
        page = self.page
        link = self.call('pan.mail.license', 'search', [])
        self.call('pan.mail.license', 'write', link, {
            'key_encrypted': 'ui-check', 'entitlement_json': json.dumps(
                {'mails_included': 500, 'mails_used_month': 512, 'card': False})})
        try:
            rows = self.open_card()
            self.shot('settings-mail-limit.png')
            card = [self.read_row(r) for r in rows]
            if [r['key'] for r in card] != self.CARD_ORDER:
                self.fail(f'over the mail limit the card shows {[r["key"] for r in card]}')
                return
            if (card[0]['count'], card[0]['line']) != ('1', ''):
                self.fail(f'the account row over the mail limit reads {card[0]}')
            self.rows_only_report(rows, 'over the mail limit')
            self.click_row(rows[0])
            page.wait_for_selector(self.ACCOUNT_PAGE_ROW, timeout=30000)
            page.wait_for_timeout(800)
            self.shot('settings-mail-limit-account.png')
            form = page.query_selector('.o_form_view')
            actions = self.account_actions(form)
            if actions != ['Add a Card', 'Check Again']:
                self.fail(f'the account page over the mail limit offers {actions}, '
                          f'expected Add a Card, then Check Again')
            self.error_free('Settings over the month\'s mails')
        finally:
            self.call('pan.mail.license', 'write', link,
                      {'entitlement_json': False, 'key_encrypted': 'ui-check'})

    def account_page_past_due(self):
        """A failed payment: the account row on the card carries the red
        count, and the page it opens says why in a red row with the fix
        under it. The Status fact there is grey and counts nothing: one way
        to say broken, and the count belongs to the row that opens the page."""
        page = self.page
        link = self.call('pan.mail.license', 'search_read', [], fields=['status'])
        if not link:
            return
        before = link[0]['status']
        self.call('pan.mail.license', 'write', [link[0]['id']], {'status': 'past_due'})
        try:
            rows = self.open_card()
            card = [self.read_row(r) for r in rows]
            if not card or card[0]['count'] != '1':
                self.fail(f'a failed payment leaves the account row without a count: {card[:1]}')
            self.click_row(rows[0])
            page.wait_for_selector(self.ACCOUNT_PAGE_ROW, timeout=30000)
            page.wait_for_timeout(800)
            self.shot('account-past-due.png')
            form = page.query_selector('.o_form_view')
            counts = [c for c in form.query_selector_all('.o_mailpro_row_count') if c.is_visible()]
            if counts:
                self.fail(f'the account page carries {len(counts)} red count(s); the '
                          'reason row says it, the count is the card\'s')
            status = form.query_selector('.o_mailpro_row[data-key=status]')
            if status and 'o_mailpro_row_danger' in (status.get_attribute('class') or ''):
                self.fail('the Status fact on the account page is red beside the reason row')
            reason = form.query_selector('.o_mailpro_row[data-key=status_reason]')
            if not reason or not reason.is_visible():
                self.fail('a failed payment has no reason row on the account page')
            self.error_free('the account page of a failed payment')
        finally:
            self.call('pan.mail.license', 'write', [link[0]['id']], {'status': before})

    def copy_marker(self):
        """A copy says so in one line, on the settings page and in the Inbox.

        pan_mail_pro#379: on a neutralized database outgoing mail goes to the
        host's catcher and nothing is read, and a person testing on staging
        must not take that for the product. The line is absent on this
        database as seeded, and present once it is a copy: the flag Odoo's
        neutralization writes is set here and taken away again after. In the
        Inbox it sits above the bar, never over a pane.
        """
        page = self.page
        text = 'Staging'

        def open_settings():
            page.goto(f'{self.base}/odoo/settings', wait_until='domcontentloaded')
            page.wait_for_selector('a.tab[data-key=pan_mail_pro]', timeout=60000)
            page.click('a.tab[data-key=pan_mail_pro]')
            page.wait_for_selector(self.CARD_ROW, timeout=30000)
            page.wait_for_timeout(800)
            return [m for m in page.query_selector_all('.o_mailpro_copy_marker')
                    if m.is_visible()]

        if open_settings():
            self.fail('the settings page says "Staging" on a database that is not one')
        self.call('ir.config_parameter', 'set_param', 'database.is_neutralized', 'True')
        try:
            markers = open_settings()
            self.shot('settings-copy.png')
            # The card says it in its Pantalytics Account row (the Mail Pro
            # canvas, V11), not in a line above it.
            if markers:
                self.fail(f'a copy shows {len(markers)} copy lines above the card, expected none')
            account = [self.read_row(r) for r in page.query_selector_all(self.CARD_ROW)][:1]
            if not account or account[0]['value'] != text:
                self.fail(f'the account row on a copy reads {account}, expected "{text}"')
            self.error_free('Settings on a copy')

            action = dict(module_menu_actions(self.call)).get('Inbox')
            page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
            try:
                page.wait_for_selector('.o_mailpro_inbox .o_mailpro_copy_marker', timeout=30000)
                page.wait_for_selector('.o_mailpro_topbar', timeout=30000)
            except Exception:
                self.fail('the Inbox on a copy does not say it is a copy')
                return
            page.wait_for_timeout(1500)
            self.shot('inbox-copy.png')
            marker = page.query_selector('.o_mailpro_inbox .o_mailpro_copy_marker')
            if ' '.join(marker.inner_text().split()) != text:
                self.fail(f'the Inbox copy line reads "{marker.inner_text()}"')
            line, bar = marker.bounding_box(), page.query_selector('.o_mailpro_topbar').bounding_box()
            if not line or not bar or line['y'] + line['height'] > bar['y'] + 1:
                self.fail('the Inbox copy line is not above the bar')
            elif line['width'] < bar['width'] - 1:
                # The settings page caps its own line at the checklist's
                # width; that rule once reached the Inbox too.
                self.fail(f"the Inbox copy line is {line['width']:.0f}px wide, "
                          f"the bar under it {bar['width']:.0f}px")
            self.error_free('Inbox on a copy')
        finally:
            self.call('ir.config_parameter', 'set_param', 'database.is_neutralized', False)

    # The rows a copy refuses (docs/plans/staging.md): on a copy they would
    # end in "This Odoo instance is neutralized".
    COPY_REFUSED = ('run_now', 'catch_up', 'skip_missed', 'check_access', 'admin_center',
                    'sign_in', 'server_login', 'pick_owner', 'disconnect')

    def copy_screens(self):
        """A copy shows production: Settings, the Email Provider level and a
        mailbox page each carry the copy line, no red count and no row the
        copy refuses (docs/plans/staging.md). The seed has two stopped
        mailboxes, red outside a copy (`settings`): on a copy their health
        is production's, so nothing here counts it."""
        page = self.page
        text = 'Staging'
        action = dict(module_menu_actions(self.call)).get('Mailboxes')
        stopped = self.call('pan.mail.mailbox', 'search_read', [('state', '=', 'error')],
                            fields=['email'], limit=1)

        def judge(where, rows):
            line = [m for m in page.query_selector_all('.o_mailpro_copy_marker')
                    if m.is_visible()]
            if where == 'Settings':
                # The card's account row says it (V11); see `copy_marker`.
                line = [r for r in rows if self.read_row(r)['value'] == text][:1]
                if not line:
                    self.fail('Settings on a copy does not say Staging in a row')
            elif len(line) != 1 or ' '.join(line[0].inner_text().split()) != text:
                self.fail(f'{where} on a copy does not carry the copy line once: '
                          f'{[m.inner_text() for m in line]}')
            read = [self.read_row(r) for r in rows]
            red = [r['key'] for r in read if r['count']]
            if red:
                self.fail(f'{where} on a copy is red on {red}')
            refused = [r['key'] for r in read if r['key'] in self.COPY_REFUSED]
            if refused:
                self.fail(f'{where} on a copy offers {refused}, which a copy refuses')
            if [r for r in read if r['value'] == 'Set Up']:
                self.fail(f'{where} on a copy offers Set Up')
            self.error_free(f'{where} on a copy')

        # 1440, the laptop a tester opens staging on; the card's 2000 is
        # `settings`'s.
        was = dict(page.viewport_size)
        page.set_viewport_size({'width': 1440, 'height': 900})
        self.call('ir.config_parameter', 'set_param', 'database.is_neutralized', 'True')
        try:
            rows = self.open_card()
            self.shot('copy-settings.png')
            judge('Settings', rows)

            if self.open_provider_row():
                rows = self.level()
                self.shot('copy-provider-level.png')
                judge('the Email Provider level', rows)

            if action and stopped:
                page.goto(f'{self.base}/odoo/action-{action}/{stopped[0]["id"]}',
                          wait_until='domcontentloaded')
                rows = self.level()
                self.shot('copy-mailbox.png')
                judge('a stopped mailbox page', rows)
                page.click('.o_form_view .o_mailpro_row[data-key="sync"]')
                page.wait_for_selector('.o_form_view .o_mailpro_row[data-key="sync_switch"]',
                                       timeout=30000)
                page.wait_for_timeout(800)
                rows = [r for r in page.query_selector_all('.o_form_view .o_mailpro_row')
                        if r.is_visible()]
                self.shot('copy-mailbox-sync.png')
                read = [self.read_row(r) for r in rows]
                bad = [r['key'] for r in read if r['count'] or r['key'] in self.COPY_REFUSED]
                if bad:
                    self.fail(f'the Sync level of a stopped mailbox on a copy shows {bad}')
                self.error_free('the Sync level on a copy')
            else:
                self.fail('the seed has no stopped mailbox to open on a copy')
        finally:
            self.call('ir.config_parameter', 'set_param', 'database.is_neutralized', False)
            page.set_viewport_size(was)

    def inbox_no_mailbox(self):
        """A database with no mailbox yet opens the Inbox on the way back to
        the setup checklist, one line and one button, not on chatter mail: on
        a fresh Odoo.sh database it opened on OdooBot's "Welcome to Odoo!"
        (3 Nov). The button is Finish Setup, to Settings, Mail Pro: a mailbox
        needs the provider before it (6 Nov)."""
        action = dict(module_menu_actions(self.call)).get('Inbox')
        page = self.page
        mailboxes = self.call('pan.mail.mailbox', 'search', [])
        self.call('pan.mail.mailbox', 'write', mailboxes, {'active': False})
        try:
            page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
            try:
                page.wait_for_selector('.o_mailpro_gate_no_mailbox', timeout=30000)
            except Exception:
                self.fail('a database with no mailbox does not show the no-mailbox Inbox')
                return
            page.wait_for_timeout(800)
            self.shot('inbox-no-mailbox.png')
            if page.query_selector('.o_mailpro_item, .o_mailpro_folder'):
                self.fail('with no mailbox the Inbox still draws conversations or folders')
            buttons = [b.inner_text().strip() for b in
                       page.query_selector_all('.o_mailpro_gate_screen_no_mailbox button')
                       if b.is_visible()]
            if buttons != ['Finish Setup']:
                self.fail(f'the no-mailbox Inbox offers {buttons}, expected "Finish Setup"')
                return
            page.click('.o_mailpro_gate_screen_no_mailbox button')
            try:
                page.wait_for_selector('div.app_settings_block[data-key=pan_mail_pro]',
                                       timeout=60000)
            except Exception:
                self.fail(f'"Finish Setup" did not open the Mail Pro settings; '
                          f'it is on {page.url}')
                return
            self.error_free('the no-mailbox Inbox')
        finally:
            self.call('pan.mail.mailbox', 'write', mailboxes, {'active': True})

    def inbox_new_email_new_contact(self):
        """New email on a contact that does not exist yet: the picker's own
        New makes it, and the contact saved is the one the composer opens on
        (3 Nov: "New email on: Contact" had no New button)."""
        action = dict(module_menu_actions(self.call)).get('Inbox')
        page = self.page
        name = 'Ui Check Newcontact'
        page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
        try:
            page.wait_for_selector('.o_mailpro_new', timeout=30000)
            page.wait_for_timeout(1000)
            page.click('.o_mailpro_new')
            page.wait_for_selector('.o_mailpro_link_dialog .o_mailpro_link_row', timeout=15000)
            rows = [r for r in page.query_selector_all('.o_mailpro_link_dialog .o_mailpro_link_row')
                    if ' '.join(r.inner_text().split()) == 'Contact']
            if not rows:
                self.fail('New Email offers no Contact to write on')
                return
            rows[0].click()
            page.wait_for_selector(ODOO_PICKER, timeout=15000)
            page.wait_for_timeout(800)
            create = page.query_selector(ODOO_PICKER + ' button.o_create_button')
            if not create or not create.is_visible():
                self.fail('"New email on: Contact" has no New button')
                return
            create.click()
            page.wait_for_selector('.modal .o_form_view .o_field_widget[name=name] input',
                                   timeout=15000)
            page.fill('.modal .o_form_view .o_field_widget[name=name] input', name)
            page.fill('.modal .o_form_view .o_field_widget[name=email] input',
                      'newcontact@ui-check.test')
            self.shot('inbox-new-email-new-contact.png')
            page.click('.modal .o_form_button_save')
            try:
                page.wait_for_selector('.o_mailpro_composer .o_form_view', timeout=15000)
            except Exception:
                self.fail('the contact made in New email\'s picker did not open the composer')
                return
            shown = page.query_selector('.o_mailpro_odoo_record .o_mailpro_odoo_record_name')
            if not shown or shown.inner_text().strip() != name:
                self.fail(f'the composer opened on "{shown and shown.inner_text().strip()}", '
                          f'not the contact just made')
            if not page.query_selector('.o_mailpro_composer [name="partner_ids"] .o_tag'):
                self.fail('the new contact is not in To')
            discard = page.query_selector(
                '.o_mailpro_conversation_head button:has-text("Discard")')
            if discard:
                discard.click()
                page.wait_for_timeout(1000)
            self.error_free('New email on a new contact')
        finally:
            made = self.call('res.partner', 'search', [('name', '=', name)])
            if made:
                self.call('res.partner', 'write', made, {'active': False})

    def pan_apps_status(self):
        rows = self.call('pan.apps.link', 'search_read', [], fields=['status'])
        return rows[0]['status'] if rows else 'not_connected'

    def pan_apps_approved(self):
        """What Approve and the poll leave on pan_apps' row: a key and
        active. Collecting it is pan_apps' own test (tests/test_connect.py
        in odoo-pantalytics-app-store)."""
        self.call('pan.apps.link', 'write', self.call('pan.apps.link', 'search', []), {
            'status': 'active', 'key': 'mp_' + 'U' * 52,
            'user_code': False, 'verify_url': False, 'device_token': False})

    def pan_apps_forget(self):
        """pan_apps' row back to never connected. Its ACL refuses unlink
        (a row is the connection, not a record to throw away), so it is
        written, the way Disconnect writes it."""
        self.call('pan.apps.link', 'write', self.call('pan.apps.link', 'search', []), {
            'status': 'not_connected', 'key': False, 'user_code': False,
            'verify_url': False, 'device_token': False, 'staging': False,
            'valid_until': False, 'entitlement_json': False, 'last_error': False})

    def inbox_not_connected(self):
        """Without a Pantalytics account the Inbox is one button, and the
        button connects (#380).

        The read layer refuses on an unconnected instance, so panes drawn over
        that refusal would be a product that looks finished and is not. What
        this asserts: no folder list, exactly one Connect button, and that the
        button starts pan_apps' pairing (the one connection to Pantalytics,
        2026-12-10; Mail Pro's own is not started) and opens the approval
        page in this tab. Approve there comes back to the Inbox, open, with nothing more to
        press. It used to open Settings, where a second Connect button and
        "Not connected" read as if the first click had failed.

        Both halves of the platform are stood in. The approval page at the
        network (`page.route`, one Approve link to the return route, which is
        what the real page's 303 does), the pairing start in the Odoo server
        by `tools/ci_addons/pan_mail_pro_ci_platform`, and the key the poll
        would hand over on the row, the way the seed stands in a connected
        instance; collecting it is `tests/test_inbox_gate.py`'s.
        """
        action = dict(module_menu_actions(self.call)).get('Inbox')
        if not action:
            self.fail('there is no Inbox menu')
            return
        page = self.page
        approval = 'https://pantalytics.test/admin/link'
        back = f'{self.base}/pan_apps/pantalytics/return'

        def approval_page(route):
            route.fulfill(status=200, content_type='text/html', body=(
                '<!doctype html><title>Pantalytics</title>'
                f'<a id="approve" href="{back}">Approve</a>'))

        self.call('pan.mail.license', 'unlink', self.call('pan.mail.license', 'search', []))
        self.pan_apps_forget()
        self.call('ir.config_parameter', 'set_param', 'pan_mail_pro_ci.platform_stub', approval)
        page.route(f'{approval}**', approval_page)
        try:
            page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
            try:
                page.wait_for_selector('.o_mailpro_gate', timeout=30000)
            except Exception:
                self.fail('an unlinked database does not show the Inbox gate')
                return
            page.wait_for_timeout(800)
            self.shot('inbox-not-connected.png')
            if page.query_selector('.o_mailpro_folder'):
                self.fail('an unlinked database still draws the mailbox list')
            # Inside Odoo's shell (canvas 13): the navbar stays, the one
            # button is in the bar, one line says why, and there is no logo
            # and no "Back to Odoo" out of a screen that never left.
            if not self.visible('nav.o_main_navbar'):
                self.fail("the Inbox gate hides Odoo's navbar")
            if not page.query_selector('.o_mailpro_gate_screen .o_mailpro_topbar .btn-primary'):
                self.fail('the Inbox gate has no primary button in its bar')
            title = page.query_selector('.o_mailpro_gate_title')
            if not title or title.inner_text().strip() != 'Not connected to Pantalytics':
                self.fail('the Inbox gate does not say "Not connected to Pantalytics"')
            if page.query_selector('.o_mailpro_gate img') or \
                    page.query_selector('.o_mailpro_gate_screen a:has-text("Back to Odoo")'):
                self.fail('the Inbox gate still draws a logo or a "Back to Odoo"')
            connect = [b for b in page.query_selector_all('.o_mailpro_gate_screen button')
                       if b.is_visible() and b.inner_text().strip() == 'Connect to Pantalytics']
            if len(connect) != 1:
                self.fail(f'the Inbox gate shows {len(connect)} Connect buttons, expected 1')
                return
            inbox_path = urllib.parse.urlsplit(page.url).path
            connect[0].click()
            try:
                page.wait_for_url(f'{approval}**', timeout=30000)
            except Exception:
                self.fail(f'Connect on the Inbox gate does not open the approval page '
                          f'in this tab; it is on {page.url}')
                return
            if 'code=UICK-0380' not in page.url:
                self.fail(f'the approval page opens without the code in it: {page.url}')
            if self.call('pan.mail.license', 'search', []):
                self.fail('Connect on the Inbox gate started Mail Pro\'s own pairing')
            if self.pan_apps_status() != 'pending':
                self.fail(f'Connect on the Inbox gate started no pan_apps pairing: '
                          f'{self.pan_apps_status()}')
                return
            # What Approve, the poll and pan_apps' first heartbeat leave:
            # pan_apps connected, Mail Pro's answer carried onto its row.
            self.pan_apps_approved()
            link = [{'id': self.call('pan.mail.license', 'create', {
                'status': 'active',
                'entitlement_json': json.dumps({'status': 'active'}),
                'valid_until': (datetime.datetime.now(datetime.UTC)
                                + datetime.timedelta(days=14)
                                ).strftime('%Y-%m-%d %H:%M:%S')})}]
            page.click('#approve')
            try:
                page.wait_for_selector('.o_mailpro_folder', timeout=60000)
            except Exception:
                self.fail(f'Approve does not land back in an open Inbox; it is on {page.url}')
                return
            page.wait_for_timeout(800)
            self.shot('inbox-connected-from-the-gate.png')
            if urllib.parse.urlsplit(page.url).path != inbox_path:
                self.fail(f'Approve lands on {page.url}, not on the Inbox it started from')
            if page.query_selector('.o_mailpro_gate'):
                self.fail('the Inbox gate is still there after Approve')
            self.error_free('Inbox connected from its gate')

            # A key the answer said no to (no plan): a new pairing is not the
            # fix, so the same button opens Settings, which says what is.
            self.call('pan.mail.license', 'write', [link[0]['id']], {'status': 'canceled'})
            page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
            page.wait_for_selector('.o_mailpro_gate_screen button', timeout=30000)
            page.click('.o_mailpro_gate_screen button')
            try:
                page.wait_for_selector('div.app_settings_block[data-key=pan_mail_pro]',
                                       timeout=60000)
            except Exception:
                self.fail('the Inbox gate on a workspace with no plan does not open '
                          'the Mail Pro settings')
            self.error_free('Inbox gate with no plan')
        finally:
            page.unroute(f'{approval}**')
            self.call('ir.config_parameter', 'set_param', 'pan_mail_pro_ci.platform_stub', False)
            self.pan_apps_forget()
            self.call('pan.mail.license', 'unlink', self.call('pan.mail.license', 'search', []))
            self.call('pan.mail.license', 'create', {
                'status': 'active', 'key_encrypted': 'ui-check',
                'connected_account': 'seed@pantalytics.test',
                'connected_on': datetime.datetime.now(datetime.UTC).strftime('%Y-%m-%d %H:%M:%S'),
                'valid_until': (datetime.datetime.now(datetime.UTC)
                                + datetime.timedelta(days=14)
                                ).strftime('%Y-%m-%d %H:%M:%S')})

    def inbox_gate_on_copy(self):
        """On a copy the gate's Connect pairs it as staging (#384).

        A fresh install on staging used to meet a gate with no button: the
        license refused to connect a copy. Now the copy line sits above the
        gate, the one Connect button starts a pairing whose start call says
        `staging: true` (read back from the platform stand-in, which records
        it), and Approve lands in an open Inbox that still says it is a copy.
        The signed answer the poll and heartbeat would bring is stood in on
        the row, `staging` in it, the way `inbox_not_connected` stands in a
        production's.
        """
        action = dict(module_menu_actions(self.call)).get('Inbox')
        if not action:
            self.fail('there is no Inbox menu')
            return
        page = self.page
        approval = 'https://pantalytics.test/admin/link'
        back = f'{self.base}/pan_apps/pantalytics/return'
        start_param = 'pan_mail_pro_ci.platform_stub_start'

        def approval_page(route):
            route.fulfill(status=200, content_type='text/html', body=(
                '<!doctype html><title>Pantalytics</title>'
                f'<a id="approve" href="{back}">Link</a>'))

        self.call('pan.mail.license', 'unlink', self.call('pan.mail.license', 'search', []))
        self.pan_apps_forget()
        self.call('ir.config_parameter', 'set_param', 'database.is_neutralized', 'True')
        self.call('ir.config_parameter', 'set_param', 'pan_mail_pro_ci.platform_stub', approval)
        self.call('ir.config_parameter', 'set_param', start_param, False)
        page.route(f'{approval}**', approval_page)
        try:
            page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
            try:
                page.wait_for_selector('.o_mailpro_gate', timeout=30000)
                page.wait_for_selector('.o_mailpro_inbox .o_mailpro_copy_marker', timeout=30000)
            except Exception:
                self.fail('a copy that is not connected does not show the gate under its copy line')
                return
            page.wait_for_timeout(800)
            self.shot('inbox-copy-not-connected.png')
            connect = [b for b in page.query_selector_all('.o_mailpro_gate_screen button')
                       if b.is_visible() and b.inner_text().strip() == 'Connect to Pantalytics']
            if len(connect) != 1:
                self.fail(f'the Inbox gate on a copy shows {len(connect)} Connect buttons, expected 1')
                return
            inbox_path = urllib.parse.urlsplit(page.url).path
            connect[0].click()
            try:
                page.wait_for_url(f'{approval}**', timeout=30000)
            except Exception:
                self.fail(f'Connect on a copy\'s gate does not open the approval page; '
                          f'it is on {page.url}')
                return
            start = json.loads(self.call('ir.config_parameter', 'get_param', start_param) or '{}')
            if start.get('staging') is not True:
                self.fail(f'Connect on a copy did not say staging: {start}')
            if self.pan_apps_status() != 'pending':
                self.fail(f'Connect on a copy started no pan_apps pairing: '
                          f'{self.pan_apps_status()}')
                return
            # What Link, the poll and pan_apps' heartbeat leave: a staging
            # answer for Mail Pro, carried onto its row.
            self.pan_apps_approved()
            self.call('pan.mail.license', 'create', {
                'status': 'active',
                'entitlement_json': json.dumps({'staging': True, 'status': 'active'}),
                'valid_until': (datetime.datetime.now(datetime.UTC)
                                + datetime.timedelta(days=14)
                                ).strftime('%Y-%m-%d %H:%M:%S')})
            page.click('#approve')
            try:
                page.wait_for_selector('.o_mailpro_topbar', timeout=60000)
            except Exception:
                self.fail(f'Link on a copy does not land back in an open Inbox; it is on {page.url}')
                return
            page.wait_for_timeout(800)
            self.shot('inbox-copy-connected.png')
            if urllib.parse.urlsplit(page.url).path != inbox_path:
                self.fail(f'Link on a copy lands on {page.url}, not on the Inbox it started from')
            if page.query_selector('.o_mailpro_gate'):
                self.fail('the Inbox gate on a copy is still there after Link')
            if not page.query_selector('.o_mailpro_inbox .o_mailpro_copy_marker'):
                self.fail('a connected copy no longer says it is a copy')
            self.error_free('Inbox on a copy connected from its gate')
        finally:
            page.unroute(f'{approval}**')
            self.call('ir.config_parameter', 'set_param', 'pan_mail_pro_ci.platform_stub', False)
            self.pan_apps_forget()
            self.call('ir.config_parameter', 'set_param', start_param, False)
            self.call('ir.config_parameter', 'set_param', 'database.is_neutralized', False)
            self.call('pan.mail.license', 'unlink', self.call('pan.mail.license', 'search', []))
            self.call('pan.mail.license', 'create', {
                'status': 'active', 'key_encrypted': 'ui-check',
                'connected_account': 'seed@pantalytics.test',
                'connected_on': datetime.datetime.now(datetime.UTC).strftime('%Y-%m-%d %H:%M:%S'),
                'valid_until': (datetime.datetime.now(datetime.UTC)
                                + datetime.timedelta(days=14)
                                ).strftime('%Y-%m-%d %H:%M:%S')})

    # -- The Inbox's tour (#393) ----------------------------------------------

    TOUR = 'pan_mail_pro_inbox_tour'
    TOUR_SAYS = {
        'record': 'Every conversation sits on an Odoo record. Your reply lands in its chatter.',
        'link': 'Wrong record? Link it to another one. The rest of the conversation follows.',
        'contact': "Mail that matched no other record is linked to the sender's contact. "
                   'Find it under Linked to a contact.',
        'search': 'Search this folder by sender, subject or a word in the mail.',
    }
    TOUR_RECORD = '.o_mailpro_odoo_record:not(.o_mailpro_folded) .o_mailpro_odoo_record_head'
    TOUR_RECORD_TOGGLE = '.o_mailpro_split_odoo_record .o_mailpro_split_toggle'
    TOUR_LINK = ('.o_mailpro_conversation:not(.o_mailpro_folded) '
                 '.o_mailpro_chips .o_mailpro_relink_toggle')
    TOUR_FILTERS = '.o_mailpro_topbar .o_searchview_dropdown_toggler'
    TOUR_SEARCH = '.o_mailpro_topbar .o_searchview_input'

    def tour_pointer_at(self, page, selector, where):
        """Odoo's tour pointer, beside the first visible `selector`.

        Polled: between two steps the pointer hides, and the next one is
        drawn once the observer has seen the anchor. A minute, because the
        first tour on a fresh database waits for Odoo to build the
        `web_tour.interactive` bundle.
        """
        for _ in range(240):
            anchor = next((el for el in page.query_selector_all(selector) if el.is_visible()), None)
            # 20's open sentence wears the pointer's class too; the pointer
            # itself is the one without the content class.
            pointer = page.query_selector('.o_tour_pointer:not(.o_tour_pointer_content)')
            if anchor and pointer and pointer.is_visible():
                a, b = anchor.bounding_box(), pointer.bounding_box()
                if a and b:
                    gap_x = max(a['x'] - (b['x'] + b['width']), b['x'] - (a['x'] + a['width']), 0)
                    gap_y = max(a['y'] - (b['y'] + b['height']), b['y'] - (a['y'] + a['height']), 0)
                    if gap_x < 60 and gap_y < 60:
                        return anchor
            page.wait_for_timeout(250)
        self.fail(f'{where}: no tour pointer beside {selector}')
        return None

    def tour_step(self, page, selector, says, shot, where):
        """One step: the pointer at its anchor, its sentence, then the click.

        The sentence opens on hover, the way Odoo's pointer opens it, and the
        step moves on when the anchor itself is clicked: there is no Next in
        19.0's tour.
        """
        anchor = self.tour_pointer_at(page, selector, where)
        if not anchor:
            return False
        if says:
            # 18 and 19 open the sentence when the anchor is hovered; 20
            # opens it from the pointer's own tip, as a popover beside it.
            # Forced: a mouse move to the element's centre, without
            # Playwright's stability wait, which on 20's phone layout never
            # ends for a filter button that is visible, still and hoverable.
            anchor.hover(force=True)
            page.wait_for_timeout(600)
            content = page.query_selector('.o_tour_pointer_content')
            if not content or not content.is_visible():
                tip = page.query_selector('.o_tour_pointer_tip')
                if tip:
                    tip.hover(force=True)
                    page.wait_for_timeout(600)
                    content = page.query_selector('.o_tour_pointer_content')
            text = ' '.join(content.text_content().split()) if content else ''
            if not text.startswith(self.TOUR_SAYS[says]):
                self.fail(f'{where} says "{text}", expected "{self.TOUR_SAYS[says]}"')
            if self.out:
                page.screenshot(path=os.path.join(self.out, shot))
        try:
            anchor.click(timeout=8000)
        except Exception:
            anchor.click(force=True)
        page.wait_for_timeout(500)
        return True

    def tour_close_dialog(self, page, where):
        """Change link opens the picker; the tour waits behind it."""
        try:
            page.wait_for_selector('.modal', timeout=10000)
        except Exception:
            self.fail(f'{where}: Change link opened no dialog')
            return
        page.wait_for_timeout(300)
        page.keyboard.press('Escape')
        try:
            page.wait_for_selector('.modal', state='detached', timeout=5000)
        except Exception:
            self.fail(f'{where}: the link picker does not close on Escape')

    def tour_over(self, page, where):
        page.wait_for_timeout(1000)
        current = page.evaluate("() => localStorage.getItem('current_tour')")
        if current == self.TOUR:
            self.fail(f'{where}: the tour is still running after its last step')
        pointer = page.query_selector('.o_tour_pointer')
        if pointer and pointer.is_visible():
            self.fail(f'{where}: a tour pointer is still on the Inbox after the last step')

    def inbox_tour(self):
        """Odoo's own tour of the Inbox: once by itself, then from the "?".

        Four steps on a monitor, in the issue's order: the Odoo record pane,
        Change link beside the Linked-to chip, the filter menu that holds On a
        contact only, the search box. It starts on its own the first time
        there is mail, does not start a second time, and the "?" in the top
        bar starts it again, at 1280px (the record pane folded, so step one
        points at the open row's record) and on a phone (the bar first, then
        into a conversation and over to its record).
        """
        action = dict(module_menu_actions(self.call)).get('Inbox')
        if not action:
            return
        admin = self.call('res.users', 'search', [('login', '=', 'admin')])
        tour = self.call('web_tour.tour', 'search', [('name', '=', self.TOUR)])
        if not tour:
            self.fail('the Inbox tour has no web_tour.tour row')
            return
        # Not seen yet, whatever an earlier run of this check left behind.
        self.call('web_tour.tour', 'write', tour, {'user_consumed_ids': [(3, admin[0])]})
        inbox = f'{self.base}/odoo/action-{action}'
        page = self.page

        page.goto(inbox, wait_until='domcontentloaded')
        page.wait_for_selector('.o_mailpro_inbox .o_mailpro_item', timeout=30000)
        where = 'the Inbox tour'
        if not self.tour_step(page, self.TOUR_RECORD, 'record', 'inbox-tour-1-record.png', where):
            return
        if not self.tour_step(page, self.TOUR_LINK, 'link', 'inbox-tour-2-link.png', where):
            return
        self.tour_close_dialog(page, where)
        if not self.tour_step(page, self.TOUR_FILTERS, 'contact', 'inbox-tour-3-contact.png', where):
            return
        if not self.tour_step(page, self.TOUR_SEARCH, 'search', 'inbox-tour-4-search.png', where):
            return
        self.tour_over(page, where)
        seen = self.call('web_tour.tour', 'search_count',
                         [('name', '=', self.TOUR), ('user_consumed_ids', 'in', admin)])
        if not seen:
            self.fail('the Inbox tour ran and is not recorded as seen')

        # Once: the next visit is the Inbox and nothing else.
        page.goto(inbox, wait_until='domcontentloaded')
        page.wait_for_selector('.o_mailpro_inbox .o_mailpro_item', timeout=30000)
        page.wait_for_timeout(3000)
        pointer = page.query_selector('.o_tour_pointer')
        if (pointer and pointer.is_visible()) or page.evaluate(
                "() => localStorage.getItem('current_tour')") == self.TOUR:
            self.fail('the Inbox tour started a second time')

        # The "?" starts it again, here at 1280px.
        page.set_viewport_size({'width': 1280, 'height': 900})
        page.goto(inbox, wait_until='domcontentloaded')
        page.wait_for_selector('.o_mailpro_inbox .o_mailpro_item', timeout=30000)
        page.wait_for_timeout(1500)
        where = 'the Inbox tour at 1280px'
        try:
            button = page.query_selector('.o_mailpro_topbar .o_mailpro_tour_start')
            if not button or not button.is_visible():
                self.fail('the Inbox top bar has no "?" to start the tour again')
                return
            button.click()
            # The record pane waits behind the conversation here: step one
            # is the button that swaps it in, and the same button swaps the
            # conversation back before step two.
            ok = (self.tour_step(page, self.TOUR_RECORD_TOGGLE, 'record',
                                 'inbox-tour-1280-1-record.png', where)
                  and self.tour_step(page, self.TOUR_RECORD_TOGGLE, None, None, where)
                  and self.tour_step(page, self.TOUR_LINK, 'link',
                                     'inbox-tour-1280-2-link.png', where))
            if ok:
                self.tour_close_dialog(page, where)
                ok = (self.tour_step(page, self.TOUR_FILTERS, 'contact',
                                     'inbox-tour-1280-3-contact.png', where)
                      and self.tour_step(page, self.TOUR_SEARCH, 'search',
                                         'inbox-tour-1280-4-search.png', where))
            if ok:
                self.tour_over(page, where)
        finally:
            page.set_viewport_size({'width': WIDE, 'height': 1100})

        # A phone opens on the list, where the bar is.
        context = self.browser.new_context(viewport={'width': 390, 'height': 844})
        phone = context.new_page()
        where = 'the Inbox tour on a phone'
        try:
            login(phone, self.base)
            phone.goto(inbox, wait_until='domcontentloaded')
            phone.wait_for_selector('.o_mailpro_inbox .o_mailpro_item', timeout=30000)
            phone.wait_for_timeout(2500)
            pointer = phone.query_selector('.o_tour_pointer')
            if pointer and pointer.is_visible():
                self.fail('the Inbox tour started again on a phone after it was seen')
            button = phone.query_selector('.o_mailpro_topbar .o_mailpro_tour_start')
            if not button or not button.is_visible():
                self.fail('a phone has no "?" to start the Inbox tour')
                return
            button.click()
            # The search box first: on a phone tapping it opens Odoo's filter
            # menu, and the filter step then closes it again.
            if not self.tour_step(phone, self.TOUR_SEARCH, 'search',
                                  'inbox-tour-phone-1-search.png', where):
                return
            if not phone.query_selector('.o_filter_menu'):
                self.fail(f'{where}: the filter step has no filter menu in sight')
            if not self.tour_step(phone, self.TOUR_FILTERS, 'contact',
                                  'inbox-tour-phone-2-contact.png', where):
                return
            if not self.tour_step(phone, '.o_mailpro_conversation_list .o_mailpro_item '
                                  '.o_mailpro_chip:not(.o_mailpro_chip_live)', 'record',
                                  'inbox-tour-phone-3-record.png', where):
                return
            if not self.tour_step(phone, '.o_mailpro_odoo_record_button', None, None, where):
                return
            phone.wait_for_timeout(800)
            if not self.tour_step(phone, '.o_mailpro_odoo_record:not(.o_mailpro_folded) '
                                  '.o_mailpro_chips .o_mailpro_relink_toggle', 'link',
                                  'inbox-tour-phone-4-link.png', where):
                return
            self.tour_close_dialog(phone, where)
            self.tour_over(phone, where)
        finally:
            context.close()


    # -- Every menu this module adds -----------------------------------------

    def menus(self):
        """Open every menu the module declares and prove it renders.

        The menus are read from the server rather than clicked out of the
        navbar: they moved from an app of their own to Settings → Technical in
        19.0.7.0.0, and a check that walks the navbar only ever tests where
        they happen to live today. Half of them are behind developer mode,
        which a browser walk would have to switch on first; their action URL
        opens regardless.
        """
        for name, action_id in module_menu_actions(self.call):
            self.page.goto(f'{self.base}/odoo/action-{action_id}',
                           wait_until='domcontentloaded')
            self.page.wait_for_timeout(2000)
            self.error_free(name)
            self.shot(f'view-{slug(name)}.png')
        self.issues_list()

    def issues_list(self):
        """Issues (C5): the columns a person fixes from, and the list opens
        on what is open. Rows are the suite's (tests/test_issues.py): the
        ledger takes no create over RPC, so the columns are read off the
        list view the screen draws, and the screen is looked at."""
        page = self.page
        action = dict(module_menu_actions(self.call)).get('Issues')
        if not action:
            self.fail('there is no Issues menu')
            return
        arch = self.call('pan.mail.error', 'get_views', [[False, 'list']])['views']['list']['arch']
        root = ET.fromstring(arch)
        shown = [f.get('string') or f.get('name') for f in root.iter('field')
                 if f.get('column_invisible') not in ('1', 'True')
                 and f.get('optional') != 'hide']
        wanted = ['Severity', 'Mailbox', 'Problem', 'How to Fix', 'When', 'Run']
        if shown != wanted:
            self.fail(f'the Issues list has the columns {shown}, expected {wanted}')
        was = dict(page.viewport_size)
        try:
            page.set_viewport_size({'width': 1440, 'height': 900})
            page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
            page.wait_for_selector('.o_searchview', timeout=30000)
            page.wait_for_timeout(1200)
            self.shot('issues-list.png')
            facets = ' '.join(page.inner_text('.o_searchview').split())
            if 'Open' not in facets:
                self.fail(f'the Issues list does not open on Open: {facets!r}')
            self.error_free('the Issues list')
        finally:
            page.set_viewport_size(was)

    # -- The Inbox ------------------------------------------------------------

    # The mailbox list is the shape the mail client next to this one has: a mailbox
    # and its folders. Our own states are not folders and do not go here --
    # a mailbox list of invented names reads as a filter panel wearing a mailbox list's
    # clothes, which is what people notice first and trust least.
    FOLDERS = ('Inbox', 'Sent', 'Drafts')

    # Your own mailbox adds the two Odoo never imports, read live or not at
    # all. A shared mailbox has no Archive here: there is nothing to read.
    OWN_FOLDERS = FOLDERS + ('Archive', 'Deleted')

    # Those states, as filters in Odoo's own filter menu on the end of Odoo's
    # own search bar: one control for both ways of narrowing the list, and the
    # one the rest of the web client already uses. The names come from the
    # Inbox's search view; Date is the standard month/quarter/year filter and
    # Custom Filter is Odoo's, so both prove the menu is really Odoo's.
    # The two everyday questions -- have I read it, is it in Odoo -- come
    # first; the triage filters sit under them.
    FILTERS = ('Unread', 'Read', 'Not in Odoo', 'In Odoo', 'Flagged',
               'Linked to a contact', 'Date')

    def conversation_view(self):
        """The Inbox renders four panes with real mail in them.

        A screen that renders is not a screen that reads, which is why this
        asserts the panes are actually filled: the seed puts three messages on
        one lead, so an empty list here means the read layer returned nothing
        and the screen would ship as a convincing empty shell.
        """
        action = dict(module_menu_actions(self.call)).get('Inbox')
        if not action:
            self.fail('there is no Inbox menu')
            return

        page = self.page
        page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
        try:
            page.wait_for_selector('.o_mailpro_inbox', timeout=30000)
        except Exception:
            self.fail('the Inbox did not render at all')
            return
        page.wait_for_timeout(2500)
        self.error_free('Inbox')

        folders = [el.inner_text().split('\n')[0].strip()
                for el in page.query_selector_all('.o_mailpro_folder')]
        if folders != list(self.FOLDERS):
            self.fail(f'the folder list reads {folders}, expected {list(self.FOLDERS)}')

        # The bar reads the way Outlook's does: New Email on the left, and one
        # search control in the middle holding both ways to narrow the list --
        # what you type, and the filters behind the arrow on its end. It is
        # Odoo's own `SearchBar`, so these are Odoo's own classes: if they
        # stop matching, the screen has grown a search box of its own again.
        if not page.query_selector('.o_mailpro_new'):
            self.fail('the Inbox has no New Email button')
        if not page.query_selector('.o_mailpro_topbar .o_cp_searchview .o_searchview_input'):
            self.fail("the Inbox top bar does not hold Odoo's own search bar")
        if not page.query_selector('.o_mailpro_topbar .o_searchview_dropdown_toggler'):
            self.fail('the filters are not on the end of the search bar')
        if page.query_selector('.o_mailpro_conversation_list_head .o_mailpro_filter_toggle'):
            self.fail('the conversation list still carries its own filter button')

        # Inside Odoo's shell (canvas 10): Odoo's navbar is drawn over the
        # Inbox and carries the systray and the way back, so the Inbox's own
        # bar carries neither. Its bar says where you are ("Inbox"), and New
        # Email is the one primary button on the screen.
        if not self.visible('nav.o_main_navbar'):
            self.fail("Odoo's navbar is not drawn over the Inbox: it went fullscreen again")
        if page.query_selector('.o_mailpro_topbar .o_mailpro_home, .o_mailpro_topbar .o_menu_systray'):
            self.fail('the Inbox bar still draws its own way home or systray')
        crumb = page.query_selector('.o_mailpro_topbar .o_mailpro_crumb')
        if not crumb or crumb.inner_text().strip() != 'Inbox':
            self.fail('the Inbox bar does not say where you are')
        primaries = [b for b in page.query_selector_all('.o_mailpro_inbox .btn-primary') if b.is_visible()]
        if len(primaries) != 1 or 'o_mailpro_new' not in (primaries[0].get_attribute('class') or ''):
            self.fail('the Inbox shows %d primary buttons, expected only New Email: %r'
                      % (len(primaries), [b.inner_text().strip()[:20] for b in primaries]))

        # The filter menu opens once, over the list, not once per mailbox.
        page.click('.o_mailpro_topbar .o_searchview_dropdown_toggler')
        page.wait_for_timeout(800)
        items = [el.inner_text().strip()
                 for el in page.query_selector_all('.o_filter_menu .o_menu_item')]
        if items[:len(self.FILTERS)] != list(self.FILTERS):
            self.fail(f'the filter menu reads {items}, expected {list(self.FILTERS)} first')
        else:
            # A filter narrows the list and says so as a facet in the bar; a
            # second click gives the folder back. The menu stays open while
            # you do it, because it is Odoo's own menu.
            page.query_selector_all('.o_filter_menu .o_menu_item')[0].click()
            page.wait_for_timeout(1500)
            if not page.query_selector('.o_filter_menu .o_menu_item.selected'):
                self.fail('clicking a filter did not mark it as the one in use')
            facet = page.query_selector('.o_cp_searchview .o_searchview_facet .o_facet_value')
            if not facet:
                self.fail('the filter in use is not named in the search bar')
            elif facet.inner_text().strip() != self.FILTERS[0]:
                self.fail(f'the facet reads {facet.inner_text().strip()!r}, '
                          f'expected {self.FILTERS[0]!r}')
            page.query_selector_all('.o_filter_menu .o_menu_item')[0].click()
            page.wait_for_timeout(1500)
            if page.query_selector('.o_filter_menu .o_menu_item.selected'):
                self.fail('clicking the filter again did not clear it')
            self.error_free('Inbox filter menu')
        self.shot('inbox-filter-menu.png')
        page.keyboard.press('Escape')
        page.wait_for_timeout(500)

        # The cross on the facet is the other way back: pick a filter, remove
        # it where it is named, and the menu agrees it is gone.
        page.click('.o_mailpro_topbar .o_searchview_dropdown_toggler')
        page.wait_for_timeout(800)
        page.query_selector_all('.o_filter_menu .o_menu_item')[0].click()
        page.wait_for_timeout(1500)
        page.keyboard.press('Escape')
        page.wait_for_timeout(500)
        remove = page.query_selector('.o_cp_searchview .o_facet_remove')
        if not remove:
            self.fail('the facet has no way to remove the filter')
        else:
            remove.click()
            page.wait_for_timeout(1500)
            if page.query_selector('.o_cp_searchview .o_searchview_facet'):
                self.fail('removing the facet did not clear the filter')
            self.error_free('Inbox facet')

        # Typing and pressing Enter is the search, the way it is everywhere
        # else in Odoo: the word becomes a facet, the list follows, and the
        # facet is the way back. Enter needs the autocomplete to have caught
        # up -- it activates the item under the caret, and that list is built
        # asynchronously, so pressing it in the same tick as the typing
        # activates nothing at all.
        page.fill('.o_mailpro_topbar .o_searchview_input', 'zzzznothingmatchesthis')
        try:
            page.wait_for_selector('.o_searchview_autocomplete', timeout=5000)
        except Exception:
            self.fail('typing in the search bar offered nothing to search')
        page.wait_for_timeout(800)
        page.keyboard.press('Enter')
        page.wait_for_timeout(2500)
        if page.query_selector_all('.o_mailpro_item'):
            self.fail('searching did not narrow the conversation list')
        if not page.query_selector('.o_cp_searchview .o_searchview_facet'):
            self.fail('what was searched for is not named in the search bar')
        remove = page.query_selector('.o_cp_searchview .o_facet_remove')
        if remove:
            remove.click()
        page.wait_for_timeout(2500)
        if not page.query_selector_all('.o_mailpro_item'):
            self.fail('clearing the search did not give the conversations back')
        self.error_free('Inbox search')

        # New Email asks which record to write on before it opens anything:
        # a mail this module sends with nothing behind it is the state the
        # filter menu one line up exists to find. It is the same two-step
        # dialog linking uses, which is the point -- one thing to learn.
        def record_pane_name():
            el = page.query_selector(
                '.o_mailpro_odoo_record .o_mailpro_odoo_record_name')
            return el.inner_text().strip() if el else ''

        before_new = record_pane_name()
        page.click('.o_mailpro_new')
        try:
            page.wait_for_selector('.o_mailpro_link_dialog', timeout=15000)
        except Exception:
            self.fail('New Email opened no record picker')
            return
        rows = page.query_selector_all('.o_mailpro_link_dialog .o_mailpro_link_row')
        if not rows:
            self.fail('New Email offers nothing to write the mail on')
        else:
            self.shot('inbox-new-email.png')
            rows[0].click()          # step one: the kind of record
            # Step two is Odoo's own record picker over the model's list.
            try:
                page.wait_for_selector(ODOO_PICKER + ' .o_data_row', timeout=15000)
            except Exception:
                self.fail('New Email step two offers no records')
                return
            records = page.query_selector_all(ODOO_PICKER + ' .o_data_row')
            # The name is the first column with words in it: the row's text
            # is every column at once, and a contact's first column is the
            # avatar.
            cell = next(c for c in records[0].query_selector_all('.o_data_cell')
                        if c.inner_text().strip())
            picked = cell.inner_text().strip()
            cell.click()             # step two: the record itself
            # The composer opens in the conversation pane, the same one a
            # reply uses. A regression here is New Email having gone back to
            # being a popup over the Inbox.
            try:
                page.wait_for_selector('.o_mailpro_composer .o_form_view',
                                       timeout=15000)
            except Exception:
                self.fail('picking a record did not open the composer in the pane')
                return
            if page.query_selector('.modal .o_mail_composer_form'):
                self.fail('New Email opened the composer in a dialog')
            # Step two picked a contact, and a contact is its own recipient:
            # the tag has to be in "To" before anyone types, the same
            # assertion Reply makes further down.
            if not page.query_selector('.o_mailpro_composer [name="partner_ids"] .o_tag'):
                self.fail('New Email opened a composer with nobody in To')
            # The record pane belongs to the mail being written, not to the
            # conversation that happened to be open behind it.
            shown = record_pane_name()
            if shown != picked:
                self.fail(f'the record pane shows "{shown}", expected the picked "{picked}"')
            head = page.query_selector('.o_mailpro_conversation_head .o_mailpro_conversation_title')
            if not head or head.inner_text().strip() != 'New Email':
                self.fail('the pane head does not say a new email is being written')
            if not page.query_selector(
                    '.o_mailpro_conversation_head button:has-text("Send")'):
                self.fail('the New Email composer has no Send button')
            self.shot('inbox-new-email-composer.png')
            # Discard rather than Escape: Escape leaves the draft open, and
            # an open composer takes every check after this one down with it.
            discard = page.query_selector(
                '.o_mailpro_conversation_head button:has-text("Discard")')
            if not discard:
                self.fail('an open New Email cannot be discarded')
            else:
                discard.click()
                page.wait_for_timeout(1000)
            if page.query_selector('.o_mailpro_composer'):
                self.fail('the New Email composer stayed open after Discard')
                return
            # And gives the conversation its own record back.
            after = record_pane_name()
            if after != before_new:
                self.fail(f'after Discard the record pane shows "{after}", '
                          f'expected "{before_new}"')
        self.error_free('Inbox New Email')

        # The mailbox sits in the mailbox list above its own folders, the way it does
        # in the mail client next to this one. The seed makes two, so this is
        # also the only place that proves switching mailbox works at all.
        MAILBOX = '.o_mailpro_mailbox:not(.o_mailpro_all_mailboxes)'

        def mailbox_names():
            return [el.inner_text().strip()
                    for el in page.query_selector_all(MAILBOX)]

        def active_names():
            return [el.inner_text().strip()
                    for el in page.query_selector_all('.o_mailpro_mailbox_active')]

        def open_mailbox(index):
            page.query_selector_all(MAILBOX)[index].click()
            page.wait_for_timeout(1500)
            return active_names()

        def row_mailboxes():
            return [el.inner_text().strip() for el
                    in page.query_selector_all('.o_mailpro_item .o_mailpro_mailbox_tag')]

        def tag_on(subject):
            """The mailbox named on the row carrying this subject, or ''."""
            for item in page.query_selector_all('.o_mailpro_item'):
                if subject.lower() in item.inner_text().lower():
                    tag = item.query_selector('.o_mailpro_mailbox_tag')
                    return tag.inner_text().strip() if tag else ''
            return None

        # Every mailbox at once, as the row above them. With two seeded
        # mailboxes it is where the reader lands, and each row says which one
        # it is in -- the part that is silent when it breaks, because a list
        # that spans two accounts and names neither looks exactly right.
        all_row = page.query_selector('.o_mailpro_all_mailboxes')
        if not all_row:
            self.fail('the mailbox list has no All mailboxes row with two mailboxes')
        else:
            if all_row.inner_text().strip() != 'All mailboxes':
                self.fail(f'the row reads "{all_row.inner_text().strip()}", '
                          f'expected "All mailboxes"')
            if active_names() != ['All mailboxes']:
                self.fail(f'the Inbox opens on {active_names()}, '
                          f'expected All mailboxes with two mailboxes seeded')
            # The two seeded threads are one per mailbox, so this reads the
            # whole promise in two lines: both are here, and each says which
            # mailbox it is its own.
            for subject, mailbox in (('Asafdichtingen', 'sales'),
                                     ('Verlenging onderhoudscontract', 'support')):
                found = tag_on(subject)
                if found is None:
                    self.fail(f'All mailboxes does not show "{subject}", '
                              f'which is seeded in {mailbox}@example.com')
                elif found != mailbox:
                    self.fail(f'"{subject}" names the mailbox {found!r}, '
                              f'expected {mailbox!r}')
            self.shot('inbox-all-mailboxes.png')

        names = mailbox_names()
        seeded = 0
        if len(names) < 2:
            self.fail(f'{len(names)} mailboxes in the mailbox list, expected the seeded 2')
        else:
            # By name, not position: the seed's notification mailbox is the
            # admin's own address, which is listed too since #387 and sorts
            # first.
            seeded = next((i for i, name in enumerate(names) if name.startswith('sales@')), 0)
            other = 1 if seeded != 1 else 0
            if open_mailbox(other) != names[other:other + 1]:
                self.fail('clicking a mailbox did not open it')
            # Back to the one the seeded mail is in, so everything below reads
            # the filled screen.
            open_mailbox(seeded)
            # One mailbox is not a list that spans any: repeating the same
            # address down thirty rows is the noise this is drawn against.
            if row_mailboxes():
                self.fail('a single mailbox still names itself on every row')

        # A mailbox folds its folders away and unfolds them again, the way an
        # account does in Outlook. Asserted on the folder rows, not on the
        # chevron: the chevron pointing the right way proves nothing about
        # what is on screen.
        def folder_rows():
            return len(page.query_selector_all('.o_mailpro_folder'))

        def fold(index):
            page.query_selector_all(
                '.o_mailpro_mailbox_row:not(.o_mailpro_all_row) '
                '.o_mailpro_mailbox_toggle')[index].click()
            page.wait_for_timeout(1200)
            return folder_rows()

        if len(names) >= 2:
            before = folder_rows()
            if fold(seeded) != before - len(self.FOLDERS):
                self.fail('folding a mailbox left its folders on screen')
            if fold(seeded) != before:
                self.fail('unfolding a mailbox did not bring its folders back')

        # Everything clickable is a real button, so a keyboard can reach it.
        for selector, what in ((MAILBOX, 'mailbox'),
                               ('.o_mailpro_mailbox_toggle', 'mailbox chevron'),
                               ('.o_mailpro_folder', 'folder'),
                               ('.o_mailpro_item', 'conversation')):
            divs = [el for el in page.query_selector_all(selector)
                    if el.evaluate('el => el.tagName') != 'BUTTON']
            if divs:
                self.fail(f'{len(divs)} {what} rows are not buttons')

        items = page.query_selector_all('.o_mailpro_item')
        if not items:
            self.fail('the conversation list is empty with seeded mail on a lead')
        else:
            # Every line carries a face: the contact's photo, Odoo's letter
            # circle when the partner has none, initials when the sender is
            # nobody in the database. A line without one reads as broken.
            faceless = [el for el in items
                        if not el.query_selector('.o_mailpro_avatar')]
            if faceless:
                self.fail(f'{len(faceless)} conversation rows have no avatar')
            selected = page.query_selector_all('.o_mailpro_item_active')
            if len(selected) != 1:
                self.fail(f'{len(selected)} conversations look selected, expected 1')
            # And a line of the mail under the subject, the way every mail
            # client draws a list. It is the one part of the row that can go
            # empty without going wrong: the snippet stops where the quoted
            # history starts, so a mail that opens with a quote previews as
            # an empty span, which is invisible rather than visibly broken.
            blank = []
            echoes = []
            for el in items:
                snippet = el.query_selector('.o_mailpro_preview')
                text = snippet.inner_text().strip() if snippet else ''
                subject = el.query_selector('.o_mailpro_subject')
                if not text:
                    blank.append(el)
                elif subject and text == subject.inner_text().strip():
                    echoes.append(el)
            if blank:
                self.fail(f'{len(blank)} conversation rows show no preview line')
            if echoes:
                self.fail(f'{len(echoes)} previews are a second copy of the subject')

        messages = page.query_selector_all('.o_mailpro_message')
        if not messages:
            self.fail('the conversation pane shows no messages')
        elif len(messages) > 1:
            # A conversation is a stack, newest at the top: the message you came
            # for is open and the history under it is one line each. Nine
            # open bodies is a page you have to scroll, and the newest
            # message is the part anybody reads first.
            opened = page.query_selector_all('.o_mailpro_message_open')
            if len(opened) != 1:
                self.fail(f'{len(opened)} messages are open, expected 1')
            elif not messages[0].evaluate(
                    'el => el.classList.contains("o_mailpro_message_open")'):
                self.fail('the open message is not the top one')
            closed = page.query_selector(
                '.o_mailpro_message:not(.o_mailpro_message_open)'
                ' .o_mailpro_message_head')
            if not closed:
                self.fail('a collapsed message has no header to click open')
            else:
                closed.click()
                page.wait_for_timeout(400)
                if len(page.query_selector_all('.o_mailpro_message_open')) != 2:
                    self.fail('clicking a collapsed message did not open it')
                else:
                    # Back to the shape the screenshot below is meant to show.
                    closed.click()
                    page.wait_for_timeout(400)

        # Who was on the open mail, the way Outlook shows it: To and Cc on
        # one line under the sender, and the whole block -- From with its
        # address, To, Cc, Date -- behind a click on that line. Folded by
        # default; a header four lines tall on every open mail is the thing
        # the fold exists to avoid.
        meta = page.query_selector('.o_mailpro_message_open .o_mailpro_meta_toggle')
        if meta is None:
            self.fail('the open message has no To/Cc line')
        elif page.query_selector('.o_mailpro_message_open .o_mailpro_meta_full'):
            self.fail('the header details are open before anybody asked')
        else:
            meta.click()
            full = self.until(lambda: page.query_selector(
                '.o_mailpro_message_open .o_mailpro_meta_full'))
            if full is None:
                self.fail('clicking the To/Cc line did not open the header')
            else:
                # text_content, not inner_text: the labels are set in
                # capitals by CSS, and inner_text returns what is drawn.
                labels = [dt.text_content().strip() for dt in full.query_selector_all('dt')]
                for word in ('From', 'To', 'Date'):
                    if word not in labels:
                        self.fail(f'the open header has no {word} line')
                self.shot('inbox-message-details.png')
                meta.click()
                page.wait_for_timeout(300)

        # The fourth pane is the product. If the form view cannot mount, the
        # pane falls back and this is the only place that would notice.
        if page.query_selector('.o_mailpro_odoo_record .o_form_view') is None:
            self.fail('the record pane did not mount the record form')

        # ...and the form's own statusbar buttons stay out of it. A filled
        # "Convert to Opportunity" in the fourth pane is a louder button than
        # Reply, on a screen whose one job is replying.
        loud = [b for b in page.query_selector_all(
            '.o_mailpro_odoo_record .o_form_statusbar button') if b.is_visible()]
        if loud:
            self.fail('the record pane shows %d form buttons beside Reply'
                      % len(loud))

        # The chatter goes with them. Two composers a divider apart is the
        # thing the tab strip replaced, and the one that loses is the one
        # that cannot thread a reply. Visibility rather than presence: it is
        # hidden with CSS, so it still mounts -- what must not happen is that
        # somebody sees it or tabs into it.
        chatter = [el for el in page.query_selector_all(
            '.o_mailpro_odoo_record .o-mail-Form-chatter, '
            '.o_mailpro_odoo_record .o-mail-Chatter') if el.is_visible()]
        if chatter:
            self.fail('the record pane still shows a chatter')

        # The four readings of a conversation, in one strip over pane 3.
        # The label is the first span; the second is the count, and reading
        # the button's text gives "Activities2" the moment there is one.
        tabs = [el.query_selector('span').inner_text().strip()
                for el in page.query_selector_all('.o_mailpro_tab')]
        if tabs != ['Mail', 'Mail + notes', 'Files', 'Activities']:
            self.fail(f'the tab strip reads {tabs}')
        else:
            for name in ('Mail + notes', 'Files', 'Activities', 'Mail'):
                tab = page.query_selector(f'.o_mailpro_tab:has(span:text-is("{name}"))')
                tab.click()
                page.wait_for_timeout(900)
                self.error_free(f'the {name} tab')
                if name == 'Files':
                    self.check_files_tab(page)

            # The Activities tab draws Odoo's own activity card, so a follow-up
            # reads here exactly as it does in the chatter: the type's icon, the
            # deadline's colour and Mark Done. A restyled row of our own would
            # pass every other assertion on this screen.
            page.query_selector('.o_mailpro_tab:has-text("Activities")').click()
            page.wait_for_selector('.o_mailpro_activities', timeout=15000)
            page.wait_for_timeout(900)
            cards = page.query_selector_all('.o_mailpro_activities .o-mail-Activity')
            if len(cards) != 2:
                self.fail(f'the Activities tab drew {len(cards)} activity cards, expected 2')
            elif not page.query_selector(
                    '.o_mailpro_activities .o-mail-Activity-iconContainer.text-bg-danger'):
                self.fail('no overdue activity, so the state colours are not Odoo\'s')
            elif not page.query_selector('.o_mailpro_activities .o-mail-Activity-markDone'):
                self.fail('the activity card carries no Mark Done button')
            self.shot('inbox-activities.png')
            page.query_selector('.o_mailpro_tab:has(span:text-is("Mail"))').click()
            page.wait_for_timeout(600)
            self.check_followers(page)

        # One writing action per tab, and each on the tab that shows what it
        # writes. Both everywhere is how a note written in Mail vanishes on
        # save, and how a reply gets sent from a screen showing no mail.
        if page.query_selector('.o_mailpro_conversation_head button:has-text("Log note")'):
            self.fail('the Mail tab offers Log note')

        # Reply: a reader-only inbox is half a product, and this is the click
        # that proves it is not one. On a desktop it is secondary: New Email
        # is the screen's one primary (canvas 10).
        reply = page.query_selector('.o_mailpro_conversation_head button.o_mailpro_primary_action:has-text("Reply")')
        if reply and 'btn-primary' in (reply.get_attribute('class') or ''):
            self.fail('Reply is a second primary button beside New Email')
        if not reply:
            self.fail('the conversation has no Reply button')
        else:
            reply.click()
            try:
                # In the pane, not on top of it: a dialog over the Inbox hides
                # the list, the record and the mail being answered. A `.modal`
                # here is the composer having gone back to being a popup.
                page.wait_for_selector('.o_mailpro_composer .o_form_view', timeout=15000)
            except Exception:
                problem = self.dialog_in_the_way()
                self.fail('Reply opened no composer in the conversation pane'
                          + (f': {problem}' if problem else ''))
            else:
                page.wait_for_timeout(600)
                if page.query_selector('.modal .o_form_view'):
                    self.fail('Reply opened the composer in a dialog')
                # While writing, Send is the one primary and comes first;
                # New Email steps back (canvas 11).
                new = page.query_selector('.o_mailpro_new')
                if new and 'btn-primary' in (new.get_attribute('class') or ''):
                    self.fail('New Email stays primary while a reply is open')
                order = page.evaluate(
                    "[...document.querySelectorAll('.o_mailpro_conversation_head button')]"
                    ".filter(b => b.offsetParent).map(b => b.innerText.trim())"
                    ".filter(t => ['Send', 'Save Draft', 'Discard', 'Close'].includes(t))")
                if order[:1] != ['Send']:
                    self.fail(f'the composer buttons read {order}, Send not first')
                # The chatter fills "To" from the record; the composer on its
                # own fills nothing, and a reply to nobody is the one bug a
                # green suite cannot see. The seeded conversation has a customer,
                # so their tag has to be there before anyone types.
                if not page.query_selector('.o_mailpro_composer [name="partner_ids"] .o_tag'):
                    self.fail('Reply opened a composer with nobody in To')
                # And it answers the mail, not the record: the subject is the
                # conversation's, so the customer's client files it where they read
                # the question. The record's name here means the reply left
                # as a new conversation.
                subject = page.query_selector('.o_mailpro_composer [name="subject"] input')
                value = subject.input_value() if subject else ''
                # "offerte revisie" is in the mail's subject and not in the
                # lead's name, so the record-name fallback cannot pass this.
                if 'offerte revisie' not in value.lower():
                    self.fail(f'Reply subject is "{value}", not the conversation subject')
                # The arch's footer is cut out of every form that is not in a
                # dialog, so without the inline view there is no way to attach
                # a file to a reply -- and nothing errors, the paperclip is
                # simply not there.
                if not page.query_selector(
                        '.o_mailpro_composer .o_mailpro_composer_tools'):
                    self.fail('the reply has no attachment or template row')
                # The record stays readable beside the reply. That is the
                # whole reason this is a pane and not a dialog.
                if not page.query_selector('.o_mailpro_odoo_record .o_form_view'):
                    self.fail('the record pane went away while replying')
                # And so does the mail being answered: Outlook's shape, the
                # reply on top and the conversation under it. Replacing the
                # thread with the composer is what put the sentence somebody
                # is answering behind a Discard.
                history = page.query_selector(
                    '.o_mailpro_composing .o_mailpro_messages .o_mailpro_message')
                if not history:
                    self.fail('the conversation went away while replying')
                else:
                    form = page.query_selector('.o_mailpro_composing .o_mailpro_composer')
                    if history.bounding_box()['y'] <= form.bounding_box()['y']:
                        self.fail('the conversation sits above the reply, not under it')
                self.shot('inbox-reply.png')
                # A dialog on top of the reply is this screen's failure mode:
                # the pane renders, something throws behind it, and the next
                # click times out thirty seconds later somewhere unrelated.
                over_the_reply = self.dialog_in_the_way()
                if over_the_reply:
                    self.fail(f'a dialog opened over the reply: {over_the_reply}')
                # Discard rather than Escape: Escape leaves the draft open,
                # and the screenshot below is what a reviewer looks at.
                discard = page.query_selector(
                    '.o_mailpro_conversation_head button:has-text("Discard")')
                if not discard:
                    self.fail('an open reply cannot be discarded')
                else:
                    discard.click()
                    # Not `.o_mailpro_messages`: the thread is on screen
                    # while the reply is open too. What Discard closes is the
                    # composer, so that is what has to go.
                    page.wait_for_selector('.o_mailpro_composer', state='detached',
                                           timeout=15000)
                    page.wait_for_selector('.o_mailpro_messages', timeout=15000)
                    page.wait_for_timeout(600)
            left_open = self.dialog_in_the_way()
            if left_open:
                self.fail(f'a dialog was left over the Inbox: {left_open}')

        # Log note is the other half of "this screen writes in one pane". It
        # is the same composer with the note subtype, so the thing to prove is
        # that it lands in the pane too and says what it will do: a button
        # reading Send over a note is how somebody mails a customer their own
        # internal margin. It lives in Mail + notes, which is the tab that shows
        # a note once it is written.
        page.click('.o_mailpro_tab:has-text("Mail + notes")')
        # Wait for the tab to be drawn rather than for a fixed time: on a busy
        # runner 900 ms was too short, and the Mail tab's Reply was still there.
        try:
            page.wait_for_selector('.o_mailpro_conversation_head button:has-text("Reply")',
                                   state='detached', timeout=15000)
        except Exception:
            self.fail('the Mail + notes tab offers Reply')
        page.wait_for_timeout(900)
        note = page.query_selector('.o_mailpro_conversation_head button:has-text("Log note")')
        if not note:
            self.fail('there is no way to log a note')
        else:
            note.click()
            try:
                page.wait_for_selector('.o_mailpro_composer .o_form_view', timeout=15000)
            except Exception:
                self.fail('Log note opened no composer in the conversation pane')
            else:
                page.wait_for_timeout(600)
                over_the_note = self.dialog_in_the_way()
                if over_the_note:
                    self.fail(f'a dialog opened over the note: {over_the_note}')
                if not page.query_selector(
                        '.o_mailpro_conversation_head button:has-text("Log")'):
                    self.fail('the note is sent by a button that says Send')
                discard = page.query_selector(
                    '.o_mailpro_conversation_head button:has-text("Discard")')
                if discard:
                    discard.click()
                    # Not `.o_mailpro_messages`: the thread is on screen
                    # while the reply is open too. What Discard closes is the
                    # composer, so that is what has to go.
                    page.wait_for_selector('.o_mailpro_composer', state='detached',
                                           timeout=15000)
                    page.wait_for_selector('.o_mailpro_messages', timeout=15000)
                    page.wait_for_timeout(600)

        self.unfolding()
        self.drafts(page)
        self.panes()
        self.zoom()

        self.shot('inbox.png')

        # The chip opens the record on top of the Inbox. The breadcrumb then
        # names the screen it came from, and a client action is only named
        # by its component: the action record's name is not read.
        chip = page.query_selector('.o_mailpro_chips .o_mailpro_chip_button')
        if chip:
            # The app's tile, and a loaded one: a broken image is what a
            # wrong module name looks like, and nothing else reports it.
            icon = chip.query_selector('.o_mailpro_chip_icon')
            if not icon:
                self.fail('the Linked-to chip has no app icon')
            elif not icon.evaluate('img => img.complete && img.naturalWidth > 0'):
                self.fail('the Linked-to chip icon did not load')
            chip.click()
            try:
                page.wait_for_selector('.o_form_view .o_breadcrumb', timeout=15000)
                page.wait_for_timeout(400)
                crumbs = page.inner_text('.o_breadcrumb')
                if 'Inbox' not in crumbs:
                    self.fail(f'the breadcrumb above the record reads "{crumbs}", not Inbox')
                page.go_back()
                page.wait_for_selector('.o_mailpro_inbox', timeout=15000)
                page.wait_for_timeout(600)
            except Exception as exc:
                self.fail(f'the Filed-on chip did not open the record: {exc}')

        # A wide monitor is where the complaint arrives from, and a narrow one
        # is where the fourth pane is meant to step aside rather than squeeze.
        page.set_viewport_size({'width': 1280, 'height': 900})
        if not self.until(lambda: not self.visible('.o_mailpro_odoo_record')):
            self.fail('the record pane still takes space at 1280px')
        # The pane stepped aside; the record did not. The way back rides the
        # divider it left behind, at the edge the record went behind rather
        # than across the screen in the top bar.
        if page.query_selector('.o_mailpro_odoo_record_button'):
            self.fail('at 1280px the conversation head still carries a Record button')
        toggle = page.query_selector('.o_mailpro_split_odoo_record .o_mailpro_split_toggle')
        if not toggle or not toggle.is_visible():
            self.fail('at 1280px the record divider carries no button to open it from')
        else:
            box = toggle.bounding_box()
            if box['width'] < 32 or abs(box['width'] - box['height']) > 2:
                self.fail('the record toggle is %dx%dpx, not a finger-sized square'
                          % (box['width'], box['height']))
            if 'odoo record' not in (toggle.get_attribute('aria-label') or '').lower():
                self.fail('the record button does not say what it opens: %r'
                          % toggle.get_attribute('aria-label'))
            if toggle.get_attribute('aria-expanded') != 'false':
                self.fail('the record is folded but its button reads expanded')
            toggle.click()
            page.wait_for_timeout(600)
            record = page.query_selector('.o_mailpro_odoo_record')
            if not record or not record.is_visible():
                self.fail('tapping the button did not open the record at 1280px')
            elif record.bounding_box()['width'] < 500:
                self.fail('the record opened %dpx wide at 1280px, not the column'
                          % record.bounding_box()['width'])
            if self.visible('.o_mailpro_conversation'):
                self.fail('the conversation stayed open next to the record at 1280px')
            self.shot('inbox-narrow-record.png')
            # The record has the column now, so the same divider offers the
            # pane that is not showing: the conversation, by name.
            toggle = page.query_selector('.o_mailpro_split_odoo_record .o_mailpro_split_toggle')
            if 'conversation' not in (toggle.get_attribute('aria-label') or '').lower():
                self.fail('with the record open its divider does not offer the '
                          'conversation back: %r' % toggle.get_attribute('aria-label'))
            toggle.click()
            self.settled()
            if not self.visible('.o_mailpro_conversation'):
                self.fail('tapping the button again did not bring the conversation back')
            if self.visible('.o_mailpro_odoo_record'):
                self.fail('the record stayed open next to the conversation at 1280px')
        # The mailbox list is the one pane that folds from the top bar: the
        # menu icon whether it is open or shut, pressed while it is open,
        # and the phone's drawer control too. No second control anywhere.
        fold = page.query_selector('.o_mailpro_pane_toggle_mailbox_list')
        if not fold or not fold.is_visible():
            self.fail('at 1280px the top bar has no button for the mailbox list')
        else:
            if not fold.query_selector('.fa-bars'):
                self.fail('the mailbox list button is not the menu icon')
            if fold.get_attribute('aria-pressed') != 'true':
                self.fail('the mailbox list is open but its button does not read pressed')
            fold.click()
            page.wait_for_timeout(400)
            if not self.until(lambda: not self.visible('.o_mailpro_mailbox_list')):
                self.fail('the button did not fold the mailbox list at 1280px')
            fold = page.query_selector('.o_mailpro_pane_toggle_mailbox_list')
            if not fold or not fold.is_visible():
                self.fail('folding the mailbox list took its own button off the screen')
            elif fold.get_attribute('aria-pressed') != 'false':
                self.fail('the mailbox list is folded but its button still reads pressed')
            else:
                self.shot('inbox-narrow-mailboxes-folded.png')
                fold.click()
                page.wait_for_timeout(400)
                if not self.visible('.o_mailpro_mailbox_list'):
                    self.fail('the button did not bring the mailbox list back at 1280px')
        self.shot('inbox-narrow.png')

        self.phone()

        page.set_viewport_size({'width': WIDE, 'height': 1100})
        page.wait_for_timeout(600)
        for selector, name in (('.o_mailpro_mailbox_list', 'the mailbox list'),
                               ('.o_mailpro_conversation_list', 'the conversation list'),
                               ('.o_mailpro_conversation', 'the conversation')):
            if not self.visible(selector):
                self.fail(f'{name} did not come back at {WIDE}px')

        # The middle of a wide monitor is the most expensive space on it. Mail
        # reads best at about 48rem, so a conversation pane much wider than
        # that leaves room the record is there to take.
        # Only a pane with a record in it can take it, so the empty state is
        # not this assertion's business.
        if page.query_selector('.o_mailpro_odoo_record .o_form_view'):
            conversation = page.query_selector(
                '.o_mailpro_conversation').bounding_box()['width']
            record = page.query_selector(
                '.o_mailpro_odoo_record').bounding_box()['width']
            if conversation > 840:
                self.fail('at %dpx the conversation pane is %dpx wide around a '
                          '768px column of mail' % (WIDE, conversation))
            if record < 500:
                self.fail('at %dpx the record pane is %dpx wide: the room the '
                          'conversation left did not reach it' % (WIDE, record))
            self.shot('inbox-wide-record.png')

    def slow_network(self):
        """A slow server is a waiting screen, never a frozen or a wrong one.

        Every other check runs against a server on the same machine, where
        each answer lands before a person could see the screen wait -- so the
        skeletons, the dimmed list and the token that drops a stale answer
        were all green by never being reached. Here the two reads a person
        waits on are held in the browser and released by hand, and the screen
        is read while they are out (docs/plans/smooth-inbox.md):

        - the four panes are drawn before the list has answered;
        - the list shows its skeleton, and the conversation pane its own,
          never "Linked to nothing yet" over a conversation that may be linked;
        - a second click while the first read is out ends on the second;
        - a folder switch dims the old list instead of blanking it;
        - an answer inside 150ms shows no skeleton at all.
        """
        action = dict(module_menu_actions(self.call)).get('Inbox')
        if not action:
            return
        page = self.browser.new_page(viewport={'width': WIDE, 'height': 1100})
        login(page, self.base)
        held = []
        holding = {'on': True}

        def hold(route):
            if holding['on']:
                held.append(route)
            else:
                route.continue_()

        def release():
            while held:
                route = held.pop(0)
                try:
                    route.continue_()
                except Exception:
                    pass  # aborted by the screen itself: the point of the abort

        def opacity(selector):
            return page.evaluate(
                "(s) => { const el = document.querySelector(s);"
                " return el ? Number(getComputedStyle(el).opacity) : null; }", selector)

        for method in ('search_conversations', 'read_conversation'):
            page.route(f'**/web/dataset/call_kw/pan.mail.conversation/{method}*', hold)
        page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
        try:
            page.wait_for_selector('.o_mailpro_conversation_list', timeout=30000)
        except Exception:
            self.fail('the Inbox waits for its list before drawing anything')
            release()
            page.close()
            return
        page.wait_for_timeout(600)
        if not held:
            self.fail('the Inbox read no list after it was drawn')
        if (opacity('.o_mailpro_conversation_list .o_mailpro_skeleton') or 0) < 0.9:
            self.fail('the conversation list shows no skeleton while it waits')

        # The list answers; the conversation it opens is still out.
        release()
        try:
            page.wait_for_selector('.o_mailpro_group', timeout=15000)
        except Exception:
            self.fail('the conversation list did not fill once its read was released')
            page.close()
            return
        page.wait_for_timeout(600)
        if page.query_selector('.o_mailpro_conversation .o_mailpro_unlinked_title, '
                               '.o_mailpro_conversation .o_mailpro_relink_open'):
            self.fail('the conversation pane says "not linked" before its read answered')
        if (opacity('.o_mailpro_conversation .o_mailpro_pane_skeleton') or 0) < 0.9:
            self.fail('the conversation pane shows no skeleton while it waits')
        if page.query_selector('.o_mailpro_odoo_record .o_mailpro_empty_title'):
            self.fail('the record pane says "No record yet" before the read answered')
        if self.out:
            page.screenshot(path=os.path.join(self.out, 'slow_conversation.png'))

        # A second click while the first read is out: the second one wins.
        rows = page.query_selector_all('.o_mailpro_group_head')
        if len(rows) >= 2:
            want = rows[1].query_selector('.o_mailpro_subject').inner_text().strip()
            rows[1].query_selector('.o_mailpro_item').click()
            page.wait_for_timeout(300)
            release()
            page.wait_for_timeout(1500)
            release()
            page.wait_for_timeout(800)
            title = page.query_selector('.o_mailpro_conversation .o_mailpro_conversation_title')
            got = title.inner_text().strip() if title else ''
            if got != want:
                self.fail(f'a second click while the first read was out ended on '
                          f'{got!r}, not {want!r}')
        release()

        # Another folder: the old rows stay, dimmed, while the new ones come.
        page.wait_for_timeout(500)
        folder = page.query_selector('.o_mailpro_folder:not(.o_mailpro_folder_active)')
        if folder:
            folder.click()
            page.wait_for_timeout(600)
            if not page.query_selector('.o_mailpro_conversation_list_body.o_mailpro_stale'):
                self.fail('a folder switch does not mark the old list as stale')
            elif (opacity('.o_mailpro_conversation_list_body') or 1) > 0.75:
                self.fail('a folder switch leaves the old list looking current')
            release()
            page.wait_for_timeout(800)
            if page.query_selector('.o_mailpro_conversation_list_body.o_mailpro_stale'):
                self.fail('the list stays dimmed after its answer arrived')

        # A fast answer: whatever skeleton the click drew is still invisible.
        holding['on'] = False
        release()
        page.wait_for_timeout(500)
        row = page.query_selector('.o_mailpro_item:not(.o_mailpro_item_active)')
        if row:
            row.click()
            seen = opacity('.o_mailpro_conversation .o_mailpro_pane_skeleton')
            if seen is not None and seen > 0.05:
                self.fail('a skeleton shows the moment a conversation is clicked')
        page.wait_for_timeout(800)
        dialog = page.query_selector('.o_error_dialog, .o_dialog_error')
        if dialog:
            self.fail(f'the Inbox on a slow network opened an error dialog: '
                      f'{dialog.inner_text()[:200]}')
        page.close()

    def chatter_door(self):
        """Door 1: a record's chatter has a way into the Inbox, and it works.

        Everything about this button lives in the browser -- it is added by
        inheriting Odoo's own chatter template, drawn from a count over RPC,
        and it opens a client action with the record in its context. A wrong
        xpath, a patch that lands after Odoo copied its components, or a
        context key nothing reads all leave a chatter that looks right and a
        door that is not there.
        """
        page = self.page
        lead = self.call('crm.lead', 'search',
                         [('name', '=', 'Asafdichtingen, revisie')], limit=1)
        if not lead:
            self.fail('the seeded lead is gone, so door 1 cannot be checked')
            return
        page.goto(f'{self.base}/odoo/m-crm.lead/{lead[0]}',
                  wait_until='domcontentloaded')
        try:
            page.wait_for_selector('.o-mail-Chatter', timeout=30000)
        except Exception:
            self.fail('the lead form drew no chatter')
            return
        page.wait_for_timeout(1500)
        door = page.query_selector('.o_mailpro_door')
        if not door or not door.is_visible():
            self.fail('a record with mail has no Open in mail button')
            self.error_free('the chatter')
            return
        if 'open in mail' not in door.inner_text().strip().lower():
            self.fail(f'the door reads "{door.inner_text().strip()}"')
        self.shot('chatter-open-in-mail.png')

        door.click()
        try:
            page.wait_for_selector('.o_mailpro_inbox', timeout=30000)
        except Exception:
            self.fail('Open in mail did not open the Inbox')
            return
        page.wait_for_timeout(2500)
        # One thread on the record, so it opens on that conversation rather
        # than on a list to pick from.
        if not page.query_selector('.o_mailpro_messages .o_mailpro_message'):
            self.fail('the Inbox opened on no conversation')
        title = page.query_selector('.o_mailpro_conversation_list_title')
        # Uppercased by the stylesheet, so read it the way the eye does.
        heading = title.inner_text().strip() if title else ''
        if 'asafdichtingen' not in heading.lower():
            self.fail(f'the narrowed list is headed "{heading}", not the record')
        rows = page.query_selector_all('.o_mailpro_item')
        if len(rows) != 1:
            self.fail(f'the list narrowed to the record shows {len(rows)} conversations')
        self.shot('inbox-from-chatter.png')

        # And a way back out of it: a list that is short for a reason nobody
        # can see is the bug the filter button already answers.
        clear = page.query_selector('.o_mailpro_record_clear')
        if not clear:
            self.fail('the narrowed list has no way back to the mailbox')
        else:
            clear.click()
            page.wait_for_timeout(2500)
            if len(page.query_selector_all('.o_mailpro_item')) <= 1:
                self.fail('leaving the record did not give the mailbox back')
        self.error_free('the chatter door')

        # A record without mail gets no button: the door is a place, not a
        # decoration on every form in the database.
        company = self.call('ir.model.data', 'search_read',
                            [('module', '=', 'base'), ('name', '=', 'main_partner')],
                            fields=['res_id'])
        if company:
            page.goto(f"{self.base}/odoo/m-res.partner/{company[0]['res_id']}",
                      wait_until='domcontentloaded')
            try:
                page.wait_for_selector('.o-mail-Chatter', timeout=30000)
            except Exception:
                self.fail('the contact form drew no chatter')
                return
            page.wait_for_timeout(1500)
            if page.query_selector('.o_mailpro_door'):
                self.fail('a record without mail carries an Open in mail button')

        # Back on the Inbox, the way the check after this one is handed it.
        action = dict(module_menu_actions(self.call)).get('Inbox')
        page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
        page.wait_for_selector('.o_mailpro_inbox', timeout=30000)
        page.wait_for_timeout(2500)

    # A host no seeded mail names, so any request to it is the mail below.
    IMAGE_HOST = 'images.sender.example'

    def held_images(self):
        """A remote image is not fetched until the reader asks (#549).

        The mail's own pane held its images back while the record pane beside
        it drew the same mail once more, in the chatter Odoo mounts under
        every form, hidden by a stylesheet: what is not displayed is still
        fetched. Only the wire shows that, so this watches the wire. No
        request on opening a linked conversation, one once Show images is
        pressed, and Odoo's own chatter on the record's own page as Odoo
        made it.
        """
        page, call = self.page, self.call
        mailbox = call('pan.mail.mailbox', 'search', [('email', '=', 'sales@example.com')])
        sender = call('res.partner', 'create', {
            'name': 'Beeldpost B.V.', 'email': 'news@beeldpost.example'})
        lead = call('crm.lead', 'create', {'name': 'Brochure aanvraag', 'partner_id': sender})
        mail = call('mail.message', 'create', {
            'model': 'crm.lead', 'res_id': lead, 'message_type': 'email',
            'subject': 'Onze brochure', 'author_id': sender,
            'email_from': 'news@beeldpost.example', 'x_direction': 'incoming',
            'x_mailbox_id': mailbox[0],
            'body': '<p>Bekijk de brochure.</p><img src="https://%s/brochure.png" width="20" '
                    'height="20">' % self.IMAGE_HOST})
        fetched = []
        pattern = f'https://{self.IMAGE_HOST}/**'

        def image(route):
            fetched.append(route.request.url)
            route.fulfill(status=200, content_type='image/svg+xml',
                          body='<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"/>')

        action = dict(module_menu_actions(call)).get('Inbox')
        page.route(pattern, image)
        try:
            page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
            row = '.o_mailpro_item:has-text("Onze brochure")'
            page.wait_for_selector(row, timeout=30000)
            page.click(row)
            try:
                page.wait_for_selector('.o_mailpro_images_held', timeout=15000)
                page.wait_for_selector('.o_mailpro_odoo_record .o_form_view .o_form_sheet', timeout=15000)
            except Exception:
                self.fail('the mail with a remote image opened without its held line or its record')
                return
            page.wait_for_timeout(3000)
            self.shot('inbox-images-held.png')
            if fetched:
                self.fail(f'opening a linked conversation fetched {len(fetched)} remote image(s) '
                          'before the reader asked')
            if page.query_selector('.o_mailpro_odoo_record .o-mail-Message'):
                self.fail("the record pane draws the record's messages")
            self.error_free('a mail with held images')

            before = len(fetched)
            page.click('.o_mailpro_images_held button')
            if not self.until(lambda: len(fetched) > before):
                self.fail('Show images fetched no image')

            # The record's own page is Odoo's, chatter and all.
            page.goto(f'{self.base}/odoo/m-crm.lead/{lead}', wait_until='domcontentloaded')
            try:
                page.wait_for_selector(
                    '.o-mail-Chatter .o-mail-Message:has-text("Bekijk de brochure.")', timeout=30000)
            except Exception:
                self.fail("the record's own page lost its chatter")
        finally:
            page.unroute(pattern)
            call('mail.message', 'unlink', [mail])
            call('crm.lead', 'unlink', [lead])
            call('res.partner', 'unlink', [sender])
            page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
            page.wait_for_selector('.o_mailpro_inbox', timeout=30000)
            page.wait_for_timeout(2500)

    def retry_button(self):
        """Retry behind the red envelope (Odoo 19 and 20; on 18 the envelope
        opens Odoo's own Sending Failures, and that is what is checked there).

        The button is a patch on Odoo's own popover and an xpath into its
        template: either one missing leaves a popover that looks right and a
        mail nobody can send again. So: a failed mail that did not leave has
        one button, and pressing it queues that mail and takes the button
        away; one that may have arrived has none.
        """
        page = self.page
        partner = self.call('res.partner', 'create', {
            'name': 'Retry Klant', 'email': 'retry@customer.test'})
        me = self.call('res.users', 'search_read', [('login', '=', 'admin')],
                       fields=['partner_id'])[0]['partner_id'][0]

        def failed(subject, safe):
            message = self.call('mail.message', 'create', {
                'model': 'res.partner', 'res_id': partner, 'message_type': 'comment',
                'subtype_id': self.call('ir.model.data', 'search_read', [
                    ('module', '=', 'mail'), ('name', '=', 'mt_comment')],
                    fields=['res_id'])[0]['res_id'],
                'author_id': me, 'subject': subject, 'body': f'<p>{subject}</p>'})
            mail = self.call('mail.mail', 'create', {
                'mail_message_id': message, 'is_notification': True, 'state': 'exception',
                'body_html': '<p>x</p>', 'recipient_ids': [(6, 0, [partner])],
                'failure_reason': 'The mailbox is full', 'x_retry_safe': safe})
            self.call('mail.notification', 'create', {
                'mail_message_id': message, 'mail_mail_id': mail, 'author_id': me,
                'res_partner_id': partner, 'notification_type': 'email',
                'notification_status': 'exception', 'failure_type': 'mail_smtp',
                'failure_reason': 'The mailbox is full'})
            return mail

        lost = failed('Misschien aangekomen', False)
        mail = failed('Niet verstuurd', True)
        try:
            page.goto(f'{self.base}/odoo/m-res.partner/{partner}',
                      wait_until='domcontentloaded')

            def open_envelope(subject):
                envelope = (f'.o-mail-Message:has-text("{subject}") '
                            '.o-mail-Message-notification.text-danger')
                try:
                    page.wait_for_selector(envelope, timeout=30000)
                    page.click(envelope)
                    page.wait_for_selector('.o-mail-MessageNotificationPopover', timeout=10000)
                except Exception:
                    self.fail(f'no red envelope with a popover on "{subject}"')
                    return []
                page.wait_for_timeout(500)
                return page.query_selector_all('.o-mail-MessageNotificationPopover button')

            if manifest_version().startswith('18.'):
                self.resend_on_18()
                return
            if open_envelope('Misschien aangekomen'):
                self.fail('a mail that may have arrived offers a button')
            page.keyboard.press('Escape')
            page.wait_for_timeout(500)
            buttons = open_envelope('Niet verstuurd')
            labels = [button.inner_text().strip() for button in buttons]
            if labels != ['Retry']:
                self.fail(f'the failed mail offers {labels}, not one Retry')
                return
            # Odoo's popover says "Connection failed" by itself; ours is the
            # sentence after it, over the store, whose method 20 renamed (#501).
            said = page.inner_text('.o-mail-MessageNotificationPopover')
            if 'The mailbox is full' not in said:
                self.fail(f'the popover of a failed mail gives no reason: {said!r}')
            self.shot('retry-button.png')
            buttons[0].click()
            page.wait_for_timeout(2000)
            if page.query_selector('.o_mailpro_retry'):
                self.fail('Retry is still there after the click')
            states = {row['id']: row['state'] for row in self.call(
                'mail.mail', 'read', [mail, lost], ['state'])}
            if states.get(mail) != 'outgoing' or states.get(lost) != 'exception':
                self.fail(f'Retry left the mails as {states}')
            self.error_free('the Retry button')
        finally:
            # Nothing of this check may leave.
            self.call('mail.mail', 'write', [mail, lost], {'state': 'cancel'})

    def resend_on_18(self):
        """Odoo 18's answer to a failed mail: its Resend wizard, not a popover.
        The envelope opens it, it offers Try Again, and the reason Mail Pro
        wrote is one click away under See Error Details."""
        page = self.page
        try:
            page.click('.o-mail-Message:has-text("Niet verstuurd") '
                       '.o-mail-Message-notification.text-danger', timeout=30000)
            page.wait_for_selector('.modal button[name="resend_mail_action"]', timeout=15000)
            self.shot('retry-button.png')
            page.click('.modal button[name="action_open_resend_partner"]')
            # A page of its own, not a second dialog.
            page.wait_for_selector('.o_form_view :text("The mailbox is full")', timeout=15000)
        except Exception as error:
            self.fail('the red envelope does not open Odoo 18\'s Sending Failures with '
                      f'the reason: {str(error).splitlines()[0]}')
        self.error_free('the Resend wizard')

    # The folder that is the mailbox itself rather than what Odoo imported,
    # and the two questions it exists to answer.
    LIVE_FILTERS = ('Not in Odoo', 'In Odoo')

    def live_folder(self):
        """Your own mailbox's Inbox is the mailbox itself, nobody else's is,
        and not before this session has the provider's word that it is you.

        The seed cannot reach a provider -- the token is the word "demo" --
        so what this proves is the half a browser can: a fresh session is
        asked to confirm it is you and makes no live read until it has, the
        action goes to Microsoft with the address filled in, and then, with
        the proof stood in for at the browser, Inbox under the mailbox you
        own reads the provider and no other Inbox does, the filter over it
        asks about Odoo rather than about linking, and a folder that cannot
        reach its provider says so instead of throwing. Who may call the
        methods underneath, and what the server says to a session without
        the proof, is `tests/test_live_mailbox.py` and
        `tests/test_live_verify.py`, where it belongs.
        """
        action_id = dict(module_menu_actions(self.call)).get('Inbox')
        if not action_id:
            return  # `conversation_view` already said so.

        page = self.page
        # The checks after this one read the screen this one leaves, so both
        # the window and the folder go back where they were found.
        was = dict(page.viewport_size)
        page.set_viewport_size({'width': 1600, 'height': 1000})
        page.goto(f'{self.base}/odoo/action-{action_id}', wait_until='domcontentloaded')
        try:
            page.wait_for_selector('.o_mailpro_inbox', timeout=30000)
        except Exception:
            self.fail('the Inbox did not render for the live folder check')
            page.set_viewport_size(was)
            return
        page.wait_for_timeout(2500)

        def folders(block):
            return [el.inner_text().split('\n')[0].strip()
                    for el in block.query_selector_all('.o_mailpro_folder')]

        # A mailbox renders its folders as a block next to its row, and only
        # while it stands open. The screen opens on the first mailbox, which
        # is a shared one: its Inbox is what Odoo imported.
        open_blocks = page.query_selector_all('.o_mailpro_folders')
        if not open_blocks:
            self.fail('no mailbox stands open in the mailbox list')
            self.leave_live_folder(was)
            return

        mailboxes = page.query_selector_all('.o_mailpro_mailbox')
        if len(mailboxes) < 2:
            self.fail("the seed has no mailbox of this user's own to read")
            self.leave_live_folder(was)
            return
        mailboxes[-1].click()
        page.wait_for_timeout(2500)

        # The three folders every mailbox has, with Inbox the live one now
        # rather than a fourth that says "the whole mailbox", and after them
        # the two only your own mailbox has: Odoo imports neither Archive
        # nor Deleted, so they are read from the provider or not at all.
        own = folders(page.query_selector_all('.o_mailpro_folders')[-1])
        if own != list(self.OWN_FOLDERS):
            self.fail(f'the mailbox you own reads {own}, expected {list(self.OWN_FOLDERS)}')
            self.leave_live_folder(was)
            return

        # Before this session has the provider's word that it is the owner,
        # the live folders ask for it: one line and one action over what Odoo
        # imported, and no live read at all -- a fresh browser is exactly the
        # session a hoster's "log in as" opens, so a live request here would
        # be the hole the gate exists to close. `tests/test_live_verify.py`
        # proves the server refuses; this proves the screen does not ask.
        asked = []
        page.route('**/pan.mail.conversation/live_messages',
                   lambda route: (asked.append(route.request.url), route.continue_()))
        page.query_selector_all('.o_mailpro_folders')[-1] \
            .query_selector_all('.o_mailpro_folder')[0].click()
        try:
            page.wait_for_selector('.o_mailpro_conversation_list .o_mailpro_verify',
                                   timeout=15000)
        except Exception:
            self.fail('the live folder did not ask to confirm it is you')
            page.unroute('**/pan.mail.conversation/live_messages')
            self.leave_live_folder(was)
            return
        page.wait_for_timeout(500)
        self.error_free('the live folder before the proof')
        line = page.query_selector('.o_mailpro_conversation_list .o_mailpro_verify')
        if 'Sign in with Microsoft 365' not in line.inner_text():
            self.fail(f'the confirm line reads {line.inner_text()!r}, '
                      'expected the provider by name')
        action = page.query_selector('.o_mailpro_verify_action')
        if not action or action.inner_text().strip() != 'Sign in with Microsoft 365':
            self.fail('the confirm line has no "Sign in with Microsoft 365" action')
        if len(page.query_selector_all('.o_mailpro_verify')) != 1:
            self.fail('the confirm line is drawn more than once')
        # Archive has nothing Odoo imported, so before the proof it is the
        # line and nothing else: not "Nothing in Archive", which would say
        # the folder is empty when it has not been read.
        page.query_selector_all('.o_mailpro_folders')[-1] \
            .query_selector_all('.o_mailpro_folder')[3].click()
        page.wait_for_timeout(1500)
        if not page.query_selector('.o_mailpro_conversation_list .o_mailpro_verify'):
            self.fail('Archive before the proof does not ask to confirm it is you')
        if page.query_selector('.o_mailpro_conversation_list .o_mailpro_empty'):
            self.fail('Archive before the proof claims to be empty')
        if asked:
            self.fail(f'the live folder was read before the proof: {asked}')
        self.shot('inbox-live-confirm.png')
        page.unroute('**/pan.mail.conversation/live_messages')

        # The action is a full page round trip to Microsoft with the address
        # filled in and the silent try first. The seed's registration is
        # fake, so Microsoft is stood in for at the network: what is
        # asserted is the URL this Odoo sends the browser to.
        sent = []

        def microsoft(route):
            sent.append(route.request.url)
            route.fulfill(status=200, content_type='text/html',
                          body='<title>Microsoft (stood in for)</title>')

        page.route('**/login.microsoftonline.com/**', microsoft)
        try:
            with page.expect_request('**/login.microsoftonline.com/**', timeout=30000):
                page.click('.o_mailpro_verify_action')
        except Exception:
            self.fail('Sign in with Microsoft 365 did not reach Microsoft')
        finally:
            page.unroute('**/login.microsoftonline.com/**')
        if sent:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(sent[0]).query)
            if query.get('login_hint') != ['rutger@example.com']:
                self.fail(f'the sign-in opens on {query.get("login_hint")}, '
                          'not on the mailbox address')
            if query.get('prompt') != ['none']:
                self.fail('the first try at Microsoft is not the silent one')

        # From here the session is treated as proven, at the browser: the
        # list that says so is answered with `verified` on, and the live read
        # with what this seed can reach, which is nothing. The server's own
        # answer to a session without the proof is the test file's.
        def proven(route):
            response = route.fetch()
            rows = response.json()
            for row in rows.get('result') or []:
                row['verified'] = True
            route.fulfill(response=response, json=rows)

        def unreachable(route):
            request_id = (route.request.post_data_json or {}).get('id')
            route.fulfill(status=200, content_type='application/json', body=json.dumps({
                'jsonrpc': '2.0', 'id': request_id,
                'result': {'rows': [], 'scanned': 0, 'connected': False}}))

        page.route('**/pan.mail.conversation/live_mailboxes', proven)
        page.route('**/pan.mail.conversation/live_messages', unreachable)
        page.goto(f'{self.base}/odoo/action-{action_id}', wait_until='domcontentloaded')
        page.wait_for_selector('.o_mailpro_inbox', timeout=30000)
        page.wait_for_timeout(2500)
        page.query_selector_all('.o_mailpro_mailbox')[-1].click()
        page.wait_for_timeout(2500)

        # Waited on by its own request rather than by what is on screen.
        # Every DOM condition here is true of the folder you just left --
        # its rows are still up, and Owl has not drawn the skeleton yet --
        # so any of them passes before the live read has begun.
        with page.expect_response(
                lambda response: 'live_messages' in response.url,
                timeout=60000):
            page.query_selector_all('.o_mailpro_folders')[-1] \
                .query_selector_all('.o_mailpro_folder')[0].click()
        # The read is in: what is left is the render.
        try:
            page.wait_for_selector(
                '.o_mailpro_conversation_list .o_mailpro_empty, '
                '.o_mailpro_conversation_list .o_mailpro_item', timeout=15000)
        except Exception:
            self.fail('the live folder never settled into rows or a reason')
            self.leave_live_folder(was)
            return
        page.wait_for_timeout(500)
        self.error_free('the live folder')
        # With no conversation open the pane is a sentence, and the fold
        # button on its edge must sit beside it, not on it.
        title = page.query_selector('.o_mailpro_conversation > .o_mailpro_empty .o_mailpro_empty_title')
        for button in page.query_selector_all('.o_mailpro_split_toggle'):
            if not title or not button.is_visible():
                continue
            a, b = title.bounding_box(), button.bounding_box()
            if (a['x'] < b['x'] + b['width'] and b['x'] < a['x'] + a['width']
                    and a['y'] < b['y'] + b['height'] and b['y'] < a['y'] + a['height']):
                self.fail('a fold button covers "%s"' % title.inner_text().strip())
        if page.query_selector('.o_mailpro_conversation_list .o_mailpro_verify'):
            self.fail('a proven session is still asked to confirm it is you')

        # An unreachable provider is this folder being unavailable, not this
        # screen breaking. Asserted inside the list, because the pane next to
        # it has an empty state of its own and it is always there.
        if not page.query_selector(
                '.o_mailpro_conversation_list .o_mailpro_empty'):
            self.fail('the live folder listed mail it cannot have reached')

        # Two filters in Odoo's own filter menu, like every other question
        # about the list. Picking one reads the provider again with it, and
        # a second click puts it away. The list behind it is empty either
        # way, because this instance reaches no provider.
        page.click('.o_mailpro_topbar .o_searchview_dropdown_toggler')
        page.wait_for_timeout(800)
        items = [el.inner_text().strip()
                 for el in page.query_selector_all('.o_filter_menu .o_menu_item')]
        missing = [name for name in self.LIVE_FILTERS if name not in items]
        if missing:
            self.fail(f'the filter menu has no {missing}: it reads {items}')
        else:
            pick = f'.o_filter_menu .o_menu_item:text-is("{self.LIVE_FILTERS[0]}")'
            with page.expect_response(
                    lambda response: 'live_messages' in response.url,
                    timeout=60000):
                page.click(pick)
            page.wait_for_timeout(1000)
            if not page.query_selector(f'{pick}.selected'):
                self.fail('picking a live filter did not mark it as the one in use')
            self.error_free('the live filter')
            page.click(pick)
            page.wait_for_timeout(1500)
        page.keyboard.press('Escape')
        page.wait_for_timeout(500)
        self.shot('inbox-live-folder.png')
        self.live_row_in_odoo()
        page.unroute('**/pan.mail.conversation/live_messages')
        page.unroute('**/pan.mail.conversation/live_mailboxes')
        self.leave_live_folder(was)

    def live_row_in_odoo(self):
        """A mail in your own mailbox that Odoo imported through another one.

        The everyday shape of it: you are on Cc, a colleague's mailbox (or
        info@) imported the thread first, and your own Inbox lists it as
        in Odoo. Narrowed to your mailbox, the read found none of that mail
        and the pane drew a subject, a Files count and nothing else.

        The seed reaches no provider, so the row is the provider's answer
        stood in for: one live row linked to the lead whose mail the seed
        put in sales@. What is proved is the half that broke -- the mail
        Odoo has is read wherever it arrived.
        """
        page = self.page
        lead = self.call('crm.lead', 'search_read',
                         [('name', '=', 'Asafdichtingen, revisie')],
                         fields=['id', 'name'])
        if not lead:
            self.fail('the seed has no lead for the live row to point at')
            return
        row = {
            'model': 'crm.lead', 'res_id': lead[0]['id'], 'message_id': False,
            'live': True, 'live_id': 'ui-check-live', 'linked': True,
            'subject': 'Re: Offerte revisie asafdichtingen',
            'preview': 'Prima. Dan graag opdracht bevestigen.',
            'correspondent': 'Vandermolen Techniek B.V.',
            'email': 'bart@vandermolen.example', 'partner_id': False,
            'date': datetime.datetime.now(datetime.UTC).strftime('%Y-%m-%d %H:%M:%S'),
            'count': 1, 'record_name': lead[0]['name'], 'unread': False,
            'flagged': False, 'mailbox': 'rutger@example.com',
        }

        def answer(route):
            request_id = (route.request.post_data_json or {}).get('id')
            route.fulfill(status=200, content_type='application/json', body=json.dumps({
                'jsonrpc': '2.0', 'id': request_id,
                'result': {'rows': [row], 'scanned': 1, 'connected': True}}))

        page.route('**/pan.mail.conversation/live_messages', answer)
        try:
            with page.expect_response(
                    lambda response: 'live_messages' in response.url,
                    timeout=60000):
                page.query_selector_all('.o_mailpro_folders')[-1] \
                    .query_selector_all('.o_mailpro_folder')[0].click()
            page.wait_for_selector('.o_mailpro_conversation_list .o_mailpro_item',
                                   timeout=15000)
            with page.expect_response(
                    lambda response: 'read_conversation' in response.url,
                    timeout=60000):
                page.click('.o_mailpro_conversation_list .o_mailpro_item')
            page.wait_for_timeout(1000)
            if not page.query_selector('.o_mailpro_conversation .o_mailpro_message'):
                self.fail('a live row that is in Odoo opens on no mail when another '
                          'mailbox imported it')
            self.error_free('a live row in Odoo')
            self.shot('inbox-live-row-in-odoo.png')
        finally:
            page.unroute('**/pan.mail.conversation/live_messages')

    def leave_live_folder(self, viewport):
        """Back to the first mailbox's Inbox, at the window we came in on."""
        page = self.page
        page.set_viewport_size(viewport)
        page.wait_for_timeout(500)
        mailboxes = page.query_selector_all('.o_mailpro_mailbox')
        if mailboxes:
            mailboxes[0].click()
            page.wait_for_timeout(1500)
        blocks = page.query_selector_all('.o_mailpro_folders')
        if blocks:
            folders = blocks[0].query_selector_all('.o_mailpro_folder')
            if folders:
                folders[0].click()
                page.wait_for_timeout(2000)

    def linking(self):
        """The screen where a match is corrected, and the correction sticking.

        Two things here are worth a browser and nothing else can prove them.
        That the suggestion is offered as one record and not a candidate list,
        and that clicking it actually moves the conversation: a `link_to`
        that works over RPC and leaves the screen showing the old state is a
        bug a green Python suite cannot see.

        "Linked to a contact" is the filter this works from: a mail the
        ladder could not place is still linked to something, and the contact
        is what -- delivered, to a place nobody is looking, which is the
        whole reason the filter exists.

        A contact is a record (#422), so the conversation reads "Linked to
        <contact>" like any other, never "not linked", and the suggestion is
        a choice: link it to the other record instead.
        """
        page = self.page
        page.click('.o_mailpro_topbar .o_searchview_dropdown_toggler')
        page.wait_for_timeout(800)
        pill = page.query_selector(
            '.o_filter_menu .o_menu_item:text-is("Linked to a contact")')
        if not pill:
            self.fail('there is no "Linked to a contact" filter to link from')
            return
        pill.click()
        page.wait_for_timeout(1500)
        page.keyboard.press('Escape')
        page.wait_for_timeout(500)

        items = page.query_selector_all('.o_mailpro_item')
        if len(items) < 2:
            self.fail(f'{len(items)} contact-only conversations, expected the seeded 2')
            return
        items[0].click()
        page.wait_for_timeout(1500)

        # Linked, to the contact: the chip row names it, and nothing on the
        # pane says the conversation is not linked.
        chips = ' '.join(el.inner_text() for el in page.query_selector_all(
            '.o_mailpro_conversation .o_mailpro_chips'))
        # Lower case: the label is drawn in capitals, and inner_text says so.
        if 'linked to' not in chips.lower() or not any(
                name in chips for name in ('Vandermolen', 'Keersluis')):
            self.fail(f'a conversation on a contact does not read "Linked to <contact>": {chips!r}')
        unlinked = page.query_selector('.o_mailpro_conversation .o_mailpro_unlinked_title')
        if unlinked:
            self.fail(f'a conversation on a contact says "{unlinked.inner_text()}"')

        # One suggestion. A list here would be the triage queue coming back in
        # another shape, asking the reader to do the matching we could not.
        suggestions = page.query_selector_all('.o_mailpro_suggestion')
        if len(suggestions) != 1:
            self.fail(f'{len(suggestions)} suggestions on screen, expected exactly 1')
            return
        text = suggestions[0].inner_text()
        if 'Asafdichtingen' not in text:
            self.fail(f'the suggestion reads "{text}" and does not name the record')
        if 'instead' not in text:
            self.fail(f'the suggestion is not offered as a choice: "{text}"')
        # The confidence is a number for the routing log, not for this screen.
        if '%' in text or '0.6' in text:
            self.fail(f'the suggestion shows a score: "{text}"')

        # The picker: our own list of the kinds of record, then Odoo's own
        # record picker, and nothing on screen until somebody asks for it.
        # Worth a browser because a Python test sees neither dialog nor the
        # facet the second one opens with.
        if page.query_selector('.o_mailpro_link_dialog'):
            self.fail('the link picker is open on a screen nobody asked')
        opener = page.query_selector('.o_mailpro_relink_toggle')
        if not opener:
            self.fail('a linked conversation offers no way to change where it went')
            return
        opener.click()
        page.wait_for_timeout(800)
        dialog = page.query_selector('.o_mailpro_link_dialog')
        if not dialog:
            self.fail('the link picker did not open')
            return
        if not dialog.query_selector('.o_mailpro_link_search'):
            self.fail('step one of the picker has no search box')
        models = dialog.query_selector_all('.o_mailpro_link_row')
        if not models:
            self.fail('step one of the picker opened with nothing in it')
            return
        # The kinds of record wear the tile of the app that opens them, the
        # way the Linked-to chips do. A contact is always on the list and
        # Contacts always has a tile, so at least one row must carry one.
        if not dialog.query_selector('.o_mailpro_link_icon img'):
            self.fail('no kind of record in the picker wears an app icon')
        # This conversation is on a contact, so the top row is the contact,
        # marked as where the mail is now, and there is nothing to unlink.
        if 'o_mailpro_link_row_current' not in (models[0].get_attribute('class') or ''):
            self.fail('the first kind of record is not marked as where the mail is now')
        if 'where it is now' not in models[0].inner_text():
            self.fail('the current kind of record does not say so: %r' % models[0].inner_text())
        if dialog.query_selector('.o_mailpro_link_row_unlink'):
            self.fail('a conversation on a contact offers to unlink to the contact')
        self.shot('inbox-link-models.png')

        # Step two: Odoo's own record picker over the model just picked, with
        # its search bar and filters, opened on the correspondent's records
        # through a facet the reader can take off. Seeded, so the list must
        # not be empty before anybody has typed -- an empty second step is
        # the bug the previous picker had.
        models[0].click()
        try:
            page.wait_for_selector(ODOO_PICKER + ' .o_data_row', timeout=15000)
        except Exception:
            self.fail('step two opened empty instead of on the correspondent')
            return
        if page.query_selector('.o_mailpro_link_dialog'):
            self.fail('step one is still open under step two')
        picker = page.query_selector(ODOO_PICKER)
        if not picker.query_selector('.o_searchview input'):
            self.fail('step two of the picker has no search bar')
        if not picker.query_selector('.o_searchview_facet'):
            self.fail('step two opened without the correspondent as a facet')
        # Never a New on the contact: the fetcher made one for every sender.
        if picker.query_selector('.o_create_button'):
            self.fail('the record picker offers to create a contact')
        self.shot('inbox-link-records.png')

        # Typing searches rather than filtering what is drawn: a term that
        # matches nothing has to reach the server and come back empty. Enter
        # activates the autocomplete item under the caret, and that list is
        # built asynchronously, so it waits for the list the way the Inbox's
        # own search check does. The list is a dropdown, drawn in the overlay
        # container and not inside the modal.
        page.fill(ODOO_PICKER + ' .o_searchview input', 'zzzzgeenmatch')
        try:
            page.wait_for_selector('.o_searchview_autocomplete', timeout=5000)
        except Exception:
            self.fail('typing in the record picker offered nothing to search')
        page.wait_for_timeout(800)
        page.keyboard.press('Enter')
        page.wait_for_timeout(2500)
        if page.query_selector_all(ODOO_PICKER + ' .o_data_row'):
            self.fail('the record search answers rows for a term nothing matches')
        page.click(ODOO_PICKER + ' .o_form_button_cancel')
        page.wait_for_timeout(400)
        if page.query_selector(ODOO_PICKER):
            self.fail('the record picker does not close')
        self.error_free('opening the link picker')

        self.shot('inbox-unlinked.png')

        accept = page.query_selector('.o_mailpro_suggestion button')
        if not accept:
            self.fail('the suggestion has no button to accept it')
            return
        accept.click()
        page.wait_for_timeout(2500)
        self.error_free('linking a conversation')

        # It left the folder it was in, which is the only proof from here that
        # the move reached the database rather than the screen.
        remaining = page.query_selector_all('.o_mailpro_item')
        if len(remaining) != 1:
            self.fail(f'{len(remaining)} conversations left on a contact after '
                      f'linking one, expected 1')
            return
        self.creating(page)

    def creating(self, page):
        """A lead made from the mail, from step two's own New button.

        The one conversation still on a contact has no lead to link to, which
        is exactly the case: the form opens on the sender, the reader types a
        title, and the record saved is the record linked. Asserted in the
        database, because after the move the folder is empty and the screen
        has nothing left to show.
        """
        opener = page.query_selector('.o_mailpro_relink_toggle')
        if not opener:
            self.fail('the last contact-only conversation offers no way to link it')
            return
        opener.click()
        page.wait_for_timeout(800)
        page.fill('.o_mailpro_link_dialog .o_mailpro_link_search', 'Lead')
        page.wait_for_timeout(1200)
        row = page.query_selector('.o_mailpro_link_dialog .o_mailpro_link_row:has-text("Lead")')
        if not row:
            self.fail('a search for "Lead" offers no Lead in step one')
            return
        row.click()
        try:
            page.wait_for_selector(ODOO_PICKER, timeout=15000)
        except Exception:
            self.fail('step two did not open on Lead')
            return
        page.wait_for_timeout(800)
        create = page.query_selector(ODOO_PICKER + ' .o_create_button')
        if not create:
            self.fail('the record picker on Lead offers no New')
            page.click(ODOO_PICKER + ' .o_form_button_cancel')
            return
        create.click()
        # The lead's title is a `text` widget, so a textarea and not an input.
        name = '.modal .o_form_view .o_field_widget[name="name"] :is(input, textarea)'
        try:
            page.wait_for_selector(name, timeout=15000)
        except Exception:
            modal = page.query_selector('.modal')
            self.fail('New opened no lead form; on screen: %r'
                      % (modal.inner_text()[:200] if modal else 'no dialog'))
            return
        page.wait_for_timeout(800)
        title = 'Afdichtingen, twee sets'
        page.fill(name, title)
        self.shot('inbox-link-create.png')
        page.click('.modal .o_form_button_save')
        page.wait_for_timeout(3000)
        self.error_free('creating a lead from the picker')
        if page.query_selector('.modal .o_form_view'):
            self.fail('the lead form is still open after saving')
            return

        leads = self.call('crm.lead', 'search_read', [('name', '=', title)],
                          fields=['email_from', 'partner_id'])
        if len(leads) != 1:
            self.fail(f'{len(leads)} leads named {title!r} after New, expected 1')
            return
        if leads[0]['email_from'] != 'inkoop@keersluis.example':
            self.fail('the new lead does not carry the sender: %r' % leads[0]['email_from'])
        moved = self.call('mail.message', 'search_count', [
            ('model', '=', 'crm.lead'), ('res_id', '=', leads[0]['id']),
            ('subject', '=', 'Nieuwe aanvraag afdichtingen')])
        if moved != 1:
            self.fail(f'{moved} messages on the new lead, expected the conversation')
        remaining = page.query_selector_all('.o_mailpro_item')
        if remaining:
            self.fail(f'{len(remaining)} conversations still on a contact after '
                      f'creating a lead for the last one')
        self.unlinking()

    def until(self, read, timeout=10):
        """`read()` again until it answers something, or the last answer.

        For what the screen does after a click. A fixed wait and one look
        failed on a busy machine, each time on another check: the pane was
        still folding, or Odoo's list still drew its rows out of the disk
        cache (19 shows those first, then the server's)."""
        end = time.monotonic() + timeout
        while True:
            answer = read()
            if answer or time.monotonic() > end:
                return answer
            self.page.wait_for_timeout(100)

    def settled(self, timeout=10):
        """The panes after a click: a fold is a render and a 0.28s slide, and
        on a busy machine the render alone took longer than the fixed 400ms
        these checks gave it. Waits until no pane moved for two looks."""
        def shape():
            return self.page.evaluate(
                """() => [...document.querySelectorAll('.o_mailpro_panes > *')].map(
                       el => Object.values(el.getBoundingClientRect().toJSON()).join())""")
        self.page.wait_for_timeout(900)
        end, last = time.monotonic() + timeout, shape()
        while time.monotonic() < end:
            self.page.wait_for_timeout(250)
            now = shape()
            if now == last:
                return
            last = now

    def visible(self, selector):
        el = self.page.query_selector(selector)
        return bool(el and el.is_visible())

    def swipe(self, selector, dx, release=True, start=True):
        """A finger across `selector`, `dx` px sideways, in five steps.

        Real touch events, built in the page: Playwright's own touchscreen
        only taps, and the swipe is a touchstart, moves and a touchend.
        Starts in the middle of the pane, clear of the edges a phone's
        browser keeps for its own back gesture. `release=False` keeps the
        finger down, and `start=False` with `dx=0` is that finger let go.
        """
        self.page.evaluate("""([selector, dx, release, start]) => {
            const el = document.querySelector(selector);
            const box = el.getBoundingClientRect();
            const x0 = box.left + box.width / 2 - dx / 2;
            const y = box.top + box.height / 2;
            const touch = (x) => new Touch({ identifier: 1, target: el, clientX: x, clientY: y });
            const fire = (type, x) => el.dispatchEvent(new TouchEvent(type, {
                bubbles: true, cancelable: true,
                touches: type === 'touchend' ? [] : [touch(x)],
                changedTouches: [touch(x)],
            }));
            if (start) {
                fire('touchstart', x0);
                for (let i = 1; i <= 5; i++) fire('touchmove', x0 + dx * i / 5);
            }
            if (release) fire('touchend', x0 + dx);
        }""", [selector, dx, release, start])
        # Held past a flick, so letting go is a slow drag's decision.
        self.page.wait_for_timeout(700 if release else 300)

    def phone(self):
        """One pane at a time, the way a phone reads mail.

        The list, then the conversation with a way back, then the record over
        it with a way back; and the mailbox list as a drawer that closes on the
        folder you picked. Asserted on what is on screen, because every pane
        is still in the same template and the difference is entirely which
        of them the width lets through.
        """
        page = self.page
        page.set_viewport_size({'width': 390, 'height': 844})
        page.wait_for_timeout(600)

        # Shrinking the window mid-conversation keeps the conversation; the
        # check starts from the list either way.
        back = page.query_selector('.o_mailpro_back')
        if back:
            back.click()
            self.settled()
        if not self.until(lambda: self.visible('.o_mailpro_conversation_list')):
            self.fail('a phone does not open on the conversation list')
            return
        if self.visible('.o_mailpro_conversation'):
            self.fail('the conversation sits next to the list on a phone')
        list_width = page.query_selector('.o_mailpro_conversation_list').bounding_box()['width']
        if list_width < 370:
            self.fail('the list takes %dpx of a 390px phone' % list_width)

        # The row's last line is one line. It holds the mailbox, the record
        # and the message count, and each of those is a span of text:
        # squeezed, a flex line that does not wrap takes it out of the items
        # themselves, so "5 messages" broke in two and every row in the list
        # grew a line. Asked per item and in its own line-heights, because
        # how tall a line is belongs to the font and how many of them there
        # are is the thing being asserted.
        lines = page.evaluate("""
            () => {
                const meta = document.querySelector('.o_mailpro_item .o_mailpro_meta');
                if (!meta) { return []; }
                return [...meta.children].map((el) => {
                    const cs = getComputedStyle(el);
                    const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.5;
                    const box = el.getBoundingClientRect().height
                        - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom)
                        - parseFloat(cs.borderTopWidth) - parseFloat(cs.borderBottomWidth);
                    return { text: el.textContent.trim().slice(0, 24), lines: box / lh };
                });
            }
        """)
        for entry in lines:
            if entry['lines'] > 1.5:
                self.fail('"%s" wraps to %.1f lines on a phone, so every row is taller'
                          % (entry['text'], entry['lines']))

        # The mailbox list is a drawer: absent until asked for, over the list while
        # open, gone again once a folder is picked.
        if self.visible('.o_mailpro_mailbox_list'):
            self.fail('the mailbox list takes space on a phone before it is asked for')
        if page.query_selector('.o_mailpro_split'):
            self.fail('a phone draws a divider between panes that take turns anyway')

        # A phone has room for the mail or for the chrome. The systray is the
        # chrome and stays behind the icon on the left, which is the one piece
        # of it a phone keeps: without it this screen has no way out at all.
        # Not rendered, rather than hidden: the zone wears `o_main_navbar` to
        # borrow web's styling, and a theme that writes
        # `.o_main_navbar { display: flex !important }` puts it back on the
        # screen -- which is how a phone ended up with a systray, a 55px
        # search box and a filter caret on a second line out of the bar.
        if page.query_selector('.o_mailpro_topbar_end'):
            self.fail('a phone still renders the systray zone, so a theme can show it')

        # What is left fits the bar: the compose button is a pencil without
        # its label, and the search takes the rest of the row. Odoo's search
        # bar is an `input-group`, so a squeeze wraps the filter caret onto a
        # second line and out of a bar that is 52px tall -- which is a shape
        # to assert, not a rule to trust.
        bar = page.query_selector('.o_mailpro_topbar').bounding_box()
        label = page.query_selector('.o_mailpro_new_label')
        if label and label.is_visible():
            self.fail('New Email keeps its label on a phone, which is a third of the bar')
        search = page.query_selector('.o_mailpro_topbar .o_cp_searchview')
        if not search:
            self.fail('a phone has no search bar in the Inbox')
        else:
            box = search.bounding_box()
            if box['width'] < 150:
                self.fail('the search box is %dpx wide on a 390px phone' % box['width'])
            if box['height'] > bar['height'] or box['y'] + box['height'] > bar['y'] + bar['height']:
                self.fail('the search bar does not fit the bar it is in on a phone')
        if not self.visible('nav.o_main_navbar'):
            self.fail("a phone has no Odoo navbar over the Inbox, so no way back")
        button = page.query_selector('.o_mailpro_pane_toggle_mailbox_list')
        if not button or not button.is_visible():
            self.fail('a phone has no button for the mailbox list')
            return
        button.click()
        self.settled()
        if not self.visible('.o_mailpro_mailbox_list'):
            self.fail('the mailbox list button opened nothing on a phone')
        else:
            # Open, the drawer is a dialog: the keyboard went in with it,
            # the list behind it is inert, and it says so.
            if not page.evaluate(
                    "() => !!document.activeElement"
                    " && !!document.activeElement.closest('.o_mailpro_mailbox_list')"):
                self.fail('opening the mailbox list drawer did not put the keyboard in it')
            if not page.query_selector('.o_mailpro_conversation_list[inert]'):
                self.fail('the list behind the open drawer is still reachable')
            if not page.query_selector(
                    '.o_mailpro_mailbox_list[role="dialog"][aria-modal="true"]'):
                self.fail('the open drawer is not a modal dialog')
            # Escape is the way out from the keyboard, and it lands back on
            # the button that opened the drawer.
            page.keyboard.press('Escape')
            self.settled()
            if self.visible('.o_mailpro_mailbox_list'):
                self.fail('Escape did not close the mailbox list drawer')
            if not page.evaluate(
                    "() => !!document.activeElement && document.activeElement"
                    ".classList.contains('o_mailpro_pane_toggle_mailbox_list')"):
                self.fail('closing the drawer with Escape did not put the keyboard '
                          'back on its button')
            page.query_selector('.o_mailpro_pane_toggle_mailbox_list').click()
            self.settled()
            if not self.visible('.o_mailpro_mailbox_list'):
                self.fail('the mailbox list button did not open the drawer a second time')
            drawer = page.query_selector('.o_mailpro_mailbox_list').bounding_box()
            if drawer['width'] > 340:
                self.fail('the mailbox list drawer covers the whole phone')
            self.shot('inbox-phone-mailboxes.png')
            folder = page.query_selector('.o_mailpro_folder')
            if folder:
                folder.click()
                page.wait_for_timeout(800)
            if self.visible('.o_mailpro_mailbox_list'):
                self.fail('picking a folder left the mailbox list drawer open')

        item = page.query_selector('.o_mailpro_item')
        if not item:
            self.fail('no conversation to open on the phone')
            return
        item.click()
        page.wait_for_timeout(1200)
        if not self.visible('.o_mailpro_conversation'):
            self.fail('opening a conversation on a phone showed nothing')
            return
        if self.visible('.o_mailpro_conversation_list'):
            self.fail('the list stayed on screen under the conversation on a phone')
        self.shot('inbox-phone.png')

        # Reading is the mail and nothing else: the list's bar goes, what the
        # conversation is linked to waits in the record pane, and Reply is
        # over the bottom of the mail where a thumb is. The screenshot this
        # started from had the first line of mail halfway down the phone.
        if self.visible('.o_mailpro_topbar'):
            self.fail('the search bar stays on screen while a phone reads a mail')
        for selector in ('.o_mailpro_chips', '.o_mailpro_suggestion', '.o_mailpro_followers'):
            if self.visible('.o_mailpro_conversation ' + selector):
                self.fail(f'{selector} is still above the mail on a phone')
        reading = page.query_selector('.o_mailpro_messages')
        if reading and reading.bounding_box()['y'] > 844 * 0.25:
            self.fail('the mail starts %dpx down a 844px phone'
                      % reading.bounding_box()['y'])
        # Reply is the primary button at the top of the conversation, where
        # Odoo puts a phone's first header button (canvas 12), not a pill
        # floating over the bottom of the mail.
        reply = page.query_selector('.o_mailpro_conversation_head button.btn-primary:has-text("Reply")')
        if not reply or not reply.is_visible():
            self.fail('a phone has no primary Reply in the conversation head')
        elif reply.bounding_box()['y'] > 844 * 0.4:
            self.fail('Reply is %dpx down the phone, not at the top' % reply.bounding_box()['y'])
        if page.evaluate("[...document.querySelectorAll('.o_mailpro_conversation button')]"
                         ".some(b => b.offsetParent && getComputedStyle(b.closest('.o_mailpro_actions') || b).position === 'absolute')"):
            self.fail('a button still floats over the mail on a phone')
        # A finger, not a pointer: every button in that bar and the two at
        # the top are at least the 44px a phone mail app draws them at. The
        # first version had 24px icons beside a 36px Reply.
        for button in page.query_selector_all(
                '.o_mailpro_actions button, .o_mailpro_back, .o_mailpro_odoo_record_button'):
            if not button.is_visible():
                continue
            box = button.bounding_box()
            if box['height'] < 43 or box['width'] < 43:
                self.fail('a phone button is %dx%dpx, smaller than a fingertip: %r'
                          % (box['width'], box['height'],
                             (button.get_attribute('title') or button.inner_text())[:30]))
        # The mail takes the width: the open body starts under the avatar,
        # not beside it.
        body = page.query_selector('.o_mailpro_message_open .o_mailpro_body')
        if body:
            text_left = page.evaluate(
                "el => el.getBoundingClientRect().left"
                " + parseFloat(getComputedStyle(el).paddingLeft)", body)
            if text_left > 390 * 0.15:
                self.fail('the mail text starts %dpx in on a 390px phone' % text_left)

        # The head is chrome and the mail is the screen. It ran to three
        # lines of subject, two of correspondent and two of Linked-to, which
        # left the mail a third of a phone -- so what it may take is pinned
        # here rather than left to the next screenshot somebody looks at.
        head = page.query_selector('.o_mailpro_conversation_head')
        if not head:
            self.fail('the phone conversation has no head')
        else:
            share = head.bounding_box()['height'] / 844
            if share > 0.3:
                self.fail('the phone conversation head takes %d%% of the screen'
                          % (share * 100))
            title = page.query_selector('.o_mailpro_conversation_title')
            if title and title.bounding_box()['height'] > 30:
                self.fail('the phone subject wraps instead of truncating')

        # The record, over the conversation, and the way back from it. Its
        # chevron points right, at the pane it asks for: there is no divider
        # on a phone and no boundary to move, the record arrives over the
        # screen from the right, and the way back to the list is a chevron
        # pointing the other way at the other end of the same row. The
        # divider's own rule would draw this one pointing left, which is that
        # same arrow twice doing opposite things.
        button = page.query_selector('.o_mailpro_odoo_record_button')
        if not button:
            self.fail('the phone conversation head offers no way to the record')
        else:
            if not button.query_selector('.fa-chevron-right'):
                self.fail('the way to the record on a phone does not point at '
                          'the record')
            button.click()
            page.wait_for_timeout(800)
            record = page.query_selector('.o_mailpro_odoo_record')
            if not record or not record.is_visible():
                self.fail('the Record button showed no record on a phone')
            else:
                share = record.bounding_box()['width'] / 390
                if share < 0.9:
                    self.fail('the phone record takes %d%% of the screen' % (share * 100))
                if not self.visible('.o_mailpro_odoo_record .o_mailpro_phone_link'):
                    self.fail('the record pane does not say what the conversation '
                              'is linked to on a phone')
                self.shot('inbox-phone-record.png')
                back_to_inbox = page.query_selector(
                    '.o_mailpro_odoo_record_zoom, .o_mailpro_odoo_record .o_mailpro_empty button')
                back_to_inbox.click()
                self.settled()
                if not self.visible('.o_mailpro_conversation'):
                    self.fail('Back to the Inbox did not bring the conversation back on a phone')

            # The same two moves with a finger: left to the record, right
            # back from it. The record is loaded before the finger arrives
            # and comes in under it, rather than a blank pane while it builds.
            if not page.query_selector('.o_mailpro_odoo_record .o_form_view, '
                                       '.o_mailpro_odoo_record .o_mailpro_empty'):
                self.fail('the phone record is not loaded before a swipe asks for it')
            self.swipe('.o_mailpro_conversation', -80, release=False)
            box = page.query_selector('.o_mailpro_odoo_record').bounding_box()
            if not self.visible('.o_mailpro_odoo_record') or box['x'] > 390 - 60:
                self.fail('a finger swiping left on a phone conversation uncovers '
                          'an empty screen instead of the record')
            self.swipe('.o_mailpro_conversation', 0, release=True, start=False)
            if self.visible('.o_mailpro_odoo_record'):
                self.fail('a swipe let go short left the phone record on screen')
            self.swipe('.o_mailpro_conversation', -250)
            if not self.visible('.o_mailpro_odoo_record'):
                self.fail('swiping left on a phone conversation did not open the record')
            else:
                self.swipe('.o_mailpro_odoo_record', 250)
                if self.visible('.o_mailpro_odoo_record') or not self.visible('.o_mailpro_conversation'):
                    self.fail('swiping right on the phone record did not bring the '
                              'conversation back')

        # Writing takes the whole phone: the composer is as wide as the
        # screen, the conversation's chips are gone from above it, and the
        # back arrow with them -- Discard is the way out of a draft.
        # Reply lives on the Mail tab, and an earlier check may have left
        # the strip elsewhere; a check that skips itself on a stale tab
        # proves nothing.
        mail_tab = page.query_selector('.o_mailpro_tab:has(span:text-is("Mail"))')
        if mail_tab:
            mail_tab.click()
            page.wait_for_timeout(600)
        reply = page.query_selector('.o_mailpro_conversation_head button:has-text("Reply")')
        if not reply:
            self.fail('the phone conversation has no Reply button on the Mail tab')
        else:
            reply.click()
            try:
                page.wait_for_selector('.o_mailpro_composer .o_form_view', timeout=15000)
                page.wait_for_timeout(600)
                composer = page.query_selector('.o_mailpro_composer')
                if composer.bounding_box()['width'] < 370:
                    self.fail('the phone composer takes %dpx of a 390px screen'
                              % composer.bounding_box()['width'])
                if self.visible('.o_mailpro_chips'):
                    self.fail('the Linked-to chips stay above the phone composer')
                if self.visible('.o_mailpro_back'):
                    self.fail('the back arrow offers to drop the draft on a phone')
                self.shot('inbox-phone-compose.png')
                page.click('.o_mailpro_conversation_head button:has-text("Discard")')
                self.settled()
            except Exception as exc:
                self.fail(f'Reply on a phone opened no composer: {exc}')

        back = page.query_selector('.o_mailpro_back')
        if not back:
            self.fail('the phone conversation has no way back to the list')
            return

        # The other end of that row, and the other half of the rule the record
        # button above is held to: each chevron points at the pane it asks
        # for, so the list is left and the record is right.
        if not back.query_selector('.fa-chevron-left'):
            self.fail('the phone way back does not point at the list')

        back.click()
        self.settled()
        if not self.visible('.o_mailpro_conversation_list'):
            self.fail('Back did not bring the list back on a phone')
            return
        if not self.visible('.o_mailpro_topbar'):
            self.fail('the search bar did not come back with the list on a phone')

        # And with a finger: right from the conversation is the list.
        page.query_selector('.o_mailpro_item').click()
        page.wait_for_timeout(1200)
        self.swipe('.o_mailpro_conversation', 250)
        if not self.visible('.o_mailpro_conversation_list'):
            self.fail('swiping right on a phone conversation did not bring the list back')


    def drafts(self, page):
        """Save draft, and the unsent mail that comes back.

        The round trip is the point, and it is checked with a word typed into
        the reply rather than with "is there anything there": the composer
        recomputes its own body while a form mounts, so a draft can come back
        as a perfectly good empty composer that nothing reports. The marker
        has to survive the server -- it shows in the strip's preview -- and
        the form, where it is in the editor when the draft is reopened, and
        the failure says which of the two lost it.

        It ends where it started: the draft is deleted and the Inbox folder is
        open again, because every check after this one reads the seeded mail.
        """
        marker = 'Levertijdmarkering'
        tabs = page.query_selector_all('.o_mailpro_tab')
        if not tabs:
            self.fail('the conversation has no tab strip to write from')
            return
        tabs[0].click()  # Mail: where a reply is written, and where it lands.
        page.wait_for_timeout(900)

        reply = page.query_selector('.o_mailpro_conversation_head button:has-text("Reply")')
        if not reply:
            self.fail('there is no Reply button to write a draft from')
            return
        reply.click()
        try:
            page.wait_for_selector('.o_mailpro_composer .o_form_view', timeout=15000)
        except Exception:
            self.fail('Reply opened no composer to save as a draft')
            return
        page.wait_for_timeout(600)
        editor = page.query_selector('.o_mailpro_composer .odoo-editor-editable')
        if not editor:
            self.fail('the composer has no editor to write a draft in')
            return
        editor.click()
        page.keyboard.type(marker)
        page.wait_for_timeout(600)

        save = page.query_selector(
            '.o_mailpro_conversation_head button:has-text("Save Draft")')
        if not save:
            self.fail('an open reply cannot be saved as a draft')
            return
        save.click()
        try:
            # The strip above the thread: the unsent answer, where it was left.
            page.wait_for_selector('.o_mailpro_draft', timeout=15000)
        except Exception:
            self.fail('Save draft stored nothing on the conversation')
            return
        page.wait_for_timeout(600)
        if page.query_selector('.o_mailpro_composer .o_form_view'):
            self.fail('Save draft left the composer open over the stored copy')
        # The server's own reading of what was typed, on the strip. A marker
        # missing here means the words never reached the table, which is a
        # different bug from a form that draws them and then forgets them.
        strip = page.inner_text('.o_mailpro_draft')
        if marker not in strip:
            self.fail(f'the stored draft does not preview what was typed: {strip!r}')
        self.shot('inbox-draft.png')

        # The third folder in the mailbox list, and the draft in it.
        drafts_folder = page.query_selector('.o_mailpro_folder:has-text("Drafts")')
        if not drafts_folder:
            self.fail('the mailbox list has no Drafts folder')
            return
        drafts_folder.click()
        # Wait for the row, not for a clock: the list is one request away
        # and the request takes what the box gives it.
        # The row that carries what was typed, not any row: the list the
        # folder replaces is still on screen while the new one loads.
        try:
            page.wait_for_selector(
                f'.o_mailpro_conversation_list .o_mailpro_item:has-text("{marker}")', timeout=15000)
        except Exception:
            self.fail('the Drafts folder is empty after saving a draft')
            return
        page.wait_for_timeout(300)
        rows = page.query_selector_all('.o_mailpro_conversation_list .o_mailpro_item')
        # One click on a draft is "carry on writing it", so the composer opens
        # with the conversation behind it rather than a list row to click again.
        rows[0].click()
        try:
            page.wait_for_selector('.o_mailpro_composer .o_form_view', timeout=15000)
        except Exception:
            self.fail('a draft row did not reopen its composer')
            return
        page.wait_for_timeout(900)
        body = page.query_selector('.o_mailpro_composer .odoo-editor-editable')
        if not body:
            self.fail('a reopened draft has no editor at all')
        elif marker not in body.inner_text():
            # Both halves in the message: the subject says whether this is the
            # draft's own wizard at all, the editor says what it is holding.
            subject = page.query_selector('.o_mailpro_composer [name="subject"] input')
            self.fail('a reopened draft came back without what was typed'
                      f' (subject: {subject.input_value() if subject else None!r},'
                      f' editor: {body.inner_text()[:120]!r})')
        close = page.query_selector(
            '.o_mailpro_conversation_head button:has-text("Close")')
        if not close:
            self.fail('an open draft says Discard, which reads as "delete it"')
        else:
            close.click()
            page.wait_for_timeout(900)

        # And it can be thrown away, which is the only destructive thing on
        # this screen. The seeded database goes back to what it was.
        delete = page.query_selector('.o_mailpro_draft_delete')
        if not delete:
            self.fail('a stored draft cannot be deleted from the conversation')
        else:
            delete.click()
            page.wait_for_timeout(900)
            # It asks first: there is no Trash for a draft, so this is the one
            # click on this screen that destroys something for good.
            confirm = page.query_selector('.modal footer button.btn-primary')
            if not confirm:
                self.fail('deleting a draft destroys it without asking')
            else:
                confirm.click()
                page.wait_for_timeout(1500)
                if page.query_selector('.o_mailpro_draft'):
                    self.fail('the deleted draft is still on the conversation')
                left_open = self.dialog_in_the_way()
                if left_open:
                    self.fail(f'a dialog was left over the Inbox: {left_open}')

        inbox = page.query_selector('.o_mailpro_folder:has-text("Inbox")')
        if inbox:
            inbox.click()
            page.wait_for_timeout(1500)
        self.error_free('drafts')
        self.draft_on_leaving(page)

    def draft_on_leaving(self, page):
        """Walking away from a half-written answer keeps it.

        The silent loss this feature exists for: somebody types two lines,
        clicks the next conversation, and the words are gone with no warning.
        Only the browser can prove this one -- it is the editor's own late
        change notification that has to reach the save.
        """
        reply = page.query_selector('.o_mailpro_conversation_head button:has-text("Reply")')
        if not reply:
            self.fail('there is no Reply button to leave a draft behind')
            return
        reply.click()
        try:
            page.wait_for_selector('.o_mailpro_composer .o_form_view', timeout=15000)
        except Exception:
            self.fail('Reply opened no composer to walk away from')
            return
        page.wait_for_timeout(600)
        editor = page.query_selector('.o_mailpro_composer .odoo-editor-editable')
        if not editor:
            self.fail('the composer has no editor to type in')
            return
        editor.click()
        page.keyboard.type('Nog even nakijken')
        page.wait_for_timeout(600)

        rows = page.query_selector_all('.o_mailpro_conversation_list .o_mailpro_item')
        if not rows:
            self.fail('no conversation to click away to')
            return
        rows[0].click()
        try:
            page.wait_for_selector('.o_mailpro_draft', timeout=15000)
        except Exception:
            self.fail('clicking away from a written reply lost it')
            return
        page.wait_for_timeout(600)

        delete = page.query_selector('.o_mailpro_draft_delete')
        if delete:
            delete.click()
            page.wait_for_timeout(900)
            confirm = page.query_selector('.modal footer button.btn-primary')
            if confirm:
                confirm.click()
                page.wait_for_timeout(1200)
        left_open = self.dialog_in_the_way()
        if left_open:
            self.fail(f'a dialog was left over the Inbox: {left_open}')
        self.error_free('draft on leaving')
    def unfolding(self):
        """The chevron: a conversation unfolds into the mails it is made of.

        Three things a browser proves and no Python test can. That the
        chevron is only offered where there is something behind it -- a
        one-mail conversation that unfolds into one mail is a control that
        lies. That it unfolds as many rows as the row above it says it has.
        And that clicking one of them opens the conversation pane *on that
        mail*, which is the whole reason the rows are clickable and the part
        that is a seeded `state.open` rather than a method anybody can call.
        """
        page = self.page
        rows = page.query_selector_all('.o_mailpro_group')
        if not rows:
            self.fail('the conversation list draws no rows to unfold')
            return

        # The chevron is a claim about the row it sits on, so read the claim.
        for row in rows:
            count = row.query_selector('.o_mailpro_muted')
            said = count.inner_text().strip() if count else ''
            twist = row.query_selector('.o_mailpro_twist:not(.o_mailpro_twist_blank)')
            if said == '1 message' and twist:
                self.fail('a one-mail conversation offers a chevron')
            if said.endswith('messages') and not twist:
                self.fail(f'a conversation of {said} has no chevron')

        group = None
        group_at = -1
        for index, row in enumerate(rows):
            if row.query_selector('.o_mailpro_twist:not(.o_mailpro_twist_blank)'):
                group, group_at = row, index
                break
        if not group:
            self.fail('no seeded conversation holds more than one mail')
            return

        # Opening a conversation unfolds it, and earlier steps in this run
        # have opened one. Start from folded, or the first click below is a
        # fold and everything after it reads backwards.
        if group.query_selector('.o_mailpro_child'):
            group.query_selector('.o_mailpro_twist').click()
            page.wait_for_timeout(600)

        expected = int(group.query_selector('.o_mailpro_muted')
                       .inner_text().strip().split()[0])
        group.query_selector('.o_mailpro_twist').click()
        try:
            page.wait_for_selector('.o_mailpro_child', timeout=15000)
        except Exception:
            self.fail('the chevron unfolded nothing')
            return
        page.wait_for_timeout(600)
        children = group.query_selector_all('.o_mailpro_child')
        if len(children) != expected:
            self.fail(f'the chevron unfolded {len(children)} mails, '
                      f'the row says {expected}')
        # Same three things as the row above them, about one mail each.
        for child in children:
            if child.evaluate('el => el.tagName') != 'BUTTON':
                self.fail('an unfolded mail is not a button')
            author = child.query_selector('.o_mailpro_from')
            snippet = child.query_selector('.o_mailpro_preview')
            if not author or not author.inner_text().strip():
                self.fail('an unfolded mail names no sender')
            if not snippet or not snippet.inner_text().strip():
                self.fail('an unfolded mail shows no preview line')
        self.shot('inbox-unfolded.png')

        # The bottom one is the oldest, so it is the one the pane does *not*
        # open by itself. Clicking it has to move the pane, or the rows are
        # decoration.
        if len(children) > 1:
            children[-1].click()
            page.wait_for_timeout(2000)
            opened = page.query_selector_all('.o_mailpro_message_open')
            if len(opened) != 1:
                self.fail(f'{len(opened)} messages open after picking one, expected 1')
            else:
                stack = page.query_selector_all('.o_mailpro_message')
                if stack and stack[0].evaluate(
                        'el => el.classList.contains("o_mailpro_message_open")'):
                    self.fail('picking the oldest mail opened the newest one')

        # And it folds back: a chevron that only opens is a chevron that
        # leaves the list longer every time somebody looks at a thread.
        twist = group.query_selector('.o_mailpro_twist')
        twist.click()
        # Up to five seconds: a loaded machine draws it later than 600ms.
        for _ in range(25):
            page.wait_for_timeout(200)
            if not group.query_selector_all('.o_mailpro_child'):
                break
        if group.query_selector_all('.o_mailpro_child'):
            self.fail('the chevron did not fold the conversation back')

        # And the click that opens a conversation unfolds it too, the way
        # Outlook does: the thread you are reading is the one on screen. The
        # chevron is then only the way to look without opening.
        group.query_selector('.o_mailpro_item').click()
        try:
            page.wait_for_selector('.o_mailpro_child', timeout=15000)
        except Exception:
            self.fail('opening a conversation did not unfold it')
            return
        page.wait_for_timeout(600)
        children = group.query_selector_all('.o_mailpro_child')
        if len(children) != expected:
            self.fail(f'opening a conversation unfolded {len(children)} mails, '
                      f'the row says {expected}')

        # They start where the sender's name starts on the row above: past
        # the chevron and past the picture, so the thread reads as one column
        # and not as a second list shifted left.
        if children:
            name = group.query_selector('.o_mailpro_item .o_mailpro_from')
            child_name = children[0].query_selector('.o_mailpro_from')
            if name and child_name:
                head_x = name.bounding_box()['x']
                child_x = child_name.bounding_box()['x']
                if abs(head_x - child_x) > 2:
                    self.fail(f'an unfolded mail starts at {child_x:.0f}px, '
                              f'the sender above it at {head_x:.0f}px')
        self.shot('inbox-unfolded-on-open.png')

        # One at a time: opening the next conversation folds this one, or the
        # list grows a row for every thread the reader has ever looked at.
        other = None
        # By position, not by handle: two handles on the same element do not
        # compare equal, so a handle test would pick the row it just left.
        for index, row in enumerate(page.query_selector_all('.o_mailpro_group')):
            if index != group_at and row.query_selector(
                    '.o_mailpro_twist:not(.o_mailpro_twist_blank)'):
                other = row
                break
        if other:
            other.query_selector('.o_mailpro_item').click()
            page.wait_for_timeout(1200)
            if group.query_selector_all('.o_mailpro_child'):
                self.fail('opening another conversation left the first unfolded')
        self.error_free('unfolding a conversation')

    def panes(self):
        """The dividers move, the side panes fold, and the browser remembers.

        The remembering is the half that cannot be seen in a screenshot and is
        the half people notice: a width you have to set again every morning is
        worse than one you were never offered. So this one reloads the page
        and looks again.
        """
        page = self.page

        divider = page.query_selector('.o_mailpro_split_conversation_list')
        pane = page.query_selector('.o_mailpro_conversation_list')
        if not divider or not pane:
            self.fail('the conversation list has no divider to drag')
            return

        # The keyboard's half of the divider: a separator with a value, and
        # the value inside the range it announces. A separator that reads a
        # width its own min and max do not allow is a control a screen
        # reader cannot describe.
        handle = divider.query_selector('[role="separator"]')
        if not handle:
            self.fail('the conversation list divider carries no separator')
        else:
            try:
                now = float(handle.get_attribute('aria-valuenow'))
                low = float(handle.get_attribute('aria-valuemin'))
                high = float(handle.get_attribute('aria-valuemax'))
            except (TypeError, ValueError):
                self.fail('the separator does not report a width and its range')
            else:
                if not low <= now <= high:
                    self.fail('the separator reports %s, outside its %s to %s'
                              % (now, low, high))

        before = pane.bounding_box()['width']
        box = divider.bounding_box()
        # 200px down the strip, well clear of anything sticky at the top of
        # the panes it sits between.
        grab = (box['x'] + box['width'] / 2, box['y'] + 200)
        page.mouse.move(*grab)
        page.mouse.down()
        page.mouse.move(grab[0] + 90, grab[1], steps=8)
        page.mouse.up()
        self.settled()

        widened = page.query_selector('.o_mailpro_conversation_list').bounding_box()['width']
        if widened - before < 40:
            self.fail('dragging the divider 90px moved the list %dpx'
                      % (widened - before))

        # The button on a divider sits inside one pane and never on the line.
        # A circle centred on a 5px divider is half over each neighbour, and
        # neither half is over nothing: on the left the scrollbar the pane
        # runs down its own edge, on the right the first line of the next
        # pane's header. Both are invisible to every other assertion here and
        # both are what the reader sees.
        tops = set()
        for name, inside in (('conversation_list', 'right'), ('odoo_record', 'left')):
            line = page.query_selector('.o_mailpro_split_%s' % name)
            button = line.query_selector('.o_mailpro_split_toggle') if line else None
            if not button or not button.is_visible():
                self.fail('the %s divider carries no fold button' % name)
                continue
            box, strip = button.bounding_box(), line.bounding_box()
            if inside == 'right' and box['x'] < strip['x'] + strip['width']:
                self.fail('the %s button starts %dpx left of its own divider'
                          % (name, strip['x'] + strip['width'] - box['x']))
            if inside == 'left' and box['x'] + box['width'] > strip['x']:
                self.fail('the %s button runs %dpx past its own divider'
                          % (name, box['x'] + box['width'] - strip['x']))
            tops.add(round(box['y']))
        if len(tops) > 1:
            self.fail('the two fold buttons sit at %s, not on one line'
                      % sorted(tops))

        # ...and the pane it sits beside does not run a scrollbar up behind
        # it. The head is a row above a body that scrolls, not a sticky block
        # inside a pane that scrolls as one.
        body = page.query_selector('.o_mailpro_conversation_list_body')
        if not body:
            self.fail('the conversation list lost the body that scrolls under its head')
        elif body.evaluate('el => el.parentElement.scrollHeight'
                           ' > el.parentElement.clientHeight + 1'):
            self.fail('the conversation list scrolls as one pane, so its scrollbar '
                      'runs the full height of the edge its fold button is on')

        fold = page.query_selector('.o_mailpro_split_odoo_record .o_mailpro_split_toggle')
        if not fold:
            self.fail('the record pane cannot be folded away')
            return
        fold.click()
        self.settled()
        record = page.query_selector('.o_mailpro_odoo_record')
        if record and record.is_visible():
            self.fail('the record pane did not fold away')
        # No width to set beside a folded pane, so the separator is no
        # longer a tab stop: the button is the control there.
        handle = page.query_selector('.o_mailpro_split_odoo_record [role="separator"]')
        if not handle:
            self.fail('the folded record divider lost its separator')
        elif handle.get_attribute('tabindex') is not None:
            self.fail('the folded record divider still takes the keyboard')
        # The room the record gave up goes to the mail, not to blank paper
        # beside a column that stopped at its own measure.
        pane = page.query_selector('.o_mailpro_conversation')
        mail = page.query_selector('.o_mailpro_messages')
        if pane and mail:
            gap = pane.bounding_box()['width'] - mail.bounding_box()['width']
            if gap > 40:
                self.fail('with the record folded the mail stops %dpx short of '
                          'its pane' % gap)
        self.shot('inbox-folded.png')

        # Both of those are a preference, not a gesture: they survive the
        # reload or they were never worth storing.
        page.reload(wait_until='domcontentloaded')
        try:
            page.wait_for_selector('.o_mailpro_item', timeout=30000)
        except Exception:
            self.fail('the Inbox did not come back after a reload')
            return
        page.wait_for_timeout(1200)

        record = page.query_selector('.o_mailpro_odoo_record')
        if record and record.is_visible():
            self.fail('the folded record pane came back on reload')
        kept = page.query_selector('.o_mailpro_conversation_list').bounding_box()['width']
        if abs(kept - widened) > 8:
            self.fail('the list width was %dpx before the reload and %dpx after'
                      % (widened, kept))

        # The divider stays drawn with no width to offer, because the button
        # on it is the way back: a folded pane whose control goes with it is
        # a pane you hunt for.
        toggle = page.query_selector('.o_mailpro_split_odoo_record .o_mailpro_split_toggle')
        if not toggle or not toggle.is_visible():
            self.fail('the folded record pane left no button to bring it back')
        else:
            if toggle.get_attribute('aria-expanded') != 'false':
                self.fail('the record is folded but its button still reads expanded')
            if not toggle.query_selector('.fa-chevron-left'):
                self.fail('the folded record\'s button does not point at the room '
                          'it would take back')
            toggle.click()
        divider = page.query_selector('.o_mailpro_split_conversation_list')
        if divider:
            divider.dblclick(position={'x': 2, 'y': 200})
        self.settled()
        if not self.visible('.o_mailpro_odoo_record'):
            self.fail('the record pane did not come back when unfolded')

        # The list folds too, the same way, and the room it leaves goes to the
        # pane that has no width of its own: the Odoo record, not the
        # conversation, which keeps the width its divider was dragged to.
        record_before = page.query_selector('.o_mailpro_odoo_record').bounding_box()['width']
        thread_before = page.query_selector('.o_mailpro_conversation').bounding_box()['width']
        fold = page.query_selector('.o_mailpro_split_conversation_list .o_mailpro_split_toggle')
        if not fold:
            self.fail('the conversation list cannot be folded away')
            return
        fold.click()
        self.settled()
        if not self.until(lambda: not self.visible('.o_mailpro_conversation_list')):
            self.fail('the conversation list did not fold away')
        record_after = page.query_selector('.o_mailpro_odoo_record').bounding_box()['width']
        thread_after = page.query_selector('.o_mailpro_conversation').bounding_box()['width']
        if record_after - record_before < 100:
            self.fail('folding the list gave the record %dpx, not the list\'s width'
                      % (record_after - record_before))
        if thread_after - thread_before > 8:
            self.fail('folding the list stretched the conversation by %dpx instead'
                      % (thread_after - thread_before))
        self.shot('inbox-list-folded.png')

        # Both left panes folded, each from its own control: the mailbox
        # list from the top bar, the conversation list from its divider.
        # That leaves exactly one button floating beside the conversation's
        # header -- the list's own, wearing the list icon -- and the title
        # starts beside it rather than under it. The mailbox list's divider
        # goes with the pane: it has no width to offer and no button to hold.
        page.query_selector('.o_mailpro_pane_toggle_mailbox_list').click()
        self.settled()
        if self.visible('.o_mailpro_mailbox_list'):
            self.fail('the mailbox list did not fold away')
        if page.query_selector('.o_mailpro_split_mailbox_list'):
            self.fail('the folded mailbox list left its divider on the screen')
        floating = page.query_selector_all('.o_mailpro_split_toggle')
        if len(floating) != 2:
            self.fail('%d fold buttons on the dividers, not the conversation '
                      "list's and the record's" % len(floating))
        back = page.query_selector('.o_mailpro_split_conversation_list .o_mailpro_split_toggle')
        title = page.query_selector('.o_mailpro_conversation_title')
        if not back:
            self.fail('the folded conversation list left no button to bring it back')
            return
        if not back.query_selector('.fa-chevron-right'):
            self.fail('the folded list\'s button does not point at the room it '
                      'would take back')
        if title:
            edge = back.bounding_box()['x'] + back.bounding_box()['width']
            if title.bounding_box()['x'] < edge:
                self.fail('the conversation title starts %dpx under the fold button'
                          % (edge - title.bounding_box()['x']))
        mailbox_list_btn = page.query_selector('.o_mailpro_pane_toggle_mailbox_list')
        new_btn = page.query_selector('.o_mailpro_new')
        if not mailbox_list_btn or not new_btn:
            self.fail('folding the mailbox list lost its own button')
        elif mailbox_list_btn.bounding_box()['x'] > new_btn.bounding_box()['x']:
            self.fail('the mailboxes button sits to the right of New Email')
        else:
            self.shot('inbox-two-folded.png')
            mailbox_list_btn.click()
            self.settled()
            if not self.visible('.o_mailpro_mailbox_list'):
                self.fail('the menu button did not bring the mailbox list back')
            page.query_selector(
                '.o_mailpro_split_conversation_list .o_mailpro_split_toggle').click()
            self.settled()
            if not self.visible('.o_mailpro_conversation_list'):
                self.fail('the button did not bring the list back')

    def zoom(self):
        """The record on the whole screen, and the way back out of it.

        Zoom is the one pane state that is not stored, so this one asserts the
        opposite of what `panes` asserts: a reload lands on the Inbox, not on
        the record somebody was reading yesterday.
        """
        page = self.page

        button = page.query_selector('.o_mailpro_odoo_record_zoom')
        if not button:
            # The reload above lands on the list; pick a conversation so the
            # fourth pane has a record to zoom.
            item = page.query_selector('.o_mailpro_item')
            if item:
                item.click()
                page.wait_for_timeout(1200)
            button = page.query_selector('.o_mailpro_odoo_record_zoom')
        if not button:
            self.fail('the record pane has no control to take the screen')
            return

        # One way to make the record bigger. Leaving for the record's own
        # screen is offered once you are on the whole screen, not beside it.
        if page.query_selector('.o_mailpro_odoo_record_open'):
            self.fail('Open sits next to Expand in the record pane')

        # It is an icon, the same quiet round one the pane toggles wear --
        # the label it used to carry is the tooltip now.
        if not button.query_selector('.fa-expand'):
            self.fail('Expand is not the expand arrows')
        if button.inner_text().strip():
            self.fail('the Expand button still carries a text label')
        if not button.get_attribute('aria-label'):
            self.fail('the icon-only Expand button has no accessible name')

        button.click()
        self.settled()

        for selector, name in (('.o_mailpro_conversation_list', 'the conversation list'),
                               ('.o_mailpro_conversation', 'the conversation'),
                               ('.o_mailpro_mailbox_list', 'the mailbox list'),
                               ('.o_mailpro_split_conversation_list', 'a divider')):
            pane = page.query_selector(selector)
            if pane and pane.is_visible():
                self.fail(f'{name} is still on screen while the record is zoomed')

        open_link = page.query_selector('.o_mailpro_odoo_record_open')
        if not open_link:
            self.fail('the zoomed record has no way to its own screen')
        elif not open_link.query_selector('.fa-external-link'):
            self.fail('the way to the record\'s own screen wears no external arrow')

        if not page.query_selector('.o_mailpro_odoo_record_zoom .fa-compress'):
            self.fail('the zoomed record offers no way back to the pane')

        record = page.query_selector('.o_mailpro_odoo_record')
        panes = page.query_selector('.o_mailpro_panes')
        if not record or not record.is_visible():
            self.fail('the record pane went away when it was zoomed')
            return

        # It slides over the other panes rather than replacing them, which is
        # a thing about where it ends up: an overlay over the whole pane row,
        # left edge on the row's own left edge. A record that merely grew to
        # 90% of the row cannot have slid over anything.
        row, seat = panes.bounding_box(), record.bounding_box()
        share = seat['width'] / row['width']
        if share < 0.99:
            self.fail('the zoomed record takes %d%% of the screen' % (share * 100))
        if abs(seat['x'] - row['x']) > 1:
            self.fail('the zoomed record starts %dpx into the pane row'
                      % (seat['x'] - row['x']))

        # Covered, not gone: the panes underneath keep the widths the reader
        # dragged, so the way back reveals the screen instead of rebuilding
        # it. `is_visible()` above already read them as off screen.
        listing = page.query_selector('.o_mailpro_conversation_list')
        if listing and listing.bounding_box() and listing.bounding_box()['width'] < 100:
            self.fail('the conversation list lost its width while the record was zoomed')
        self.shot('inbox-zoom.png')

        page.query_selector('.o_mailpro_odoo_record_zoom').click()
        self.settled()
        for selector, name in (('.o_mailpro_conversation_list', 'the conversation list'),
                               ('.o_mailpro_conversation', 'the conversation')):
            pane = page.query_selector(selector)
            if not pane or not pane.is_visible():
                self.fail(f'{name} did not come back when the zoom was closed')

        # A reading mode, not a preference: the reload lands on the Inbox.
        page.query_selector('.o_mailpro_odoo_record_zoom').click()
        self.settled()
        page.reload(wait_until='domcontentloaded')
        try:
            page.wait_for_selector('.o_mailpro_item', timeout=30000)
        except Exception:
            self.fail('the Inbox did not come back after a reload')
            return
        page.wait_for_timeout(1200)
        pane = page.query_selector('.o_mailpro_conversation_list')
        if not pane or not pane.is_visible():
            self.fail('the reload came back zoomed on the record')

    def read_state(self):
        """Read and unread, and the correction reaching the database.

        Three things a Python test cannot see. That opening a conversation
        marks it read without anybody clicking anything, that the read-state
        button puts a visible dot back on the row the reader is looking at
        rather than reshuffling the list under them, and that both of those
        are a column in the database afterwards and not a class on a div.
        """
        action = dict(module_menu_actions(self.call)).get('Inbox')
        if not action:
            self.fail('there is no Inbox menu')
            return

        page = self.page
        page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
        try:
            page.wait_for_selector('.o_mailpro_item', timeout=30000)
        except Exception:
            self.fail('the Inbox did not render for the read-state check')
            return
        page.wait_for_timeout(1500)

        def unread_in_db():
            return self.call('mail.message', 'search_count',
                             [('x_is_read', '=', False)])

        active = page.query_selector('.o_mailpro_item_active')
        if not active:
            self.fail('no conversation is open to read')
            return
        if active.evaluate('el => el.classList.contains("o_mailpro_item_unread")'):
            self.fail('the conversation that is open still reads as unread')

        button = page.query_selector('.o_mailpro_read_toggle')
        if not button:
            self.fail('an open conversation offers no way to mark it unread')
            return
        if button.get_attribute('title') != 'Mark unread':
            self.fail('the read-state button does not offer to mark a read '
                      'conversation unread')
        before = unread_in_db()
        button.click()
        page.wait_for_timeout(1500)
        active = page.query_selector('.o_mailpro_item_active')
        if not active:
            self.fail('marking unread lost the conversation the reader had open')
            return
        if not active.evaluate('el => el.classList.contains("o_mailpro_item_unread")'):
            self.fail('marking unread left the row reading as read')
        # The class is not the point: the reader has to see it. A dot in the
        # gutter, because the row they marked is also the open one, and one
        # font weight of difference on a filled row is invisible.
        head = page.query_selector('.o_mailpro_group_head_active')
        if not head or not head.query_selector('.o_mailpro_unread_dot'):
            self.fail('the row marked unread shows no unread dot')
        after = unread_in_db()
        if after <= before:
            self.fail('marking unread wrote nothing to the database')
        self.shot('inbox-unread.png')

        # The same button is the way back, and it says so. A button whose
        # second click does nothing is the bug this replaced.
        button = page.query_selector('.o_mailpro_read_toggle')
        if not button or button.get_attribute('title') != 'Mark read':
            self.fail('the read-state button does not offer to read an unread '
                      'conversation again')
            return
        button.click()
        page.wait_for_timeout(1500)
        active = page.query_selector('.o_mailpro_item_active')
        if active and active.evaluate(
                'el => el.classList.contains("o_mailpro_item_unread")'):
            self.fail('marking it read again left the row reading as unread')
        if unread_in_db() != before:
            self.fail('marking it read again did not clear it in the database')

        # Right-click on a row opens the row menu, the way Outlook does, and
        # Mark unread from it reaches the database without opening anything.
        head = page.query_selector('.o_mailpro_group_head_active')
        if not head:
            self.fail('no open row to right-click')
            return
        head.click(button='right')
        try:
            item = page.wait_for_selector(
                '.o-dropdown-item:has-text("Mark unread")', timeout=5000)
        except Exception:
            self.fail('right-clicking a row opens no menu with Mark unread')
            return
        item.click()
        page.wait_for_timeout(1500)
        if unread_in_db() <= before:
            self.fail('Mark unread from the row menu wrote nothing to the database')
        self.shot('inbox-row-menu.png')
        self.error_free('Inbox read state')

    # -- The Email Provider level (#508) --------------------------------------

    PROVIDER_FIELDS = ['provider', 'client_id', 'client_secret_encrypted', 'tenant_id',
                       'registration']

    def level(self):
        """The rows on the Email Provider level that is open now."""
        self.page.wait_for_selector('.o_form_view .o_mailpro_rows .o_mailpro_row', timeout=30000)
        self.page.wait_for_timeout(800)
        return [r for r in self.page.query_selector_all('.o_form_view .o_mailpro_rows .o_mailpro_row')
                if r.is_visible()]

    def level_bare(self, where):
        """A level is its title and its rows: no top-bar buttons, no pills."""
        page = self.page
        for selector, what in (('.o_form_view .o_form_statusbar button', 'a header button'),
                               ('.o_form_view .o_field_widget[name=status] .badge', 'a status pill'),
                               ('.o_form_button_save:visible', 'a save icon'),
                               ('.o_control_panel .o_form_button_create:visible', 'a New button')):
            if page.query_selector(selector):
                self.fail(f'{where} shows {what}')

    def open_provider_row(self):
        rows = self.open_card()
        provider = next((r for r in rows if r.get_attribute('data-key') == 'provider'), None)
        if not provider:
            self.fail('the card has no Email Provider row')
            return False
        self.click_row(provider)
        return True

    def pick_provider(self, label):
        """Pick `label` in the Provider pop-up of the level that is open,
        the way a person does, and wait for the rows to follow."""
        page = self.page
        field = '.o_form_view .o_mailpro_row[data-key=provider] .o_field_widget[name=provider]'
        select = page.query_selector(f'{field} select')
        if select:
            select.select_option(label=label)
        else:
            page.click(f'{field} input, {field} .o_select_menu_toggler, {field}')
            page.click(f'.o_select_menu_item:has-text("{label}"), '
                       f'.dropdown-item:has-text("{label}")')
        page.wait_for_timeout(1500)

    def provider_level_own_app(self):
        """The seed's own Azure app (#369), working: a row named after the
        level it opens, Your Azure App, shows the end of its client id and
        no red, because a working own app is not a fault. That
        level shows the Azure values with Sign In as a row, and the move to
        Mail Pro's app as an ordinary action row. A sign-in that ran out is
        red: the level leads with Sign-In Expired and Sign In under it, and
        the Your Azure App row carries the count."""
        page = self.page
        if not self.open_provider_row():
            return
        level = self.level()
        rows = {r['key']: r for r in map(self.read_row, level)}
        self.shot('provider-level-own-app.png')
        app = rows.get('app', {})
        if (app.get('label'), app.get('line'), app.get('chevron')) != (
                'Your Azure App', '', True) or app.get('count'):
            self.fail(f'a working own app reads {app}; a plain "Your Azure App" row, no red')
        if not app.get('value', '').startswith('Client ID \u2026'):
            self.fail(f'Your Azure App reads {app.get("value")!r}, not its client id\'s end')
        text = page.inner_text('.o_form_view')
        for gone in ('Application (client) ID', 'Directory (tenant) ID', 'Pantalytics app',
                     'deprecated', 'Sign in through', 'Client Secret'):
            if gone in text:
                self.fail(f'the Email Provider level shows "{gone}"')
        self.level_bare('the own-app level')
        self.click_row(next(r for r in level if r.get_attribute('data-key') == 'app'))
        try:
            page.wait_for_selector('.o_form_view .o_mailpro_azure', timeout=30000)
        except Exception:
            self.fail('Your Azure App does not open its Azure values: '
                      + (self.dialog_in_the_way() or page.url))
            return
        page.wait_for_timeout(800)
        self.shot('provider-level-azure.png')
        title = ' '.join(page.inner_text('.o_form_view .oe_title').split()) \
            if page.query_selector('.o_form_view .oe_title') else ''
        if title != 'Your Azure App':
            self.fail(f'the row says "Your Azure App" and the level it opens is "{title}"')
        for name in ('client_id', 'client_secret', 'tenant_id', 'redirect_uri'):
            if not page.query_selector(f'.o_form_view .o_field_widget[name={name}]'):
                self.fail(f'the own Azure app level has no {name}')

        def reason_and_fix():
            group = page.query_selector('.o_form_view .o_mailpro_azure_reason')
            if not group or not group.is_visible():
                return None, []
            visible = [r for r in group.query_selector_all('.o_mailpro_row') if r.is_visible()]
            first = visible[0] if visible else None
            reason = ' '.join(first.inner_text().split()) if first \
                and 'o_mailpro_row_danger' in (first.get_attribute('class') or '') else None
            return reason, [' '.join(r.inner_text().split()) for r in visible[1:]]

        reason, fix = reason_and_fix()
        if reason or fix:
            self.fail(f'a working own Azure app leads with {reason!r} {fix}; nothing broke')
        if page.query_selector('.o_form_view .o_mailpro_row_danger:visible'):
            self.fail('a working own Azure app shows a red row')
        actions = [' '.join(a.inner_text().split()) for a in
                   page.query_selector_all('.o_form_view .o_mailpro_row_action') if a.is_visible()]
        if actions != ['Sign In with Microsoft', "Use Mail Pro's Microsoft App"]:
            self.fail(f'the own Azure app level offers {actions}')
        if self.sheet_buttons():
            self.fail(f'the own Azure app level has a button {self.sheet_buttons()}; '
                      'an action is a row')
        if page.query_selector('.o_form_view .o_mailpro_rows [role=listitem][href], '
                               '.o_form_view .o_mailpro_rows button[role=listitem]'):
            self.fail('an interactive row is announced as a list item')
        self.level_bare('the own Azure app level')

        # Broken: every sign-in through the own app ran out.
        token_fields = ['refresh_token_encrypted', 'access_token_encrypted', 'token_expiry']
        own = self.call('pan.mail.account', 'search_read',
                        [('provider', '=', 'outlook'), ('registration', '=', 'own')],
                        fields=token_fields)
        if not own:
            return
        try:
            self.call('pan.mail.account', 'write', [a['id'] for a in own],
                      {'refresh_token_encrypted': False, 'access_token_encrypted': False})
            page.reload(wait_until='domcontentloaded')
            page.wait_for_selector('.o_form_view .o_mailpro_azure', timeout=30000)
            page.wait_for_timeout(1000)
            self.shot('provider-level-azure-broken.png')
            reason, fix = reason_and_fix()
            if reason != 'Sign-In Expired' or fix != ['Sign In with Microsoft']:
                self.fail(f'an own app whose sign-in ran out leads with {reason!r} {fix}, '
                          'not "Sign-In Expired" and Sign In under it')
            provider_rows = self.call('pan.mail.provider', 'search_read',
                                      [('provider', '=', 'outlook')], fields=['level_rows'])
            # Your Azure App while another sign-in still works, Sign In
            # Again when none does: either way the level is red.
            counted = [row for group in json.loads(
                (provider_rows or [{}])[0].get('level_rows') or '{}').get('groups', [])
                for row in group.get('rows', []) if row.get('count')]
            if not counted:
                self.fail('an own app whose sign-in ran out leaves the Email Provider '
                          'level without a red count')
            actions = [' '.join(a.inner_text().split()) for a in
                       page.query_selector_all('.o_form_view .o_mailpro_row_action')
                       if a.is_visible()]
            if actions.count('Sign In with Microsoft') != 1:
                self.fail(f'the broken own app level offers Sign In twice: {actions}')
        finally:
            for account in own:
                self.call('pan.mail.account', 'write', [account['id']],
                          {name: account[name] for name in token_fields})

    def provider_level_choice(self):
        """Nothing signed in: the level is "Email Provider" and three rows,
        each with a tile and a chevron. Microsoft 365 starts the sign-in
        (stood in for at the network), Google Workspace opens its own
        level, Other opens the IMAP account form. A sign-in started there
        ends back on the card."""
        page = self.page
        rows = self.call('pan.mail.provider', 'search_read', [], fields=self.PROVIDER_FIELDS)
        link = self.call('pan.mail.license', 'search', [])
        self.call('pan.mail.license', 'write', link, {'key_encrypted': 'ui-check'})
        self.call('pan.mail.provider', 'unlink', [r['id'] for r in rows])
        accounts = self.call('pan.mail.account', 'search_read', [],
                             fields=['refresh_token_encrypted'], context={'active_test': False})
        self.call('pan.mail.account', 'write', [a['id'] for a in accounts],
                  {'refresh_token_encrypted': False})
        def google(route):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(route.request.url).query)
            state = (query.get('state') or [''])[0]
            route.fulfill(status=302, headers={
                'Location': f'{self.base}/google_oauth/callback?state={urllib.parse.quote(state)}'})

        try:
            # Mailboxes exist, so nobody signed in is something that broke.
            card = {r['key']: r for r in self.card()}
            self.shot('settings-no-provider.png')
            if (card.get('provider', {}).get('count'), card.get('provider', {}).get('line')) \
                    != ('1', ''):
                self.fail(f'with mailboxes and nobody signed in the provider row reads '
                          f'{card.get("provider")}')
            if not self.open_provider_row():
                return
            # Mailboxes and sign-ins on Microsoft 365: that provider's Sign In
            # Again, not three tiles that would move them all elsewhere.
            level = [self.read_row(r) for r in self.level()]
            self.shot('provider-level-sign-in-again.png')
            title = ' '.join(page.inner_text('.o_form_view .oe_title').split())
            if title != 'Microsoft 365' or [(r['key'], r['label'], r['count']) for r in level] \
                    != [('sign_in', 'Sign In Again', '1')]:
                self.fail(f'nobody signed in to a provider in use: "{title}", {level}')
            # A provider nothing uses yet is a choice again.
            made = self.call('pan.mail.provider', 'search', [])
            self.call('pan.mail.provider', 'write', made, {'provider': 'gmail'})
            self.open_provider_row()
            level = self.level()
            self.shot('provider-level-choice.png')
            if len(made) != 1 or not page.url.rstrip('/').endswith(f'/{made[0]}'):
                self.fail(f'the provider row opened {page.url}, not the one saved row {made}')
            title = ' '.join(page.inner_text('.o_form_view .oe_title').split())
            if title != 'Email Provider':
                self.fail(f'the level with nothing signed in is titled "{title}"')
            crumb = ' '.join(page.inner_text('.o_breadcrumb').split())
            if not crumb.startswith('Settings') or not crumb.endswith('Email Provider'):
                self.fail(f'the breadcrumb reads "{crumb}", not Settings / Email Provider')
            # The Mail Pro canvas, V6: the Provider as a pop-up in its row,
            # Google's own app, then its sign-in (greyed until the app is
            # there).
            choice = [self.read_row(r) for r in level]
            if [r['key'] for r in choice] != ['provider', 'app', 'sign_in']:
                self.fail(f'the level with nothing signed in reads {choice}')
            if not page.query_selector(
                    '.o_form_view .o_mailpro_row[data-key=provider] .o_field_widget[name=provider]'):
                self.fail('the Provider row is not a pop-up')
            labels = {r['key']: r['label'] for r in choice}
            if labels.get('sign_in') != 'Sign In with Google':
                self.fail(f'the Google sign-in row reads {labels.get("sign_in")}')
            self.level_bare('the choice level')

            # IMAP / SMTP, picked in the pop-up: Sign In, then the
            # account form.
            self.pick_provider('IMAP / SMTP')
            level = [r for r in self.level() if r.get_attribute('data-key') == 'sign_in']
            self.shot('provider-level-imap-choice.png')
            if not level:
                self.fail('picking IMAP / SMTP offers no Sign In')
            else:
                self.click_row(level[0])
                try:
                    page.wait_for_selector('.o_form_view .o_field_widget[name=imap_host]',
                                           timeout=30000)
                except Exception:
                    self.fail('Sign In on IMAP / SMTP does not open the IMAP account form: '
                              + (self.dialog_in_the_way() or page.url))
                self.shot('provider-level-imap.png')
            self.call('pan.mail.provider', 'write', made, {'provider': 'gmail'})

            # Google Workspace: its own level (the app row), then Sign In
            # with Google.
            self.open_provider_row()
            self.click_row(next(r for r in self.level() if r.get_attribute('data-key') == 'app'))
            page.wait_for_selector('.o_form_view .o_mailpro_google', timeout=30000)
            page.wait_for_timeout(800)
            self.shot('provider-level-google.png')
            title = ' '.join(page.inner_text('.o_form_view .oe_title').split())
            if title != 'Google Workspace':
                self.fail(f'the Google level is titled "{title}"')
            text = page.inner_text('.o_form_view')
            for wanted in ('Client ID', 'Client Secret', 'Redirect URI'):
                if wanted not in text:
                    self.fail(f'the Google level does not show "{wanted}"')
            for name in ('client_id', 'client_secret'):
                # Empty inputs have no border here: without an example they
                # read as empty rows, and nobody typed in them (15 Dec).
                if not page.get_attribute(
                        f'.o_form_view .o_field_widget[name={name}] input', 'placeholder'):
                    self.fail(f'{name} shows no example, so it does not look like a field')
            if 'Create in Google Cloud' in text:
                self.fail('the Google level still shows "Create in Google Cloud"')
            guide = page.query_selector(
                '.o_form_view a.o_mailpro_help[aria-label="How to create a Google app"]')
            if not guide or guide.get_attribute('target') != '_blank' \
                    or 'knowledge/article/128' not in (guide.get_attribute('href') or ''):
                self.fail('Client ID has no (?) opening the guide in a new tab')
            if self.sheet_buttons():
                self.fail(f'the Google level has a button {self.sheet_buttons()}; '
                          'Sign In is a row')
            if page.query_selector('.o_form_view .o_required_modifier, .o_form_view .o_field_invalid'):
                self.fail('a fresh Google level shows a field as required')
            if page.query_selector('.o_form_view .o_mailpro_rows [role=listitem][href]'):
                self.fail('an interactive row on the Google level is announced as a list item')
            actions = [' '.join(a.inner_text().split()) for a in
                       page.query_selector_all('.o_form_view .o_mailpro_row_action') if a.is_visible()]
            if actions != ['Sign In with Google']:
                self.fail(f'the Google level offers {actions}, expected "Sign In with Google"')
                return
            page.fill('.o_form_view .o_field_widget[name=client_id] input',
                      '000000000001-test.apps.googleusercontent.com')
            page.fill('.o_form_view .o_field_widget[name=client_secret] input', 'ui-check-secret')
            page.route('**/accounts.google.com/**', google)
            try:
                page.click('.o_form_view .o_mailpro_provider_sign_in')
                page.wait_for_selector('#o_mailpro_oauth_back', timeout=30000)
                back = page.get_attribute('#o_mailpro_oauth_back', 'href') or ''
                if not back.endswith('/odoo/settings#pan_mail_pro'):
                    self.fail(f'a sign-in from the Google level goes back to {back}, not the card')
                else:
                    page.click('#o_mailpro_oauth_back')
                    page.wait_for_selector(self.CARD_ROW, timeout=30000)
            except Exception:
                self.fail(f'Sign In with Google did not come back to the card; on {page.url}')
            finally:
                page.unroute('**/accounts.google.com/**')
        finally:
            for account in accounts:
                self.call('pan.mail.account', 'write', [account['id']],
                          {'refresh_token_encrypted': account['refresh_token_encrypted']})
            self.call('pan.mail.provider', 'unlink', self.call('pan.mail.provider', 'search', []))
            for row in rows:
                self.call('pan.mail.provider', 'create',
                          {name: row[name] for name in self.PROVIDER_FIELDS})
            self.call('pan.mail.license', 'write', link, {'key_encrypted': 'ui-check'})

    def provider_level_signed_in(self):
        """Signed in: the provider's name as the title, then what is the
        company's: Provider (it opens the reader's own Signed In As),
        Internal Domains, and on Mail Pro's own Microsoft app no app row.
        Who is signed in and their own mailbox are My Preferences', the
        notification mailbox the mailbox's own switch. Disconnect in red,
        alone, behind a confirm that says it is everybody's sign-in."""
        page = self.page
        rows = self.call('pan.mail.provider', 'search_read', [], fields=self.PROVIDER_FIELDS)
        link = self.call('pan.mail.license', 'search', [])
        self.call('pan.mail.license', 'write', link, {'key_encrypted': 'ui-check'})
        accounts = self.call('pan.mail.account', 'search_read', [('provider', '=', 'outlook')],
                             fields=['refresh_token_encrypted', 'access_token_encrypted',
                                     'token_expiry'],
                             context={'active_test': False})
        self.call('pan.mail.provider', 'unlink', [r['id'] for r in rows])
        self.call('pan.mail.provider', 'create', {
            'provider': 'outlook', 'registration': 'pantalytics',
            'pantalytics_client_id': 'ui-check'})
        try:
            card = {r['key']: r for r in self.card()}
            if card['provider']['value'] != 'Microsoft 365' or card['provider']['count']:
                self.fail(f'signed in, the provider row reads {card["provider"]}')
            self.open_provider_row()
            level = self.level()
            self.shot('provider-level-signed-in.png')
            title = ' '.join(page.inner_text('.o_form_view .oe_title').split())
            if title != 'Microsoft 365':
                self.fail(f'the signed-in level is titled "{title}"')
            groups = page.query_selector_all('.o_form_view .o_mailpro_rows_group')
            keys = [[r.get_attribute('data-key') for r in g.query_selector_all('.o_mailpro_row')]
                    for g in groups]
            # The Mail Pro canvas, V8: Provider as a fact, the reader's own
            # Signed In As, Internal Domains; Disconnect alone.
            if keys != [['provider_name', 'signed_in_as', 'domains'], ['disconnect']]:
                self.fail(f'the signed-in level groups its rows as {keys}')
                return
            read = {r['key']: r for r in map(self.read_row, level)}
            if read['provider_name']['value'] != 'Microsoft 365' \
                    or read['provider_name']['chevron']:
                self.fail(f'the Provider row reads {read["provider_name"]}')
            text = page.inner_text('.o_form_view')
            for gone in ('My Mailbox', 'Notification Mailbox'):
                if gone in text:
                    self.fail(f'the Email Provider level still shows "{gone}"')
            if page.query_selector('.o_form_view .o_mailpro_rows_footer'):
                self.fail('the Email Provider level still carries a footer')
            disconnect = level[-1]
            if 'text-danger' not in (disconnect.get_attribute('class') or ''):
                self.fail('Disconnect is not red')
            self.level_bare('the signed-in level')
            if '\u2014' in text:
                self.fail('the level carries an em dash')

            # Signed In As opens the reader's own sign-in, one level down: a
            # page in the level's breadcrumb, never a dialog.
            self.click_row(level[1])
            page.wait_for_timeout(1500)
            if page.query_selector('.modal .o_mailpro_rows'):
                self.fail('Signed In As opens as a dialog')
            keys = [r.get_attribute('data-key') for r in
                    page.query_selector_all('.o_form_view .o_mailpro_rows .o_mailpro_row')
                    if r.is_visible()]
            # Signed In is a fact, hidden while the account has no date (the
            # seeded sign-ins were made, not signed in).
            if [k for k in keys if k != 'connected_date'] != ['address', 'provider', 'disconnect']:
                self.fail(f'Signed In As does not open the reader\'s sign-in: {keys}')
            self.shot('provider-level-my-sign-in.png')

            # Disconnect, behind a confirm that names the consequence.
            self.open_provider_row()
            self.click_row(self.level()[-1])
            try:
                page.wait_for_selector('.modal:visible', timeout=10000)
            except Exception:
                self.fail('Disconnect runs without asking first')
                return
            sentence = ' '.join(page.inner_text('.modal .modal-body').split())
            if sentence != ('Every sign-in with Microsoft 365 is removed, for everybody. '
                            'Mail stops until someone signs in again.'):
                self.fail(f'the Disconnect confirm reads "{sentence}"')
            self.shot('provider-disconnect-confirm.png')
            if not page.query_selector('.modal .modal-footer button.btn-danger'):
                self.fail('the Disconnect confirm is not a red button')
            page.click('.modal .modal-footer button.btn-danger')
            page.wait_for_timeout(2500)
            left = self.call('pan.mail.account', 'search_count',
                             [('provider', '=', 'outlook'),
                              ('refresh_token_encrypted', '!=', False)],
                             context={'active_test': False})
            if left:
                self.fail(f'after Disconnect {left} Microsoft sign-in(s) are still there')
            # The screen reloads itself; the old rows must not read a record
            # of the form that went with it ("Component is destroyed").
            if page.query_selector('.o_error_dialog, .o_dialog_error'):
                self.fail('Disconnect ends in an error dialog')
        finally:
            for account in accounts:
                self.call('pan.mail.account', 'write', [account['id']], {
                    name: account[name] for name in
                    ('refresh_token_encrypted', 'access_token_encrypted', 'token_expiry')})
            self.call('pan.mail.provider', 'unlink', self.call('pan.mail.provider', 'search', []))
            for old in rows:
                self.call('pan.mail.provider', 'create',
                          {name: old[name] for name in self.PROVIDER_FIELDS})
            self.call('pan.mail.license', 'write', link, {'key_encrypted': 'ui-check'})

    def notification_mailbox_forms(self):
        """A personal mailbox carrying the system email (#387): the
        Mailboxes list offers no way to create a shared mailbox at Microsoft
        (#417), the mailbox keeps its Sync page, and on the form (#420) the
        personal mailbox names its owner read-only while a shared one lets
        it be picked."""
        page = self.page
        mailboxes = self.call('pan.mail.mailbox', 'search_read', [],
                              fields=['email', 'is_notification_mailbox', 'provider_type'])
        carrier = next((m for m in mailboxes if m['is_notification_mailbox']), None)
        shared = next((m for m in mailboxes if m['provider_type'] == 'shared'
                       and not m['is_notification_mailbox']), None)
        if not carrier or carrier['provider_type'] != 'personal' or not shared:
            self.fail(f'the seed has no personal notification mailbox and shared one: {mailboxes}')
            return
        action = dict(module_menu_actions(self.call)).get('Mailboxes')
        page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
        page.wait_for_selector('.o_list_view', timeout=30000)
        page.wait_for_timeout(1200)
        if page.query_selector('a.o_mailpro_create_shared, .o_mailpro_show_me'):
            self.fail('the Mailboxes list still offers "Create a shared mailbox" (#417)')
        self.form_text(f'{self.base}/odoo/action-{action}/{carrier["id"]}')
        if not page.query_selector('.o_form_view .o_mailpro_row[data-key="sync"]'):
            self.fail('the notification mailbox has no way to its Sync page')
        owner = ('.o_form_view .o_mailpro_row[data-key="owner_pick"] '
                 '.o_field_widget[name="owner_user_id"]')

        def owner_level():
            page.click('.o_form_view .o_mailpro_row[data-key="owner"]')
            page.wait_for_selector(owner, timeout=30000)
            page.wait_for_timeout(600)

        owner_level()
        if not page.query_selector(owner):
            self.fail('the personal mailbox does not show its owner')
        elif page.query_selector(f'{owner} input'):
            self.fail('the personal mailbox lets its owner be picked')
        self.form_text(f'{self.base}/odoo/action-{action}/{shared["id"]}')
        owner_level()
        if not page.query_selector(f'{owner} input'):
            self.fail('the shared mailbox does not let its owner be picked')
        self.shot('mailbox-notification-sync.png')

    def breadcrumb_back_to_mail_pro(self):
        """A level opened from the Mail Pro card says Settings in its
        breadcrumb, and that crumb lands on the Mail Pro tab, not on the
        first app of Settings."""
        page = self.page
        if not self.open_provider_row():
            return
        self.level()
        crumb = page.query_selector('.o_breadcrumb .breadcrumb-item:not(.active) a, '
                                    '.o_breadcrumb .breadcrumb-item a')
        if not crumb:
            self.fail('the Email Provider level has no breadcrumb back')
            return
        if ' '.join(crumb.inner_text().split()) != 'Settings':
            self.fail(f'the crumb back from Email Provider reads "{crumb.inner_text()}"')
        crumb.click()
        try:
            page.wait_for_selector('.app_settings_block[data-key=pan_mail_pro]', timeout=30000)
            page.wait_for_selector(self.CARD_ROW, timeout=30000)
        except Exception:
            shown = page.eval_on_selector_all('.app_settings_block',
                                              'els => els.map(e => e.dataset.key)')
            self.fail(f'the Settings crumb lands on {shown}, not on Mail Pro')
            return
        page.wait_for_timeout(600)
        self.shot('breadcrumb-back-settings.png')

    def no_empty_fact_rows(self):
        """A fact without a value is not drawn: no row on the account page,
        the Email Provider level or a mailbox page reads a label and then
        nothing."""
        page = self.page
        empties = """() => [...document.querySelectorAll('.o_form_view .o_mailpro_rows .o_mailpro_row')]
            .filter(r => r.offsetParent && r.tagName === 'DIV'
                    && !r.classList.contains('o_mailpro_row_danger')
                    && !r.classList.contains('o_mailpro_row_setting')
                    && !r.querySelector('.o_field_widget, .o_mailpro_row_value, .o_mailpro_row_count, .o_mailpro_row_check'))
            .map(r => r.dataset.key)"""
        rows = self.open_card()
        account = next((r for r in rows if r.get_attribute('data-key') == 'account'), None)
        if account:
            self.click_row(account)
            try:
                page.wait_for_selector(self.ACCOUNT_PAGE_ROW, timeout=30000)
                page.wait_for_timeout(800)
                crumbs = ' '.join(page.inner_text('.o_breadcrumb').split())
                if not crumbs.endswith('Pantalytics Account'):
                    self.fail(f'the account page is called {crumbs!r} in its breadcrumb')
                found = page.evaluate(empties)
                if found:
                    self.fail(f'the account page draws fact rows with no value: {found}')
            except Exception as e:
                self.fail(f'the account page did not open for the empty-row check: {e}')
        if self.open_provider_row():
            self.level()
            found = page.evaluate(empties)
            if found:
                self.fail(f'the Email Provider level draws fact rows with no value: {found}')

    def domain_suggestion(self):
        """The domains row (on the Email Provider level) reports; the
        Internal domains list it opens offers
        what can be read off the database, one button beside New, only while
        the list is empty, and never the Odoo host (#382)."""
        page = self.page
        was = self.call('pan.mail.domain', 'get_domains')
        company = self.call('res.company', 'search_read', [], fields=['email'], limit=1)[0]
        self.call('res.company', 'write', [company['id']],
                  {'email': 'info@ui-check-db.odoo.com'})
        self.call('pan.mail.domain', 'unlink', self.call('pan.mail.domain', 'search', []))
        try:
            # The row is the Email Provider level's since the card has three.
            self.open_provider_row()
            rows = self.level()
            self.rows_only_report(rows, 'with no internal domains')
            domains = next((r for r in rows if r.get_attribute('data-key') == 'domains'), None)
            if not domains:
                self.fail('with no internal domains the Email Provider level hides the domains row')
                return
            if 'example.com' in domains.inner_text():
                self.fail('the domains row still names a domain to add on the level')
            self.click_row(domains)
            page.wait_for_selector('.o_list_view', timeout=30000)
            page.wait_for_timeout(1200)
            self.shot('domains-empty.png')
            add = page.query_selector('button.o_mailpro_add_suggested')
            if not add or not add.is_visible():
                self.fail('the empty Internal domains list offers no suggested domains')
                return
            label = ' '.join(add.inner_text().split())
            if 'example.com' not in label:
                self.fail(f'the suggestion reads "{label}", without the mailboxes\' domain')
            if 'odoo.com' in label:
                self.fail(f'the suggestion offers the Odoo host: "{label}"')
            add.click()
            page.wait_for_timeout(1500)
            if 'example.com' not in self.call('pan.mail.domain', 'get_domains'):
                self.fail('Add on the Internal domains list added nothing')
            if page.query_selector('button.o_mailpro_add_suggested'):
                self.fail('the suggestion stays on a list that is no longer empty')
            self.error_free('the Internal domains list')
        finally:
            self.call('pan.mail.domain', 'unlink', self.call('pan.mail.domain', 'search', []))
            self.call('pan.mail.domain', 'create', [{'name': name} for name in was])
            self.call('res.company', 'write', [company['id']], {'email': company['email']})

    # -- Status by absence ----------------------------------------------------

    def mailbox_status(self):
        """A working mailbox offers nothing, a stopped one explains itself.

        The form used to carry Sync Now and Send test email in its header on
        every mailbox, and its one status counter read `last_sync_date` under
        the label "Last synced" -- the fetch cursor, which on a quiet mailbox
        stands still for weeks while every run completes. So the screen could
        not tell the reader it was fine, and had two buttons where the answer
        belonged.

        Both halves are the check, and the Inbox half is counted rather than
        merely found: absence is the whole interface, so a mark that is always
        drawn would pass a test that only looks for one.
        """
        action = dict(module_menu_actions(self.call)).get('Mailboxes')
        inbox = dict(module_menu_actions(self.call)).get('Inbox')
        if not action:
            self.fail('there is no Mailboxes menu')
            return
        rows = self.call('pan.mail.mailbox', 'search_read',
                         [('is_notification_mailbox', '=', False)],
                         fields=['email', 'state', 'last_check_date'], limit=1)
        if not rows:
            self.fail('the seed has no mailbox to inspect')
            return
        mailbox_id, was = rows[0]['id'], rows[0]['state']
        url = f'{self.base}/odoo/action-{action}/{mailbox_id}'

        def marks():
            """How many mailboxes the Inbox is currently marking."""
            if not inbox:
                return None
            page = self.page
            page.goto(f'{self.base}/odoo/action-{inbox}', wait_until='domcontentloaded')
            try:
                page.wait_for_selector('.o_mailpro_inbox', timeout=30000)
            except Exception:
                self.fail('the Inbox did not render for the status check')
                return None
            page.wait_for_timeout(2500)
            return len(page.query_selector_all('.o_mailpro_mailbox_alert'))

        try:
            # Healthy: a run finished a moment ago and nothing is wrong.
            self.call('pan.mail.mailbox', 'write', [mailbox_id],
                      {'state': 'active', 'error_message': False,
                       'sync_failure_count': 0,
                       'last_check_date': datetime.datetime.now(
                           datetime.UTC).strftime('%Y-%m-%d %H:%M:%S')})
            quiet = marks()
            text = self.form_text(url)
            self.shot('mailbox-healthy.png')
            # One status, said once, on the Sync row: On, and no count.
            sync_row = self.page.query_selector('.o_form_view .o_mailpro_row[data-key="sync"]')
            if not sync_row or 'On' not in sync_row.inner_text():
                self.fail('a mailbox that ran a moment ago does not say On on its Sync row: '
                          + (sync_row.inner_text() if sync_row else 'no row'))
            elif sync_row.query_selector('.o_mailpro_row_count'):
                self.fail('a working mailbox counts something on its Sync row')
            if self.page.query_selector('.o_form_view .o_form_statusbar button'):
                self.fail('the mailbox page has a header button')
            if self.page.query_selector('.o_form_view .o_mailpro_row_count:visible'):
                self.fail('a working mailbox shows a red count on a row')
            for gone in ('Sync Now', 'Send test email', 'Try again', 'Check Now',
                         'Sign In as This Address', 'Sign in as this address'):
                if gone in text:
                    self.fail(f'the mailbox page still offers "{gone}"')
            if self.page.query_selector('.o_form_view .o_mailpro_row_problem:visible'):
                self.fail('a working mailbox shows a problem on a row')
            if not self.page.query_selector('.o_form_view .o-mail-Chatter, .o_form_view .o-mail-ChatterContainer, .o-mail-Form-chatter'):
                self.fail('the mailbox page has no chatter beside it')

            # One page (#420): no tabs, no setup steps.
            self.shot('mailbox-form.png')
            if self.page.query_selector('.o_form_view .o_notebook'):
                self.fail('the mailbox form still has tabs')
            if self.page.query_selector('.o_form_view .o_mailpro_step'):
                self.fail('the mailbox form still draws setup steps')
            if 'Last synced' in text:
                self.fail('the form still labels the fetch cursor "Last synced"')

            # One way to say a thing: no line under a label, no footer, no
            # explaining sentence, Advanced written once.
            if self.page.query_selector('.o_form_view .o_mailpro_row_line, '
                                        '.o_form_view .o_mailpro_rows_footer'):
                self.fail('the mailbox page still draws a line or a footer under its rows')
            if len(self.page.query_selector_all('.o_form_view .o_mailpro_advanced')) != 1:
                self.fail('Advanced is not written exactly once on the mailbox page')
            if self.page.query_selector('.o_form_view .o_mailpro_join'):
                self.fail('the mailbox page still joins hand-built rows to the widget')
            self.rows_only_report(
                [r for r in self.page.query_selector_all('.o_form_view .o_mailpro_row')
                 if r.is_visible() and not r.query_selector('.o_field_widget')],
                'the mailbox page')
            colours = self.page.evaluate('''() => {
                const label = document.querySelector(
                    '.o_form_view .o_mailpro_row_destructive .o_mailpro_row_label');
                return label ? getComputedStyle(label).color : null; }''')
            if colours and colours.replace(' ', '') not in ('rgb(217,48,37)', 'rgb(255,122,107)'):
                self.fail(f'Archive is not the one red: {colours}')

            # Owner and the Mail Log open their level; the Mail Log page is
            # named the same as its row and shows no raw markup.
            self.page.click('.o_form_view .o_mailpro_row[data-key="owner"]')
            self.page.wait_for_selector('.o_form_view.o_mailpro_mailbox_owner', timeout=30000)
            self.page.wait_for_timeout(800)
            self.shot('mailbox-owner.png')
            if self.page.query_selector('.o_form_view .o_form_statusbar button, '
                                        '.o_form_view header button'):
                self.fail('the Owner level has a header button')
            if not self.visible('.o_form_view .o_mailpro_row[data-key="owner_pick"] '
                                '.o_field_widget[name="owner_user_id"]'):
                self.fail('the Owner level does not draw the owner in its row')
            if 'Unnamed' in self.page.inner_text('.o_form_view'):
                self.fail('the Owner level reads "Unnamed": the field it draws was read '
                          'without its display name')
            self.error_free('the Owner level')
            self.form_text(url)
            self.page.evaluate('''() => document.querySelector(
                '.o_form_view .o_mailpro_advanced')?.setAttribute('open', '')''')
            self.page.click('.o_form_view .o_mailpro_row[data-key="access"]')
            self.page.wait_for_selector('.o_form_view.o_mailpro_mailbox_access', timeout=30000)
            self.page.wait_for_timeout(800)
            self.shot('mailbox-access.png')
            if self.page.query_selector('.o_form_view header button, '
                                        '.o_form_view .o_form_statusbar button'):
                self.fail('the Access level has a header button')
            self.error_free('the Access level')
            self.form_text(url)
            self.page.click('.o_form_view .o_mailpro_row[data-key="mail_log"]')
            self.page.wait_for_selector('.o_list_view, .o_view_nocontent', timeout=30000)
            self.page.wait_for_timeout(800)
            self.shot('mailbox-mail-log.png')
            crumbs = ' '.join(self.page.inner_text('.o_breadcrumb').split()) \
                if self.page.query_selector('.o_breadcrumb') else ''
            if not crumbs.endswith('Mail Log'):
                self.fail(f'the Mail Log row opens a page called {crumbs!r}')
            body = self.page.inner_text('.o_action_manager')
            if '<p' in body or '</p>' in body:
                self.fail('the Mail Log page shows its help as raw markup')
            self.form_text(url)

            # Routing is a row of the mailbox page, whatever the level.
            if 'Routing' not in text or self.visible(
                    '.o_form_view .o_mailpro_row[data-key="routing"] .o_field_widget[name="alias_id"]') is False:
                self.fail('the mailbox page has no Routing row to pick a team')

            # The Sync page: the same record, settings, the switch and runs.
            self.page.click('.o_form_view .o_mailpro_row[data-key="sync"]')
            self.page.wait_for_selector('.o_form_view.o_mailpro_mailbox_sync', timeout=30000)
            self.page.wait_for_timeout(1000)
            self.shot('mailbox-sync-page.png')
            sync_text = self.page.inner_text('.o_form_view')
            for word in ('Sync Level', 'Import From', 'Last Run', 'Runs', 'Run Now'):
                if word not in sync_text:
                    self.fail(f'the Sync page has no "{word}"')
            crumbs = self.page.inner_text('.o_breadcrumb') if self.page.query_selector('.o_breadcrumb') else ''
            if 'Sync' not in crumbs:
                self.fail(f'the Sync page is not a level of its own in the breadcrumb: {crumbs!r}')
            self.page.click('.o_form_view .o_mailpro_row[data-key="runs"]')
            self.page.wait_for_selector('.o_list_view', timeout=30000)
            self.page.wait_for_timeout(800)
            self.shot('mailbox-runs.png')
            if self.page.query_selector('.o_list_view .o_data_row .badge.text-bg-success, '
                                        '.o_list_view .o_data_row .text-bg-success'):
                self.fail('the Runs list draws a green pill')
            row = self.page.query_selector('.o_list_view .o_data_row')
            if row:
                row.click()
                self.page.wait_for_selector('.o_form_view.o_mailpro_run_form', timeout=30000)
                self.page.wait_for_timeout(800)
                self.shot('mailbox-run.png')
                run_text = self.page.inner_text('.o_form_view')
                for word in ('Run', 'Took', 'Read', 'Linked'):
                    if word not in run_text:
                        self.fail(f'the run page has no "{word}" row')
            self.error_free('the mailbox, its Sync page and its runs')

            # Stale: the heartbeat is old enough that nobody is reading this
            # mailbox, with no error recorded anywhere. The Sync row counts
            # it in red, and the list counts the mailbox.
            self.call('pan.mail.mailbox', 'write', [mailbox_id],
                      {'last_check_date': '2020-01-01 00:00:00'})
            self.form_text(url)
            self.shot('mailbox-stale.png')
            problem = self.page.query_selector(
                '.o_form_view .o_mailpro_row[data-key="sync"] .o_mailpro_row_count')
            if not problem or not problem.is_visible():
                self.fail('the Sync row of a mailbox that stopped being read shows no count')
            self.page.click('.o_form_view .o_mailpro_row[data-key="sync"]')
            self.page.wait_for_selector('.o_form_view.o_mailpro_mailbox_sync', timeout=30000)
            self.page.wait_for_timeout(800)
            # One way to say broken: a red reason of one to three words on
            # the level, the fix as rows under it, no sentence.
            reason = self.page.query_selector('.o_form_view .o_mailpro_row[data-key="reason"]')
            words = ' '.join(reason.inner_text().split()) if reason else ''
            if not words or len(words.split()) > 3 or 'o_mailpro_row_danger' not in (
                    reason.get_attribute('class') or ''):
                self.fail('the Sync page of a mailbox that stopped being read gives no '
                          f'red reason of one to three words: {words!r}')
            elif reason.evaluate('el => el.tagName.toLowerCase()') != 'div':
                self.fail('the red reason on the Sync page is a button; it opens nothing')
            self.sync_fix('a mailbox that stopped being read', 'run_now', 'Run Now')
            self.shot('mailbox-stale-sync.png')

            # Broken with a provider's error: the reason in plain words, never
            # the exception, and the fix that answers that reason.
            self.call('pan.mail.mailbox', 'write', [mailbox_id], {
                'error_message': 'GraphAPIError: 403 ErrorAccessDenied: Access is denied. '
                                 'Check credentials and try again.',
                'sync_failure_count': 3,
                'last_check_date': datetime.datetime.now(
                    datetime.UTC).strftime('%Y-%m-%d %H:%M:%S')})
            self.form_text(url)
            self.page.click('.o_form_view .o_mailpro_row[data-key="sync"]')
            self.page.wait_for_selector('.o_form_view.o_mailpro_mailbox_sync', timeout=30000)
            self.page.wait_for_timeout(800)
            self.shot('mailbox-error-sync.png')
            reason = self.page.query_selector('.o_form_view .o_mailpro_row[data-key="reason"]')
            words = ' '.join(reason.inner_text().split()) if reason else ''
            if words != 'Access Denied':
                self.fail(f'a sync refused with 403 gives the reason {words!r}, '
                          'not "Access Denied"')
            if 'GraphAPIError' in self.page.inner_text('.o_form_view') or 'ErrorAccessDenied' \
                    in self.page.inner_text('.o_form_view'):
                self.fail('the Sync page shows the raw exception')
            self.sync_fix('a sync refused with 403', 'check_access', 'Check Access')
            self.call('pan.mail.mailbox', 'write', [mailbox_id],
                      {'error_message': False, 'sync_failure_count': 0,
                       'last_check_date': '2020-01-01 00:00:00'})
            self.page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
            self.page.wait_for_selector('.o_list_view', timeout=30000)
            self.page.wait_for_timeout(800)
            if not self.page.query_selector('.o_list_view .o_mailpro_count_cell .badge'):
                self.fail('the Mailboxes list does not count the mailbox that stopped')
            cell = self.page.query_selector(
                '.o_list_view .o_data_row td[name=sync_onoff]')
            words = []

            def not_running():
                words[:] = self.page.eval_on_selector_all(
                    '.o_list_view .o_data_row td[name=sync_onoff]',
                    'els => els.map(e => e.innerText.trim())')
                return 'Not Running' in words

            if cell and not self.until(not_running):
                self.fail(f'the Sync column of the Mailboxes list reads {words}; the '
                          'mailbox that stopped says no state word')

            loud = marks()
            if quiet is not None and loud is not None:
                if loud != quiet + 1:
                    self.fail(
                        f'the Inbox marked {quiet} mailbox(es) while this one was '
                        f'healthy and {loud} once it stopped, expected one more')
                self.shot('inbox-mailbox-stale.png')
        finally:
            self.call('pan.mail.mailbox', 'write', [mailbox_id],
                      {'state': was, 'last_check_date': False})

    def sync_fix(self, where, key, label):
        """Directly under the red reason on the Sync page: one fix row, in
        the link colour, and that action nowhere else on the page."""
        rows = [r for r in self.page.query_selector_all('.o_form_view .o_mailpro_row')
                if r.is_visible()]
        keys = [r.get_attribute('data-key') for r in rows]
        if 'reason' not in keys:
            return
        after = rows[keys.index('reason') + 1] if keys.index('reason') + 1 < len(rows) else None
        read = self.read_row(after) if after else {}
        if (read.get('key'), read.get('label')) != (key, label) or \
                'o_mailpro_row_action' not in (after.get_attribute('class') or ''):
            self.fail(f'on the Sync page of {where} the row under the reason is {read}, '
                      f'not "{label}" in the link colour')
        if keys.count(key) != 1:
            self.fail(f'the Sync page of {where} offers "{label}" {keys.count(key)} times')

    # -- The connect banner ---------------------------------------------------

    def connect_banner(self):
        """It reaches the people who have to act, and nobody else.

        Both halves are the check. The banner lives inside `web.WebClient`
        rather than in an action, so a wrong xpath takes the whole client down
        and no server-side check can see it -- and one shown to somebody who is
        already connected is a bar on every screen that teaches people to stop
        reading bars. The seed connects admin, so admin must not see it; a
        colleague who has not signed in must.
        """
        self.page.goto(f'{self.base}/odoo/settings', wait_until='domcontentloaded')
        self.page.wait_for_selector('.o_main_navbar', timeout=60000)
        self.page.wait_for_timeout(1200)
        self.error_free('the webclient')
        if self.page.query_selector('.o_mailpro_connect_banner'):
            self.fail('the connect banner is shown to a user who is already connected')

        login = 'ui-unconnected@example.com'
        found = self.call('res.users', 'search', [('login', '=', login)])
        if not found:
            self.call('res.users', 'create', {
                'name': 'Not Connected Yet', 'login': login, 'password': login,
                self.groups_field(): [(6, 0, self.call(
                    'ir.model.data', 'check_object_reference', 'base', 'group_user')[1:])],
            })

        page = self.browser.new_context(
            viewport={'width': WIDE, 'height': 1100}).new_page()
        try:
            page.goto(f'{self.base}/web/login', wait_until='domcontentloaded')
            page.fill('input[name=login]', login)
            page.fill('input[name=password]', login)
            page.click('button[type=submit]')
            page.wait_for_selector('.o_main_navbar', timeout=60000)
            # On a screen with Odoo's navbar. Where a login lands depends on
            # the menu order, and the Inbox hides that navbar for a bar of
            # its own (which borrows the class), so the measurement is taken
            # on Discuss, which every series has.
            page.goto(f'{self.base}/odoo/discuss', wait_until='domcontentloaded')
            page.wait_for_selector('nav.o_main_navbar', timeout=60000)
            page.wait_for_timeout(1500)
            banner = page.query_selector('.o_mailpro_connect_banner')
            if not banner:
                self.fail('a user who has not connected a mailbox is never asked to')
                return
            if self.out:
                page.screenshot(path=os.path.join(self.out, 'connect-banner.png'))
            box = banner.bounding_box()
            navbar = page.query_selector('nav.o_main_navbar').bounding_box()
            if box['y'] < navbar['y'] + navbar['height'] - 1:
                self.fail('the connect banner covers the navbar instead of sitting under it')
            content = page.query_selector('.o_action_manager, .o_content').bounding_box()
            if content['y'] < box['y'] + box['height'] - 1:
                self.fail('the connect banner floats over the page instead of pushing it down')
            if not banner.query_selector('a[href="/mail_pro/connect"]'):
                self.fail('the connect banner has no way into the consent screen')
            self.banner_survives_enterprise(page)

            banner.query_selector('.o_mailpro_connect_close').click()
            page.wait_for_timeout(400)
            if page.query_selector('.o_mailpro_connect_banner'):
                self.fail('dismissing the connect banner does not hide it')
        finally:
            page.context.close()

    def banner_survives_enterprise(self, page):
        """The banner must not be reachable only through `WebClient.components`.

        Enterprise mounts `WebClientEnterprise`, whose class body copies
        `WebClient.components` at definition time -- before this module is
        loaded. A component this module adds to that dict is therefore absent
        from the class that is actually mounted, Owl cannot resolve the tag,
        and the webclient does not mount at all: a white screen on every
        Enterprise database, with nothing in the server log (#85).

        CI runs the community image, so the banner above is drawn either way.
        What tells the two apart is where it came from, and that is readable
        here: the banner rendered *and* nothing of ours is in that snapshot.
        """
        keys = page.evaluate(
            "() => { const m = odoo.loader.modules.get('@web/webclient/webclient');"
            " return m ? Object.keys(m.WebClient.components) : null; }")
        if keys is None:
            self.fail('cannot read WebClient.components — the check below proves nothing')
        elif any(key.startswith('MailPro') for key in keys):
            self.fail('the connect banner is registered in WebClient.components, '
                      'which Enterprise has already snapshotted — it will white-screen there')

    # Every visible line of text under `root` (the Inbox unless said
    # otherwise), with the colour it is drawn in and the colour it actually
    # sits on: the background of the nearest ancestor that paints one,
    # translucent layers composited on the way up. Returns the lines below
    # `min` contrast, worst first.
    LOW_CONTRAST_JS = """([min, rootSelector]) => {
        const rgba = (value) => {
            const m = value.match(/rgba?\\(([^)]+)\\)/);
            if (!m) return null;
            const p = m[1].split(',').map(Number);
            return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
        };
        const over = (top, under) => ({
            r: top.r * top.a + under.r * (1 - top.a),
            g: top.g * top.a + under.g * (1 - top.a),
            b: top.b * top.a + under.b * (1 - top.a), a: 1});
        const backdrop = (el) => {
            const layers = [];
            for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
                const bg = rgba(getComputedStyle(node).backgroundColor);
                if (bg && bg.a > 0) {
                    layers.push(bg);
                    if (bg.a >= 1) break;
                }
            }
            let colour = {r: 255, g: 255, b: 255, a: 1};
            for (const layer of layers.reverse()) colour = over(layer, colour);
            return colour;
        };
        const lum = (c) => {
            const ch = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
            return 0.2126 * ch(c.r) + 0.7152 * ch(c.g) + 0.0722 * ch(c.b);
        };
        const ratio = (a, b) => {
            const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
            return (hi + 0.05) / (lo + 0.05);
        };
        const root = document.querySelector(rootSelector || '.o_mailpro_inbox');
        if (!root) return [{text: 'nothing to check', cls: rootSelector, ratio: 0}];
        const low = [];
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        const seen = new Set();
        for (let text = walker.nextNode(); text; text = walker.nextNode()) {
            const el = text.parentElement;
            if (!text.textContent.trim() || seen.has(el)) continue;
            seen.add(el);
            const style = getComputedStyle(el);
            const box = el.getBoundingClientRect();
            if (!box.width || !box.height || style.visibility !== 'visible'
                || el.closest('[aria-hidden="true"], .o_mailpro_skeleton, :disabled')) continue;
            const ink = rgba(style.color);
            if (!ink) continue;
            const ground = backdrop(el);
            const value = ratio(over(ink, ground), ground);
            if (value < min) {
                low.push({text: text.textContent.trim().slice(0, 40),
                          cls: (el.className || el.tagName).toString().slice(0, 60),
                          ratio: Math.round(value * 100) / 100});
            }
        }
        return low.sort((a, b) => a.ratio - b.ratio);
    }"""

    def dark_mode(self):
        """The Inbox in Odoo's dark mode: dark panes, and text you can read.

        Odoo builds a second stylesheet for dark mode, and every colour this
        module paints has to come from the palette that follows it. A literal
        stays light: white panes around a dark Odoo record, and the record's
        values in #001d21 on a dark sheet, which is what a customer saw.

        Dark mode is Enterprise. The community image CI runs gets it from
        `tools/ci_addons/pan_mail_pro_ci_dark`, so the first assertion is
        that the dark bundle actually loaded: without it everything below
        would pass by looking at the light screen.
        """
        action = dict(module_menu_actions(self.call)).get('Inbox')
        if not action:
            return
        context = self.browser.new_context(viewport={'width': WIDE, 'height': 1100})
        host = urllib.parse.urlparse(self.base).hostname
        context.add_cookies([{'name': 'color_scheme', 'value': 'dark',
                              'domain': host, 'path': '/'}])
        page = context.new_page()
        try:
            login(page, self.base)
            page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
            page.wait_for_selector('.o_mailpro_inbox .o_mailpro_item', timeout=30000)
            page.wait_for_selector('.o_mailpro_odoo_record .o_form_view', timeout=30000)
            page.wait_for_timeout(2000)
            if self.out:
                page.screenshot(path=os.path.join(self.out, 'inbox-dark.png'))

            scheme = page.evaluate("() => getComputedStyle(document.documentElement)"
                                   ".getPropertyValue('--o-webclient-color-scheme').trim()")
            if scheme != 'dark':
                self.fail(f'the dark bundle did not load (color scheme {scheme!r}): '
                          'the dark-mode checks below prove nothing')
                return

            # Every pane, and the record's head, paints a dark background.
            for selector in ('.o_mailpro_inbox', '.o_mailpro_mailbox_list',
                             '.o_mailpro_conversation_list', '.o_mailpro_conversation',
                             '.o_mailpro_odoo_record_head', '.o_mailpro_odoo_record'):
                colour = page.evaluate(
                    """(sel) => { const el = document.querySelector(sel);
                       if (!el) return null;
                       for (let n = el; n; n = n.parentElement) {
                           const bg = getComputedStyle(n).backgroundColor;
                           const p = (bg.match(/[\\d.]+/g) || []).map(Number);
                           if (p.length && (p.length < 4 || p[3] > 0)) return p.slice(0, 3);
                       }
                       return null; }""", selector)
                if colour is None:
                    self.fail(f'dark mode: {selector} is not on the screen')
                elif sum(colour) / 3 > 96:
                    self.fail(f'dark mode: {selector} is painted rgb{tuple(colour)}, '
                              'a light colour that does not follow the scheme')

            # 3:1, WCAG's floor for anything on screen. The palette's own
            # muted grey clears 4.5; a colour with no dark side lands near 1.
            low = page.evaluate(self.LOW_CONTRAST_JS, [3, '.o_mailpro_inbox'])
            if low:
                lines = '; '.join(f"{item['text']!r} ({item['cls']}) {item['ratio']}:1"
                                  for item in low[:8])
                self.fail(f'dark mode: {len(low)} line(s) of text below 3:1 -- {lines}')
        finally:
            context.close()

    def form_text(self, url):
        self.page.goto(url, wait_until='domcontentloaded')
        self.page.wait_for_selector('.o_form_view', timeout=30000)
        self.page.wait_for_timeout(1200)
        return self.page.inner_text('.o_form_view')

    def check_followers(self, page):
        """Who Odoo notifies about the record, from the end of the tab strip.

        The button is ours; the list it opens is the chatter's own, so Follow
        and Unfollow have to move the count on the button the way they move
        the chatter's. The seeded record may already count the admin among
        its followers (whoever creates a record follows it), so the check
        starts from whichever of the two the list offers and ends where it
        began.
        """
        button = page.query_selector('.o_mailpro_followers')
        if not button or not button.is_visible():
            self.fail('the tab strip offers no Followers button')
            return
        if 'follow' not in button.inner_text().lower():
            self.fail('the followers button does not say what it opens: %r'
                      % button.inner_text())

        def count():
            el = page.query_selector('.o_mailpro_followers .o_mailpro_tab_count')
            return int(el.inner_text().strip()) if el else 0

        def open_list():
            page.query_selector('.o_mailpro_followers').click()
            page.wait_for_timeout(600)
            menu = page.query_selector('.o-mail-Followers-dropdown')
            return menu if menu and menu.is_visible() else None

        before = count()
        menu = open_list()
        if not menu:
            self.fail('the Followers button opened no list')
            return
        if not page.query_selector('.o-mail-Followers-dropdown a:has-text("Add Followers")'):
            self.fail('the follower list offers no Add Followers to an admin')
        following = bool(menu.query_selector('.o-mail-FollowerList-unfollowBtn'))
        first = '.o-mail-FollowerList-unfollowBtn' if following else '.o-mail-FollowerList-followBtn'
        second = '.o-mail-FollowerList-followBtn' if following else '.o-mail-FollowerList-unfollowBtn'
        step = -1 if following else 1
        self.shot('inbox-followers.png')
        if not menu.query_selector(first):
            # 18's follower list has no Follow or Unfollow in it: that toggle
            # is a button of the chatter's own there, and the Inbox has no
            # chatter. The list is still the list (docs/plans/multi-version.md
            # names the gap); the round trip is 19's and 20's.
            if not menu.query_selector('.o-mail-Follower'):
                self.fail('the follower list names no follower')
            page.keyboard.press('Escape')
            return
        menu.query_selector(first).click()
        page.wait_for_timeout(900)
        if count() != before + step:
            self.fail('%s left the followers count at %d, expected %d'
                      % ('Unfollow' if following else 'Follow', count(), before + step))
        label = page.query_selector('.o_mailpro_followers').inner_text().lower()
        if ('following' in label) == following:
            self.fail('the button still reads %r after %s'
                      % (label, 'Unfollow' if following else 'Follow'))
        # Leave the record the way it was found.
        menu = open_list()
        if not menu or not menu.query_selector(second):
            self.fail('the follower list offers no way back after %s'
                      % ('Unfollow' if following else 'Follow'))
            page.keyboard.press('Escape')
            return
        menu.query_selector(second).click()
        page.wait_for_timeout(900)
        if count() != before:
            self.fail('the followers count is %d after a round trip, expected %d'
                      % (count(), before))

    def unlinking(self):
        """Only the contact, with the follower list open -- and back.

        The unlink row is the way to say "this belongs on no record", and it
        moves the conversation to its contact. With the follower list open,
        because that is the render that crashed: the Followers button read
        the record's thread after linking had emptied the record, and the
        screen was an error dialog. Then back onto the lead through step two.

        After `linking()`, on purpose: mail on a contact is one conversation
        however many threads it holds, so unlinking onto a contact that still
        carries a fallback mail merges the two, and linking back takes both.
        By now the suggestion has moved that mail onto the lead, and the
        contact is empty. The Inbox is reopened so it starts on the lead
        thread the way every other check does.
        """
        page = self.page
        action = dict(module_menu_actions(self.call)).get('Inbox')
        page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
        try:
            page.wait_for_selector('.o_mailpro_chip_button', timeout=30000)
        except Exception:
            self.fail('the Inbox did not open on a linked conversation to unlink')
            return
        page.wait_for_timeout(1500)
        chips = ' '.join(el.inner_text() for el in page.query_selector_all('.o_mailpro_chip_button'))
        if 'Asafdichtingen' not in chips:
            self.fail('the Inbox opened on %r, not on the lead thread' % chips)
            return
        button = page.query_selector('.o_mailpro_followers')
        if not button:
            self.fail('no Followers button to open before unlinking')
            return
        button.click()
        page.wait_for_timeout(600)
        if not page.query_selector('.o-mail-Followers-dropdown'):
            self.fail('the follower list does not open before unlinking')
            return
        page.click('.o_mailpro_relink_toggle')
        unlink = self.until(lambda: page.query_selector(
            '.o_mailpro_link_dialog .o_mailpro_link_row_unlink'))
        if not unlink:
            self.fail('a conversation on a lead offers no way back to the contact')
            page.keyboard.press('Escape')
            return
        if 'Vandermolen' not in unlink.inner_text():
            self.fail('the unlink row does not name the contact: %r' % unlink.inner_text())
        unlink.click()
        # The chips follow one request; wait for them rather than for a clock.
        try:
            page.wait_for_function(
                "() => [...document.querySelectorAll('.o_mailpro_chip_button')]"
                ".some(el => el.innerText.includes('Vandermolen'))", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(500)
        self.error_free('unlinking with the follower list open')
        if page.query_selector('.o_mailpro_link_dialog') or page.query_selector(ODOO_PICKER):
            self.fail('the unlink row opened step two instead of answering both steps')
            return
        chips = ' '.join(el.inner_text() for el in page.query_selector_all('.o_mailpro_chip_button'))
        if 'Vandermolen' not in chips or 'Asafdichtingen' in chips:
            self.fail('after unlinking the conversation is linked to %r' % chips)
            return
        self.shot('inbox-unlinked-to-contact.png')

        # Back: Lead is the top row under the contact, and the facet leaves
        # the customer's one lead as the only row in step two.
        page.click('.o_mailpro_relink_toggle')
        row = self.until(lambda: page.query_selector(
            '.o_mailpro_link_dialog .o_mailpro_link_row:has-text("Lead")'))
        if not row:
            self.fail('step one offers no Lead to link back to')
            page.keyboard.press('Escape')
            return
        row.click()
        try:
            page.wait_for_selector(ODOO_PICKER + ' .o_data_row', timeout=15000)
        except Exception:
            self.fail('step two opened without the customer\'s lead')
            return
        page.click(ODOO_PICKER + ' .o_data_row')
        page.wait_for_timeout(2500)
        self.error_free('linking back to the lead')
        chips = ' '.join(el.inner_text() for el in page.query_selector_all('.o_mailpro_chip_button'))
        if 'Asafdichtingen' not in chips:
            self.fail('after linking back the conversation is linked to %r' % chips)

    def check_files_tab(self, page):
        """The Files tab is Odoo's own attachment list, or it is a copy.

        The card, the viewer behind a click and the uploader are what people
        already know from the chatter; a row of links of our own looked fine
        and could do none of the three. So the assertion is on Odoo's own
        class names -- the moment this screen grows a file list of its own,
        this check is what says so.
        """
        # 19 and 20 draw an AttachmentContainer; 18 a card, or an image
        # straight on the list when the file is one.
        card = self.until(lambda: page.query_selector(
            '.o_mailpro_files :is(.o-mail-AttachmentContainer, .o-mail-AttachmentCard, '
            '.o-mail-AttachmentImage)'))
        if not card:
            self.fail("the Files tab draws no attachment card")
            return
        self.shot('inbox-files.png')
        card.click()
        try:
            page.wait_for_selector('.o-FileViewer', timeout=10000)
        except Exception:
            self.fail('a file in the Files tab opens no viewer')
        else:
            close = page.query_selector('.o-FileViewer [aria-label="Close"]')
            if close:
                close.click()
            else:
                page.keyboard.press('Escape')
            page.wait_for_timeout(400)
        # Attaching a file is half of what the chatter's file list is for.
        if not page.query_selector('.o_mailpro_files input[type="file"]'):
            self.fail('the Files tab has no way to attach a file')

    # -- Help improve Mail Pro: what reaches the wire is wireframe -----------

    # Everything the seed puts on the Inbox screen. None of it may reach the
    # sink: not in a replay chunk, not in an event, not in an attribute.
    SEEDED = (
        'Asafdichtingen', 'Vandermolen', 'bart@vandermolen.example',
        'Offerte revisie', 'levertijd', 'Storing aan de pers', 'Keersluis',
        'inkoop@keersluis.example', 'Nieuwe aanvraag afdichtingen',
        'asafdichting.png',
    )

    def improve(self):
        """Help improve Mail Pro switched on, and the recording read back.

        The promise on the settings page is that a recording carries no word,
        no field and no attribute of the screen. A Python test cannot see what
        rrweb serialises, so this points the Inbox at a sink on this machine,
        opens a conversation, switches a tab, and reads every byte posthog-js
        sent: replay chunks, events, the lot. A seeded subject or address in
        any of it is the failure this check exists for. It also asserts the
        SDK fetched nothing (the recorder is in the bundle) and that the
        person is the server's `u:` pseudonym.

        Then it throws an error on the page whose message *is* a seeded
        address and subject, and reads the `$exception` back: the error has
        to arrive (that is how a broken Inbox is seen from here) and the
        message has to arrive scrubbed, which only a real posthog-js running
        our `before_send` can prove.
        """
        sink = start_sink()
        link = self.call('pan.mail.license', 'search', [])
        if not link:
            self.fail('no Pantalytics link row to switch Help improve Mail Pro on')
            return
        self.call('pan.mail.license', 'write', link, {
            'improve': True, 'improve_host': sink.host,
            'improve_token': 'phc_ui_check', 'replay_sample': 1.0,
        })
        self.settings_improve()
        # Its own browser context, looking like a person's browser: the SDK
        # drops every event from a bot, and "HeadlessChrome" in the user
        # agent, `navigator.webdriver`, and "HeadlessChrome" among the client
        # hint brands (`navigator.userAgentData`, which the headless shell CI
        # runs still reports under a rewritten user agent) each mark one. The
        # product keeps that filter, which is right; the check has to get
        # past all three.
        context = self.browser.new_context(
            viewport={'width': WIDE, 'height': 1100},
            user_agent='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36')
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', { get: () => false });"
            "Object.defineProperty(navigator, 'userAgentData', { get: () => undefined });")
        page = context.new_page()
        # Everything the page says, printed when the step fails: the SDK
        # logs why it stays quiet, and a runner has no other way to tell us.
        console = []
        page.on('console', lambda m: console.append(f'{m.type}: {m.text[:300]}'))
        page.on('pageerror', lambda e: console.append(f'pageerror: {str(e)[:300]}'))
        page.on('requestfailed', lambda r: console.append(f'requestfailed: {r.url[:200]} {r.failure}'))
        try:
            login(page, self.base)
            action = dict(module_menu_actions(self.call)).get('Inbox')
            # A full page load: the config rides in session_info.
            page.goto(f'{self.base}/odoo/action-{action}', wait_until='domcontentloaded')
            page.wait_for_selector('.o_mailpro_inbox', timeout=30000)
            page.wait_for_timeout(2000)
            items = page.query_selector_all('.o_mailpro_item')
            if items:
                items[0].click()
                page.wait_for_timeout(1500)
            tab = page.query_selector('.o_mailpro_tab:has-text("Files")')
            if tab:
                tab.click()
                page.wait_for_timeout(800)
            # Replay is batched; give it long enough to flush more than once.
            for _ in range(25):
                page.wait_for_timeout(1000)
                if sink.saw('/s/') and sink.saw('/e/', 'inbox_opened'):
                    break
            if self.out:
                page.screenshot(path=os.path.join(self.out, 'inbox-improve.png'), full_page=True)
            dialog = page.query_selector('.o_error_dialog, .o_dialog_error')
            if dialog:
                # The technical details name the line; the dialog's own text
                # names nothing.
                details = dialog.query_selector('a:has-text("technical details"), button:has-text("technical details")')
                if details:
                    details.click()
                    page.wait_for_timeout(300)
                text = ' '.join(dialog.inner_text().split())
                cause = text[text.find('Caused by'):][:400] if 'Caused by' in text else ''
                self.fail('the Inbox with Help improve Mail Pro on opened an error dialog: %r %s'
                          % (text[:300], cause))
            # Now break something on purpose, with the seeded secrets in the
            # message. Odoo's error service shows its dialog for it, which is
            # right and why this comes after the dialog assertion above.
            page.evaluate("""([address, subject]) => {
                const error = new Error(`Could not open "${subject}" from ${address}`);
                window.dispatchEvent(new ErrorEvent('error', {
                    error, message: error.message, filename: 'ui_check.js', lineno: 1, colno: 1,
                }));
            }""", [self.SEEDED[2], self.SEEDED[3]])
            for _ in range(10):
                page.wait_for_timeout(1000)
                if sink.saw('/e/', '$exception'):
                    break
            if not sink.saw('/e/', '$exception'):
                self.fail('an error thrown on the Inbox never reached the sink as $exception')

            if not sink.saw('/e/', 'inbox_opened'):
                self.fail('inbox_opened never reached the sink '
                          f'(got {sorted({p for p, _ in sink.received})})')
                state = page.evaluate("""() => {
                    const s = odoo.loader.modules.get('@web/session');
                    const ph = window.posthog;
                    return {
                        config: s && s.session && s.session.pan_mail_improve,
                        posthog: typeof ph, loaded: !!(ph && ph.__loaded),
                        host: ph && ph.config && ph.config.api_host,
                        ua: navigator.userAgent, webdriver: navigator.webdriver,
                        ready: document.readyState,
                    };
                }""")
                print(f'    state: {state}')
                for line in console[-40:]:
                    print(f'    console {line}')
            if not sink.saw('/s/'):
                self.fail('no replay chunk reached the sink in 25s')
            if not sink.saw('/e/', 'conversation_opened') and items:
                self.fail('opening a conversation sent no conversation_opened')
            wire = '\n'.join(text for _, text in sink.received)
            # The positive control: the recording holds a serialised DOM with
            # its text turned to stars (class names too, every attribute is
            # masked), so a clean read below means masked, not empty or
            # undecoded.
            if '"tagName"' not in wire or wire.count('*') < 1000:
                self.fail('the replay carries no masked DOM, so nothing below proves masking')
            if '<snapshot not decoded' in wire:
                self.fail('a replay snapshot could not be decoded, so it was not read')
            for secret in self.SEEDED:
                if secret in wire:
                    self.fail(f'"{secret}" reached the wire: the masking does not hold')
            if '"distinct_id":"u:' not in wire.replace(' ', ''):
                self.fail('the person on the wire is not the server\'s u: pseudonym')
            if 'admin' in wire.lower().replace('/odoo/', ''):
                # The login of the user driving this check must not travel.
                self.fail('the login reached the wire')
            if sink.fetched:
                self.fail(f'posthog-js fetched {sink.fetched}: nothing may be loaded '
                          'from the host, the recorder is in the bundle')
        finally:
            context.close()
            self.call('pan.mail.license', 'write', link, {
                'improve': False, 'improve_host': False, 'improve_token': False,
                'replay_sample': 0.0,
            })
            sink.stop()

    # -- My Preferences → Mail Pro -------------------------------------------

    def preferences(self):
        """The sync ladder where the person whose mail it is can reach it.

        It is the mailbox's own `sync_level` on a second screen, and that
        screen is a dialog no Python test renders: a field that lands outside
        its group, a slider that draws no stops, or a save that writes
        nothing are all invisible to the suite. The save is the half that
        cannot be faked -- `pan.mail.mailbox` is write-only to mailbox
        managers, and this user is not one, so an inverse that forgot its
        `sudo()` fails exactly here.

        A user of its own: the seeded admin already holds the one Microsoft
        account a user may have, and their own address is the notification
        mailbox, which is the workspace's. Last of all the checks, so nothing
        earlier sees the extra user or the extra mailbox.
        """
        login = 'ui-personal@example.com'
        found = self.call('res.users', 'search', [('login', '=', login)])
        if found:
            uid = found[0]
        else:
            uid = self.call('res.users', 'create', {
                'name': 'Personal Mailbox', 'login': login, 'password': login,
                'email': login,
                self.groups_field(): [(6, 0, self.call(
                    'ir.model.data', 'check_object_reference', 'base', 'group_user')[1:])],
            })
            self.call('pan.mail.account', 'create', {
                'user_id': uid, 'provider': 'outlook', 'email': login,
                'refresh_token': 'demo', 'access_token': 'demo'})
        found = self.call('pan.mail.mailbox', 'search', [('email', '=', login)])
        mailbox = found[0] if found else self.call('pan.mail.mailbox', 'create', {
            'email': login, 'provider': 'outlook', 'owner_user_id': uid})
        self.call('pan.mail.mailbox', 'write', [mailbox], {'sync_level': 'replies'})

        page = self.browser.new_context(
            viewport={'width': WIDE, 'height': 1100}).new_page()
        try:
            page.goto(f'{self.base}/web/login', wait_until='domcontentloaded')
            page.fill('input[name=login]', login)
            page.fill('input[name=password]', login)
            page.click('button[type=submit]')
            page.wait_for_selector('.o_main_navbar', timeout=60000)
            # The user menu is drawn before it listens (Owl 3 on 20 mounts
            # the navbar's dropdowns a beat after the bar): a click that
            # opened nothing is clicked again.
            for _ in range(4):
                page.click('.o_main_navbar .o_user_menu')
                try:
                    page.wait_for_selector(
                        '.o-dropdown--menu .dropdown-item:has-text("Preferences")', timeout=4000)
                    break
                except Exception:
                    page.wait_for_timeout(500)
            page.click('.o-dropdown--menu .dropdown-item:has-text("Preferences")')
            page.wait_for_selector('.modal .o_form_view', timeout=30000)
            # A tab is an <a> up to 19 and a <button> on 20.
            tab = page.query_selector('.modal .o_notebook .nav-link:has-text("Mail Pro")')
            if not tab:
                self.fail('My Preferences has no Mail Pro tab')
                return
            tab.click()
            page.wait_for_timeout(600)
            if self.out:
                page.screenshot(path=os.path.join(self.out, 'preferences-mail-pro.png'))

            text = page.inner_text('.modal .o_form_view')
            # Four rows (B1): Signed In As and Sync open a level, My Mailbox
            # and Last Run are facts.
            keys = [r.get_attribute('data-key') for r in page.query_selector_all(
                '.modal .o_field_widget[name="x_pan_mail_rows"] .o_mailpro_row')]
            if keys != ['signed_in', 'my_mailbox', 'sync_level', 'last_run']:
                self.fail(f'My Preferences shows the rows {keys}')
            for row in ('Signed In As', 'My Mailbox', 'Sync', 'Last Run'):
                if row not in text:
                    self.fail(f'My Preferences has no "{row}" row')
            # Signed in as: the address, where "connected" used to be a tick.
            if login not in text:
                self.fail('My Preferences does not say which address the user is signed in as')
            if page.query_selector('.modal .o_form_view .o_mailpro_sync_level'):
                self.fail('My Preferences draws the slider inline; it is a level of its own')

            # The Sync Level row opens the slider over the dialog, every
            # stop clicked; it ends on the widest.
            page.click('.modal .o_mailpro_row[data-key="sync_level"]')
            if not self.sync_slider_walk(page, '.modal .o_form_view',
                                         'x_pan_mail_sync_level', 'My Preferences',
                                         shots={0: 'sync-slider-stop0-light.png',
                                                3: 'sync-slider-stop3-light.png'}):
                return
            if 'newsletters' in page.inner_text('.modal .o_form_view:has(.o_mailpro_sync_level)'):
                self.fail('My Preferences still carries the everyone warning')
            page.click('.modal .o_form_button_save')
            page.wait_for_timeout(1500)
            dialog = page.query_selector('.o_error_dialog, .o_dialog_error')
            if dialog:
                self.fail(f'saving the Sync Level failed: {dialog.inner_text()[:200]}')
            page.click('.modal button[name=preference_save]')
            page.wait_for_timeout(1500)
            dialog = page.query_selector('.o_error_dialog, .o_dialog_error')
            if dialog:
                self.fail(f'saving My Preferences failed: {dialog.inner_text()[:200]}')
            level = self.call('pan.mail.mailbox', 'read', [mailbox],
                              fields=['sync_level'])[0]['sync_level']
            if level != 'everyone':
                self.fail(f'My Preferences saved, the mailbox still reads {level}')
            # Signed In As, from My Preferences opened again: the dialog
            # closes for the page.
            for _ in range(4):
                page.click('.o_main_navbar .o_user_menu')
                try:
                    page.wait_for_selector(
                        '.o-dropdown--menu .dropdown-item:has-text("Preferences")', timeout=4000)
                    break
                except Exception:
                    page.wait_for_timeout(500)
            page.click('.o-dropdown--menu .dropdown-item:has-text("Preferences")')
            page.wait_for_selector('.modal .o_form_view', timeout=30000)
            page.query_selector('.modal .o_notebook .nav-link:has-text("Mail Pro")').click()
            page.wait_for_timeout(600)
            # Signed In As opens its level (B3): the account, its provider,
            # when it signed in, and Disconnect a red row alone at the end.
            # No button in a header, no Default Mailbox.
            # A page, not a dialog over the Preferences dialog (Setup v3).
            page.click('.modal .o_mailpro_row[data-key="signed_in"]')
            try:
                page.wait_for_selector(
                    '.o_action_manager .o_field_widget[name="x_pan_mail_signed_in_rows"] '
                    '.o_mailpro_row[data-key="disconnect"]', timeout=30000)
            except Exception:
                self.fail('Signed In As does not open its level with Disconnect')
            else:
                page.wait_for_timeout(600)
                if self.out:
                    page.screenshot(path=os.path.join(self.out, 'preferences-signed-in.png'))
                if page.query_selector('.modal .o_field_widget[name="x_pan_mail_signed_in_rows"]'):
                    self.fail('Signed In As opens as a dialog over My Preferences')
                level = page.query_selector(
                    '.o_action_manager .o_field_widget[name="x_pan_mail_signed_in_rows"]')
                groups = level.query_selector_all('.o_mailpro_rows_group')
                last = groups[-1].query_selector_all('.o_mailpro_row') if groups else []
                if len(last) != 1 or last[0].get_attribute('data-key') != 'disconnect':
                    self.fail('Disconnect is not alone in the last card of Signed In As')
                elif 'o_mailpro_row_destructive' not in (last[0].get_attribute('class') or ''):
                    self.fail('Disconnect is not a red row')
                facts = [r.get_attribute('data-key') for r in
                         groups[0].query_selector_all('.o_mailpro_row')] if groups else []
                if [k for k in facts if k != 'connected_date'] != ['address', 'provider']:
                    self.fail(f'Signed In As shows {facts}, not Account, Provider, Signed In')
                level_text = level.inner_text()
                if 'Microsoft 365' not in level_text or login not in level_text:
                    self.fail(f'Signed In As reads {level_text!r}')
                if level.query_selector('.o_mailpro_row[data-key="default_mailbox"]'):
                    self.fail('Signed In As still draws the Default Mailbox')
                if page.query_selector('.o_form_view button[name="action_disconnect_mailbox"]'):
                    self.fail('Signed In As still carries a Disconnect button')

            self.preferences_stopped(page, uid, mailbox)
        finally:
            page.context.close()
        self.preferences_dark(login)

    def preferences_stopped(self, page, uid, mailbox):
        """The user's own sync stopped on an expired sign-in (B1b): the
        reason in red on top, Sign In Again under it in the link colour.
        Put back after."""
        token_fields = ['refresh_token_encrypted', 'access_token_encrypted']
        accounts = self.call('pan.mail.account', 'search_read', [('user_id', '=', uid)],
                             fields=token_fields, context={'active_test': False})
        before = self.call('pan.mail.mailbox', 'read', [mailbox],
                           fields=['sync_enabled', 'state', 'sync_failure_count',
                                   'error_message'])[0]
        self.call('pan.mail.mailbox', 'write', [mailbox], {
            'sync_enabled': False, 'state': 'error', 'sync_failure_count': 5,
            'error_message': 'invalid_grant: the refresh token expired'})
        self.call('pan.mail.account', 'write', [a['id'] for a in accounts],
                  {name: False for name in token_fields})
        try:
            page.reload(wait_until='domcontentloaded')
            page.wait_for_selector('.o_main_navbar', timeout=60000)
            page.click('.o_main_navbar .o_user_menu')
            page.click('.o-dropdown--menu .dropdown-item:has-text("Preferences")')
            page.wait_for_selector('.modal .o_form_view', timeout=30000)
            page.click('.modal .o_notebook .nav-link:has-text("Mail Pro")')
            page.wait_for_timeout(800)
            if self.out:
                page.screenshot(path=os.path.join(self.out, 'preferences-stopped.png'))
            rows = [self.read_row(r) for r in page.query_selector_all(
                '.modal .o_field_widget[name="x_pan_mail_rows"] .o_mailpro_row')]
            keys = [r['key'] for r in rows]
            if keys[:2] != ['reason', 'sign_in']:
                self.fail(f'a stopped sync on My Preferences reads {keys}, not the reason '
                          'and Sign In Again')
                return
            reason = page.query_selector('.modal .o_mailpro_row[data-key="reason"]')
            if 'o_mailpro_row_danger' not in (reason.get_attribute('class') or ''):
                self.fail('the reason of a stopped sync is not red')
            if rows[1]['label'] != 'Sign In Again':
                self.fail(f'the fix under a stopped sync reads {rows[1]["label"]!r}')
            closers = [b for b in page.query_selector_all('.modal .btn-close') if b.is_visible()]
            if closers:
                closers[-1].click()
        finally:
            for account in accounts:
                self.call('pan.mail.account', 'write', [account['id']],
                          {name: account[name] for name in token_fields})
            self.call('pan.mail.mailbox', 'write', [mailbox], {
                name: before[name] for name in
                ('sync_enabled', 'state', 'sync_failure_count', 'error_message')})

    def preferences_dark(self, login):
        """The slider in dark mode: every line of it, each row's detail
        opened, clears 3:1. Its two ends are screenshot for the review."""
        context = self.browser.new_context(viewport={'width': WIDE, 'height': 1100})
        host = urllib.parse.urlparse(self.base).hostname
        context.add_cookies([{'name': 'color_scheme', 'value': 'dark',
                              'domain': host, 'path': '/'}])
        dark = context.new_page()
        root = '.modal .o_form_view .o_field_widget[name="x_pan_mail_sync_level"]'
        try:
            dark.goto(f'{self.base}/web/login', wait_until='domcontentloaded')
            dark.fill('input[name=login]', login)
            dark.fill('input[name=password]', login)
            dark.click('button[type=submit]')
            dark.wait_for_selector('.o_main_navbar', timeout=60000)
            for _ in range(4):
                dark.click('.o_main_navbar .o_user_menu')
                try:
                    dark.wait_for_selector(
                        '.o-dropdown--menu .dropdown-item:has-text("Preferences")', timeout=4000)
                    break
                except Exception:
                    dark.wait_for_timeout(500)
            dark.click('.o-dropdown--menu .dropdown-item:has-text("Preferences")')
            dark.wait_for_selector('.modal .o_form_view', timeout=30000)
            dark.click('.modal .o_notebook .nav-link:has-text("Mail Pro")')
            dark.click('.modal .o_mailpro_row[data-key="sync_level"]')
            dark.wait_for_selector(f'{root} .o_mailpro_sync_level', timeout=15000)
            scheme = dark.evaluate("() => getComputedStyle(document.documentElement)"
                                   ".getPropertyValue('--o-webclient-color-scheme').trim()")
            if scheme != 'dark':
                self.fail(f'the dark bundle did not load for the slider ({scheme!r})')
                return
            for stop, name in ((0, 'sync-slider-stop0-dark.png'),
                               (3, 'sync-slider-stop3-dark.png')):
                dark.click(f'{root} .o_mailpro_sync_stop[data-stop="{stop}"]')
                dark.wait_for_timeout(600)
                if self.out:
                    dark.locator(root).screenshot(path=os.path.join(self.out, name))
            for dot in dark.query_selector_all(f'{root} .o_mailpro_sync_info'):
                dot.click()
            dark.wait_for_timeout(300)
            if self.out:
                dark.locator(root).screenshot(
                    path=os.path.join(self.out, 'sync-slider-details-dark.png'))
            low = dark.evaluate(self.LOW_CONTRAST_JS, [3, f'{root} .o_mailpro_sync_level'])
            if low:
                lines = '; '.join(f"{item['text']!r} ({item['cls']}) {item['ratio']}:1"
                                  for item in low[:8])
                self.fail(f'dark mode: {len(low)} line(s) of the sync slider below 3:1 -- {lines}')
        finally:
            context.close()

    # The four stops, their names under the slider and the full labels a
    # screen reader hears (`sync_level`'s selection).
    SYNC_STOPS = ('Replies', '+ sent replies', '+ existing contacts', '+ new contacts')
    SYNC_LABELS = ('Replies', 'Received and sent replies',
                   'Replies and existing contacts',
                   'Replies, existing and new contacts')
    # The grid's rows in screen order, receiving then sending (#419): the
    # first stop at which each is in Odoo, None for the one no stop brings in.
    SYNC_GROUPS = ('Receiving', 'Sending')
    SYNC_ROWS = (0, 2, 3, 1, None)

    def sync_slider_walk(self, page, scope, field, where, shots=None):
        """Click every stop of the sync level slider under `scope` and read
        the grid back: the intro above the slider, the two groups, one In
        Odoo column on for the rows the stop brings in (`SYNC_ROWS`), the row
        a stop adds marked for a moment, the full label in `aria-valuetext`,
        the line under the grid. Then the arrows, and each row's info dot
        opening and closing its line. Leaves the slider on the last stop.

        `shots` maps a stop to a screenshot name, taken of the widget's row.
        Returns False when the slider is not there at all.
        """
        root = f'{scope} .o_field_widget[name="{field}"] .o_mailpro_sync_level'
        try:
            page.wait_for_selector(root, timeout=15000)
        except Exception:
            self.fail(f'{where}: the sync level is not the slider')
            return False
        if page.query_selector(f'{scope} .o_field_widget[name="{field}"] .o_radio_input'):
            self.fail(f'{where}: the sync level is still a radio')

        # The words around the grid: the intro above the slider, one column
        # head, the two group headings, the line under it (#419).
        words = page.evaluate("""(root) => {
            const el = document.querySelector(root);
            const intro = el.querySelector('.o_mailpro_sync_intro');
            const slider = el.querySelector('.o_mailpro_sync_slider');
            const never = el.querySelector('.o_mailpro_sync_never');
            const grid = el.querySelector('.o_mailpro_sync_grid');
            const text = (n) => (n ? n.textContent.trim() : '');
            return {
                intro: text(intro),
                introFirst: !!(intro && slider && (intro.compareDocumentPosition(slider)
                    & Node.DOCUMENT_POSITION_FOLLOWING)),
                cols: [...el.querySelectorAll('thead th')].map(text),
                groups: [...el.querySelectorAll('.o_mailpro_sync_heading')].map(text),
                never: text(never),
                neverLast: !!(never && grid && (grid.compareDocumentPosition(never)
                    & Node.DOCUMENT_POSITION_FOLLOWING)),
            };
        }""", root)
        if not words['intro'].startswith('Mail Pro links each conversation') \
                or not words['introFirst']:
            self.fail(f'{where}: no intro above the slider ({words["intro"][:60]!r})')
        if words['cols'] != ['In Odoo']:
            self.fail(f'{where}: the grid\'s columns read {words["cols"]}, expected one, In Odoo')
        if tuple(words['groups']) != self.SYNC_GROUPS:
            self.fail(f'{where}: the grid\'s groups read {words["groups"]}')
        if 'Block Email Sync' not in words['never'] or not words['neverLast']:
            self.fail(f'{where}: no line under the grid on what never comes in')
        text = page.inner_text(root).lower()
        for vague in ('lands on', 'goes on', 'sent items'):
            if vague in text:
                self.fail(f'{where}: the slider still says "{vague}"')

        # Each name under its own stop, on one line, none over its neighbour.
        geometry = page.evaluate("""(root) => {
            const el = document.querySelector(root);
            const range = el.querySelector('input[type=range]').getBoundingClientRect();
            const track = el.querySelector('.o_mailpro_sync_stops').getBoundingClientRect();
            return [...el.querySelectorAll('.o_mailpro_sync_stop')].map((b) => {
                const r = b.getBoundingClientRect();
                return {text: b.textContent.trim(), left: r.left, right: r.right,
                        height: r.height, line: parseFloat(getComputedStyle(b).lineHeight),
                        rangeLeft: range.left, rangeRight: range.right,
                        trackLeft: track.left, trackWidth: track.width};
            });
        }""", root)
        names = tuple(stop['text'] for stop in geometry)
        if names != self.SYNC_STOPS:
            self.fail(f'{where}: the stops read {names}, expected {self.SYNC_STOPS}')
        for i, stop in enumerate(geometry):
            if stop['height'] > stop['line'] * 1.5:
                self.fail(f'{where}: "{stop["text"]}" breaks onto two lines')
            if i and stop['left'] < geometry[i - 1]['right']:
                self.fail(f'{where}: "{stop["text"]}" runs into "{geometry[i - 1]["text"]}"')
            frac = i / (len(geometry) - 1)
            at = stop['trackLeft'] + frac * stop['trackWidth']
            if i == 0:
                off = stop['left'] - stop['rangeLeft']
            elif i == len(geometry) - 1:
                off = stop['right'] - stop['rangeRight']
            else:
                off = (stop['left'] + stop['right']) / 2 - at
            if abs(off) > 3:
                self.fail(f'{where}: "{stop["text"]}" sits {off:.0f}px off its stop')

        def grid():
            return page.evaluate("""(root) => {
                const el = document.querySelector(root);
                const input = el.querySelector('input[type=range]');
                return {
                    value: input.value,
                    text: input.getAttribute('aria-valuetext'),
                    rows: [...el.querySelectorAll('.o_mailpro_sync_row')].map(
                        (r) => r.dataset.row),
                    odoo: [...el.querySelectorAll('.o_mailpro_sync_row')].map(
                        (r) => !!r.querySelector('.o_mailpro_sync_odoo .o_mailpro_sync_on')),
                    // What each In Odoo cell draws: a check, an empty mark
                    // (a later stop brings the row in) or Never (#513).
                    marks: [...el.querySelectorAll('.o_mailpro_sync_row')].map((r) => {
                        const cell = r.querySelector('.o_mailpro_sync_odoo');
                        if (cell.querySelector('.o_mailpro_sync_on')) return 'on';
                        if (cell.querySelector('.o_mailpro_sync_off')) return 'off';
                        if (cell.querySelector('.o_mailpro_sync_no')
                            && cell.textContent.trim() === 'Never') return 'never';
                        return cell.innerHTML;
                    }),
                    flash: [...el.querySelectorAll('.o_mailpro_sync_row')].map(
                        (r) => r.classList.contains('o_mailpro_sync_flash')),
                };
            }""", root)

        def expect(stop, why):
            # The click updates the record; the field draws on the next
            # render, so wait for the label a screen reader would hear.
            try:
                page.wait_for_function(
                    "([root, text]) => document.querySelector(root + ' input[type=range]')"
                    ".getAttribute('aria-valuetext') === text",
                    arg=[root, self.SYNC_LABELS[stop]], timeout=3000)
            except Exception:
                pass
            state = grid()
            if state['value'] != str(stop):
                self.fail(f'{where}: {why}, the slider is at {state["value"]}, expected {stop}')
            if state['text'] != self.SYNC_LABELS[stop]:
                self.fail(f'{where}: {why}, aria-valuetext is {state["text"]!r}')
            if state['rows'] != [str(row) for row in range(len(self.SYNC_ROWS))]:
                self.fail(f'{where}: {why}, the rows are {state["rows"]}')
            wanted = [first is not None and stop >= first for first in self.SYNC_ROWS]
            if state['odoo'] != wanted:
                self.fail(f'{where}: {why}, the In Odoo column reads {state["odoo"]}, '
                          f'expected {wanted}')
            # Every row up to this stop is checked and every empty mark is a
            # row a later stop brings in, so the top stop leaves none empty
            # (#513). The row no stop brings in says Never, not an empty mark.
            marks = ['never' if first is None else 'on' if stop >= first else 'off'
                     for first in self.SYNC_ROWS]
            if state['marks'] != marks:
                self.fail(f'{where}: {why}, the In Odoo marks read {state["marks"]}, '
                          f'expected {marks}')
            return state

        page.click(f'{root} .o_mailpro_sync_stop[data-stop="0"]')
        page.wait_for_timeout(500)
        expect(0, 'on Replies')
        for stop in range(4):
            page.click(f'{root} .o_mailpro_sync_stop[data-stop="{stop}"]')
            state = expect(stop, f'after clicking "{self.SYNC_STOPS[stop]}"')
            # The row this stop adds is the one that is marked, and only it.
            if stop and state['flash'] != [first == stop for first in self.SYNC_ROWS]:
                self.fail(f'{where}: moving to stop {stop} marked rows {state["flash"]}')
            page.wait_for_timeout(500)
            if shots and stop in shots and self.out:
                page.locator(f'{scope} .o_field_widget[name="{field}"]').screenshot(
                    path=os.path.join(self.out, shots[stop]))

        # The keyboard: the arrows move the slider, one stop at a time.
        page.focus(f'{root} input[type=range]')
        page.keyboard.press('ArrowLeft')
        page.wait_for_timeout(200)
        expect(2, 'after ArrowLeft from the last stop')
        page.keyboard.press('ArrowRight')
        page.wait_for_timeout(200)
        expect(3, 'after ArrowRight')
        focused = page.evaluate(
            "(root) => document.activeElement === document.querySelector(root + ' input[type=range]')",
            root)
        if not focused:
            self.fail(f'{where}: the slider loses focus to the arrows')

        # Every row's info dot opens one muted line and closes it again.
        for row in range(len(self.SYNC_ROWS)):
            dot = f'{root} .o_mailpro_sync_row[data-row="{row}"] .o_mailpro_sync_info'
            line = f'{root} .o_mailpro_sync_row[data-row="{row}"] .o_mailpro_sync_detail'
            page.click(dot)
            page.wait_for_timeout(150)
            if page.get_attribute(dot, 'aria-expanded') != 'true' \
                    or not page.is_visible(line) or len(page.inner_text(line)) < 20:
                self.fail(f'{where}: the info dot of row {row} does not open its line')
            elif 'link' not in page.inner_text(line):
                self.fail(f'{where}: row {row}\'s line does not say which record '
                          'Mail Pro links the conversation to')
            page.click(dot)
            page.wait_for_timeout(150)
            if page.get_attribute(dot, 'aria-expanded') != 'false' or page.query_selector(line):
                self.fail(f'{where}: the info dot of row {row} does not close its line')
        return True

    def sync_slider(self):
        """The Sync page has one Sync Level row; it opens the Sync Level page,
        the same slider and grid as My Preferences: every stop walked, the
        widest saved, no warning under it. Dark-mode contrast is checked on My
        Preferences (`preferences_dark`)."""
        action = dict(module_menu_actions(self.call)).get('Mailboxes')
        rows = self.call('pan.mail.mailbox', 'search_read',
                         [('is_notification_mailbox', '=', False)],
                         fields=['sync_level', 'state'], limit=1)
        if not action or not rows:
            self.fail('no mailbox to show the sync level on')
            return
        mailbox, was = rows[0]['id'], rows[0]
        page = self.page
        try:
            page.goto(f'{self.base}/odoo/action-{action}/{mailbox}', wait_until='domcontentloaded')
            page.wait_for_selector('.o_form_view .o_mailpro_row[data-key="sync"]', timeout=30000)
            page.click('.o_form_view .o_mailpro_row[data-key="sync"]')
            # One Sync Level row on the Sync page, no slider there.
            page.wait_for_selector('.o_form_view .o_mailpro_row[data-key="sync_level"]',
                                   timeout=30000)
            if page.query_selector('.o_form_view .o_mailpro_sync_level'):
                self.fail('the Sync page draws the slider inline; it is a page of its own')
            self.shot('mailbox-sync-page.png')
            page.click('.o_form_view .o_mailpro_row[data-key="sync_level"]')
            page.wait_for_selector(
                '.o_form_view .o_field_widget[name="sync_level"] .o_mailpro_sync_level',
                timeout=30000)
            page.wait_for_timeout(600)
            crumbs = page.inner_text('.o_breadcrumb')
            if 'Sync Level' not in crumbs or 'Sync' not in crumbs.replace('Sync Level', ''):
                self.fail(f'the Sync Level page breadcrumb reads {crumbs!r}')
            # The same slider and grid as My Preferences, every stop
            # clicked; it ends on the widest.
            if not self.sync_slider_walk(page, '.o_form_view', 'sync_level', 'the Sync Level page',
                                         shots={3: 'mailbox-sync-slider.png'}):
                return
            if 'newsletters' in page.inner_text('.o_form_view .o_form_sheet'):
                self.fail('the widest level still carries the everyone warning')
            page.click('.o_form_button_save')
            page.wait_for_timeout(1500)
            self.error_free('saving the sync level')
            # Back on the mailbox page, Routing picks a team at any level.
            page.click('.o_breadcrumb .breadcrumb-item:has-text("Sync") a, '
                       '.o_breadcrumb a:text-is("Sync")')
            page.wait_for_selector('.o_form_view .o_mailpro_row[data-key="sync_level"]',
                                   timeout=30000)
            if self.visible('.o_form_view .o_field_widget[name="alias_id"]') is not False:
                self.fail('the Sync page still carries Routing; it is a row of the mailbox')
            self.shot('mailbox-sync-routing.png')
            level = self.call('pan.mail.mailbox', 'read', [mailbox],
                              fields=['sync_level'])[0]['sync_level']
            if level != 'everyone':
                self.fail(f'the Sync page saved the widest level, the mailbox reads {level}')
        finally:
            self.call('pan.mail.mailbox', 'write', [mailbox],
                      {'sync_level': was['sync_level'], 'state': was['state']})
    def error_free(self, where):
        dialog = self.page.query_selector('.o_error_dialog, .o_dialog_error')
        if dialog:
            self.fail(f'{where} opened an error dialog: {dialog.inner_text()[:200]}')
        if not self.page.query_selector('.o_content'):
            self.fail(f'{where} rendered no view')


class _Sink(http.server.BaseHTTPRequestHandler):
    """Stands in for the proxy: answers posthog-js and keeps what it sent."""

    received = []   # (path, decoded text)
    fetched = []    # GET paths: nothing should ever be fetched
    CORS = {
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
        'Access-Control-Allow-Headers': '*',
    }

    def log_message(self, *args):
        pass

    def _reply(self, status, body=b'', content_type='application/json'):
        self.send_response(status)
        for name, value in self.CORS.items():
            self.send_header(name, value)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_OPTIONS(self):
        self._reply(204)

    def do_GET(self):
        path = self.path.split('?')[0]
        if path.startswith('/array/') and path.endswith('/config'):
            # The SDK's own remote config, the JSON the real host serves: it
            # is what switches recording on. No flags, no surveys, no site
            # apps, so nothing else is asked for.
            self._reply(200, json.dumps({
                'token': 'phc_ui_check', 'supportedCompression': ['gzip-js'],
                'hasFeatureFlags': False, 'autocapture_opt_out': True,
                'capturePerformance': False, 'surveys': False,
                'sessionRecording': {'endpoint': '/s/'},
            }).encode())
            return
        type(self).fetched.append(path)
        self._reply(404, b'{}')

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(length) if length else b''
        type(self).received.append((self.path.split('?')[0], _decode(self.path, body)))
        if self.path.startswith('/flags'):
            # What PostHog answers when recording is on for the project.
            self._reply(200, json.dumps({
                'featureFlags': {}, 'sessionRecording': {'endpoint': '/s/'},
                'supportedCompression': ['gzip-js'],
            }).encode())
        else:
            self._reply(200, b'{"status": 1}')


def _decode(path, body):
    """What posthog-js sent, as text: gzip for batches, base64 for beacons.

    A replay chunk is gzip twice over: the batch, and inside it the DOM of
    every full snapshot and mutation, gzipped again by the SDK and carried as
    a string. The outer layer alone reads as clean whatever the screen held,
    so the inner one is opened too and appended, which is the only reading
    that can catch a subject in an attribute.
    """
    try:
        if body[:2] == b'\x1f\x8b' or 'compression=gzip-js' in path:
            text = gzip.decompress(body).decode('utf-8', 'replace')
        elif body.startswith(b'data='):
            raw = urllib.parse.unquote_plus(body[5:].decode())
            text = base64.b64decode(raw + '=' * (-len(raw) % 4)).decode('utf-8', 'replace')
        else:
            text = body.decode('utf-8', 'replace')
    except Exception as error:  # noqa: BLE001 - keep the bytes rather than lose them
        return f'{error!r}: {body!r}'
    return text + _inner_snapshots(text)


def _inner_snapshots(text):
    """The DOM inside every rrweb event of a replay batch, decompressed."""
    try:
        batch = json.loads(text)
    except ValueError:
        return ''
    if not isinstance(batch, list):
        batch = [batch]
    out = []
    for event in batch:
        props = event.get('properties') if isinstance(event, dict) else None
        for snapshot in (props or {}).get('$snapshot_data') or []:
            data = snapshot.get('data') if isinstance(snapshot, dict) else None
            if isinstance(data, str) and data[:2] == '\x1f\x8b':
                try:
                    out.append(gzip.decompress(data.encode('latin-1')).decode('utf-8', 'replace'))
                except Exception as error:  # noqa: BLE001 - say so, rather than pass
                    out.append(f'<snapshot not decoded: {error!r}>')
            elif isinstance(snapshot, dict) and isinstance(snapshot.get('data'), dict):
                out.append(json.dumps(snapshot['data']))
    return '\n' + '\n'.join(out) if out else ''


class _RunningSink:
    def __init__(self, server, thread):
        self.server = server
        self.thread = thread
        self.host = f'http://127.0.0.1:{server.server_address[1]}'
        _Sink.received = []
        _Sink.fetched = []

    @property
    def received(self):
        return list(_Sink.received)

    @property
    def fetched(self):
        return list(_Sink.fetched)

    def saw(self, path_prefix, text=''):
        return any(p.startswith(path_prefix) and text in t for p, t in _Sink.received)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def start_sink():
    """The stand-in proxy, on a free port on this machine, in a thread."""
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Sink)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return _RunningSink(server, thread)


def rpc_for(url, db):
    """A `call(model, method, *args, **kw)` against the preview database."""
    uid = xmlrpc.client.ServerProxy(f'{url}/xmlrpc/2/common').authenticate(
        db, 'admin', 'admin', {})
    proxy = xmlrpc.client.ServerProxy(f'{url}/xmlrpc/2/object')

    def call(model, method, *args, **kw):
        return proxy.execute_kw(db, uid, 'admin', model, method, list(args), kw)
    return call


def module_menu_actions(call):
    """(name, action id) for every menu `pan_mail_pro` declares, from the server."""
    declared = call('ir.model.data', 'search_read',
                    [('module', '=', 'pan_mail_pro'), ('model', '=', 'ir.ui.menu')],
                    fields=['res_id'])
    menus = call('ir.ui.menu', 'read', [d['res_id'] for d in declared],
                 fields=['name', 'action'])
    found = []
    for menu in menus:
        # "ir.actions.act_window,232" — a menu without one is a section header.
        if not menu['action']:
            continue
        found.append((menu['name'], menu['action'].split(',')[1]))
    return found


def slug(name):
    return name.lower().replace(' ', '-')


class FirstRun:
    """The first run, walked on the seeded instance (Setup v3, the Mail Pro
    canvas V1 to V18): the card counting 1 to 3 of 3, the Email Provider
    level before and after the sign-in, the Internal Domains it proposed,
    the admin's own mailbox with its test mail waiting, answered, and not
    answered, a copy, and Start Sync. Last of all the checks: it takes the
    seed's mailboxes, sign-ins, domains, provider and link away to start
    from nothing, and leaves the database at the end of the first run.
    Every screen at 1440px, as `setup-v3-NN-*.png`."""

    TITLE = '.o_mailpro_setup .o_mailpro_rows_title'
    ADDRESS = 'rene@machinebouw.test'
    OUTSIDE = 'rene.klercq@gmail.com'

    def __init__(self, checks):
        self.c = checks
        self.page = checks.page
        self.call = checks.call

    def shot(self, number, name):
        self.page.wait_for_timeout(600)
        self.c.shot(f'setup-v3-{number:02d}-{name}.png')

    def title(self):
        node = self.page.query_selector(self.TITLE)
        return ' '.join(node.inner_text().split()) if node and node.is_visible() else ''

    def card(self, keys, title, where):
        rows = [self.c.read_row(r) for r in self.c.open_card()]
        if [r['key'] for r in rows] != keys:
            self.c.fail(f'{where}: the card shows {[r["key"] for r in rows]}, expected {keys}')
        if self.title() != title:
            self.c.fail(f'{where}: the card is titled "{self.title()}", expected "{title}"')
        return {r['key']: r for r in rows}

    def rows(self, selector='.o_form_view .o_mailpro_rows .o_mailpro_row'):
        self.page.wait_for_selector(selector, timeout=30000)
        self.page.wait_for_timeout(800)
        return {r.get_attribute('data-key'): r for r in self.page.query_selector_all(selector)
                if r.is_visible()}

    def read(self, rows):
        return {key: self.c.read_row(row) for key, row in rows.items()}

    def reset(self):
        call = self.call
        for model in ('pan.mail.mailbox', 'pan.mail.account'):
            ids = call(model, 'search', [], context={'active_test': False})
            if ids:
                call(model, 'unlink', ids)
        for model in ('pan.mail.domain', 'pan.mail.provider', 'pan.mail.license'):
            ids = call(model, 'search', [])
            if ids:
                call(model, 'unlink', ids)
        for key in ('pan_mail_pro.first_run_done', 'pan_mail_pro.proposed_domains'):
            call('ir.config_parameter', 'set_param', key, False)
        call('res.users', 'write', [2], {'email': self.ADDRESS})

    def walk(self):
        c, page = self.c, self.page
        was = dict(page.viewport_size)
        page.set_viewport_size({'width': 1440, 'height': 900})
        try:
            self.reset()
        except Exception as error:  # noqa: BLE001 - said once, the walk cannot start
            c.fail(f'the first run cannot start from nothing: {str(error)[:300]}')
            return
        try:
            self._walk()
        finally:
            page.set_viewport_size(was)
            self.call('ir.config_parameter', 'set_param', 'database.is_neutralized', False)

    def _walk(self):
        c, page, call = self.c, self.page, self.call
        count = '%s of 3 \u00b7 Mail on your records'

        # V1: the account and nothing after it.
        rows = self.card(['account'], count % 1, 'at the start')
        if (rows['account']['value'], rows['account']['link']) != ('Set Up', True):
            c.fail(f'at the start the account row reads {rows["account"]}')
        self.shot(1, 'card-1-of-3')

        # V2: connected, the provider is the step.
        now = datetime.datetime.now(datetime.UTC)
        call('pan.mail.license', 'create', {
            'status': 'active', 'key_encrypted': 'ui-check',
            'connected_account': 'rene@pantalytics.test',
            'connected_on': now.strftime('%Y-%m-%d %H:%M:%S'),
            'valid_until': (now + datetime.timedelta(days=14)).strftime('%Y-%m-%d %H:%M:%S')})
        rows = self.card(['account', 'provider'], count % 2, 'connected')
        if rows['provider']['value'] != 'Set Up':
            c.fail(f'connected, the provider row reads {rows["provider"]}')
        self.shot(2, 'card-2-of-3')

        # V3: the Email Provider level, the Provider as a pop-up and the
        # sign-in it asks for. Microsoft is stood in for at the network.
        c.open_provider_row()
        level = self.read(self.rows())
        if list(level) != ['provider', 'sign_in'] \
                or level['sign_in']['label'] != 'Sign In with Microsoft':
            c.fail(f'the Email Provider level reads {level}')
        if not page.query_selector(
                '.o_form_view .o_mailpro_row[data-key=provider] .o_field_widget[name=provider]'):
            c.fail('the Provider row is not a pop-up')
        self.shot(3, 'email-provider')
        # The sign-in starts at our platform, which no check may call: the
        # row's call is answered with where the platform would send it.
        open_row = '**/web/dataset/call_kw/pan.mail.provider/action_open_row'

        def platform(route):
            body = route.request.post_data_json or {}
            if (body.get('params') or {}).get('args', [None, None])[1] != 'sign_in':
                return route.continue_()
            route.fulfill(status=200, content_type='application/json', body=json.dumps({
                'jsonrpc': '2.0', 'id': body.get('id'), 'result': {
                    'type': 'ir.actions.act_url', 'target': 'self',
                    'url': 'https://login.microsoftonline.com/organizations/oauth2/v2.0/'
                           'authorize?client_id=ui-check&response_type=code'}}))

        page.route(open_row, platform)
        page.route('**/login.microsoftonline.com/**', lambda route: route.fulfill(
            status=200, content_type='text/html', body='<title>Microsoft</title>'))
        try:
            with page.expect_request('**/login.microsoftonline.com/**', timeout=30000):
                c.click_row(self.rows()['sign_in'])
        except Exception:
            c.fail('Sign In with Microsoft does not reach Microsoft: '
                   + (c.dialog_in_the_way() or page.url))
        finally:
            page.unroute(open_row)
            page.unroute('**/login.microsoftonline.com/**')

        # V8: signed in (the callback's work, made here), the domains it
        # proposed waiting on the level.
        call('pan.mail.account', 'create', {
            'user_id': 2, 'provider': 'outlook', 'email': self.ADDRESS,
            'refresh_token': 'ui-check', 'access_token': 'ui-check'})
        call('ir.config_parameter', 'set_param', 'pan_mail_pro.proposed_domains', json.dumps(
            [['machinebouw.test', True], ['machinebouw.onmicrosoft.test', True]]))
        self.card(['account', 'provider'], count % 2, 'signed in, domains not saved')
        c.open_provider_row()
        level = self.read(self.rows())
        if [k for k in level if k != 'disconnect'] != ['provider_name', 'signed_in_as', 'domains']:
            c.fail(f'signed in, the level reads {list(level)}')
        elif level['signed_in_as']['value'] != self.ADDRESS \
                or level['domains']['value'] != 'Set Up':
            c.fail(f'signed in, the level reads {level}')
        self.shot(4, 'signed-in')

        # V9: Internal Domains, both proposed and ticked, then Save Domains.
        c.click_row(self.rows()['domains'])
        domains = self.rows()
        if list(domains) != ['domain:machinebouw.test', 'domain:machinebouw.onmicrosoft.test',
                             'save_domains']:
            c.fail(f'the Internal Domains level reads {list(domains)}')
        crumb = ' '.join(page.inner_text('.o_breadcrumb').split())
        if not crumb.endswith('Internal Domains'):
            c.fail(f'the Internal Domains level\'s breadcrumb reads "{crumb}"')
        self.shot(5, 'internal-domains')
        if call('pan.mail.domain', 'search_count', []):
            c.fail('a proposed domain was saved before Save Domains')
        c.click_row(domains['save_domains'])
        page.wait_for_selector(c.CARD_ROW, timeout=30000)
        if call('pan.mail.domain', 'search_count', []) != 2:
            c.fail('Save Domains did not save both domains')

        # V10: the card at 3 of 3, Mailboxes the step.
        rows = self.card(['account', 'provider', 'mailboxes'], count % 3, 'domains saved')
        if (rows['provider']['value'], rows['mailboxes']['value']) != ('Microsoft 365', 'Set Up'):
            c.fail(f'domains saved, the card reads {rows}')
        self.shot(6, 'card-3-of-3')

        # V12: the admin's own mailbox.
        c.click_row(c.open_card()[-1])
        mailbox = self.read(self.rows())
        if list(mailbox) != ['address', 'sync_level', 'send_test', 'reply', 'start_sync']:
            c.fail(f'the first-run mailbox reads {list(mailbox)}')
        elif [k for k, row in self.rows().items()
              if row.evaluate("el => el.tagName") == 'DIV'] != ['address', 'reply', 'start_sync']:
            c.fail('a first-run step that has to wait can be clicked, or one whose turn it is cannot')
        elif mailbox['reply']['value'] or mailbox['start_sync']['value'] \
                or any(row['count'] for row in mailbox.values()):
            c.fail(f'a step that waits says more than its name: {mailbox}')
        elif mailbox['address']['value'] != self.ADDRESS or mailbox['sync_level']['value'] != 'Replies':
            c.fail(f'the first-run mailbox reads {mailbox}')
        url = page.url
        self.shot(7, 'mailbox')

        # V13: Send Test Mail asks the outside address, then the reply waits.
        c.click_row(self.rows()['send_test'])
        try:
            page.wait_for_selector('.modal .o_field_widget[name=test_mail_to] input', timeout=30000)
            page.fill('.modal .o_field_widget[name=test_mail_to] input', self.OUTSIDE)
            page.click('.modal button[name=action_send_test_mail]')
            page.wait_for_selector('.modal .o_field_widget[name=test_mail_to]', state='detached',
                                   timeout=30000)
        except Exception:
            c.fail('Send Test Mail does not ask the address and send: '
                   + (c.dialog_in_the_way() or page.url))
            return
        page.goto(url, wait_until='domcontentloaded')
        waiting = self.read(self.rows())
        if [k for k in waiting if k not in ('address', 'sync_level')] \
                != ['test_mail', 'reply_waiting', 'open_webmail', 'check_now', 'start_sync']:
            c.fail(f'with the test mail sent the mailbox reads {list(waiting)}')
        elif waiting['reply_waiting']['value'] != 'Waiting':
            c.fail(f'the reply row reads {waiting["reply_waiting"]}')
        self.shot(8, 'reply-waiting')

        # V14 and V15: the reply on the contact.
        box = call('pan.mail.mailbox', 'search_read', [('email', '=', self.ADDRESS)],
                   fields=['test_mail_message_id'])[0]
        sent = call('mail.message', 'read', [box['test_mail_message_id'][0]],
                    fields=['res_id', 'model'])[0]
        partner = sent['res_id']
        call('res.partner', 'write', [partner], {'name': 'René Klercq'})
        reply = call('mail.message', 'create', {
            'model': 'res.partner', 'res_id': partner, 'message_type': 'email',
            'author_id': partner, 'email_from': self.OUTSIDE,
            'subject': 'Re: Mail Pro Test Mail', 'body': '<p>It works.</p>',
            'parent_id': box['test_mail_message_id'][0]})
        page.goto(url, wait_until='domcontentloaded')
        answered = self.read(self.rows())
        if (answered.get('reply', {}).get('label'), answered.get('reply', {}).get('value')) \
                != (f'Reply from {self.OUTSIDE}', 'On René Klercq') \
                or 'open_record' not in answered or 'start_sync' not in answered:
            c.fail(f'with the reply in the mailbox reads {answered}')
        self.shot(9, 'reply-on-record')
        c.click_row(self.rows()['open_record'])
        try:
            page.wait_for_selector('.o-mail-Chatter .o-mail-Message:has-text("It works.")',
                                   timeout=30000)
        except Exception:
            c.fail('Open Record does not open the contact with the reply in its chatter')
        self.shot(10, 'contact')

        # V16: no reply after ten minutes.
        call('mail.message', 'unlink', [reply])
        call('mail.message', 'write', [box['test_mail_message_id'][0]],
             {'date': '2020-01-01 00:00:00'})
        page.goto(url, wait_until='domcontentloaded')
        silent = self.read(self.rows())
        if silent.get('no_reply', {}).get('count') != '1' \
                or silent.get('send_test', {}).get('label') != 'Send Again' \
                or silent.get('mail_log', {}).get('value') != '1 sent':
            c.fail(f'with no reply the mailbox reads {silent}')
        self.shot(11, 'no-reply')

        # V17 and V11: a copy, where the test mail went to the test inbox.
        call('ir.config_parameter', 'set_param', 'database.is_neutralized', 'True')
        page.goto(url, wait_until='domcontentloaded')
        copy = self.read(self.rows())
        if copy.get('test_inbox', {}).get('value') != 'Test Inbox' or 'start_sync' not in copy:
            c.fail(f'on a copy the first-run mailbox reads {copy}')
        self.shot(12, 'staging-mailbox')
        rows = self.card(['account', 'provider', 'mailboxes'], count % 3, 'on a copy')
        if rows['account']['value'] != 'Staging':
            c.fail(f'on a copy the account row reads {rows["account"]}')
        self.shot(13, 'staging-card')
        call('ir.config_parameter', 'set_param', 'database.is_neutralized', False)

        # V18: Start Sync, and the card without its count.
        page.goto(url, wait_until='domcontentloaded')
        c.click_row(self.rows()['start_sync'])
        page.wait_for_selector(c.CARD_ROW, timeout=30000)
        rows = self.card(['account', 'provider', 'mailboxes'], '', 'after Start Sync')
        if rows['mailboxes']['value'] == 'Set Up' or rows['mailboxes']['count']:
            c.fail(f'after Start Sync the mailboxes row reads {rows["mailboxes"]}')
        if not call('pan.mail.mailbox', 'search_count', [('sync_enabled', '=', True)]):
            c.fail('Start Sync did not switch the sync on')
        self.shot(14, 'done')

        # A mailbox made with New syncs from Save: its ordinary page, and the
        # test mail in a card above Advanced until mail came in.
        self.new_mailbox(url)
        c.error_free('the first run')


    def new_mailbox(self, first_url):
        c, page, call = self.c, self.page, self.call
        ordinary = ['owner', 'sync', 'routing', 'mail_log']
        made = call('pan.mail.mailbox', 'create', {
            'email': 'info@machinebouw.test', 'provider': 'outlook',
            'owner_user_id': 2, 'first_steps': True})
        url = first_url.rsplit('/', 1)[0] + f'/{made}'

        def steps(where, name, expected):
            page.goto(url, wait_until='domcontentloaded')
            rows = self.read(self.rows())
            keys = [k for k in rows if k not in ('notification', 'access', 'errors', 'archive')]
            if keys != ordinary + expected:
                c.fail(f'a New mailbox {where} reads {keys}')
            c.shot(name)
            return rows

        if not call('pan.mail.mailbox', 'read', [made], fields=['sync_enabled'])[0]['sync_enabled']:
            c.fail('a New mailbox does not sync from Save')
        steps('before the test mail', 'new-mailbox-1-before.png', ['send_test', 'reply'])
        call('pan.mail.mailbox', 'write', [made], {'test_mail_to': self.OUTSIDE})
        call('pan.mail.mailbox', 'action_send_test_mail', [made])
        steps('waiting for the reply', 'new-mailbox-2-waiting.png',
              ['test_mail', 'reply_waiting', 'open_webmail', 'check_now'])
        sent = call('pan.mail.mailbox', 'read', [made],
                    fields=['test_mail_message_id'])[0]['test_mail_message_id'][0]
        partner = call('mail.message', 'read', [sent], fields=['res_id'])[0]['res_id']
        call('mail.message', 'create', {
            'model': 'res.partner', 'res_id': partner, 'message_type': 'email',
            'author_id': partner, 'email_from': self.OUTSIDE, 'x_mailbox_id': made,
            'x_direction': 'incoming', 'subject': 'Re: Mail Pro Test Mail',
            'body': '<p>It works.</p>', 'parent_id': sent})
        steps('with the reply in', 'new-mailbox-3-reply.png',
              ['test_mail', 'reply', 'open_record'])
        c.click_row(self.rows()['open_record'])
        try:
            page.wait_for_selector('.o-mail-Chatter .o-mail-Message:has-text("It works.")',
                                   timeout=30000)
        except Exception:
            c.fail('Open Record on a New mailbox does not open the contact')
        steps('once the reply was opened', 'new-mailbox-4-after.png', [])


def login(page, url):
    page.goto(f'{url}/web/login', wait_until='domcontentloaded')
    page.fill('input[name=login]', 'admin')
    page.fill('input[name=password]', 'admin')
    page.click('button[type=submit]')
    page.wait_for_url('**/odoo**', timeout=60000)
    page.wait_for_timeout(1500)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--url', default='http://localhost:8069')
    ap.add_argument('--out', default='', help='directory for screenshots')
    ap.add_argument('--db', default='ui_db', help='the database tools/ui_preview.sh made')
    args = ap.parse_args()
    if args.out:
        os.makedirs(args.out, exist_ok=True)

    with sync_playwright() as p:
        launch = {'executable_path': CHROME} if os.path.exists(CHROME) else {}
        browser = p.chromium.launch(**launch)
        page = browser.new_page(viewport={'width': WIDE, 'height': 1100})
        login(page, args.url)

        checks = Checks(page, args.out, browser)
        page.on('pageerror', lambda error:
                checks.js_errors.append(str(error).splitlines()[0][:300]))
        # Odoo's error service catches what Owl throws, so the only trace of
        # it outside the dialog is the console.
        page.on('console', lambda message: message.type == 'error'
                and checks.js_errors.append(message.text.splitlines()[0][:300]))
        checks.base = args.url
        checks.db = args.db
        checks.call = rpc_for(args.url, args.db)
        checks.settings()
        checks.settings_not_connected()
        checks.settings_key_refused()
        checks.settings_mail_limit()
        checks.account_page_past_due()
        checks.copy_marker()
        checks.copy_screens()
        checks.inbox_tour()
        checks.inbox_not_connected()
        checks.inbox_gate_on_copy()
        checks.inbox_no_mailbox()
        checks.menus()
        checks.conversation_view()
        checks.inbox_new_email_new_contact()
        checks.slow_network()
        checks.retry_button()
        checks.chatter_door()
        checks.held_images()
        checks.live_folder()
        checks.linking()
        checks.read_state()
        checks.improve()
        checks.provider_level_own_app()
        checks.provider_level_choice()
        checks.provider_level_signed_in()
        checks.notification_mailbox_forms()
        checks.breadcrumb_back_to_mail_pro()
        checks.no_empty_fact_rows()
        checks.domain_suggestion()
        checks.mailbox_status()
        checks.sync_slider()
        checks.connect_banner()
        checks.preferences()
        checks.dark_mode()
        FirstRun(checks).walk()
        browser.close()

    if checks.failures:
        print('UI check failed:')
        for failure in checks.failures:
            print(f'  - {failure}')
        for error in checks.js_errors:
            print(f'  js: {error}')
        sys.exit(1)
    print('UI check passed.')


if __name__ == '__main__':
    main()
