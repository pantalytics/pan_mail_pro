# -*- coding: utf-8 -*-
"""
Correcting a match, and what the correction buys.

The move itself is the boring half. The half worth testing is the thread link
it writes: after somebody files a conversation by hand, the *next* mail in it
must match at rule 3, exactly, without anyone being asked again. That is the
only part of triage that compounds, and it is invisible from the screen -- so
if it silently stopped happening, nothing would say so.

The rest of these are the three things `link_to` deliberately does not do,
each of which would be a quiet regression rather than a failure: it must not
subscribe anybody to the destination, it must not accept a caller who cannot
write that destination, and it must not move a note.
"""
import os
import re
import unittest.mock
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from odoo.addons.pan_mail_pro.models.pan_mail_matcher import RULE_THREAD_LINK_LEGACY
from .common import groups_field


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestLinkTo(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['pan.mail.domain'].set_domains(['company.test'])
        cls.Log = cls.env['pan.mail.routing.log']
        cls.customer = cls.env['res.partner'].create({
            'name': 'Vandermolen Techniek',
            'email': 'bart@vandermolen.test',
        })
        cls.mailbox = cls.env['pan.mail.mailbox'].create({
            'email': 'support@company.test',
            'provider': 'imap',
            'mailbox_type': 'shared',
        })
        cls.lead = cls.env['crm.lead'].create({
            'name': 'Asafdichtingen',
            'partner_id': cls.customer.id,
        })
        cls.manager_group = cls.env.ref('pan_mail_pro.group_mail_mailbox_manager')
        cls.env.user.sudo().write({groups_field(cls.env): [(4, cls.manager_group.id)]})

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    THREAD = '<root@vandermolen.test>'

    def _fallback_mail(self, subject='Storing aan de pers'):
        """A mail that landed on the contact because nothing matched.

        The exact shape the log records for `outcome = fallback`, including
        the thread link, because that link is what the correction repoints.
        """
        message = self.env['mail.message'].create({
            'model': 'res.partner',
            'res_id': self.customer.id,
            'message_type': 'email',
            'subject': subject,
            'body': '<p>De pers loopt vast.</p>',
            'author_id': self.customer.id,
            'email_from': self.customer.email,
            'x_direction': 'incoming',
            'x_mailbox_id': self.mailbox.id,
        })
        self.env['pan.mail.thread.link'].record(
            mailbox=self.mailbox, thread_id=self.THREAD,
            model='res.partner', res_id=self.customer.id,
            message=message, key_type='rfc',
        )
        log = self.Log.sudo().create({
            'mailbox_id': self.mailbox.id,
            'mail_message_id': message.id,
            'outcome': 'fallback',
            'subject': subject,
            'email_from': self.customer.email,
            'thread_id': self.THREAD,
        })
        return message, log

    # ------------------------------------------------------------------ #
    # What the correction buys
    # ------------------------------------------------------------------ #

    def test_link_to_moves_the_message(self):
        message, _log = self._fallback_mail()

        result = self.Log.link_to([message.id], 'crm.lead', self.lead.id)

        self.assertEqual(message.model, 'crm.lead')
        self.assertEqual(message.res_id, self.lead.id)
        self.assertEqual(result['name'], self.lead.display_name)

    def test_link_to_repoints_the_thread_so_the_next_mail_needs_nobody(self):
        """The whole point. One click, and rule 3 answers from then on."""
        message, _log = self._fallback_mail()
        self.Log.link_to([message.id], 'crm.lead', self.lead.id)

        decision = self.env['pan.mail.matcher']._match(
            {
                'message_id': '<second@vandermolen.test>',
                'thread_id': None,
                'subject': 'Re: Storing aan de pers',
                'headers': {'References': self.THREAD},
            },
            mailbox=self.mailbox,
        )

        self.assertEqual(decision['model'], 'crm.lead')
        self.assertEqual(decision['res_id'], self.lead.id)
        self.assertEqual(decision['rule'], 'thread_link')

    def test_link_to_marks_the_row_reviewed_and_drops_the_suggestion(self):
        """A corrected row is answered, so it stops asking."""
        message, log = self._fallback_mail()
        log.write({
            'suggested_model': 'crm.lead',
            'suggested_res_id': self.lead.id,
            'suggested_name': self.lead.display_name,
        })

        self.Log.link_to([message.id], 'crm.lead', self.lead.id)

        self.assertTrue(log.reviewed)
        self.assertTrue(log.corrected_at)
        self.assertFalse(log.suggested_model)

    def test_a_correction_is_counted_against_the_rule_it_overruled(self):
        """What the heartbeat reports per rule: decided, and overruled by hand."""
        message, log = self._fallback_mail()
        log.write({'rule': 'subject_participants'})
        since = fields.Datetime.now() - timedelta(hours=1)
        before = {r['rule']: r for r in self.Log.rule_counts_since(since)}
        self.assertEqual(before['subject_participants']['corrected'], 0)

        self.Log.link_to([message.id], 'crm.lead', self.lead.id)

        after = {r['rule']: r for r in self.Log.rule_counts_since(since)}
        self.assertEqual(after['subject_participants']['wins'], 1)
        self.assertEqual(after['subject_participants']['corrected'], 1)
        for row in after.values():
            self.assertEqual(set(row), {'rule', 'wins', 'corrected'})

    def test_a_fallback_counts_under_none(self):
        self._fallback_mail()
        since = fields.Datetime.now() - timedelta(hours=1)
        rows = {r['rule']: r for r in self.Log.rule_counts_since(since)}
        self.assertGreaterEqual(rows['none']['wins'], 1)

    def test_link_to_moves_the_whole_conversation_it_is_given(self):
        """Leaving half a thread behind splits it across two records."""
        first, _log = self._fallback_mail()
        second, _log2 = self._fallback_mail(subject='Re: Storing aan de pers')

        self.Log.link_to([first.id, second.id], 'crm.lead', self.lead.id)

        self.assertEqual(first.res_id, self.lead.id)
        self.assertEqual(second.res_id, self.lead.id)

    # ------------------------------------------------------------------ #
    # What it must not do
    # ------------------------------------------------------------------ #

    def test_link_to_subscribes_nobody(self):
        """Linking mail must not become a way to start notifying people.

        The same rule CC follows: a message arriving on a record is not a
        reason to put its author on that record's follower list.
        """
        message, _log = self._fallback_mail()
        before = set(self.lead.message_partner_ids.ids)

        self.Log.link_to([message.id], 'crm.lead', self.lead.id)

        self.assertEqual(set(self.lead.message_partner_ids.ids), before)

    def test_link_to_refuses_a_note(self):
        """Only correspondence is linked. A note belongs to its record."""
        note = self.env['mail.message'].create({
            'model': 'res.partner',
            'res_id': self.customer.id,
            'message_type': 'comment',
            'body': '<p>gebeld</p>',
        })
        with self.assertRaises(UserError):
            self.Log.link_to([note.id], 'crm.lead', self.lead.id)
        self.assertEqual(note.model, 'res.partner')

    def test_link_to_refuses_a_destination_that_is_gone(self):
        message, _log = self._fallback_mail()
        missing = self.lead.id
        self.lead.unlink()

        with self.assertRaises(UserError):
            self.Log.link_to([message.id], 'crm.lead', missing)

    def test_link_to_is_for_mailbox_managers(self):
        """The menu carries the group; the method has to carry it too.

        `link_to` answers `call_kw` from any session, so the group on the
        inbox's menu protects nothing on its own.
        """
        message, _log = self._fallback_mail()
        stranger = self.env['res.users'].create({
            'name': 'Buitenstaander',
            'login': 'linking-stranger',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })

        with self.assertRaises(AccessError):
            self.Log.with_user(stranger).link_to([message.id], 'crm.lead', self.lead.id)
        self.assertEqual(message.model, 'res.partner')

    # ------------------------------------------------------------------ #
    # Unlink: back to the contact
    # ------------------------------------------------------------------ #

    def test_unlink_is_a_move_to_the_contact(self):
        """"This belongs on no record" moves the conversation to its contact.

        Not to nothing: a message with no model is readable by its author and
        nobody else. The contact is where the fetcher lands unmatched mail,
        so it is the state the folder, the report and the suggestion already
        call unlinked -- and the thread link follows, so the next mail lands
        there too instead of on the lead somebody just said it does not
        belong to.
        """
        message = self.env['mail.message'].create({
            'model': 'crm.lead', 'res_id': self.lead.id,
            'message_type': 'email', 'subject': 'Storing aan de pers',
            'body': '<p>De pers loopt vast.</p>',
            'author_id': self.customer.id, 'email_from': self.customer.email,
            'x_direction': 'incoming', 'x_mailbox_id': self.mailbox.id,
        })
        self.env['pan.mail.thread.link'].record(
            mailbox=self.mailbox, thread_id=self.THREAD,
            model='crm.lead', res_id=self.lead.id,
            message=message, key_type='rfc',
        )
        self.Log.sudo().create({
            'mailbox_id': self.mailbox.id, 'mail_message_id': message.id,
            'outcome': 'threaded', 'subject': message.subject,
            'email_from': self.customer.email, 'thread_id': self.THREAD,
        })

        result = self.Log.link_to([message.id], 'res.partner', self.customer.id)

        self.assertEqual((message.model, message.res_id),
                         ('res.partner', self.customer.id))
        self.assertEqual(result['name'], self.customer.display_name)
        link = self.env['pan.mail.thread.link'].sudo().search([
            ('mailbox_id', '=', self.mailbox.id), ('thread_id', '=', self.THREAD)])
        self.assertEqual((link.model, link.res_id), ('res.partner', self.customer.id))

    # ------------------------------------------------------------------ #
    # Why: the rule names, in words
    # ------------------------------------------------------------------ #

    def test_every_rule_the_matcher_can_return_has_a_label(self):
        """The "Why?" line under an unlinked conversation reads `ROUTING_RULES`.

        A rule without a label shows its code there instead, which is what
        `record_reference` and `only_open_record` did for a release. The
        list of rules is the matcher's own `_match_rules()`, so a rule added
        there without a label here fails this test rather than the screen.
        The words are the screen's: a conversation is *linked*, never
        filed, and the pane is the conversation, not the thread.
        """
        from odoo.addons.pan_mail_pro.models.pan_mail_conversation import ROUTING_RULES

        rules = [name[len('_rule_'):]
                 for name in self.env['pan.mail.matcher']._match_rules()]
        self.assertTrue(rules, 'the matcher has rules')
        for rule in rules:
            with self.subTest(rule=rule):
                self.assertIn(rule, ROUTING_RULES, f'{rule} has no label')
                label = str(ROUTING_RULES[rule])
                self.assertTrue(label.strip(), f'{rule} has an empty label')
                self.assertNotIn('filed', label.lower(), 'the word is linked')
                self.assertNotIn('thread', label.lower(), 'the pane is the conversation')
        # `thread_link_legacy` is not a `_rule_*` method: `_rule_thread_link`
        # emits it as a candidate of its own when the hit came from the
        # provider's handle rather than the References root, so it reaches
        # the routing log and needs its label like the others.
        self.assertEqual(set(ROUTING_RULES), set(rules) | {RULE_THREAD_LINK_LEGACY},
                         'a label for a rule the matcher no longer has is dead text')

    def test_the_why_line_carries_the_label_as_a_plain_string(self):
        """The row goes over the wire, so a lazy translation has to have
        become a string by then. Every rule, so a code never reaches the
        screen in place of its words."""
        from odoo.addons.pan_mail_pro.models.pan_mail_conversation import ROUTING_RULES

        message, log = self._fallback_mail()
        for rule in ROUTING_RULES:
            with self.subTest(rule=rule):
                log.write({'rule': rule})
                rows = self.env['pan.mail.conversation']._rejected_for(message)
                self.assertEqual(len(rows), 1)
                self.assertIsInstance(rows[0]['rule_label'], str)
                self.assertEqual(rows[0]['rule_label'], str(ROUTING_RULES[rule]))
                self.assertNotEqual(rows[0]['rule_label'], rule,
                                    'the screen shows words, not the rule code')
        log.write({'rule': False})
        rows = self.env['pan.mail.conversation']._rejected_for(message)
        self.assertEqual(rows[0]['rule_label'], 'No rule')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestLinkPicker(TransactionCase):
    """The two steps of the picker: which kind of record, then which record.

    Both answer over RPC, so both are reachable by anyone with a session, and
    the second one takes a model name from the caller. Step two itself is
    Odoo's own record picker; what this module adds to it is the head start,
    the correspondent's own records, which is the only part of this screen
    that saves a search.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['pan.mail.domain'].set_domains(['company.test'])
        cls.Conversation = cls.env['pan.mail.conversation']
        cls.customer = cls.env['res.partner'].create({
            'name': 'Vandermolen Techniek',
            'email': 'info@vandermolen.test',
        })
        cls.contact = cls.env['res.partner'].create({
            'name': 'Bart Vandermolen',
            'email': 'bart@vandermolen.test',
            'parent_id': cls.customer.id,
        })
        cls.other = cls.env['res.partner'].create({
            'name': 'Asaf BV', 'email': 'inkoop@asaf.test',
        })
        cls.theirs = cls.env['crm.lead'].create({
            'name': 'Pers revisie', 'partner_id': cls.customer.id,
        })
        cls.not_theirs = cls.env['crm.lead'].create({
            'name': 'Asafdichtingen', 'partner_id': cls.other.id,
        })
        cls.env.user.sudo().write({groups_field(cls.env): [
            (4, cls.env.ref('pan_mail_pro.group_mail_mailbox_manager').id)]})

    # ------------------------------------------------------- step one: model

    def test_targets_start_from_what_this_database_links_mail_to(self):
        labels = {row['model'] for row in self.Conversation.link_targets()}
        self.assertIn('res.partner', labels)

    def test_the_list_is_filled_with_models_that_know_whose_record_it_is(self):
        """A chatter is not enough, or the picker becomes a directory."""
        models = {row['model'] for row in self.Conversation.link_targets()}
        self.assertIn('crm.lead', models)
        self.assertNotIn('mail.blacklist', models)

    def test_a_search_widens_past_that_list(self):
        """The model nobody has filed mail on yet is one search away."""
        found = {row['model']
                 for row in self.Conversation.link_targets(search='Lead')}
        self.assertIn('crm.lead', found)

    def test_a_search_offers_what_is_already_linked_first(self):
        rows = self.Conversation.link_targets(search='Contact')
        self.assertEqual(rows[0]['model'], 'res.partner')

    def test_a_search_for_a_customer_name_finds_the_customer(self):
        """New email: a hurried reader types the customer, not "Contact".

        The row names the record, so it answers both steps at once.
        """
        rows = self.Conversation.link_targets(search='Vandermolen')
        found = {(row['model'], row.get('res_id')) for row in rows if row.get('record')}
        self.assertIn(('res.partner', self.customer.id), found)
        self.assertIn(('res.partner', self.contact.id), found)
        self.assertNotIn(('res.partner', self.other.id), found)
        record = next(row for row in rows if row.get('res_id') == self.customer.id)
        self.assertEqual(record['label'], self.customer.display_name)
        self.assertTrue(record['model_label'])
        self.assertFalse(record.get('unlink'))

    def test_a_search_finds_a_lead_by_its_name(self):
        rows = self.Conversation.link_targets(search='Pers revisie')
        self.assertIn(('crm.lead', self.theirs.id),
                      {(row['model'], row.get('res_id')) for row in rows})

    def test_spaces_or_a_short_search_never_offer_the_plumbing(self):
        """Spaces stripped to nothing used to match every model with a
        chatter, and "ac" (for Acme) a blacklist and a server action."""
        plumbing = {'mail.blacklist', 'phone.blacklist', 'ir.cron',
                    'ir.actions.server', 'iap.account'}
        self.assertEqual(
            [row['model'] for row in self.Conversation.link_targets(search=' ')],
            [row['model'] for row in self.Conversation.link_targets()])
        for search in (' ', 'ac', 'black', 'action'):
            models = {row['model']
                      for row in self.Conversation.link_targets(search=search)}
            self.assertFalse(models & plumbing, search)

    def test_a_reader_who_may_not_change_the_customer_is_told_why(self):
        """A plain user finds the customer by name but may not put mail on
        it: one line says so, instead of "Nothing matches that"."""
        reader = self.env['res.users'].create({
            'name': 'Emma', 'login': 'picker-emma',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_user').id])],
        })
        Conversation = self.Conversation.with_user(reader)
        if self.env['res.partner'].with_user(reader).has_access('write'):
            self.skipTest('contacts are writable for every user on this database')
        rows = Conversation.link_targets(search='Vandermolen')
        self.assertEqual([row.get('notice') for row in rows], [True])
        self.assertIn('Ask your administrator', rows[0]['label'])
        self.assertEqual(Conversation.link_targets(search='Nobodyhere'), [])

    def test_the_picker_is_for_internal_users(self):
        """A portal user is refused at the door; an internal user gets the
        picker, and what it offers is bounded by `has_access('write')`."""
        stranger = self.env['res.users'].create({
            'name': 'Buitenstaander', 'login': 'picker-stranger',
            groups_field(self.env): [(6, 0, [self.env.ref('base.group_portal').id])],
        })
        with self.assertRaises(AccessError):
            self.Conversation.with_user(stranger).link_targets()
        with self.assertRaises(AccessError):
            self.Conversation.with_user(stranger).link_scope('crm.lead')

    def test_targets_wear_the_tile_of_the_app_that_opens_them(self):
        """The same icon the Linked-to chips carry, so the list reads at a
        glance. A model no app opens gets False, not base's cube."""
        rows = {row['model']: row for row in self.Conversation.link_targets()}
        self.assertEqual(rows['res.partner']['icon'],
                         self.Conversation._model_icon('res.partner'))
        self.assertEqual(rows['crm.lead']['icon'], '/crm/static/description/icon.png')

    # ----------------------------------------------------- step two: records

    def test_the_scope_opens_on_the_correspondents_own_records(self):
        """The head start for Odoo's own picker: a domain and whose it is."""
        scope = self.Conversation.link_scope('crm.lead', partner_id=self.contact.id)

        self.assertEqual(scope['partner'], self.customer.display_name)
        found = self.env['crm.lead'].search(scope['domain'])
        self.assertIn(self.theirs, found)
        self.assertNotIn(self.not_theirs, found)

    def test_the_company_answers_for_the_person_who_wrote(self):
        """Mail from one employee is about the company's records."""
        scope = self.Conversation.link_scope('res.partner', partner_id=self.contact.id)

        found = self.env['res.partner'].search(scope['domain'])
        self.assertIn(self.contact, found)
        self.assertIn(self.customer, found)
        self.assertNotIn(self.other, found)

    def test_without_a_correspondent_there_is_no_head_start(self):
        """The fallback, which is also what a model relating to a contact
        through anything but `partner_id` or `email_from` gets. That is the
        dropped case, on purpose: a third relation would be a guess nobody
        could predict from the screen. The picker then opens on the plain
        list, with no facet to take off.
        """
        scope = self.Conversation.link_scope('crm.lead')

        self.assertFalse(scope['domain'])
        self.assertEqual(scope['partner'], '')

    def test_new_email_may_make_the_contact_it_is_for(self):
        """Linking never offers New on contacts: the fetcher already made
        one for every sender. New email has no sender behind it, so the
        contact the mail is for is made right there (3 Nov)."""
        self.assertFalse(self.Conversation.link_scope('res.partner')['can_create'])
        scope = self.Conversation.link_scope('res.partner', new_mail=True)
        self.assertTrue(scope['can_create'])
        self.assertEqual(scope['defaults'], {})

    def test_the_inbox_knows_whether_there_is_a_mailbox(self):
        """Without one the Inbox opens on the way to step 4, not on
        chatter mail."""
        self.env['pan.mail.mailbox'].sudo().search([]).unlink()
        self.assertFalse(self.Conversation.inbox_has_mailbox())
        self.env['pan.mail.mailbox'].sudo().create(
            {'email': 'info@company.test', 'provider': 'outlook'})
        self.assertTrue(self.Conversation.inbox_has_mailbox())

    def test_the_scope_refuses_a_model_mail_cannot_land_on(self):
        with self.assertRaises(AccessError):
            self.Conversation.link_scope('ir.config_parameter')
        with self.assertRaises(AccessError):
            self.Conversation.link_scope('not.a.model')

    # ------------------------------------- the two rows about *this* thread

    def test_the_current_kind_of_record_comes_first(self):
        """A correction from a real record is mostly "the other one of
        these", so that row costs one click and says where the mail is."""
        rows = self.Conversation.link_targets(current_model='crm.lead')
        self.assertEqual(rows[0]['model'], 'crm.lead')
        self.assertTrue(rows[0].get('current'))
        self.assertFalse(any(row.get('current') for row in rows[1:]))

    def test_without_a_current_record_no_row_is_marked(self):
        rows = self.Conversation.link_targets()
        self.assertFalse(any(row.get('current') for row in rows))

    def test_the_unlink_row_offers_the_contact_on_a_lead(self):
        rows = self.Conversation.link_targets(
            current_model='crm.lead', partner_id=self.customer.id)
        unlink = [row for row in rows if row.get('unlink')]
        self.assertEqual(len(unlink), 1)
        self.assertEqual(rows[1], unlink[0], 'the unlink row sits under the current kind')
        self.assertEqual(unlink[0]['model'], 'res.partner')
        self.assertEqual(unlink[0]['res_id'], self.customer.id)
        self.assertIn(self.customer.display_name, unlink[0]['label'])
        # Unlink is the word on the row: the conversation is linked to the
        # lead, and this links it back to the contact (#422).
        self.assertTrue(unlink[0]['label'].startswith('Unlink'), unlink[0]['label'])

    def test_the_unlink_row_is_absent_on_a_contact(self):
        """On a contact there is nothing to unlink; Change link is the only action."""
        rows = self.Conversation.link_targets(
            current_model='res.partner', partner_id=self.customer.id)
        self.assertFalse(any(row.get('unlink') for row in rows))

    def test_the_unlink_row_is_absent_without_a_contact(self):
        rows = self.Conversation.link_targets(current_model='crm.lead')
        self.assertFalse(any(row.get('unlink') for row in rows))

    def test_the_unlink_row_is_absent_under_a_search(self):
        """A search is a question about the rest of the list."""
        rows = self.Conversation.link_targets(
            search='Lead', current_model='crm.lead', partner_id=self.customer.id)
        self.assertFalse(any(row.get('unlink') or row.get('current') for row in rows))

    # -------------------------------------------------- step two: creating

    def test_create_is_offered_where_the_reader_may_create(self):
        scope = self.Conversation.link_scope('crm.lead', partner_id=self.contact.id)
        self.assertTrue(scope['can_create'])

    def test_a_contact_is_never_created_from_the_picker(self):
        """The fetcher already made one for every sender; a second is a
        duplicate."""
        scope = self.Conversation.link_scope('res.partner', partner_id=self.contact.id)
        self.assertFalse(scope['can_create'])
        self.assertEqual(scope['defaults'], {})

    def test_a_new_record_opens_on_the_correspondent(self):
        """A lead made from a mail starts with its sender filled in."""
        scope = self.Conversation.link_scope('crm.lead', partner_id=self.contact.id)
        self.assertEqual(scope['defaults'], {'default_partner_id': self.contact.id})

    def test_a_model_without_a_partner_gets_the_address(self):
        """The `email_from` relation, the second of the two the facet reads."""
        Model = self.env['crm.lead']
        fields_ = dict(Model._fields)
        fields_.pop('partner_id')
        with unittest.mock.patch.object(type(Model), '_fields', fields_):
            scope = self.Conversation.link_scope('crm.lead', partner_id=self.contact.id)
        self.assertEqual(scope['defaults'], {
            'default_email_from': self.contact.email,
            'default_contact_name': self.contact.name,
        })

    def test_without_a_correspondent_a_new_record_starts_empty(self):
        scope = self.Conversation.link_scope('crm.lead')
        self.assertEqual(scope['defaults'], {})


MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestWhoMayLink(HttpCase):
    """The Inbox offers linking to the people `link_to` lets link (#401).

    The buttons used to show to every internal user, and a plain user who
    pressed one got an access error. The rule is `_may_link`, asked by the
    method and handed to the screen once, in the session.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plain = new_test_user(cls.env, login='link_plain', groups='base.group_user')
        cls.manager = new_test_user(
            cls.env, login='link_manager',
            groups='base.group_user,pan_mail_pro.group_mail_mailbox_manager')

    def test_the_rule_is_the_mailbox_manager_group(self):
        Log = self.env['pan.mail.routing.log']
        self.assertFalse(Log.with_user(self.plain)._may_link())
        self.assertTrue(Log.with_user(self.manager)._may_link())

    def test_the_session_says_whether_this_user_may_link(self):
        self.authenticate('link_plain', 'link_plain')
        info = self.make_jsonrpc_request('/web/session/get_session_info', {})
        self.assertIs(info['pan_mail_can_link'], False)

        self.authenticate('link_manager', 'link_manager')
        info = self.make_jsonrpc_request('/web/session/get_session_info', {})
        self.assertIs(info['pan_mail_can_link'], True)

    def test_every_button_that_links_asks_first(self):
        """Change link, Link it there and Link to a record, each behind
        `canLink`, and the row menu's Link to as well."""
        with open(os.path.join(MODULE, 'static', 'src', 'xml', 'conversation_view.xml'),
                  encoding='utf-8') as handle:
            template = handle.read()
        for label in ('Change link', 'Link it there', 'Link to a record'):
            with self.subTest(button=label):
                at = template.index(f'>{label}</button>')
                # The nearest `t-if` above the label: on the button itself,
                # or on the block that holds it.
                guards = re.findall(r't-if="([^"]*)"', template[:at])
                self.assertIn('this.state.canLink', guards[-1],
                              f'{label} is drawn for people link_to refuses')
        with open(os.path.join(MODULE, 'static', 'src', 'js', 'conversation_view',
                               'conversation_view.js'), encoding='utf-8') as handle:
            view = handle.read()
        menu = view.split('buildRowMenuItems(conversation) {', 1)[1].split('\n    }\n', 1)[0]
        self.assertLess(menu.index('if (this.state.canLink)'), menu.index('"Link to…"'))
