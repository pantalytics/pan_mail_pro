# -*- coding: utf-8 -*-
"""The read side of the conversation view.

The screen stores nothing, so there is no state to test. What there is to test
is the thing that goes wrong quietly in a layer like this: somebody reads a
message on a record they are not allowed to open. `test_access_is_the_orm_s`
is the reason this file exists; the rest guards the shapes the client depends
on, because a missing key here is a blank pane in the browser and an empty
server log.
"""
from ast import literal_eval
from datetime import timedelta
from unittest.mock import patch

from lxml import etree

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged
from .common import groups_field


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestConversationApi(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # A mailbox cannot be created before the internal domains are set:
        # without them the module cannot tell a colleague from a customer.
        cls.env['pan.mail.domain'].set_domains(['company.test'])
        cls.Conversation = cls.env['pan.mail.conversation']
        cls.customer = cls.env['res.partner'].create({
            'name': 'Vandermolen Techniek',
            'email': 'bart@vandermolen.test',
        })
        cls.mailbox = cls.env['pan.mail.mailbox'].create({
            'email': 'sales@company.test',
            'provider': 'imap',
            'mailbox_type': 'shared',
        })
        cls.lead = cls.env['crm.lead'].create({
            'name': 'Asafdichtingen',
            'partner_id': cls.customer.id,
        })
        cls.manager_group = cls.env.ref('pan_mail_pro.group_mail_mailbox_manager')

    def _mail(self, direction='incoming', subject='Offerte', record=None,
              body='<p>Kunnen jullie de levertijd bevestigen?</p>', mailbox=None):
        record = record if record is not None else self.lead
        return self.env['mail.message'].create({
            'model': record._name,
            'res_id': record.id,
            'message_type': 'email',
            'subject': subject,
            'body': body,
            'author_id': self.customer.id,
            'email_from': self.customer.email,
            'x_direction': direction,
            'x_mailbox_id': (mailbox or self.mailbox).id,
        })

    def test_an_unconnected_instance_refuses_every_read(self):
        """Mail Pro works on an Odoo linked to a Pantalytics account, and the
        Inbox is not the exception: the screen draws one Connect button, and
        this is the rule under it. A mailbox manager on an instance that is
        not connected gets a refusal from the read layer, whatever they ask."""
        manager = self.env['res.users'].create({
            'name': 'Mira Manager',
            'login': 'mira@company.test',
            'email': 'mira@company.test',
            groups_field(self.env): [(6, 0, [
                self.env.ref('base.group_user').id, self.manager_group.id])],
        })
        gated = self.Conversation.with_user(manager).with_context(
            pan_mail_pro_real_gate=True)
        with self.assertRaises(AccessError):
            gated.folder_counts()
        with self.assertRaises(AccessError):
            gated.search_conversations()
        with self.assertRaises(AccessError):
            gated.record_conversations(self.lead._name, self.lead.id)

    def _search_filter(self, name):
        """One filter of the Inbox's search view, as the search bar sends it.

        Read out of the view rather than written out here: the search bar is
        Odoo's own and the view is the only thing that decides what a filter
        asks for, so a test that spells the domain out again would keep
        passing after somebody changed it.
        """
        view = self.env.ref('pan_mail_pro.view_pan_mail_inbox_search')
        node = etree.fromstring(view.arch).find(f'.//filter[@name="{name}"]')
        self.assertIsNotNone(node, f'the search view has no {name} filter')
        return {'domain': literal_eval(node.get('domain'))}

    # ------------------------------------------------------------------ shape

    def test_empty_mailbox_returns_empty(self):
        """An empty result, never an exception: a new database opens the
        screen before a single mail has arrived."""
        rows = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)
        self.assertEqual(rows, [])

    def test_conversation_row_has_what_the_client_draws(self):
        self._mail()
        row = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)[0]
        for key in ('model', 'res_id', 'subject', 'preview', 'correspondent',
                    'date', 'count', 'record_name', 'unread'):
            self.assertIn(key, row, f'the list draws {key}')
        self.assertEqual(row['subject'], 'Offerte')
        self.assertEqual(row['model'], 'crm.lead')

    def test_preview_is_text_not_markup(self):
        """The list shows one line of the body. Tags in it would render as
        literal angle brackets in a text node."""
        self._mail(body='<p>Hallo <b>Bart</b>,<br/>dank &amp; groet</p>')
        row = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)[0]
        self.assertNotIn('<', row['preview'])
        self.assertIn('dank & groet', row['preview'])

    def test_preview_stops_where_the_quote_starts(self):
        """A one-line answer on top of the quoted thread previews as the
        answer. With the quote in it, the list reads as if the customer wrote
        what we wrote last week."""
        self._mail(body='<p>Prima, akkoord.</p>'
                        '<blockquote>Op 12 sep schreef sales@company.test: '
                        'de levertijd is drie weken</blockquote>')
        row = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)[0]
        self.assertEqual(row['preview'], 'Prima, akkoord.')
        # Outlook marks the history with a div, not a blockquote.
        self._mail(body='<p>Dank!</p><div id="divRplyFwdMsg">From: sales</div>'
                        '<div>de levertijd is drie weken</div>')
        row = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)[0]
        self.assertEqual(row['preview'], 'Dank!')

    def test_the_mailbox_list_holds_folders_and_the_search_bar_the_filters(self):
        """The mailbox list is the shape every mail client has, and nothing else.

        Our own states -- unread, and linked to a contact -- are questions
        about a list rather than places mail sits, so they are filters in the
        Inbox's search view and the counts know nothing about them. Drafts is
        a folder by that same test: unsent mail is somewhere it sits, even
        though the rows come from a table of our own rather than from
        `mail.message`.
        """
        self._mail()
        folders = self.Conversation.folder_counts(mailbox_id=self.mailbox.id)
        self.assertEqual([row['id'] for row in folders],
                         ['inbox', 'sent', 'drafts'])
        by_id = {row['id']: row['count'] for row in folders}
        self.assertEqual(by_id['inbox'], 1)
        self.assertEqual(by_id['sent'], 0)

        view = self.env.ref('pan_mail_pro.view_pan_mail_inbox_search')
        self.assertEqual(view.model, 'mail.message',
                         'the search bar searches the mail the list groups')
        names = etree.fromstring(view.arch).xpath('//filter/@name')
        self.assertEqual(names, ['unread', 'read', 'not_in_odoo', 'in_odoo',
                                 'flagged', 'on_contact', 'date'])
        # Mail on no document is visible to its author alone, and the module
        # never writes it, so a filter for it would always be empty (#149).
        self.assertNotIn('unlinked', names)

    def test_a_conversation_on_a_contact_is_linked_to_it(self):
        """A contact is a record (#422), so mail on one is linked, to it.

        The chip row the Inbox draws "Linked to" over names the contact, the
        matcher's turned-down candidates (the "Why?" under "Linked to nothing
        yet") are not read for it, and the filter that shows this mail says
        so in the same words.
        """
        message = self._mail(record=self.customer, subject='Only on the contact')
        thread = self.Conversation.read_conversation('res.partner', self.customer.id)
        self.assertIn(message.id, [m['id'] for m in thread['messages']])
        self.assertEqual([(row['model'], row['res_id']) for row in thread['records']],
                         [('res.partner', self.customer.id)])
        self.assertEqual(thread['records'][0]['name'], self.customer.display_name)
        self.assertEqual(thread['rejected'], [])

        view = self.env.ref('pan_mail_pro.view_pan_mail_inbox_search')
        on_contact = etree.fromstring(view.arch).find(".//filter[@name='on_contact']")
        self.assertEqual(on_contact.get('string'), 'Linked to a contact')
        self.assertEqual(on_contact.get('domain'), "[('model', '=', 'res.partner')]")

    def test_in_odoo_or_not_is_a_filter_the_live_read_can_hear(self):
        """Not in Odoo / In Odoo sit in the search bar, not in the list header.

        The live folder's rows are a provider's answer, so no domain reaches
        them: the Inbox reads the two context keys and hands the question to
        `live_messages`. Over an imported folder the domains say the same
        thing, so Not in Odoo is empty there and In Odoo narrows nothing.
        """
        self._mail()
        view = self.env.ref('pan_mail_pro.view_pan_mail_inbox_search')
        arch = etree.fromstring(view.arch)
        not_in = arch.find(".//filter[@name='not_in_odoo']")
        in_odoo = arch.find(".//filter[@name='in_odoo']")
        self.assertIn('pan_mail_not_in_odoo', not_in.get('context'))
        self.assertIn('pan_mail_in_odoo', in_odoo.get('context'))
        self.assertFalse(self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, domain=[('id', '=', False)]))

    def test_the_search_bar_has_a_view_to_load(self):
        """The bar is Odoo's own, and Odoo's own asks for a view id."""
        view = self.env.ref('pan_mail_pro.view_pan_mail_inbox_search')
        self.assertEqual(self.Conversation.inbox_search_view_id(), view.id)
        self.assertEqual(view.type, 'search')

    def test_a_domain_that_is_not_a_domain_is_refused(self):
        """The domain arrives over RPC, so it is parsed and not pasted."""
        with self.assertRaises(TypeError):
            self.Conversation.search_conversations(
                mailbox_id=self.mailbox.id, domain='DROP TABLE mail_message')

    def test_the_search_bar_searches_the_subject_and_the_sender(self):
        """One box, the question people type: a name or a word from a subject.

        It is the first field in the view, so it is what Enter searches.
        """
        view = self.env.ref('pan_mail_pro.view_pan_mail_inbox_search')
        first = etree.fromstring(view.arch).find('.//field')
        self.assertEqual(first.get('name'), 'subject')
        self.assertIn('email_from', first.get('filter_domain'))

    def test_unread_is_the_mailbox_s_own_read_state(self):
        """The filter and the dot on the list row read the same column.

        `x_is_read` is mirrored from the provider, so a conversation is unread
        here exactly when it is unread in Outlook. Odoo's `needaction` row is
        not consulted: it is per user and answers a different question, and
        the two would disagree the first time a colleague read the mail.
        """
        message = self._mail()
        message.x_is_read = False
        unread = self._search_filter('unread')
        rows = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, **unread)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]['unread'])

        message.x_is_read = True
        self.assertFalse(self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, **unread))

    def test_an_odoo_notification_does_not_make_a_conversation_unread(self):
        """The bell and the dot are two facts.

        A mention on a mail the mailbox has read leaves the Inbox alone; it is
        Discuss that still wants something from this reader.
        """
        message = self._mail()
        self.env['mail.notification'].create({
            'mail_message_id': message.id,
            'res_partner_id': self.env.user.partner_id.id,
            'notification_type': 'inbox',
            'is_read': False,
        })
        row = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)[0]
        self.assertFalse(row['unread'])
        self.assertFalse(self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, **self._search_filter('unread')))

    def test_sent_is_every_thread_written_in_not_the_last_word(self):
        """A customer answering does not take a thread out of Sent."""
        sent = self._mail(direction='outgoing', subject='Offerte')
        reply = self._mail(direction='incoming', subject='Re: Offerte')
        # Both are created in the same second; the reply has to be later.
        reply.date = sent.date + timedelta(minutes=1)

        rows = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, folder='sent')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['subject'], 'Re: Offerte',
                         'the row is the conversation, not the mail we sent')

    def test_a_list_row_carries_no_state_of_our_own(self):
        """A mail list has read and unread. Everything else we invented.

        "Needs reply" was a state of ours derived from the direction of the
        newest message: a second inbox to keep correct, next to the one the
        same person already triages in Outlook.
        """
        self._mail(direction='incoming')
        row = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id)[0]
        self.assertNotIn('waiting_on_us', row)
        self.assertIn('unread', row)

    def test_the_row_describes_the_conversation_not_the_page(self):
        """The subject, the date and the message count belong to the whole
        thread, whatever narrowed the list."""
        self._mail(direction='outgoing', subject='First')
        self._mail(direction='outgoing', subject='Second')
        self._mail(direction='incoming', subject='Re: Second')

        row = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id)[0]
        self.assertEqual(row['subject'], 'Re: Second')
        self.assertEqual(row['count'], 3, 'three messages, not one incoming')

    def test_pagination_does_not_repeat_or_lose_a_conversation(self):
        leads = [self.lead] + [self.env['crm.lead'].create({
            'name': f'Lead {index}', 'partner_id': self.customer.id,
        }) for index in range(2)]
        for lead in leads:
            self._mail(record=lead)

        first = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, limit=2, offset=0)
        second = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, limit=2, offset=2)
        keys = [(row['model'], row['res_id']) for row in first + second]
        self.assertEqual(len(keys), 3)
        self.assertEqual(len(set(keys)), 3, 'no conversation on two pages')

    def test_a_page_starts_where_the_last_one_ended(self):
        """`offset` is the page the client asks for, and nothing before it.

        Page two is the next conversations and none of page one's; the page
        after the last is empty rather than an error; and a negative offset
        is page one, because `offset` arrives over RPC like `limit` does.
        """
        leads = [self.lead] + [self.env['crm.lead'].create({
            'name': f'Lead {index}', 'partner_id': self.customer.id,
        }) for index in range(4)]
        for index, lead in enumerate(leads):
            message = self._mail(record=lead)
            message.date = message.date - timedelta(minutes=index)
        newest_first = [('crm.lead', lead.id) for lead in leads]

        def page(offset):
            return [(row['model'], row['res_id'])
                    for row in self.Conversation.search_conversations(
                        mailbox_id=self.mailbox.id, limit=2, offset=offset)]

        self.assertEqual(page(0), newest_first[:2])
        self.assertEqual(page(2), newest_first[2:4], 'the next two, not the first two')
        self.assertEqual(page(4), newest_first[4:], 'the last page is what is left')
        self.assertEqual(page(6), [], 'past the end is empty, not an error')
        self.assertEqual(page(-5), newest_first[:2], 'a negative offset is page one')

    def test_the_batch_queries_cover_the_page_and_not_what_came_before_it(self):
        """Loading page two costs page two.

        The newest-message and count queries are built as one OR over the
        groups of the page, so if they were built over everything from the
        first page on, every later page would cost every earlier one again.
        """
        for index in range(4):
            self._mail(record=self.env['crm.lead'].create({
                'name': f'Lead {index}', 'partner_id': self.customer.id,
            }))
        Conversation = type(self.Conversation)
        with patch.object(Conversation, '_newest_per_group', autospec=True,
                          side_effect=Conversation._newest_per_group) as newest, \
             patch.object(Conversation, '_counts_per_group', autospec=True,
                          side_effect=Conversation._counts_per_group) as counts:
            rows = self.Conversation.search_conversations(
                mailbox_id=self.mailbox.id, limit=2, offset=2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(newest.call_args.args[2]), 2,
                         'the newest-message query is built over the page\'s groups')
        self.assertEqual(len(counts.call_args.args[2]), 2,
                         'the count query is built over the page\'s messages')

    def test_a_search_narrows_the_list_and_the_rail_together(self):
        self._mail(subject='Offerte asafdichtingen')
        self._mail(record=self.env['crm.lead'].create({
            'name': 'Other', 'partner_id': self.customer.id,
        }), subject='Storing pomp')

        # What the search bar sends when somebody types a word into it.
        typed = ['|', ('subject', 'ilike', 'asafdicht'),
                 ('email_from', 'ilike', 'asafdicht')]
        rows = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, domain=typed)
        self.assertEqual(len(rows), 1)
        counts = {row['id']: row['count'] for row in self.Conversation.folder_counts(
            mailbox_id=self.mailbox.id, domain=typed)}
        self.assertEqual(counts['inbox'], 1,
                         'the mailbox list describes the same mail as the list')

    def test_the_mailbox_filter_filters(self):
        other = self.env['pan.mail.mailbox'].create({
            'email': 'support@company.test',
            'provider': 'imap',
            'mailbox_type': 'shared',
        })
        self._mail()
        message = self._mail(subject='Via support')
        message.x_mailbox_id = other

        mine = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)
        theirs = self.Conversation.search_conversations(mailbox_id=other.id)
        self.assertEqual(len(mine), 1)
        self.assertEqual(len(theirs), 1)
        self.assertEqual(theirs[0]['subject'], 'Via support')

    def test_no_mailbox_is_every_mailbox(self):
        """All mailboxes spans the mailboxes, and says which one each row is
        in. `in_a_mailbox` is what its label promises."""
        other = self.env['pan.mail.mailbox'].create({
            'email': 'support@company.test',
            'provider': 'imap',
            'mailbox_type': 'shared',
        })
        second = self.env['crm.lead'].create({
            'name': 'Onderhoudscontract', 'partner_id': self.customer.id,
        })
        self._mail()
        self._mail(subject='Via support', record=second).x_mailbox_id = other

        rows = self.Conversation.search_conversations(in_a_mailbox=True)
        self.assertEqual({row['res_id'] for row in rows},
                         {self.lead.id, second.id},
                         'All mailboxes spans both')
        self.assertEqual(
            {row['mailbox'] for row in rows},
            {'sales@company.test', 'support@company.test'},
            'every row says which mailbox it is in')

    def test_all_mailboxes_is_the_mailboxes_and_not_everything(self):
        """Mail no mailbox owns -- the chatter's, from before this module --
        is not in any mailbox, so a row labelled All mailboxes must not show
        it. Door 1 asks the same method without the flag and still gets it,
        because one record's correspondence includes that mail."""
        self._mail()
        loose = self._mail(subject='Posted from the chatter')
        loose.x_mailbox_id = False

        subjects = {row['subject'] for row
                    in self.Conversation.search_conversations(in_a_mailbox=True)}
        self.assertNotIn('Posted from the chatter', subjects)

        everything = {row['subject'] for row
                      in self.Conversation.search_conversations()}
        self.assertIn('Posted from the chatter', everything)

    def test_the_row_carries_the_mailbox_the_reply_answers_from(self):
        """The silent one. Under All mailboxes the screen has no mailbox of
        its own, so a reply that reads the folder rather than the row falls
        through to `_resolve_route()` and answers from an address the
        customer never wrote to."""
        self._mail()
        row = self.Conversation.search_conversations()[0]
        self.assertEqual(row['mailbox_id'], self.mailbox.id)
        self.assertEqual(row['mailbox'], self.mailbox.email)

    def test_the_row_is_unread_when_the_mailbox_has_not_read_it(self):
        message = self._mail()
        row = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)[0]
        self.assertFalse(row['unread'])

        message.x_is_read = False
        row = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)[0]
        self.assertTrue(row['unread'])

    def test_read_conversation_returns_its_messages(self):
        self._mail(subject='First')
        self._mail(subject='Second')
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        self.assertEqual(len(thread['messages']), 2)
        self.assertIn('records', thread)
        self.assertIn('rejected', thread)

    def test_the_pane_holds_the_whole_record_not_one_mailbox_s_half(self):
        """A thread two colleagues are on lands half in each mailbox (#206).

        Both mailboxes sync it and the Message-ID dedup leaves each message
        in whichever one fetched it first, so a pane filtered by mailbox cut
        the conversation along a line the reader cannot see, and the missing
        half held the newest reply. The list still says which mail reached
        this mailbox; the pane says what the correspondence on the record is.
        Marking read stays the mailbox's own: opening the thread must not
        mark a colleague's mail read at their provider.
        """
        colleague = self.env['pan.mail.mailbox'].create({
            'email': 'daniel@company.test',
            'provider': 'imap',
            'mailbox_type': 'shared',
        })
        mine = self._mail(subject='Out of office')
        quiet = {'pan_mail_read_mirror': True}
        mine.with_context(**quiet).write({'date': '2026-09-18 07:26:00', 'x_is_read': False})
        theirs = self._mail(subject='Re: Ready Partner worden', mailbox=colleague)
        theirs.with_context(**quiet).write({'date': '2026-09-21 07:06:00', 'x_is_read': False})

        thread = self.Conversation.read_conversation(
            'crm.lead', self.lead.id, mailbox_id=self.mailbox.id)
        self.assertEqual([m['id'] for m in thread['messages']],
                         [theirs.id, mine.id],
                         'the newest turn is in the pane whichever mailbox '
                         'fetched it')
        self.assertEqual({m['id']: m['mailbox_id'] for m in thread['messages']},
                         {mine.id: self.mailbox.id, theirs.id: colleague.id},
                         'each message says where it arrived, and the reply '
                         'leaves from the one it answers')

        rows = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)
        self.assertEqual([row['message_id'] for row in rows], [mine.id],
                         'the list is the mailbox\'s question, unchanged')

        self.Conversation.set_read('crm.lead', self.lead.id,
                                   mailbox_id=self.mailbox.id)
        self.assertTrue(mine.x_is_read)
        self.assertFalse(theirs.x_is_read,
                         'a colleague\'s mail keeps its own read state')

    def test_the_thread_reads_newest_first(self):
        """The message you came for is the newest one, and it is the one the
        pane opens. Below fifty collapsed headers it is an open message
        nobody sees, so the thread is drawn top down."""
        old = self._mail(subject='First')
        new = self._mail(subject='Second')
        old.write({'date': '2026-09-18 08:00:00'})
        new.write({'date': '2026-09-19 08:00:00'})
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        self.assertEqual([m['subject'] for m in thread['messages']],
                         ['Second', 'First'])

    # ------------------------------------------------------- under the chevron

    def test_the_chevron_unfolds_the_mails_of_one_conversation(self):
        """What the list draws under an unfolded row: who, when, one line."""
        self._mail(subject='First')
        self._mail(subject='Second')
        rows = self.Conversation.conversation_messages('crm.lead', self.lead.id)
        self.assertEqual(len(rows), 2)
        for key in ('id', 'author', 'author_id', 'date', 'preview', 'unread'):
            self.assertIn(key, rows[0], f'an unfolded mail draws {key}')

    def test_an_unfolded_mail_carries_no_body(self):
        """A list row needs a snippet, not a mail.

        Twenty unfolded threads with the body on every row is the whole
        mailbox over the wire to draw sixty lines of text, and the body is
        what the conversation pane is for.
        """
        self._mail()
        row = self.Conversation.conversation_messages('crm.lead', self.lead.id)[0]
        self.assertNotIn('body', row)
        self.assertEqual(row['preview'], 'Kunnen jullie de levertijd bevestigen?')

    def test_the_unfolded_mails_read_newest_first(self):
        """The same order as the row above them and as the pane they open."""
        old = self._mail(subject='First')
        new = self._mail(subject='Second')
        old.write({'date': '2026-09-18 08:00:00'})
        new.write({'date': '2026-09-19 08:00:00'})
        rows = self.Conversation.conversation_messages('crm.lead', self.lead.id)
        self.assertEqual([r['id'] for r in rows], [new.id, old.id])

    def test_the_chevron_shows_the_correspondence_and_not_the_notes(self):
        """The unfolded rows are what the row above them counted.

        `count` on the conversation row is mail. A chevron that unfolded into
        more rows than the row said it had would read as a list that cannot
        count, and an internal note is not a mail the conversation had.
        """
        self._mail()
        self.lead.message_post(body='<p>Bellen voor de prijs.</p>',
                               message_type='comment')
        row = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)[0]
        rows = self.Conversation.conversation_messages('crm.lead', self.lead.id)
        self.assertEqual(len(rows), row['count'])

    def test_unfolding_is_for_people_who_read_a_mailbox(self):
        """Every method on this layer is reachable over `call_kw`, by a
        portal user too; an internal user is the one it is for."""
        outsider = self.env['res.users'].create({
            'name': 'Buitenstaander',
            'login': 'outsider@company.test',
            'email': 'outsider@company.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_portal').id])],
        })
        self._mail()
        with self.assertRaises(AccessError):
            self.Conversation.with_user(outsider).conversation_messages(
                'crm.lead', self.lead.id)

    def test_notes_stay_out_of_a_screen_about_mail(self):
        self.env['mail.message'].create({
            'model': 'crm.lead',
            'res_id': self.lead.id,
            'message_type': 'comment',
            'body': '<p>Marge op regel 3 is krap</p>',
        })
        self.assertEqual(
            self.Conversation.search_conversations(mailbox_id=self.mailbox.id), [])

    # ------------------------------------------------------------- the tabs

    def _note(self, body='<p>Marge op regel 3 is krap</p>'):
        return self.env['mail.message'].create({
            'model': 'crm.lead',
            'res_id': self.lead.id,
            'message_type': 'comment',
            'body': body,
        })

    def test_the_mail_tab_is_the_correspondence_and_nothing_else(self):
        self._mail()
        self._note()
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        self.assertEqual([m['kind'] for m in thread['messages']], ['mail'])

    def test_everything_brings_the_notes_back(self):
        """The record pane lost its chatter, so this tab is where the notes
        went. If it cannot show them they exist nowhere on this screen.

        The lead logs its own creation, so this also pins the third kind: a
        record event, which the tab draws as one line rather than a card.
        """
        self._mail()
        self._note()
        kinds = set(m['kind'] for m in self.Conversation.read_conversation(
            'crm.lead', self.lead.id, scope='all')['messages'])
        self.assertEqual(kinds, {'mail', 'note', 'event'})

    def test_a_note_in_another_mailbox_s_conversation_is_still_a_note(self):
        """A note carries no mailbox, so running it through the mailbox
        filter would empty the tab that exists to show it."""
        self._mail()
        self._note()
        thread = self.Conversation.read_conversation(
            'crm.lead', self.lead.id, mailbox_id=self.mailbox.id, scope='all')
        self.assertIn('note', [m['kind'] for m in thread['messages']])
        self.assertIn('mail', [m['kind'] for m in thread['messages']])

    def test_an_outgoing_reply_is_mail_even_when_odoo_calls_it_a_comment(self):
        """The chatter posts a `comment`. One that went out over the wire is
        correspondence, and filing it under "internal note" is the mistake on
        this screen a customer eventually reads about."""
        note = self._note(body='<p>Bevestigd, drie weken.</p>')
        note.write({'x_direction': 'outgoing', 'x_mailbox_id': self.mailbox.id})
        thread = self.Conversation.read_conversation(
            'crm.lead', self.lead.id, scope='all')
        kinds = {m['id']: m['kind'] for m in thread['messages']}
        self.assertEqual(kinds[note.id], 'mail')
        self.assertNotIn('note', kinds.values())

    def test_files_and_activities_ride_along_with_every_tab(self):
        """The counts are drawn on the strip itself, so they have to be the
        same whichever tab is open. A number that moves when you click another
        tab reads as a bug."""
        attachment = self.env['ir.attachment'].create({
            'name': 'offerte.pdf',
            'raw': b'%PDF-',
        })
        self._mail().write({'attachment_ids': [(6, 0, attachment.ids)]})
        self.env['mail.activity'].create({
            # `res_model` is related to `res_model_id` and writing it alone
            # leaves the column NULL, which the model's own check constraint
            # refuses.
            'res_model_id': self.env['ir.model']._get_id('crm.lead'),
            'res_id': self.lead.id,
            'activity_type_id': self.env.ref('mail.mail_activity_data_todo').id,
            'summary': 'Levertijd navragen',
            'user_id': self.env.user.id,
        })
        for scope in ('mail', 'all'):
            thread = self.Conversation.read_conversation(
                'crm.lead', self.lead.id, scope=scope)
            self.assertEqual(thread['files']['ids'], attachment.ids, scope)
            # The rows are Odoo's own attachment store format, which is what
            # the tab's `AttachmentList` reads.
            self.assertEqual(
                [f['name'] for f in thread['files']['store']['ir.attachment']],
                ['offerte.pdf'], scope)
            self.assertEqual([a['summary'] for a in thread['activities']],
                             ['Levertijd navragen'], scope)

    def test_the_activities_tab_reads_the_store_payload_through_one_name(self):
        """The Activities tab hands the ids back and asks for Odoo's own store
        payload. The method Odoo's list called is `activity_format` up to 19
        and a Store field list on 20, so the tab asks this model, which knows
        the series, and gets the same shape on every one of them."""
        activity = self.env['mail.activity'].create({
            'res_model_id': self.env['ir.model']._get_id('crm.lead'),
            'res_id': self.lead.id,
            'activity_type_id': self.env.ref('mail.mail_activity_data_todo').id,
            'summary': 'Levertijd navragen',
            'user_id': self.env.user.id,
        })
        payload = self.Conversation.activity_store(activity.ids)
        self.assertEqual([a['summary'] for a in payload['mail.activity']],
                         ['Levertijd navragen'])
        self.assertEqual(self.Conversation.activity_store([]), {})

    def test_a_file_on_the_record_and_not_on_a_message_is_still_on_the_tab(self):
        """The tab lists what the chatter's file box lists: the record's own
        attachments. Reading only the messages made a file somebody attached
        from this screen disappear on the very next read."""
        self._mail()
        attachment = self.env['ir.attachment'].create({
            'name': 'tekening.pdf',
            'raw': b'%PDF-',
            'res_model': 'crm.lead',
            'res_id': self.lead.id,
        })
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        self.assertEqual(thread['files']['ids'], attachment.ids)

    def test_a_conversation_with_neither_says_so_with_empty_lists(self):
        self._mail()
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        self.assertEqual(thread['files'], {'ids': [], 'store': {}})
        self.assertEqual(thread['activities'], [])

    # -------------------------------------------------- the reply we sent

    def _sent_reply(self, subject='Re: Offerte', message_type='comment',
                    is_internal=False):
        """A reply written on this screen: a chatter post that went out.

        Odoo types every chatter post `comment`, or `auto_comment` when a
        template wrote it. Nothing gives it `message_type = 'email'` -- the
        sync reserves that for what it imported -- so `x_direction`, stamped
        by `mail.mail` once the provider accepted it, is the only column that
        says this mail left the building.
        """
        return self.env['mail.message'].create({
            'model': 'crm.lead',
            'res_id': self.lead.id,
            'message_type': message_type,
            'is_internal': is_internal,
            # Given, not computed: 18's mail.message.create looks the reply-to
            # up on the record for every type but user_notification, and for
            # that one it asks an empty recordset for the lead's id (KeyError).
            # Odoo's own notify path hands the value in, so this does the same.
            'reply_to': False,
            'subject': subject,
            'body': '<p>De levertijd is drie weken.</p>',
            'x_direction': 'outgoing',
            'x_mailbox_id': self.mailbox.id,
        })

    def test_a_reply_this_screen_sent_is_in_the_conversation(self):
        """The one message the reader looks for after pressing Send."""
        self._mail()
        self._sent_reply()
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        self.assertEqual([m['subject'] for m in thread['messages']],
                         ['Re: Offerte', 'Offerte'])
        self.assertEqual([m['kind'] for m in thread['messages']],
                         ['mail', 'mail'])

    def test_a_reply_this_screen_sent_is_in_sent(self):
        """Sent is where somebody looks when the conversation does not show
        it, so it has to be the same answer."""
        self._sent_reply()
        rows = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, folder='sent')
        self.assertEqual([row['subject'] for row in rows], ['Re: Offerte'])
        counts = {row['id']: row['count'] for row in self.Conversation.folder_counts(
            mailbox_id=self.mailbox.id)}
        self.assertEqual(counts['sent'], 1)

    def test_inbox_and_sent_are_counted_from_one_query_and_the_cap_holds_for_both(self):
        """One grouping query answers both numbers, and the cap on it must
        not lose Sent.

        The query returns `COUNT_CAP + 1` conversations at most, so a count
        that read them newest-first would miss a Sent conversation older than
        the page. They come back Sent-first instead: with the cap at two and
        the one conversation we wrote in the oldest of four, Inbox is capped
        and Sent still says one.
        """
        oldest = self.env['crm.lead'].create({
            'name': 'Oudste', 'partner_id': self.customer.id})
        written = self._mail(record=oldest, direction='outgoing', subject='Offerte')
        written.date = written.date - timedelta(days=1)
        for index in range(3):
            self._mail(record=self.env['crm.lead'].create({
                'name': f'Lead {index}', 'partner_id': self.customer.id,
            }))
        with patch('odoo.addons.pan_mail_pro.models.pan_mail_conversation.COUNT_CAP', 2):
            folders = {row['id']: row for row in self.Conversation.folder_counts(
                mailbox_id=self.mailbox.id)}
        self.assertEqual((folders['inbox']['count'], folders['inbox']['capped']),
                         (2, True))
        self.assertEqual((folders['sent']['count'], folders['sent']['capped']),
                         (1, False), 'the oldest conversation is still in Sent')

        # And the same numbers, uncapped, agree with the lists they sit beside.
        folders = {row['id']: row for row in self.Conversation.folder_counts(
            mailbox_id=self.mailbox.id)}
        self.assertEqual(folders['inbox']['count'], 4)
        self.assertEqual(folders['sent']['count'], len(
            self.Conversation.search_conversations(
                mailbox_id=self.mailbox.id, folder='sent')))

    def test_the_sent_count_reads_the_direction_that_sorts_last(self):
        """The one-query count takes the maximum direction per conversation
        and calls it Sent when that is `outgoing`. That holds while
        `outgoing` is the value that sorts last; a third value or a rename
        that breaks it must fail here and not on a customer's mailbox list.
        """
        values = [value for value, _label in
                  self.env['mail.message']._fields['x_direction'].selection]
        self.assertIn('outgoing', values)
        self.assertEqual(max(values), 'outgoing')

    def test_a_template_mail_is_correspondence_too(self):
        """A quote sent from the record is an `auto_comment`, and the customer
        reads it as mail like any other."""
        self._sent_reply(subject='Offerte S00031', message_type='auto_comment')
        rows = self.Conversation.search_conversations(mailbox_id=self.mailbox.id)
        self.assertEqual([row['subject'] for row in rows], ['Offerte S00031'])

    def test_a_note_that_was_mailed_to_followers_is_still_a_note(self):
        """Odoo mails an internal note to the followers, so it goes out too --
        and an assignment notification with it. Neither is correspondence."""
        self._mail()
        self._sent_reply(subject='Marge is krap', is_internal=True)
        self._sent_reply(subject='Toegewezen', message_type='user_notification')
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        self.assertEqual([m['subject'] for m in thread['messages']], ['Offerte'])

    def test_door_1_counts_the_reply_it_sent(self):
        """Open in mail reads the same definition, or the button disagrees
        with the screen it opens."""
        self._mail()
        self._sent_reply()
        door = self.Conversation.record_conversations('crm.lead', self.lead.id)
        self.assertEqual(door['here'], 2)

    # ----------------------------------------------------------------- access

    def _mailbox_manager(self, login):
        """Someone the screen is for: reads a mailbox, not the CRM.

        This is the user the layer has to be right about. A plain internal
        user sees nothing because Odoo hides the messages from them, which
        would let a layer that shows nobody anything pass this file.
        """
        return self.env['res.users'].create({
            'name': login,
            'login': login,
            'email': login,
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id,
                                  self.manager_group.id])],
        })

    def test_a_plain_user_reads_what_odoo_lets_them_read(self):
        """The Inbox is every internal user's since 19.0.27.0.0, and no
        group of this module decides what they see: a user with no Mail Pro
        right at all reads the mail on a contact, which Odoo lets them open,
        and nothing of the lead, which it does not.
        """
        self._mail()
        on_contact = self._mail(record=self.customer, subject='For everyone')
        reader = self.env['res.users'].create({
            'name': 'plain@company.test',
            'login': 'plain@company.test',
            'email': 'plain@company.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })

        as_reader = self.Conversation.with_user(reader)
        rows = as_reader.search_conversations(mailbox_id=self.mailbox.id)
        self.assertEqual([row['subject'] for row in rows], ['For everyone'])
        thread = as_reader.read_conversation('res.partner', self.customer.id)
        self.assertEqual([m['id'] for m in thread['messages']], [on_contact.id])
        self.assertEqual(
            as_reader.read_conversation('crm.lead', self.lead.id)['messages'], [])

    def test_access_is_the_orm_s(self):
        """The test this layer exists to pass.

        A mailbox manager with no CRM access sees the mail on a contact they
        may read and nothing at all of the lead: no message, no conversation,
        no record chip. Nothing here calls `sudo()` to answer a question, so
        the rule is Odoo's own and stays right when the record's rules change.
        """
        self._mail()
        self._mail(record=self.customer, subject='Not a lead')
        reader = self._mailbox_manager('sam@company.test')

        as_reader = self.Conversation.with_user(reader)
        rows = as_reader.search_conversations(mailbox_id=self.mailbox.id)
        self.assertEqual([row['subject'] for row in rows], ['Not a lead'],
                         'the positive control: they do see mail they may read')
        self.assertNotIn('crm.lead', [row['model'] for row in rows])

        thread = as_reader.read_conversation('crm.lead', self.lead.id)
        self.assertEqual(thread['messages'], [])
        self.assertEqual(thread['records'], [], 'not even the record name')

    def test_a_record_the_reader_may_not_open_is_closed_on_every_door(self):
        """The four reads that go further than `read_conversation` and could
        each leak on their own: marking read writes, unfolding lists, door 1
        counts through a `sudo()` index, and the Files tab reads attachments
        through a `sudo()`. Each one starts from a search as the reader, so a
        lead they may not open gives every one of them nothing -- and the
        unread mail on it stays unread, because a conversation you cannot
        read is a conversation you cannot mark.
        """
        attachment = self.env['ir.attachment'].create({
            'name': 'vertrouwelijk.pdf', 'raw': b'%PDF-',
        })
        message = self._mail(subject='Not for Sam')
        message.write({'attachment_ids': [(6, 0, attachment.ids)],
                       'x_is_read': False})
        self.env['ir.attachment'].create({
            'name': 'tekening.pdf', 'raw': b'%PDF-',
            'res_model': 'crm.lead', 'res_id': self.lead.id,
        })
        reader = self._mailbox_manager('sam.doors@company.test')
        as_reader = self.Conversation.with_user(reader)

        marked = as_reader.set_read('crm.lead', self.lead.id)
        self.assertEqual(marked['count'], 0)
        self.assertEqual(marked['message_ids'], [])
        self.assertFalse(message.x_is_read, 'nothing was marked read')
        marked = as_reader.set_read('crm.lead', self.lead.id, read=False)
        self.assertEqual(marked['count'], 0)

        self.assertEqual(as_reader.conversation_messages('crm.lead', self.lead.id), [])

        door = as_reader.record_conversations('crm.lead', self.lead.id)
        self.assertEqual(door['here'], 0)
        self.assertEqual(door['threads'], 0, 'the index is not asked for a record they cannot read')
        self.assertEqual(door['conversations'], 0)

        thread = as_reader.read_conversation('crm.lead', self.lead.id)
        self.assertEqual(thread['files'], {'ids': [], 'store': {}},
                         'neither the file on the mail nor the one on the record')

        # The positive control: the same calls by someone who may open it.
        self.assertEqual(self.Conversation.record_conversations(
            'crm.lead', self.lead.id)['here'], 1)
        self.assertEqual(len(self.Conversation.read_conversation(
            'crm.lead', self.lead.id)['files']['ids']), 2)

    # ---------------------------------------------------------- whose mailbox

    def _personal_mailbox(self, login):
        """A mailbox manager and the personal mailbox on their own address."""
        owner = self._mailbox_manager(login)
        mailbox = self.env['pan.mail.mailbox'].create({
            'email': login, 'provider': 'imap', 'owner_user_id': owner.id})
        self.assertEqual(mailbox.mailbox_type, 'personal')
        return owner, mailbox

    def _may_read_every_lead(self, user):
        user.write({groups_field(self.env): [
            (4, self.env.ref('sales_team.group_sale_salesman_all_leads').id)]})

    def test_a_colleague_s_mailbox_shows_its_linked_mail_and_nothing_else(self):
        """The rule, from the side of the person it keeps out.

        A mail linked to its contact is one the matcher could not place, and a
        contact is readable by everyone, so Odoo's own rule showed every unplaced mail
        of a colleague's mailbox to every manager. In somebody else's
        mailbox only the linked mail is on screen, on every door the Inbox
        has, and the counts beside the folders agree with the list.
        """
        owner, theirs = self._personal_mailbox('anna@company.test')
        self._mail(record=self.customer, subject='Only on the contact',
                   mailbox=theirs)
        self._mail(subject='On the lead', mailbox=theirs)
        reader = self._mailbox_manager('sam.whose@company.test')
        self._may_read_every_lead(reader)
        as_reader = self.Conversation.with_user(reader)

        rows = as_reader.search_conversations(mailbox_id=theirs.id)
        self.assertEqual([row['subject'] for row in rows], ['On the lead'],
                         'the positive control: linked mail on a readable record')
        rows = as_reader.search_conversations(in_a_mailbox=True)
        self.assertEqual(rows, [],
                         'All mailboxes is the list, and the list leaves it out')
        counts = {entry['id']: entry['count']
                  for entry in as_reader.folder_counts(mailbox_id=theirs.id)}
        self.assertEqual(counts['inbox'], 1)
        on_contact = self._search_filter('on_contact')
        self.assertEqual(as_reader.search_conversations(
            mailbox_id=theirs.id, **on_contact), [])

        # Every other door: reading, unfolding, marking, door 1.
        self.assertEqual(as_reader.read_conversation(
            'res.partner', self.customer.id, mailbox_id=theirs.id)['messages'], [])
        self.assertEqual(as_reader.conversation_messages(
            'res.partner', self.customer.id, mailbox_id=theirs.id), [])
        self.assertEqual(as_reader.set_read(
            'res.partner', self.customer.id, mailbox_id=theirs.id)['count'], 0)
        self.assertEqual(as_reader.record_conversations(
            'res.partner', self.customer.id)['here'], 0)

    def _salesperson(self, login):
        """A plain user who reads every lead and manages no mailbox: the
        mailbox rule shows them their own mailbox and the team's."""
        return self.env['res.users'].create({
            'name': login, 'login': login, 'email': login,
            groups_field(self.env): [(6, 0, [
                self.env.ref('base.group_user').id,
                self.env.ref('sales_team.group_sale_salesman_all_leads').id])]})

    def test_a_thread_with_a_colleague_s_mailbox_opens_for_a_plain_user(self):
        """Both write with the customer on one lead, so the thread holds mail
        from a mailbox the reader may not open. They read the mail on the
        lead, so they read the thread, and learn nothing about the mailbox
        but what the mail itself says."""
        owner, theirs = self._personal_mailbox('anna.thread@company.test')
        plain = self._mail(subject='Via Anna', mailbox=theirs)
        addressed = self._mail(subject='To Anna', mailbox=theirs)
        addressed.x_email_to = 'anna.thread@company.test'
        team = self._mail(subject='Via the team')
        reader = self._salesperson('bob.thread@company.test')
        self.env.invalidate_all()
        as_reader = self.Conversation.with_user(reader)

        rows = {row['id']: row for row in as_reader.read_conversation(
            'crm.lead', self.lead.id)['messages']}
        self.assertEqual(set(rows), {plain.id, addressed.id, team.id})
        self.assertEqual((rows[plain.id]['mailbox'], rows[plain.id]['mailbox_id'],
                          rows[plain.id]['recipients']), ('', False, ''))
        self.assertEqual((rows[addressed.id]['mailbox'], rows[addressed.id]['mailbox_id']),
                         ('anna.thread@company.test', False))
        self.assertEqual(rows[team.id]['mailbox_id'], self.mailbox.id)

        # The other doors: Mail + notes, the list, the unfolded rows, door 1.
        self.env.invalidate_all()
        with_notes = as_reader.read_conversation('crm.lead', self.lead.id, scope='all')
        self.assertLessEqual(set(rows), {row['id'] for row in with_notes['messages']})
        self.env.invalidate_all()
        listed = as_reader.search_conversations(mailbox_id=theirs.id)
        self.assertEqual([row['mailbox_id'] for row in listed], [False])
        self.env.invalidate_all()
        self.assertEqual(len(as_reader.conversation_messages('crm.lead', self.lead.id)), 3)
        self.env.invalidate_all()
        self.assertEqual(as_reader.record_conversations('crm.lead', self.lead.id)['here'], 3)

        # A manager may read the mailbox, so nothing changes for them.
        self.env.invalidate_all()
        manager = self._mailbox_manager('sam.thread@company.test')
        self._may_read_every_lead(manager)
        seen = self.Conversation.with_user(manager).read_conversation(
            'crm.lead', self.lead.id)['messages']
        self.assertEqual({row['id']: row['mailbox_id'] for row in seen}[plain.id], theirs.id)

    def test_mail_and_notes_shows_a_plain_user_the_changes_they_may_see(self):
        """Tracking rows are an administrator's model; Odoo's chatter reads
        them as the system and leaves out the fields the reader may not see."""
        if 'tracking_value_ids' not in self.env['mail.message']._fields:
            self.skipTest('20 keeps tracked changes in an addon of its own')
        self.env['mail.message'].create({
            'model': 'crm.lead', 'res_id': self.lead.id, 'message_type': 'notification',
            'tracking_value_ids': [(0, 0, {
                'field_id': self.env['ir.model.fields']._get('crm.lead', 'email_from').id,
                'old_value_char': 'old@client.test', 'new_value_char': 'new@client.test'})]})
        self.env.invalidate_all()
        rows = self.Conversation.with_user(
            self._salesperson('bob.notes@company.test')).read_conversation(
                'crm.lead', self.lead.id, scope='all')['messages']
        changes = [change for row in rows for change in row.get('tracking', [])]
        self.assertIn(('old@client.test', 'new@client.test'),
                      [(change['old'], change['new']) for change in changes])

    def test_a_team_notification_mailbox_keeps_its_name_for_everybody(self):
        """`mailbox_type` calls the ticked mailbox personal, so the rule hides
        it from a plain user; it is the team's all the same."""
        owner = self._mailbox_manager('anna.ticks@company.test')
        team = self.env['pan.mail.mailbox'].create({
            'email': 'sales.ticked@company.test', 'provider': 'imap',
            'owner_user_id': owner.id, 'is_notification_mailbox': True})
        self._mail(mailbox=team)
        self.env.invalidate_all()
        rows = self.Conversation.with_user(
            self._salesperson('bob.team@company.test')).read_conversation(
                'crm.lead', self.lead.id)['messages']
        self.assertEqual([row['mailbox'] for row in rows], ['sales.ticked@company.test'])

    def test_the_mailbox_list_is_yours_and_the_team_s(self):
        """Daniel's call: an administrator is a Mailbox Manager and sees
        every mailbox in Settings, but the Inbox lists only their own
        personal mailbox and the shared ones. The linked mail of a
        colleague's mailbox stays on its record."""
        owner, theirs = self._personal_mailbox('anna.list@company.test')
        reader, mine = self._personal_mailbox('sam.list@company.test')
        admin = self.env.ref('base.user_admin')

        for user, own in ((reader, mine), (admin, None)):
            with self.subTest(user=user.login):
                listed = {row['email'] for row in
                          self.Conversation.with_user(user).inbox_mailboxes()}
                self.assertIn(self.mailbox.email, listed, 'the shared mailbox')
                self.assertNotIn(theirs.email, listed, "a colleague's")
                if own:
                    self.assertIn(own.email, listed, 'their own')
                self.assertTrue(self.env['pan.mail.mailbox'].with_user(user)
                                .search([('id', '=', theirs.id)]),
                                'Settings still lists it')

        self._may_read_every_lead(reader)
        self._mail(subject='On the lead', mailbox=theirs)
        self.assertTrue(
            self.Conversation.with_user(reader).read_conversation(
                'crm.lead', self.lead.id)['messages'],
            'the record still shows the mail')

    def test_linked_is_not_enough_the_record_has_to_be_theirs_to_read(self):
        """The second clause of the rule stays Odoo's: linked to a lead the
        reader may not open is as closed as unlinked."""
        owner, theirs = self._personal_mailbox('anna.crm@company.test')
        self._mail(subject='On a lead they may not open', mailbox=theirs)
        reader = self._mailbox_manager('sam.nocrm@company.test')
        rows = self.Conversation.with_user(reader).search_conversations(
            mailbox_id=theirs.id)
        self.assertEqual(rows, [])

    def test_the_owner_reads_the_whole_of_their_own_mailbox(self):
        """The rule, from the side of the person it is for: the unlinked
        mail is on screen for the one person whose mailbox it came from."""
        owner, mine = self._personal_mailbox('anna.own@company.test')
        self._may_read_every_lead(owner)
        self._mail(record=self.customer, subject='Only on the contact', mailbox=mine)
        self._mail(subject='On the lead', mailbox=mine)
        as_owner = self.Conversation.with_user(owner)

        rows = as_owner.search_conversations(mailbox_id=mine.id)
        self.assertEqual(sorted(row['subject'] for row in rows),
                         ['On the lead', 'Only on the contact'])
        counts = {entry['id']: entry['count']
                  for entry in as_owner.folder_counts(mailbox_id=mine.id)}
        self.assertEqual(counts['inbox'], 2)
        on_contact = self._search_filter('on_contact')
        rows = as_owner.search_conversations(
            mailbox_id=mine.id, **on_contact)
        self.assertEqual([row['subject'] for row in rows], ['Only on the contact'])

    def test_a_cc_in_a_colleague_s_mailbox_is_on_screen_for_its_recipient(self):
        """#435. To Anna, Cc Sam: the dedup files the one copy in Anna's
        personal mailbox, linked to the contact only. Sam's own mailbox meets
        the same mail on its next sync, which puts Sam on the recipients, and
        from then on Sam reads it -- a stranger to the mail still does not."""
        owner, theirs = self._personal_mailbox('anna.cc@company.test')
        reader, mine = self._personal_mailbox('sam.cc@company.test')
        stranger = self._mailbox_manager('kim.cc@company.test')
        cc = self._mail(record=self.customer, subject='Urenschrijven', mailbox=theirs)

        def subjects(user):
            read = self.Conversation.with_user(user).read_conversation(
                'res.partner', self.customer.id, mailbox_id=mine.id)
            return [row['subject'] for row in read['messages']]

        self.assertEqual(subjects(reader), [], 'the bug: hidden before the copy is seen')
        self.env['pan.mail.fetcher']._note_copy(mine, cc)
        self.assertIn(reader.partner_id, cc.partner_ids)
        self.assertEqual(subjects(reader), ['Urenschrijven'])
        self.assertEqual(subjects(stranger), [], 'nobody else gains anything')

    def test_a_shared_mailbox_s_unlinked_mail_is_the_team_s(self):
        """The hard call, pinned: a shared mailbox has no owner, so its
        contact-only mail is the pile every manager may work through."""
        self._mail(record=self.customer, subject='Only on the contact')
        reader = self._mailbox_manager('sam.shared@company.test')
        rows = self.Conversation.with_user(reader).search_conversations(
            mailbox_id=self.mailbox.id)
        self.assertEqual([row['subject'] for row in rows], ['Only on the contact'])

    def test_mail_in_no_mailbox_is_still_on_the_record_s_door(self):
        """The one row the clause must never drop: what the chatter sent
        before this module was installed is in no mailbox, and door 1 opens
        on it."""
        message = self._mail(record=self.customer, subject='Before Mail Pro')
        message.x_mailbox_id = False
        reader = self._mailbox_manager('sam.before@company.test')
        as_reader = self.Conversation.with_user(reader)
        self.assertEqual(as_reader.record_conversations(
            'res.partner', self.customer.id)['here'], 1)
        rows = as_reader.search_conversations(
            record_model='res.partner', record_id=self.customer.id)
        self.assertEqual([row['subject'] for row in rows], ['Before Mail Pro'])

    def test_the_inbox_is_for_people_who_read_a_mailbox(self):
        """A group on a menu is not an access rule, so the methods check too:
        a portal user is refused, whatever the menu says."""
        stranger = self.env['res.users'].create({
            'name': 'Nina Nobody',
            'login': 'nina@company.test',
            'email': 'nina@company.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_portal').id])],
        })
        with self.assertRaises(AccessError):
            self.Conversation.with_user(stranger).search_conversations()

    # ---------------------------------------------------------------- remedy

    def test_a_database_behind_its_code_says_so_and_says_what_to_do(self):
        """The failure a deploy without an upgrade produces is nameable.

        Every query in this layer then dies on a missing column, and the
        banner's own words cannot diagnose that. `failure_remedy` can, from
        two version strings and no `pan_mail_*` table at all.
        """
        module = self.env['ir.module.module'].sudo().search(
            [('name', '=', 'pan_mail_pro')], limit=1)
        # `latest_version` is the string in the database, whatever its name
        # suggests. Setting it back is what a deploy without an upgrade does.
        module.write({'latest_version': '19.0.0.0.1'})
        remedy = self.Conversation.failure_remedy()
        self.assertIn('19.0.0.0.1', remedy, 'it names the version the database is on')
        self.assertIn(module.installed_version, remedy, 'and the one on disk')
        self.assertIn('Upgrade', remedy, 'and the button that fixes it')

    def test_a_database_that_is_up_to_date_offers_no_remedy(self):
        """A remedy we cannot name is worse than none: it sends the reader
        somewhere that is not where the problem is."""
        self.assertEqual(self.Conversation.failure_remedy(), '')

    def test_the_remedy_is_for_people_who_read_a_mailbox(self):
        """Same door as every other method here, for the same reason."""
        stranger = self.env['res.users'].create({
            'name': 'Nils Nobody',
            'login': 'nils@company.test',
            'email': 'nils@company.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_portal').id])],
        })
        with self.assertRaises(AccessError):
            self.Conversation.with_user(stranger).failure_remedy()

    def test_a_page_is_a_page(self):
        """`limit` arrives over RPC, and the queries under it are not free."""
        for index in range(3):
            self._mail(record=self.env['crm.lead'].create({
                'name': f'Lead {index}', 'partner_id': self.customer.id,
            }))
        rows = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id, limit=10 ** 9)
        self.assertLessEqual(len(rows), 200)

    # ------------------------------------------------------------------ doors

    def test_record_conversations_says_nothing_when_there_is_nothing(self):
        """Door 1 draws no line at all on a record without mail."""
        empty = self.Conversation.record_conversations('crm.lead', self.lead.id)
        self.assertEqual(empty['here'], 0)
        self.assertEqual(empty['elsewhere'], 0)

    def test_record_conversations_counts_what_is_here(self):
        self._mail()
        self._mail(subject='Re: Offerte', direction='outgoing')
        door = self.Conversation.record_conversations('crm.lead', self.lead.id)
        self.assertEqual(door['here'], 2)
        self.assertEqual(door['threads'], 1,
                         'mail with no thread indexed is still one conversation')
        # Everything is on this record, so the client draws no extra line.
        self.assertEqual(door['elsewhere'], 0)
        self.assertEqual(door['partner_id'], self.customer.id,
                         'the customer, not whoever happened to reply last')

    def test_a_thread_that_crossed_two_records_says_so(self):
        """The chip row and the door's count both come from the index.

        This is the one place that reads a table the ORM does not fence, so it
        is the one place worth a test of its own.

        The two links sit in two mailboxes on purpose: `pan.mail.thread.link`
        is unique on (provider, mailbox, thread), so one mailbox maps a thread
        to exactly one record. A thread reaching two records is the case where
        sales@ and support@ both saw it, and the key that may cross a mailbox
        is the `references` root, never the provider's own handle.
        """
        other = self.env['crm.lead'].create({
            'name': 'Same thread, other record', 'partner_id': self.customer.id,
        })
        second_mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'help@company.test',
            'provider': 'imap',
            'mailbox_type': 'shared',
        })
        here = self._mail()
        there = self._mail(record=other, subject='Re: Offerte')
        for message, record, mailbox in ((here, self.lead, self.mailbox),
                                         (there, other, second_mailbox)):
            self.env['pan.mail.thread.link'].create({
                'provider': 'imap',
                'mailbox_id': mailbox.id,
                'thread_id': '<root-shared@vandermolen.test>',
                'key_type': 'rfc',
                'model': record._name,
                'res_id': record.id,
                'last_message_id': message.id,
            })

        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        self.assertEqual(len(thread['records']), 2, 'both records are chips')

        door = self.Conversation.record_conversations('crm.lead', self.lead.id)
        self.assertEqual(door['elsewhere'], 1, 'one message sits elsewhere')

    def _link(self, thread_id, key_type='rfc', record=None, mailbox=None):
        """One row of the thread index, the way `record_all` writes them."""
        record = record if record is not None else self.lead
        return self.env['pan.mail.thread.link'].create({
            'provider': 'imap',
            'mailbox_id': (mailbox or self.mailbox).id,
            'thread_id': thread_id,
            'key_type': key_type,
            'model': record._name,
            'res_id': record.id,
        })

    def test_the_button_counts_the_threads_on_this_record(self):
        """Two exchanges filed on one lead is two threads, and that is the
        number Open in mail needs: one conversation it can open, several and
        the reader picks. `conversations` answers the other question -- how
        many records the mail touched -- and stays 1."""
        self._mail()
        self._link('<offerte-root@vandermolen.test>')
        self._link('<storing-root@vandermolen.test>')
        door = self.Conversation.record_conversations('crm.lead', self.lead.id)
        self.assertEqual(door['threads'], 2)
        self.assertEqual(door['conversations'], 1)

    def test_one_thread_two_mailboxes_is_one_thread(self):
        """sales@ and support@ both saw it, so there are two rows and one
        conversation. The References root is what says so; the provider's own
        handle means something else in the other mailbox, which is why the
        count is not taken from it."""
        self._mail()
        support = self.env['pan.mail.mailbox'].create({
            'email': 'support@company.test',
            'provider': 'imap',
            'mailbox_type': 'shared',
        })
        self._link('<offerte-root@vandermolen.test>')
        self._link('<offerte-root@vandermolen.test>', mailbox=support)
        door = self.Conversation.record_conversations('crm.lead', self.lead.id)
        self.assertEqual(door['threads'], 1)

    def test_a_provider_handle_is_not_a_second_thread(self):
        """One conversation carries a row per handle -- Graph's own and the
        References root. Counting rows would say two."""
        self._mail()
        self._link('AAQkAGI2...', key_type='provider')
        self._link('<offerte-root@vandermolen.test>')
        door = self.Conversation.record_conversations('crm.lead', self.lead.id)
        self.assertEqual(door['threads'], 1)

    def test_a_provider_without_a_handle_still_counts(self):
        """IMAP mints no thread id, so the root is stored as its provider
        key. A count that only read `rfc` rows would report nothing."""
        self._mail()
        self._link('<offerte-root@vandermolen.test>', key_type='provider')
        door = self.Conversation.record_conversations('crm.lead', self.lead.id)
        self.assertEqual(door['threads'], 1)

    def test_the_list_narrows_to_one_record(self):
        """What door 1 opens when the record carries more than one thread:
        the Inbox, listing this record's mail and nobody else's."""
        other = self.env['crm.lead'].create({
            'name': 'Another lead', 'partner_id': self.customer.id,
        })
        self._mail()
        self._mail(record=other, subject='Nieuwe aanvraag')
        rows = self.Conversation.search_conversations(
            mailbox_id=self.mailbox.id,
            record_model='crm.lead', record_id=self.lead.id)
        self.assertEqual([(row['model'], row['res_id']) for row in rows],
                         [('crm.lead', self.lead.id)])

    def test_a_record_chip_carries_the_icon_of_its_app(self):
        """The chip shows the tile of the app whose menu opens the model:
        a lead wears CRM's icon, and a contact wears Contacts', not the cube
        of `base`, the module that happens to define it."""
        self._mail()
        thread = self.Conversation.read_conversation('crm.lead', self.lead.id)
        chip = thread['records'][0]
        self.assertEqual(chip['model'], 'crm.lead')
        self.assertEqual(chip['icon'], '/crm/static/description/icon.png')
        self.assertEqual(self.Conversation._model_icon('res.partner'),
                         '/contacts/static/description/icon.png',
                         "a contact is a Contacts record to the reader, not base's")
        # A base model with no app around it would show base's cube, and no
        # icon reads better than one that names nothing.
        with patch.object(type(self.Conversation), '_app_icon_by_menu',
                          return_value=False):
            self.assertFalse(self.Conversation._model_icon('res.partner'))
        self.assertFalse(self.Conversation._model_icon('no.such.model'),
                         'an unknown model gets no icon, not a broken image')

    def test_the_chips_a_reader_may_not_open_are_not_there(self):
        other = self.env['crm.lead'].create({
            'name': 'Hidden', 'partner_id': self.customer.id,
        })
        second_mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'hidden@company.test',
            'provider': 'imap',
            'mailbox_type': 'shared',
        })
        on_contact = self._mail(record=self.customer)
        hidden = self._mail(record=other)
        for message, record, mailbox in ((on_contact, self.customer, self.mailbox),
                                         (hidden, other, second_mailbox)):
            self.env['pan.mail.thread.link'].create({
                'provider': 'imap',
                'mailbox_id': mailbox.id,
                'thread_id': '<root-mixed@vandermolen.test>',
                'key_type': 'rfc',
                'model': record._name,
                'res_id': record.id,
                'last_message_id': message.id,
            })

        reader = self._mailbox_manager('rita@company.test')
        thread = self.Conversation.with_user(reader).read_conversation(
            'res.partner', self.customer.id)
        self.assertEqual([row['model'] for row in thread['records']],
                         ['res.partner'])

    # ------------------------------------------------------- a new mail's To

    def test_a_new_mail_on_a_contact_goes_to_that_contact(self):
        """The composer fills "To" from nothing; the pane has to."""
        self.assertEqual(
            self.Conversation.new_mail_recipients('res.partner', self.customer.id),
            [self.customer.id])

    def test_a_new_mail_on_a_record_goes_to_its_customer(self):
        self.assertEqual(
            self.Conversation.new_mail_recipients('crm.lead', self.lead.id),
            [self.customer.id])

    def test_a_new_mail_on_a_lead_with_only_an_address_makes_the_contact(self):
        """What accepting the chatter's suggestion does, without the click."""
        lead = self.env['crm.lead'].create({
            'name': 'Koelinstallatie',
            'email_from': 'Piet de Vries <piet@devries.test>',
        })
        ids = self.Conversation.new_mail_recipients('crm.lead', lead.id)
        self.assertEqual(len(ids), 1)
        partner = self.env['res.partner'].browse(ids)
        self.assertEqual(partner.email_normalized, 'piet@devries.test')
        # Asked twice, the same contact: no second Piet.
        self.assertEqual(self.Conversation.new_mail_recipients('crm.lead', lead.id), ids)

    def test_a_new_mail_on_a_record_with_nobody_goes_to_nobody(self):
        """An empty "To" the writer sees beats a guess they do not."""
        lead = self.env['crm.lead'].create({'name': 'Anoniem'})
        self.assertEqual(self.Conversation.new_mail_recipients('crm.lead', lead.id), [])
        self.assertEqual(self.Conversation.new_mail_recipients('crm.lead', 0), [])

    def test_a_new_mail_s_to_is_for_people_who_may_open_the_record(self):
        stranger = self.env['res.users'].create({
            'name': 'Nina Nobody',
            'login': 'nina.to@company.test',
            'email': 'nina.to@company.test',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })
        with self.assertRaises(AccessError):
            self.Conversation.with_user(stranger).new_mail_recipients(
                'crm.lead', self.lead.id)
        with self.assertRaises(AccessError):
            # No chatter, so no place for a mail: the model step refuses it.
            self.Conversation.new_mail_recipients('ir.config_parameter', 1)

    def test_a_new_mail_s_to_on_a_colleague_s_lead_makes_no_contact(self):
        """The record-level half of the check above.

        A salesperson sees their own leads and nobody else's (crm's own rule
        on "own documents only"), and may write on the model, so the model
        step lets them through. The record step must not: asking "who does
        a new mail on this lead go to" on a colleague's lead would answer
        with a colleague's prospect -- and, on a lead with only an address,
        would create the contact for it on the way.
        """
        reader = self._mailbox_manager('sam.sales@company.test')
        reader.write({groups_field(self.env): [(4, self.env.ref('sales_team.group_sale_salesman').id)]})
        theirs = self.env['crm.lead'].create({
            'name': 'Koelinstallatie',
            'email_from': 'Piet de Vries <piet@devries.test>',
            'user_id': self.env.user.id,
        })
        self.assertFalse(theirs.with_user(reader).has_access('read'),
                         'the fixture: a lead the reader may not open')
        as_reader = self.Conversation.with_user(reader)

        with self.assertRaises(AccessError):
            as_reader.new_mail_recipients('crm.lead', theirs.id)
        self.assertFalse(self.env['res.partner'].search(
            [('email_normalized', '=', 'piet@devries.test')]),
            'no contact was made for an address they may not see')

        # The positive control: on their own lead the same call answers,
        # so it is the record check that refused and not the model step.
        mine = self.env['crm.lead'].create({
            'name': 'Eigen lead',
            'email_from': 'Anna Jansen <anna@jansen.test>',
            'user_id': reader.id,
        })
        ids = as_reader.new_mail_recipients('crm.lead', mine.id)
        self.assertEqual(len(ids), 1)
        self.assertEqual(self.env['res.partner'].browse(ids).email_normalized,
                         'anna@jansen.test')



