# -*- coding: utf-8 -*-
"""The sync level is a slider, and its grid says what the fetcher does (#390).

The grid under the slider claims, per stop, which emails Mail Pro brings into
Odoo (#419: two groups, receiving and sending, one In Odoo column). Those claims are written in JavaScript and enforced in Python
(`pan.mail.mailbox`'s three rung questions, which `_folders_to_sync` and
`_gate_wanted` ask), so a rung that moves in one place and not the other
would put a picture on screen the sync does not keep. This file holds the
two to each other, and holds the labels and both screens to the slider.
"""
import os
import re

from lxml import etree

from odoo.tests import tagged

from .common import MailProTestCase

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIDGET = os.path.join(MODULE, 'static', 'src', 'js', 'sync_level_field.js')

LABELS = [
    ('replies', 'Replies'),
    ('both', 'Received and sent replies'),
    ('contacts', 'Replies and existing contacts'),
    ('everyone', 'Replies, existing and new contacts'),
]


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSyncLevelSlider(MailProTestCase):

    def test_the_labels_name_what_each_stop_adds(self):
        selection = self.env['pan.mail.mailbox']._fields['sync_level'].selection
        self.assertEqual(list(selection), LABELS)

    def _source(self):
        with open(WIDGET, encoding='utf-8') as handle:
            return handle.read()

    def _rows(self):
        """The grid's rows as the widget declares them, in screen order: the
        first stop at which each one is in Odoo, None for a row no stop
        brings in."""
        block = self._source().split('const GROUPS = [', 1)[1].split('];', 1)[0]
        return [None if found == 'null' else int(found)
                for found in re.findall(r'from:\s*(\d+|null)', block)]

    def test_the_grid_is_the_gates(self):
        """Receiving: replies at every stop, a new conversation from an
        existing contact once new conversations enter, one from a new contact
        once a new address may become a contact. Sending: replies from the
        mail app once the Sent folder is read, and a new conversation started
        there at no stop (`_gate_wanted` refuses it whatever the level;
        `test_incoming_gates`' `test_no_rung_lets_the_outbox_start_a_conversation`
        holds the gate to that)."""
        self.assertEqual(self._rows(), [0, 2, 3, 1, None])
        mailbox = self.personal_mailbox.sudo()
        for stop, (value, _label) in enumerate(LABELS):
            mailbox.sync_level = value
            from_code = [
                True,
                mailbox._syncs_new_conversations(),
                mailbox._syncs_strangers(),
                mailbox._reads_sent_folder(),
                False,
            ]
            from_grid = [first is not None and stop >= first for first in self._rows()]
            self.assertEqual(from_grid, from_code, value)

    def test_each_stop_adds_one_row(self):
        """What makes it a ladder: every stop above the first turns exactly
        one row on, so the flash on a stop change marks one row."""
        firsts = [first for first in self._rows() if first is not None]
        self.assertEqual(sorted(firsts), list(range(len(LABELS))))

    def test_an_empty_mark_is_a_row_a_higher_stop_brings_in(self):
        """At every stop the rows up to it are checked, so the top stop
        leaves no empty mark (#513). The row no stop brings in says Never
        rather than drawing an empty mark that no stop fills."""
        template = os.path.join(MODULE, 'static', 'src', 'xml', 'sync_level_field.xml')
        cell = etree.parse(template).xpath('//td[contains(@class, "o_mailpro_sync_odoo")]')[0]
        off = cell.xpath('span[contains(@class, "o_mailpro_sync_off")]')[0]
        self.assertEqual(off.get('t-elif'), 'row.from !== null')
        never = cell.xpath('span[contains(@class, "o_mailpro_sync_no")]')[0]
        self.assertIsNotNone(never.get('t-else'))
        self.assertEqual(never.text, 'Never')

    def test_the_copy_links_a_conversation_to_a_record(self):
        """The widget says Mail Pro links a conversation to a record, a contact
        being one. Never that an email lands on or goes on something (#419)."""
        source = self._source().lower()
        for vague in ('lands on', 'land on', 'goes on', 'sent items', 'known contact'):
            self.assertNotIn(vague, source, vague)
        for label in (_label for _value, _label in LABELS):
            self.assertNotIn('sent items', label.lower())

    def _field(self, view, name):
        arch = self.env[view.model].get_view(view.id)['arch']
        return etree.fromstring(arch).xpath(f'//field[@name="{name}"]')

    def test_the_sync_level_page_draws_the_slider(self):
        """The Sync page has one Sync Level row; the slider and its grid are
        a page of their own (Rutger, 2026-11-26), the same widget as My
        Preferences. The mailbox form shows no level: it carries one hidden,
        only so a new team mailbox can start at Everyone."""
        rows = self._field(
            self.env.ref('pan_mail_pro.view_pan_mail_mailbox_sync_form'), 'sync_level')
        self.assertTrue(rows)
        self.assertEqual({f.get('widget') for f in rows}, {None})
        self.assertEqual({f.get('readonly') for f in rows}, {'1'})
        page = self._field(
            self.env.ref('pan_mail_pro.view_pan_mail_mailbox_sync_level_form'), 'sync_level')
        self.assertEqual({f.get('widget') for f in page}, {'mailpro_sync_level'})
        self.assertEqual({f.get('invisible') for f in self._field(
            self.env.ref('pan_mail_pro.view_pan_mail_mailbox_form'), 'sync_level')}, {'1'})

    def test_the_sync_level_row_opens_its_page(self):
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'level@example.com', 'provider': 'outlook'})
        action = mailbox.action_open_sync_level()
        self.assertEqual(action['res_id'], mailbox.id)
        self.assertEqual(action['target'], 'current')
        self.assertEqual(action['views'][0][0], self.env.ref(
            'pan_mail_pro.view_pan_mail_mailbox_sync_level_form').id)
        named = mailbox.with_context(**action['context'])
        self.assertEqual(named.display_name, 'Sync Level')
        self.assertEqual(mailbox.display_name, 'level@example.com')

    def test_no_everyone_warning(self):
        """The widest level carries no alert: the grid already says what
        lands in Odoo."""
        for xmlid in ('pan_mail_pro.view_pan_mail_mailbox_sync_form',
                      'pan_mail_pro.view_pan_mail_mailbox_sync_level_form',
                      'base.view_users_form_simple_modif', 'base.view_users_form'):
            view = self.env.ref(xmlid)
            arch = self.env[view.model].get_view(view.id)['arch']
            self.assertNotIn('newsletters', arch, xmlid)

    def test_my_preferences_draws_the_same_slider(self):
        """The user form draws the slider in place; My Preferences has a
        Sync Level row whose level draws it (A4)."""
        for xmlid in ('pan_mail_pro.view_users_pan_mail_sync_level', 'base.view_users_form'):
            fields = self._field(self.env.ref(xmlid), 'x_pan_mail_sync_level')
            self.assertTrue(fields, xmlid)
            self.assertEqual({f.get('widget') for f in fields},
                             {'mailpro_sync_level'}, xmlid)
        row = self._field(self.env.ref('base.view_users_form_simple_modif'),
                          'x_pan_mail_sync_level')
        self.assertEqual({f.get('widget') for f in row}, {None})
        self.assertEqual({f.get('readonly') for f in row}, {'1'})

    def test_my_preferences_rows_open_their_levels(self):
        user = self.env.user
        for method, xmlid in (
                ('action_pan_mail_open_signed_in', 'view_users_pan_mail_signed_in'),
                ('action_pan_mail_open_sync_level', 'view_users_pan_mail_sync_level')):
            action = getattr(user, method)()
            self.assertEqual(action['res_id'], user.id)
            self.assertEqual(action['views'][0][0],
                             self.env.ref('pan_mail_pro.%s' % xmlid).id)

    def test_a_plain_user_may_edit_their_own_levels(self):
        """Odoo draws a form read-only for a user without write on its model,
        and a plain user has none on res.users: the two levels say edit, as
        base's own preferences form does."""
        users = self.env['res.users'].with_user(self.salesperson)
        for xmlid in ('view_users_pan_mail_signed_in', 'view_users_pan_mail_sync_level'):
            view = self.env.ref('pan_mail_pro.%s' % xmlid)
            arch = etree.fromstring(users.get_views([(view.id, 'form')])['views']['form']['arch'])
            self.assertEqual(arch.get('edit'), '1', xmlid)
