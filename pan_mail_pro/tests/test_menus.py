# -*- coding: utf-8 -*-
"""One entry in Settings → Technical → Email, not seven. Plus one app.

Every screen this module adds is a configuration or a diagnostic, so they all
live under Settings → Technical → Email. Until 19.0.7.7.0 each one was hung
straight off that menu, interleaved with Odoo's own Emails / Templates /
Aliases entries and reading as seven unrelated features; two of them even
shared a sequence, so their order was whatever the loader happened to do.

They are one module, so they get one submenu. The cost of that shape is that
it is invisible from any single view file — a new screen added tomorrow will
reach for `parent="base.menu_email"` by copying its neighbours' old habit and
nothing would say otherwise. This test says otherwise.

**The one exception, named on purpose.** 19.0.10.0.0 gave the Inbox an
application of its own, by 19.0.7.0.0's own test: a tile is a promise about how
often a screen is opened, and this is the screen somebody answers customer mail
in all day. It is the exception because it is not a diagnostic. Anything else
that wants to be an app has to change this list and say why.
"""
import os
import re

from odoo.tests import tagged

from .common import MailProTestCase
from .common import groups_field

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(MODULE, *parts), encoding='utf-8') as handle:
        return handle.read()


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestMenus(MailProTestCase):

    def _declared_menus(self):
        data = self.env['ir.model.data'].search([
            ('module', '=', 'pan_mail_pro'),
            ('model', '=', 'ir.ui.menu'),
        ])
        return self.env['ir.ui.menu'].browse(data.mapped('res_id')).exists()

    def test_every_menu_hangs_off_the_one_root(self):
        root = self.env.ref('pan_mail_pro.menu_pan_mail_root')
        self.assertEqual(root.parent_id, self.env.ref('base.menu_email'))
        self.assertFalse(root.action, "the root is a section header, not a screen")

        app = self.env.ref('pan_mail_pro.menu_pan_mail_app')
        allowed = root | app | app.child_id

        strays = [
            menu.complete_name for menu in self._declared_menus() - allowed
            if menu.parent_id != root
        ]
        self.assertFalse(
            strays,
            "menus outside the Mail Pro section: %s" % strays,
        )

    def test_the_app_holds_the_inbox_and_nothing_else(self):
        """The tile is a promise about daily use. One screen keeps it."""
        app = self.env.ref('pan_mail_pro.menu_pan_mail_app')
        self.assertFalse(app.parent_id, "the app tile sits on the home screen")
        self.assertEqual(
            app.child_id.mapped('name'), ['Inbox'],
            "a second screen under the app tile needs its own argument",
        )

    def test_the_app_is_every_internal_users(self):
        """The people who answer mail are not the people who configure it.
        The tile and the Inbox under it ask for `base.group_user`; what a
        reader then sees is the ORM's, and the configuration screens keep
        their own groups under Settings.

        Equality, not membership: the loader adds the groups a menuitem
        names and removes none, so an upgraded database kept Mailbox
        Manager beside the new group until the view said `-group` for it.
        A leftover group on a menu is harmless to the reader and a lie to
        the next person who reads the XML."""
        user = self.env.ref('base.group_user')
        for xmlid in ('menu_pan_mail_app', 'menu_pan_mail_conversation'):
            menu = self.env.ref('pan_mail_pro.%s' % xmlid)
            self.assertEqual(menu[groups_field(self.env)], user, xmlid)

    def test_the_inbox_lives_inside_odoos_shell(self):
        """The Inbox is a screen of Odoo's, not a page of its own.

        `current` keeps Odoo's navbar, its systray and the way back where they
        are on every other screen (pantalytics-odoo-ui: never fullscreen). So
        the Inbox draws no home link and no systray of its own, and no screen
        of it offers a "Back to Odoo": that would be a second way out of a
        screen that never left.
        """
        action = self.env.ref('pan_mail_pro.action_pan_mail_conversation')
        self.assertEqual(action.target, 'current')

        template = read('static', 'src', 'xml', 'conversation_view.xml')
        self.assertNotIn('o_mailpro_home', template)
        self.assertNotIn('o_menu_systray', template)
        self.assertNotIn('Back to Odoo', template)
        self.assertNotIn('icon.png', template,
                         "a gate or bar of the Inbox still draws the module's logo")

    def test_no_two_menus_share_a_sequence(self):
        children = self._declared_menus().filtered(
            lambda menu: menu.parent_id == self.env.ref('pan_mail_pro.menu_pan_mail_root'))
        self.assertTrue(children, "the Mail Pro section is empty")
        sequences = children.mapped('sequence')
        self.assertEqual(
            len(set(sequences)), len(sequences),
            "two menus share a sequence, so their order is undefined: %s" % sorted(
                (menu.sequence, menu.name) for menu in children),
        )

    def test_a_mailbox_manager_can_reach_the_screens_their_acl_covers(self):
        """The group is only worth granting if it opens something.

        `ir.model.access.csv` gives Mailbox Manager write on the mailbox and
        the routing log, and `action_sync_now` is gated on that group --
        while every child menu but Internal Domains asked for
        `base.group_system`. The only people allowed to press Try again could
        not open the form it is on.

        The credentials themselves stay administrator-only on their fields
        (`groups='base.group_system'` on every secret of `pan.mail.account`)
        and in the Providers ACL; their menus are developer-mode entries.
        """
        manager = self.env.ref('pan_mail_pro.group_mail_mailbox_manager')
        for xmlid in ('menu_pan_mail_root',
                      'menu_pan_mail_mailbox',
                      'menu_pan_mail_sync_run',
                      'menu_pan_mail_error',
                      'menu_pan_mail_routing_log'):
            menu = self.env.ref('pan_mail_pro.%s' % xmlid)
            self.assertIn(manager, menu[groups_field(self.env)], xmlid)

    def test_the_technical_screens_are_developer_mode_only(self):
        """Mailboxes, Runs, Issues and Mail Log are the day-to-day screens,
        in that order. Internal Domains is a row on the Email Provider level
        and has no menu. The rest is shown in the menu in developer mode
        only. Equality: the loader adds groups and removes none, so every
        one of them names the group it used to carry with a minus."""
        no_one = self.env.ref('base.group_no_one')
        for xmlid in ('menu_pan_mail_mailbox_access', 'menu_communication_coverage',
                      'menu_communication_all'):
            menu = self.env.ref('pan_mail_pro.%s' % xmlid)
            self.assertEqual(menu[groups_field(self.env)], no_one, xmlid)
        self.assertFalse(self.env.ref('pan_mail_pro.menu_communication_domains',
                                      raise_if_not_found=False))
        day_to_day = [self.env.ref('pan_mail_pro.%s' % xmlid) for xmlid in (
            'menu_pan_mail_mailbox', 'menu_pan_mail_sync_run',
            'menu_pan_mail_error', 'menu_pan_mail_routing_log')]
        self.assertEqual([m.name for m in sorted(day_to_day, key=lambda m: m.sequence)],
                         ['Mailboxes', 'Runs', 'Issues', 'Mail Log'])

    def test_the_credential_screens_are_for_administrators_in_developer_mode(self):
        """Providers and Email Accounts hold the application registration and
        every sign-in: an administrator's, and in developer mode only. Menu
        groups are an "or", so the administrator group is the menu's own and
        developer mode is the Technical menu above it. A Mailbox Manager in
        developer mode does not get them. Declared once each: a second
        declaration with other groups is how the two used to disagree."""
        system = self.env.ref('base.group_system')
        technical = self.env.ref('base.menu_custom')
        self.assertEqual(technical[groups_field(self.env)], self.env.ref('base.group_no_one'))
        for xmlid in ('menu_pan_mail_provider', 'menu_pan_mail_account'):
            menu = self.env.ref('pan_mail_pro.%s' % xmlid)
            self.assertEqual(menu[groups_field(self.env)], system, xmlid)
            parent, ancestors = menu.parent_id, self.env['ir.ui.menu']
            while parent:
                ancestors |= parent
                parent = parent.parent_id
            self.assertIn(technical, ancestors, xmlid)
        views = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'views')
        for xmlid in ('menu_pan_mail_provider', 'menu_pan_mail_account'):
            declared = 0
            for name in (n for n in os.listdir(views) if n.endswith('.xml')):
                with open(os.path.join(views, name), encoding='utf-8') as handle:
                    declared += len(re.findall(
                        r'<menuitem id="(?:pan_mail_pro\.)?%s"' % xmlid, handle.read()))
            self.assertEqual(declared, 1, xmlid)
