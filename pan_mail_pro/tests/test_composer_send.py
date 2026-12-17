# -*- coding: utf-8 -*-
"""What the pane composer's Send may say, and what it may send.

Three findings from a walk as a plain user (iteration 1, 2026-12-16):

- A Send the server refused showed Odoo's error and a green "Email sent."
  at once. The notice is said only once the send answered.
- Reply was offered on a record the reader may read but not post on, so the
  refusal came after the answer was typed. The conversation carries
  `can_post` and the buttons follow it.
- Send on an empty composer sent an empty mail to the customer.

The JavaScript halves are read here as text, the way `test_inbox_panes.py`
reads the panes: the module's suite has no browser.
"""
import os
import re

from odoo.tests import TransactionCase, new_test_user, tagged

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(MODULE, *parts), encoding='utf-8') as handle:
        return handle.read()


@tagged('post_install', '-at_install', 'pan_mail_pro')
class TestComposerSend(TransactionCase):

    def setUp(self):
        super().setUp()
        self.hook = read('static', 'src', 'js', 'conversation_view', 'use_composer.js')
        self.send = self.hook.split('async send()')[1]

    def test_sent_is_said_only_after_the_send_answered(self):
        call = self.send.index('"action_send_mail"')
        flag = self.send.index('sent = true')
        self.assertLess(call, flag, '"sent" is set before the send answered')
        finally_block = self.send.split('} finally {')[1]
        self.assertRegex(finally_block, r'if \(sent\) \{\s*close\(\);\s*await onSent\(\);',
                         'the success notice is not gated on the send answering')
        self.assertIn('onFailed', finally_block)

    def test_an_empty_composer_is_not_sent(self):
        guard = self.send.index('isEmptyMessage(record.data)')
        save = self.send.index('record.save(')
        self.assertLess(guard, save, 'the empty check runs after the save')
        self.assertIn('export function isEmptyMessage', self.hook)

    def test_reply_follows_can_post(self):
        view = read('static', 'src', 'js', 'conversation_view', 'conversation_view.js')
        for getter in ('canReply', 'canLogNote'):
            body = re.search(r'get %s\(\) \{(.*?)\n    \}' % getter, view, re.S).group(1)
            self.assertIn('this.canPost', body, '%s ignores can_post' % getter)
        self.assertIn('can_post !== false', view)


@tagged('post_install', '-at_install', 'pan_mail_pro')
class TestCanPost(TransactionCase):
    """`can_post` is Odoo's own answer to "may this person post here"."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Conversation = cls.env['pan.mail.conversation']
        cls.customer = cls.env['res.partner'].create({
            'name': 'Vandermolen Techniek', 'email': 'bart@vandermolen.test',
        })
        cls.plain = new_test_user(cls.env, login='emma_post', groups='base.group_user')

    def test_an_administrator_may_post(self):
        self.assertTrue(self.Conversation._can_post('res.partner', self.customer.id))

    def test_a_reader_who_may_not_write_may_not_post(self):
        Partner = self.env['res.partner']
        # Odoo 20 lets a reader post on a contact (`_mail_post_access =
        # 'read'` in mail); the question here is a record that asks write.
        self.patch(type(Partner), '_mail_post_access', 'write')
        self.patch(type(Partner), 'has_access',
                   lambda records, operation: operation == 'read')
        self.assertFalse(self.Conversation.with_user(self.plain)._can_post(
            'res.partner', self.customer.id))

    def test_the_conversation_carries_it(self):
        thread = self.Conversation.read_conversation('res.partner', self.customer.id)
        self.assertIs(thread['can_post'], True)

    def test_nothing_to_post_on(self):
        self.assertFalse(self.Conversation._can_post(False, 0))
        self.assertFalse(self.Conversation._can_post('res.partner', 0))


@tagged('post_install', '-at_install', 'pan_mail_pro')
class TestNewEmailWords(TransactionCase):
    """New Email opened on "New email on" over "Search for a kind of
    record": half a sentence, and the system's word for a type."""

    def test_the_picker_speaks_plainly(self):
        dialog = read('static', 'src', 'xml', 'link_dialog.xml')
        said = ' '.join(re.findall(r'(?:placeholder|aria-label)="([^"]*)"', dialog))
        self.assertNotIn('kind of record', said)
        view = read('static', 'src', 'js', 'conversation_view', 'conversation_view.js')
        self.assertNotIn('_t("New email on")', view)


@tagged('post_install', '-at_install', 'pan_mail_pro')
class TestComposerLeavesThePage(TransactionCase):
    """A reload or Back took a typed reply with it, without a word."""

    def test_a_written_mail_asks_before_the_page_goes(self):
        hook = read('static', 'src', 'js', 'conversation_view', 'use_composer.js')
        self.assertIn('window.addEventListener("beforeunload"', hook)
        self.assertIn('window.removeEventListener("beforeunload"', hook)
        self.assertRegex(hook, r'record\?\.dirty\) \{\s*event\.preventDefault\(\)')
