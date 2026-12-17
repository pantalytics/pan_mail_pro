# -*- coding: utf-8 -*-
"""
What the Inbox says where a hurried reader looks, read off the files.

Each case is a screen a hurried user got stuck on in a browser walk
(2026-12-16): no Reply and no word why, "Email sent." beside a Sending badge,
a long link running out of its card, an Odoo record cut off at 1440 wide.
The browser check draws them; these keep the rule that drew them in place on
a run that has no browser.
"""
import os
import re

from odoo.tests import TransactionCase, tagged

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(MODULE, *parts), encoding='utf-8') as handle:
        return handle.read()


def block(scss, selector):
    """The declarations of the first rule whose selector line ends with this."""
    match = re.search(re.escape(selector) + r'\s*\{([^}]*)\}', scss)
    return match.group(1) if match else ''


@tagged('post_install', '-at_install', 'pan_mail_pro')
class TestInboxReads(TransactionCase):

    def setUp(self):
        super().setUp()
        self.js = read('static', 'src', 'js', 'conversation_view', 'conversation_view.js')
        self.template = read('static', 'src', 'xml', 'conversation_view.xml')
        self.scss = read('static', 'src', 'scss', 'conversation_view.scss')

    def test_a_reader_who_may_not_post_is_told_where_reply_would_be(self):
        line = re.search(r'<span t-if="this.cannotPost"[^>]*>([^<]+)</span>', self.template)
        self.assertTrue(line, 'no line where Reply would be')
        self.assertIn('not reply', line.group(1))
        self.assertIn('get cannotPost()', self.js)
        self.assertIn('can_post === false', self.js)

    def test_a_queued_reply_is_not_called_sent(self):
        """The toast is read off the row the reply made, after the read."""
        sent = self.js[self.js.index('async onReplySent()'):self.js.index('async onReplyFailed()')]
        self.assertIn('newestSending()', sent)
        self.assertIn('_t("Sending.")', sent)
        self.assertLess(sent.index('readConversation'), sent.index('newestSending()'),
                        'the toast has to wait for the row it reads')

    def test_a_long_word_breaks_inside_the_mail(self):
        body = block(self.scss, '.o_mailpro_body')
        self.assertIn('overflow-wrap: anywhere', body)

    def test_the_record_pane_puts_its_groups_one_under_the_other(self):
        record = self.scss[self.scss.index('    .o_mailpro_odoo_record {\n'):]
        groups = block(record, '.o_group > .o_inner_group')
        self.assertIn('width: 100% !important', groups)
        zoomed = block(self.scss, '.o_mailpro_zoom_leaving .o_mailpro_odoo_record .o_group > .o_inner_group')
        self.assertIn('width: 50% !important', zoomed, 'the whole screen keeps two columns')

    def test_the_record_pane_title_takes_the_pane_width(self):
        """At 1440 the contact's name read "Vander / molen / Techni / ek"
        and the email "bart...": Odoo's window-sized title widths in a pane,
        and a word break inside the word."""
        record = self.scss[self.scss.index('    .o_mailpro_odoo_record {\n'):]
        self.assertIn('flex-wrap: wrap', block(record, '.o_form_sheet .d-flex.gap-3'))
        self.assertIn('width: 100% !important', block(record, '.o_form_sheet .w-md-50'))
        title = block(record, '.o_form_sheet h1 .text-break')
        self.assertIn('word-break: normal !important', title)
        self.assertIn('overflow-wrap: break-word', title)
