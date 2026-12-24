# -*- coding: utf-8 -*-
{
    'name': "Mail Pro - Email Integration",
    'summary': "Your own mailbox in Odoo: Microsoft 365, Gmail or IMAP/SMTP",
    'description': """
        Mail Pro
        ========

        Your own mailbox in Odoo.

        - Send from personal and shared mailboxes
        - Replies on the right record
        - Sync level per mailbox
        - Microsoft 365 (Graph API), Google Workspace (Gmail API), IMAP/SMTP
        - Encrypted credentials

        Setup: Settings > Mail Pro.

        API Permissions for Microsoft 365 (delegated). The Pantalytics Mail Pro
        app carries all of them; an own app registration needs them in Azure,
        the same ones the setup guide lists and the OAuth request asks for,
        because a permission granted in the portal but absent from the request
        is not in the token:
        - User.Read, offline_access (authentication and refresh tokens)
        - Mail.ReadWrite, Mail.ReadWrite.Shared (create the draft, read mail)
        - Mail.Send, Mail.Send.Shared (send the draft)
        - MailboxSettings.Read, User.ReadBasic.All: always asked for through
          the Pantalytics app; with an own app registration optional, asked
          for only when the system parameter pan_mail_pro.graph_inspect_scopes
          is set (tell a user account from a shared mailbox and an alias; the
          access check itself needs nothing beyond the permissions above)

        Data Disclosure:
        ----------------
        - Email content is sent/received via the Microsoft Graph API, the
          Gmail API or your own IMAP/SMTP server, depending on which provider
          a mailbox uses.
        - OAuth tokens and mailbox passwords are stored encrypted in your Odoo
          database.
        - Nothing is sent to Pantalytics unless an administrator links the
          database under Settings -> Mail Pro -> Pantalytics Account. Once
          linked, the database reports once a day: its database id, the
          module and Odoo version, where it runs (one of three words: Odoo.sh,
          Cloudpepper or self-hosted, read from the environment), how many
          accounts are connected, whether
          sync is healthy, which of the three setup steps are answered, and
          for the last 24 hours how many mails were
          sent and received, how many were
          linked to a document, to a contact only, or to nothing, per
          matching rule how often it decided and how often a person
          overruled it, how many conversations were linked by hand, and
          which kinds of failure happened how often (a fixed list of error
          codes such as "outgoing.send_failed", with a count each). A
          staging or restored copy also says that it is one (a yes/no).
          Counts, rule names, error codes and the hosting word. Never an
          address, subject, body, name, host name, file path, exception
          text or traceback.
        - Signing in with the Pantalytics Mail Pro app asks Pantalytics to
          start each Microsoft sign-in, sending this Odoo's own address to
          come back to. Microsoft's answer passes through Pantalytics on its
          way back to this Odoo; the tokens are fetched by this Odoo and
          stored here only.
        - Help improve Mail Pro is a switch on the Pantalytics workspace, off
          until an administrator turns it on there. When it is on, the Mail
          Pro inbox in the browser reports which screens, tabs and buttons
          are used and records the session with every word and every field
          masked, to Pantalytics only, never to a third party directly. An
          Odoo administrator can refuse it for this instance under Settings
          -> Mail Pro -> Pantalytics Account.
        - No AI provider is contacted. The module has no AI feature and ships
          no AI vendor SDK.
    """,
    'author': "Pantalytics B.V. by Rutger Hofste",
    'website': "https://www.pantalytics.com/apps/mail-pro/",
    'support': "support@pantalytics.com",
    'category': 'Discuss',
    'version': '19.0.60.4.0',
    'license': 'Other proprietary',  # Elastic License 2.0 — see LICENSE
    'depends': ['mail', 'base', 'crm', 'web_tour', 'pan_apps'],
    'external_dependencies': {
        'python': ['cryptography', 'requests'],
    },
    'data': [
        'security/pan_mail_pro_security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'data/mail_server_data.xml',
        'data/mail_template_data.xml',
        'data/web_tour_tour.xml',
        'views/pan_mail_menus.xml',
        'views/pan_mail_conversation_views.xml',
        'views/pan_mail_mailbox_views.xml',
        'views/pan_mail_mailbox_access_views.xml',
        'views/pan_mail_routing_log_views.xml',
        'views/pan_mail_sync_run_views.xml',
        'views/pan_mail_error_views.xml',
        'views/pan_mail_provider_views.xml',
        'views/pan_mail_license_views.xml',
        'views/pan_mail_account_views.xml',
        'views/mail_message_views.xml',
        'views/pan_mail_domain_views.xml',
        'views/pan_mail_coverage_views.xml',
        'views/templates/oauth_templates.xml',
        'views/res_config_settings_views.xml',
        'views/res_users_views.xml',
        'views/res_partner_views.xml',
        'views/mail_compose_message_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'pan_mail_pro/static/src/compat/icons.scss',
            'pan_mail_pro/static/src/scss/setup_status.scss',
            'pan_mail_pro/static/src/scss/conversation_view.scss',
            'pan_mail_pro/static/src/scss/connect_banner.scss',
            'pan_mail_pro/static/src/scss/sync_level.scss',
            'pan_mail_pro/static/src/js/mailbox_list_controller.js',
            'pan_mail_pro/static/src/js/domain_list_controller.js',
            'pan_mail_pro/static/src/js/host_field.js',
            'pan_mail_pro/static/src/js/sync_level_field.js',
            'pan_mail_pro/static/src/js/setup_rows.js',
            'pan_mail_pro/static/src/js/copy_text.js',
            'pan_mail_pro/static/src/js/connect_banner.js',
            'pan_mail_pro/static/src/compat/owl.js',
            'pan_mail_pro/static/src/compat/chatter.js',
            'pan_mail_pro/static/src/compat/store.js',
            'pan_mail_pro/static/src/compat/tour.js',
            'pan_mail_pro/static/src/compat/attachment_list.js',
            'pan_mail_pro/static/src/compat/attachment_list.xml',
            'pan_mail_pro/static/src/js/chatter_door.js',
            'pan_mail_pro/static/src/js/failure_reason.js',
            'pan_mail_pro/static/src/js/retry_mail.js',
            'pan_mail_pro/static/src/js/improve.js',
            'pan_mail_pro/static/src/js/wallet_noise.js',
            'pan_mail_pro/static/src/js/conversation_view/use_panes.js',
            'pan_mail_pro/static/src/js/conversation_view/use_composer.js',
            'pan_mail_pro/static/src/js/conversation_view/swipe.js',
            'pan_mail_pro/static/src/js/conversation_view/link_dialog.js',
            'pan_mail_pro/static/src/js/conversation_view/verify_dialog.js',
            'pan_mail_pro/static/src/js/conversation_view/inbox_tour.js',
            'pan_mail_pro/static/src/js/conversation_view/conversation_view.js',
            'pan_mail_pro/static/src/xml/domain_list_view.xml',
            'pan_mail_pro/static/src/xml/sync_level_field.xml',
            'pan_mail_pro/static/src/xml/setup_rows.xml',
            'pan_mail_pro/static/src/xml/connect_banner.xml',
            'pan_mail_pro/static/src/xml/chatter_door.xml',
            'pan_mail_pro/static/src/xml/retry_mail.xml',
            'pan_mail_pro/static/src/xml/conversation_view.xml',
            'pan_mail_pro/static/src/xml/link_dialog.xml',
            # Last: it inherits templates listed above (docs/plans/multi-version.md).
            'pan_mail_pro/static/src/compat/templates.xml',
        ],
        # Help improve Mail Pro: posthog-js (static/lib/posthog, MIT), in a
        # bundle of its own that improve.js loads only on an opted-in
        # instance, so a screen that never records never carries 650KB of SDK.
        'pan_mail_pro.assets_improve': [
            'pan_mail_pro/static/lib/posthog/posthog.js',
        ],
    },
    'images': [
        'static/description/banner.png',
        'static/description/composer_screenshot.png',
    ],
    'installable': True,
    'application': True,
    'auto_install': False,
    'post_init_hook': '_disable_smtp_servers',
    'uninstall_hook': '_restore_smtp_servers',
}
