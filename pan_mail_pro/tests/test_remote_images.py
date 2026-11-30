# -*- coding: utf-8 -*-
"""Remote images are held back until the reader asks for them (#316).

A remote image is fetched the moment a body is drawn, and a tracking pixel is
exactly that fetch: the sender learns who opened the mail, when, and from
which address. So every body the Inbox hands out has its remote images moved
to `data-pan-<attribute>`, the row says how many, and the reading pane's
Show images moves them back for that one message. What the mail carries
itself (`cid:`, `data:`) is not remote and shows without a click.

The live read's half is in `tests/test_live_mailbox.py`, beside the fakes it
needs.
"""
from lxml import etree, html as lxml_html

from odoo.tests import TransactionCase, tagged

from ..models.pan_mail_conversation import HELD_PREFIX, hold_remote_images

PIXEL = 'https://track.notion.test/open/abc123.gif'


def _elements(body):
    root = lxml_html.fragment_fromstring(body, create_parent='div')
    return [e for e in root.iter(etree.Element) if e is not root]


def _show_images(body):
    """What Show images does in the browser (`showImages`), in Python."""
    root = lxml_html.fragment_fromstring(body, create_parent='div')
    for element in root.iter(etree.Element):
        for key in [k for k in element.attrib if k.startswith(HELD_PREFIX)]:
            element.set(key[len(HELD_PREFIX):], element.get(key))
            del element.attrib[key]
    return root


@tagged('pan_mail_pro', 'post_install', '-at_install')
class TestRemoteImages(TransactionCase):

    def test_a_remote_image_is_held_back(self):
        body, held = hold_remote_images(
            '<p>Hoi</p><img src="%s" width="1" height="1">' % PIXEL)

        self.assertEqual(held, 1)
        img = _elements(body)[1]
        self.assertIsNone(img.get('src'))
        self.assertEqual(img.get('data-pan-src'), PIXEL)
        self.assertEqual(img.get('width'), '1')

    def test_http_and_scheme_relative_are_remote_too(self):
        for src in ('http://x.test/a.png', '//x.test/a.png', '  HTTPS://x.test/a.png'):
            body, held = hold_remote_images('<img src="%s">' % src)
            self.assertEqual(held, 1, src)
            self.assertNotIn(' src=', body, src)

    def test_an_image_the_mail_carries_itself_stays(self):
        """A `data:` URI (what the live read makes of a `cid:`) and an
        unresolved `cid:` are the mail's own parts, not a fetch elsewhere.
        Neither is held, and a body with nothing to hold is not touched."""
        for original in ('<p>Logo</p><img src="data:image/png;base64,iVBORw0KGgo=">',
                         '<p>Logo</p><img src="cid:logo-1@notion">',
                         '<p>See https://notion.test/page for the details.</p>',
                         '<p>A <a href="https://notion.test">link</a> is no image.</p>',
                         ''):
            self.assertEqual(hold_remote_images(original), (original, 0))

    def test_a_srcset_with_a_remote_candidate_moves_whole(self):
        srcset = 'data:image/png;base64,AAA= 1x, https://cdn.test/logo@2x.png 2x'
        body, held = hold_remote_images('<img srcset="%s">' % srcset)

        self.assertEqual(held, 1)
        img = _elements(body)[0]
        self.assertIsNone(img.get('srcset'))
        self.assertEqual(img.get('data-pan-srcset'), srcset)

    def test_a_style_that_loads_a_remote_url_is_held(self):
        """Newsletters put their pixel in a background as often as in an
        img. The rest of the style stays, with `none` in place of the url."""
        style = 'background: url("https://cdn.test/bg.png") no-repeat; color: red'
        body, held = hold_remote_images(
            '<table><tr><td style=\'%s\'>Sale</td></tr></table>' % style)

        self.assertEqual(held, 1)
        td = next(e for e in _elements(body) if e.tag == 'td')
        self.assertEqual(td.get('style'), 'background: none no-repeat; color: red')
        self.assertEqual(td.get('data-pan-style'), style)

    def test_one_element_counts_once(self):
        body, held = hold_remote_images(
            '<img src="https://a.test/1.png" srcset="https://a.test/2.png 2x">'
            '<img src="https://a.test/3.png"><img src="cid:x">')
        self.assertEqual(held, 2)

    def test_show_images_gives_the_original_back(self):
        """The held value is the original, character for character, so
        moving it back loads exactly what the sender wrote."""
        style = 'background-image: url(//cdn.test/bg.png)'
        srcset = 'https://cdn.test/a.png 1x, https://cdn.test/b.png 2x'
        original = ('<p>Hoi &amp; tot ziens</p><img src="%s">'
                    '<img srcset="%s"><div style="%s">x</div>'
                    '<img src="cid:logo">' % (PIXEL, srcset, style))
        held, count = hold_remote_images(original)
        self.assertEqual(count, 3)

        shown = _show_images(held)
        before = _show_images(original)
        self.assertEqual(
            [dict(e.attrib) for e in shown.iter(etree.Element)],
            [dict(e.attrib) for e in before.iter(etree.Element)])
        self.assertEqual(shown.text_content(), before.text_content())

    def test_a_stored_body_is_held_on_its_way_to_the_pane(self):
        """Every imported body reaches the reading pane through
        `_message_row`, the conversation and the customer timeline alike."""
        partner = self.env['res.partner'].create({
            'name': 'Notion', 'email': 'team@notion.test'})
        message = self.env['mail.message'].create({
            'model': 'res.partner', 'res_id': partner.id,
            'message_type': 'email', 'author_id': partner.id,
            'body': '<p>Your weekly digest</p><img src="%s" alt="">' % PIXEL,
        })
        self.assertIn(PIXEL, str(message.body))

        row = self.env['pan.mail.conversation']._message_row(message)

        self.assertEqual(row['blocked_images'], 1)
        self.assertIn('data-pan-src="%s"' % PIXEL, row['body'])
        self.assertNotIn('src="%s"' % PIXEL, row['body'].replace('data-pan-src', ''))
        self.assertIn('Your weekly digest', row['body'])

    def test_a_body_without_remote_images_says_none(self):
        partner = self.env['res.partner'].create({'name': 'Bart'})
        message = self.env['mail.message'].create({
            'model': 'res.partner', 'res_id': partner.id,
            'message_type': 'email', 'body': '<p>Levertijd?</p>',
        })
        row = self.env['pan.mail.conversation']._message_row(message)
        self.assertEqual(row['blocked_images'], 0)
        self.assertEqual(row['body'], message.body)
