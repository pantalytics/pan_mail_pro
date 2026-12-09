# -*- coding: utf-8 -*-
"""
Onboarding: the order in which Mail Pro can be set up.

Setting it up used to have a dead zone. Installing the module disabled every
outgoing mail server immediately, and routing through the provider needs an app
registration plus a working notification mailbox — so between install and a
finished setup, the database could not send anything at all. That includes the
user invitations an admin needs to send *in order to* finish the setup, because
users have to authorize their own accounts.

Two changes are pinned here:
- SMTP is taken over when the first mailbox is created, not at install
- internal notifications are queued, not cancelled, while notifications@ is
  still missing
"""
import ast
import json
import os
from xml.etree import ElementTree

from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger

from odoo.addons.pan_mail_pro.models.mail_mail import MARKETING, NOTIFICATION_PENDING_REASON
from odoo.addons.pan_mail_pro.models.pan_mail_mailbox import (
    SMTP_PLACEHOLDER_VALUES,
    SMTP_PLACEHOLDER_XMLID,
)
from .common import groups_field


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSmtpTakeover(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Mail Pro refuses to create a mailbox while the internal domain
        # list is empty. A domain nothing in this fixture uses, so the gate
        # opens without turning any fixture address internal.
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        cls.Mailbox = cls.env['pan.mail.mailbox']
        cls.MailServer = cls.env['ir.mail_server'].with_context(active_test=False)
        cls.placeholder = cls.env.ref('pan_mail_pro.mail_server_disabled')
        cls.env['ir.config_parameter'].sudo().set_param(
            'pan_mail_pro.smtp_takeover_done', 'False'
        )
        cls.placeholder.active = False
        cls.customer_smtp = cls.MailServer.create({
            'name': 'Customer SMTP', 'smtp_host': 'smtp.example.com',
            'smtp_port': 587, 'sequence': 10,
        })

    def test_smtp_survives_until_the_first_mailbox(self):
        """An admin must be able to invite users before Mail Pro is configured."""
        self.assertTrue(self.customer_smtp.active)
        self.assertFalse(self.placeholder.active)

    def test_first_mailbox_takes_over_smtp(self):
        self.Mailbox.create({'email': 'info@takeover.test'})

        self.assertFalse(self.customer_smtp.active,
                         "customer SMTP must be disabled once routing is live")
        self.assertTrue(self.placeholder.active)

    def test_uninstall_gives_smtp_back(self):
        """A tester who trials Mail Pro and removes it must not be left
        without outgoing mail and without a hint why."""
        from odoo.addons.pan_mail_pro import _restore_smtp_servers
        on_purpose = self.MailServer.create({
            'name': 'Switched off by the admin', 'smtp_host': 'old.example.com',
            'smtp_port': 25, 'sequence': 20, 'active': False,
        })
        self.Mailbox.create({'email': 'info@takeover.test'})
        self.assertFalse(self.customer_smtp.active)

        _restore_smtp_servers(self.env)

        self.assertTrue(self.customer_smtp.active)
        self.assertFalse(on_purpose.active, 'a server off on purpose stays off')
        self.assertFalse(self.placeholder.active)
        params = self.env['ir.config_parameter'].sudo()
        self.assertFalse(params.get_param('pan_mail_pro.smtp_takeover_done'))
        self.assertEqual(params.get_param('base_setup.default_external_email_server'), 'True')

    def test_takeover_runs_once(self):
        """A second mailbox must not re-disable a server an admin re-enabled."""
        self.Mailbox.create({'email': 'info@takeover.test'})
        self.customer_smtp.active = True

        self.Mailbox.create({'email': 'sales@takeover.test'})

        self.assertTrue(self.customer_smtp.active)

    def _brevo(self, **vals):
        return self.MailServer.create(dict({
            'name': 'Brevo', 'smtp_host': 'smtp-relay.brevo.com',
            'smtp_port': 587, 'sequence': 20,
        }, **vals))

    def _name_marketing_server(self, server):
        params = self.env['ir.config_parameter'].sudo()
        params.set_param('mass_mailing.outgoing_mail_server', 'True')
        params.set_param('mass_mailing.mail_server_id', str(server.id))

    def test_takeover_keeps_the_dedicated_marketing_server(self):
        """Email Marketing sends through SMTP on purpose (#445). The server
        it names as its Dedicated Server was chosen for campaigns, and nothing
        else is ever sent through it, so the takeover leaves it on. With
        mass_mailing installed Odoo also refuses to archive it, which used to
        fail this create."""
        brevo = self._brevo()
        self._name_marketing_server(brevo)

        self.Mailbox.create({'email': 'info@takeover.test'})

        self.assertTrue(brevo.active)
        self.assertFalse(self.customer_smtp.active)
        self.assertTrue(self.placeholder.active)

    def test_a_campaign_never_picks_the_placeholder(self):
        """The placeholder sits at sequence 0 with no from filter, so Odoo's
        own choice prefers it over a server added after the takeover, and a
        campaign went to `invalid.mail-pro.disabled` (#445). Under
        `MARKETING` it is not a candidate; every other caller still meets it."""
        self.Mailbox.create({'email': 'info@takeover.test'})
        brevo = self._brevo()
        Server = self.env['ir.mail_server'].sudo()
        servers = Server.search([], order='sequence')
        campaign = Server.with_context(**{MARKETING: True})

        self.assertEqual(Server._find_mail_server('news@takeover.test', servers)[0],
                         self.placeholder, 'outside a campaign nothing changes')
        self.assertEqual(campaign._find_mail_server('news@takeover.test', servers)[0], brevo)
        self.assertEqual(campaign._find_mail_server('news@takeover.test')[0], brevo,
                         'also when Odoo leaves the search to the server model')

    @mute_logger('odoo.addons.pan_mail_pro.models.pan_mail_mailbox')
    def test_a_deleted_placeholder_is_recreated_before_the_takeover(self):
        """An administrator can delete the placeholder. The takeover then
        used to deactivate every other server and record itself as done,
        leaving zero active servers -- which is not "no SMTP": anything still
        on Odoo's own path falls through to the smtp_server in odoo.conf,
        silently. The placeholder is put back first, under its own xml id,
        so exactly one server is active afterwards and it is this one."""
        self.placeholder.unlink()
        self.assertFalse(self.env.ref(SMTP_PLACEHOLDER_XMLID, raise_if_not_found=False))

        self.Mailbox.create({'email': 'info@takeover.test'})

        active = self.MailServer.search([('active', '=', True)])
        self.assertEqual(len(active), 1, 'one door open, never none')
        self.assertEqual(active.name, SMTP_PLACEHOLDER_VALUES['name'])
        self.assertEqual(active.smtp_host, SMTP_PLACEHOLDER_VALUES['smtp_host'])
        self.assertEqual(self.env.ref(SMTP_PLACEHOLDER_XMLID), active,
                         'under its xml id, so the uninstall hook retires it too')
        self.assertFalse(self.customer_smtp.active)
        params = self.env['ir.config_parameter'].sudo()
        self.assertEqual(params.get_param('pan_mail_pro.smtp_takeover_done'), 'True')

    def test_the_recreated_placeholder_is_the_one_the_data_file_ships(self):
        """The data file is the source of the placeholder's values and the
        Python copy is what the takeover rebuilds it from; this is the check
        that they are one record and not two."""
        path = os.path.join(os.path.dirname(__file__), '..', 'data', 'mail_server_data.xml')
        record = ElementTree.parse(path).getroot().find(".//record[@model='ir.mail_server']")
        self.assertEqual(f"pan_mail_pro.{record.get('id')}", SMTP_PLACEHOLDER_XMLID)
        shipped = {}
        for field in record.findall('field'):
            if field.get('eval') is not None:
                shipped[field.get('name')] = ast.literal_eval(field.get('eval'))
            else:
                shipped[field.get('name')] = field.text
        self.assertEqual(set(shipped), set(SMTP_PLACEHOLDER_VALUES))
        for name, value in SMTP_PLACEHOLDER_VALUES.items():
            with self.subTest(field=name):
                expected = shipped[name]
                self.assertEqual(
                    value if isinstance(expected, bool) else str(value),
                    expected if isinstance(expected, bool) else str(expected))


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestNotificationGapQueuesMail(TransactionCase):
    """The window between the first mailbox and a working notifications@."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Mail Pro refuses to create a mailbox while the internal domain
        # list is empty. A domain nothing in this fixture uses, so the gate
        # opens without turning any fixture address internal.
        cls.env['pan.mail.domain'].set_domains(['gate-fixture.test'])
        cls.colleague = cls.env['res.users'].create({
            'name': 'Colleague', 'login': 'colleague@gap.test',
            'email': 'colleague@gap.test', 'notification_type': 'email',
            groups_field(cls.env): [(6, 0, [cls.env.ref('base.group_user').id])],
        })
        # Mail Pro is switched on (a mailbox exists) but notifications@ is not
        # configured yet — exactly the state an admin is in halfway through.
        cls.env['pan.mail.mailbox'].create({
            'email': 'info@gap.test',
        })

    def _notification_to_colleague(self):
        return self.env['mail.mail'].create({
            'subject': 'Invitation',
            'body_html': '<p>Please connect your mailbox</p>',
            'email_to': self.colleague.email,
            'recipient_ids': [(6, 0, [self.colleague.partner_id.id])],
        })

    def test_internal_notification_is_queued_not_cancelled(self):
        mail = self._notification_to_colleague()

        mail.send()

        self.assertEqual(mail.state, 'outgoing',
                         "invitations must survive an unfinished setup")
        self.assertEqual(mail.failure_reason, NOTIFICATION_PENDING_REASON)

    def test_queued_mail_says_why_in_the_mail_queue(self):
        """The settings page no longer counts these. The reason has to be on
        the mail itself, or a held invitation is indistinguishable from a
        failed one for whoever opens the queue."""
        self._notification_to_colleague().send()

        held = self.env['mail.mail'].search([
            ('state', '=', 'outgoing'),
            ('failure_reason', '=', NOTIFICATION_PENDING_REASON),
        ])

        self.assertEqual(len(held), 1)
        self.assertIn('Notification mailbox', held.failure_reason)

    def test_a_chosen_sender_is_not_held_for_the_notification_mailbox(self):
        """The hold is for mail that would take the notification route.

        A mail somebody picked a sender for does not, so it goes out — or
        fails naming that mailbox — rather than waiting on notifications@.
        """
        mailbox = self.env['pan.mail.mailbox'].search(
            [('email', '=', 'info@gap.test')], limit=1)
        mail = self._notification_to_colleague()
        mail.x_send_from_mailbox_id = mailbox

        self.assertFalse(mail._is_awaiting_notification_mailbox())

        # Recorded, not held: the reason names the chosen mailbox, and the
        # composer's own send raises it at the person.
        mail.send()
        self.assertEqual(mail.state, 'exception')
        self.assertNotEqual(mail.failure_reason, NOTIFICATION_PENDING_REASON)
        with self.assertRaises(UserError):
            mail.with_context(pan_mail_interactive_send=True).send()

    def test_external_mail_still_fails_loudly(self):
        """Only internal notifications get the benefit of the doubt.

        Customer mail must not sit in a queue pretending it will be delivered,
        and must never leak out over SMTP behind the admin's back. An
        unroutable one raises, as before.
        """
        # Written by a person: mail with no user behind it is the
        # notification mailbox's, and waits for it.
        mail = self.env['mail.mail'].create({
            'subject': 'Quotation',
            'body_html': '<p>Here you go</p>',
            'author_id': self.colleague.partner_id.id,
            'email_to': 'customer@example.com',
        })

        mail.send()
        self.assertEqual(mail.state, 'exception')
        self.assertTrue(mail.failure_reason)
        with self.assertRaises(UserError):
            mail.with_context(pan_mail_interactive_send=True).send()

        self.assertNotEqual(mail.failure_reason, NOTIFICATION_PENDING_REASON)


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestSetupChecklist(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls.env.user
        cls.env['pan.mail.account'].sudo().create({
            'email': cls.admin.email or cls.admin.login, 'provider': 'outlook',
            'user_id': cls.admin.id,
            'refresh_token': 'fake-refresh', 'access_token': 'fake-access',
        })
        cls.env['pan.mail.domain'].set_domains(['checklist.test'])

    def _settings(self, vals=None):
        return self.env['res.config.settings'].create(vals or {})

    def test_the_notification_mailbox_is_whichever_one_is_ticked(self):
        """Step 5 has no form of its own: it reports the tick box on a mailbox."""
        self.assertFalse(self._settings().x_setup_notification_done)

        mailbox = self.env['pan.mail.mailbox'].create({
            'email': 'notifications@checklist.test',
            'is_notification_mailbox': True,
            'provider': 'outlook',
            'owner_user_id': self.admin.id,
        })

        settings = self._settings()
        self.assertTrue(settings.x_setup_notification_done)
        self.assertEqual(self.env['mail.mail']._notification_mailbox(), mailbox)
        # Step 4 answers with a count, step 5 with the one address (#415).
        self.assertEqual(settings.x_mailboxes_summary, '1 mailbox')
        self.assertEqual(settings.x_notification_mailbox_email, 'notifications@checklist.test')

    def test_an_oauth_notification_mailbox_needs_a_connected_owner(self):
        """The step that asked "has anybody signed in" is now this constraint."""
        stranger = self.env['res.users'].create({
            'name': 'Not Connected', 'login': 'stranger@checklist.test',
        })
        with self.assertRaises(ValidationError):
            self.env['pan.mail.mailbox'].create({
                'email': 'notifications@checklist.test',
                'is_notification_mailbox': True,
                'provider': 'outlook',
                'owner_user_id': stranger.id,
            })

    def test_ticking_another_moves_it(self):
        first = self.env['pan.mail.mailbox'].create({
            'email': 'notifications@checklist.test',
            'is_notification_mailbox': True,
            'provider': 'outlook',
            'owner_user_id': self.admin.id,
        })
        second = self.env['pan.mail.mailbox'].create({
            'email': 'system@checklist.test',
            'provider': 'outlook',
            'owner_user_id': self.admin.id,
        })

        second.is_notification_mailbox = True
        self.assertFalse(first.is_notification_mailbox)
        self.assertEqual(self.env['mail.mail']._notification_mailbox(), second)
        self.assertEqual(self._settings().x_mailboxes_summary, '2 mailboxes')

    def test_domains_step_needs_a_domain(self):
        """The only way to finish step 4 is to name your domains."""
        self.assertTrue(self._settings().x_setup_domains_done)

        self.env['pan.mail.domain'].set_domains([])
        self.assertFalse(self._settings().x_setup_domains_done)

    def test_the_suggestion_is_added_on_the_list_not_the_overview(self):
        """Step 3 only reports (#382): the domains read off the database are
        added from the Internal domains list the row opens."""
        self.env['pan.mail.mailbox'].create({
            'email': 'info@suggestme.test',
        })
        self.assertFalse(hasattr(self._settings(), 'action_apply_suggested_internal_domains'))

        self.env['pan.mail.domain'].action_add_suggested()

        self.assertIn('suggestme.test', self._settings().x_internal_domain_ids.mapped('name'))

    def test_the_domains_line_counts_the_list(self):
        """The step shows its answer, not just its heading -- and the answer
        is a count, because a list does not fit on a line and a count always
        does. The list is one arrow away."""
        self.env['pan.mail.domain'].set_domains(['one.test', 'two.test'])

        settings = self._settings()

        self.assertEqual(settings.x_internal_domains_summary, '2 domains')


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestFirstSteps(TransactionCase):
    """Where a new admin lands, and what the first mailbox form offers them.

    Found by timing a fresh install as a first-time admin (docs/plans/mvp.md,
    "Goal and done"): the install reloaded onto Discuss, and the Owner of a
    first mailbox was a required list with nobody in it.
    """

    def _open_todos(self):
        action = self.env.ref('pan_mail_pro.action_pan_mail_settings_after_install')
        return self.env['ir.actions.todo'].search(
            [('state', '=', 'open'), ('action_id', '=', action.id)])

    def test_an_install_lands_on_the_setup_steps(self):
        from odoo.addons.pan_mail_pro import _open_settings_after_install
        self.env['pan.mail.mailbox'].with_context(active_test=False).search([]).unlink()
        self._open_todos().unlink()
        _open_settings_after_install(self.env)
        todo = self._open_todos()
        self.assertEqual(len(todo), 1)
        result = self.env['ir.module.module'].next()
        self.assertEqual(result['type'], 'ir.actions.act_url')
        self.assertEqual(result['url'], '/odoo/action-pan_mail_pro.action_pan_mail_settings')
        self.assertEqual(todo.state, 'done', 'it lands there once, not after every install')

    def test_a_database_with_mailboxes_is_not_sent_back_to_setup(self):
        from odoo.addons.pan_mail_pro import _open_settings_after_install
        self._open_todos().unlink()
        self.env['pan.mail.domain'].create({'name': 'first-steps.example'})
        self.env['pan.mail.mailbox'].create({'email': 'info@first-steps.example'})
        _open_settings_after_install(self.env)
        self.assertFalse(self._open_todos())

    def test_the_settings_action_opens_the_mail_pro_tab(self):
        action = self.env.ref('pan_mail_pro.action_pan_mail_settings')
        self.assertEqual(action.res_model, 'res.config.settings')
        self.assertIn("'module': 'pan_mail_pro'", action.context)

    def test_a_new_mailbox_starts_with_its_creator_as_owner(self):
        action = self.env.ref('pan_mail_pro.action_pan_mail_mailbox')
        self.assertIn("'default_owner_user_id': uid", action.context)

    def test_a_new_mailbox_shows_no_rows_before_it_exists(self):
        """A new mailbox asks for its address and owner; the rows, each of
        which opens a level of a saved record, come once it exists."""
        arch = self.env.ref('pan_mail_pro.view_pan_mail_mailbox_form').arch
        root = ElementTree.fromstring(arch)
        self.assertIsNone(root.find('.//header'))
        # One rows widget, which on a new record draws the owner and nothing
        # else: every other row opens a level of a saved record.
        widgets = root.findall(".//field[@widget='mailpro_rows']")
        self.assertEqual([w.get('name') for w in widgets], ['rows_main'])
        new = self.env['pan.mail.mailbox'].new({'email': 'new@company.test'})
        rows = [row for group in json.loads(new.rows_main)['groups'] for row in group['rows']]
        self.assertEqual([row['key'] for row in rows], ['owner_pick'])

