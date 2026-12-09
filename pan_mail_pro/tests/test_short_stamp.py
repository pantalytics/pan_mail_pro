from datetime import datetime

from odoo.tests import TransactionCase, tagged

from ..models.pan_mail_sync_run import short_stamp


@tagged('post_install', '-at_install')
class TestShortStamp(TransactionCase):
    """A row's moment reads like the date fields beside it: month, day and
    time in the reader's language, not a fixed English '9 Dec 17:46'."""

    def test_english_reads_like_the_web_client(self):
        user = self.env.user.with_context(lang='en_US', tz='UTC')
        stamp = short_stamp(user, datetime(2026, 12, 9, 18, 16))
        # Newer CLDR puts a narrow no-break space before PM.
        self.assertEqual(stamp.replace('\u202f', ' '), 'Dec 9, 6:16 PM')

    def test_dutch_uses_its_own_order_and_clock(self):
        # `env.lang` refuses a language the database has not installed.
        self.env['res.lang']._activate_lang('nl_NL')
        user = self.env.user.with_context(lang='nl_NL', tz='UTC')
        stamp = short_stamp(user, datetime(2026, 12, 9, 18, 16))
        self.assertIn('18:16', stamp)
        self.assertTrue(stamp.startswith('9'), stamp)

    def test_the_readers_time_zone(self):
        user = self.env.user.with_context(lang='en_US', tz='Europe/Amsterdam')
        self.assertIn('7:16', short_stamp(user, datetime(2026, 12, 9, 18, 16)))

    def test_no_moment_is_no_text(self):
        self.assertEqual(short_stamp(self.env.user, False), '')