@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestInlineComposerView(TransactionCase):
    """The composer the Inbox mounts in its own pane instead of a dialog.

    A form view that is not in a dialog never renders the arch's `<footer>`,
    and nothing says so: the pane shows a composer with no paperclip and no
    template selector, and the server log is empty. The inline view moves the
    two controls a reply needs into the body. These assertions are what keeps
    it doing that.
    """

    def _arch(self):
        view = self.env.ref('pan_mail_pro.mail_compose_message_inline_form')
        return self.env['mail.compose.message'].get_view(view.id)['arch']

    def test_the_inline_composer_has_no_footer_left(self):
        arch = self._arch()
        self.assertNotIn('<footer', arch)
        self.assertIn('o_mailpro_composer_tools', arch)
        self.assertIn('mail_composer_attachment_selector', arch)

    def test_the_inline_composer_names_the_pane_s_controller(self):
        """The js_class is what hands the record to the pane's Send button."""
        self.assertIn('pan_mail_inline_composer_form', self._arch())

    def test_the_inline_composer_still_carries_send_from(self):
        """It is a primary view over mail's own, so this module's own
        extension of that form has to come with it -- a reply that cannot
        pick its mailbox sends from the wrong address."""
        self.assertIn('x_send_from_mailbox_id', self._arch())
