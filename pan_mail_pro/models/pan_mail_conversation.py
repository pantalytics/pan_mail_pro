# -*- coding: utf-8 -*-
"""
The read side of the conversation view.

This model stores nothing. It is a namespace for the queries the inbox screen
makes, and every one of them is a different `WHERE` over rows that already
exist: `mail.message` for the mail, `mail.activity` for what is next, and the
contact's own tracked-field messages for the events -- the contact's, not yet
the quote's or the ticket's, which is a widening and not a bug fix. The design is in
`docs/plans/conversation-view.md`; how it is built, in
`docs/plans/conversation-view-build.md`.

Two rules hold this layer together.

**Start from the messages, never from the index.** Every query begins with a
search on `mail.message`, so the ORM applies the record rules before we group
anything. `pan.mail.thread.link` is not access controlled: reading it first
would let a thread key betray the existence of a record the user cannot open.
A message on a record somebody cannot read is absent from their result
rather than hidden inside it. Where this file does take `sudo()` it buys a
lookup and never an answer: the thread index behind the record chips, and
the attachments of messages the search already cleared.

**Reads happen here, writes do not.** Replying, marking read, starring and
scheduling a follow-up are Odoo's own methods called on the record itself. A
wrapper would be a second implementation of a decision Odoo already made, and
the reply path (followers, notifications, the routing log) has to behave
exactly as the chatter does. The one write in here, the contact a lead's bare
address becomes when a new mail is addressed to it, is Odoo's own
find-or-create, the same one the chatter's suggestion runs.

The grouping, stated plainly because it is the one approximation in here: a
conversation is the mail on one record, merged with the mail on any other
record that shares a provider thread handle. So a quote and the ticket that
came out of it read as one conversation, which is what people open this screen
to find.
"""
import base64
import html
import logging
import re
from datetime import datetime

from lxml import etree, html as lxml_html

from odoo import models, api, fields, _
from odoo.exceptions import AccessError, UserError
from ..compat import (
    Domain, activities_store_payload, attachments_store_payload, ormcache,
    partner_ids_from_emails, tracking_values,
)
from odoo.http import request
from odoo.tools import email_split, html2plaintext
from odoo.tools.mail import html_sanitize, plaintext2html
from odoo.tools.translate import LazyTranslate

from .mail_message import READ_MIRROR_CTX
from .neutralization import database_is_copy, database_is_neutralized
from .pan_mail_domain import address_key, escape_like
from .mail_provider_client import (
    FOLDER_ARCHIVE, FOLDER_INBOX, FOLDER_SENT, FOLDER_TRASH, interactive,
)

_logger = logging.getLogger(__name__)
# Module-level strings that reach the screen are translated when they are
# read, not when the module is imported: the reader's language is only
# known inside a request.
_lt = LazyTranslate(__name__)

# What the Files tab draws at most. A tab, not a document archive: past this
# many, the record's own Files box is the screen for it.
FILE_PAGE = 50

# One page. Deliberately small: the list is read, not scrolled through.
DEFAULT_LIMIT = 30

# One page of a live mailbox. Larger than the imported list because it is not
# paged at all: the provider contract's search takes a limit and no offset, so
# this number is the whole of the first answer and the search box is the rest.
LIVE_LIMIT = 50

# The ceiling on what a caller may ask for. `limit` arrives over RPC and every
# query under it materialises rows; a page is a page.
MAX_LIMIT = 200

# An embedded image is referenced from the body as `src="cid:<Content-ID>"`,
# which no browser resolves. The live pane swaps each one for the part itself
# as a data: URI. Raster types only: the URI is built here, after the
# sanitizer, so what may go into it is decided here too.
CID_SRC = re.compile(r'''src=(["'])cid:([^"']+)\1''', re.IGNORECASE)
INLINE_IMAGE_TYPES = {'image/png', 'image/jpeg', 'image/jpg', 'image/gif',
                      'image/webp', 'image/bmp'}
# Per image. A larger one keeps its broken cid: rather than putting megabytes
# of base64 into one RPC answer; "Add to Odoo" still files it whole.
MAX_INLINE_IMAGE_BYTES = 2 * 1024 * 1024

# A remote image is fetched the moment a body is drawn, and a tracking pixel is
# exactly that: the sender learns who opened the mail, when and from which
# address. Every body this screen hands out has its remote images held back:
# the URL moves to `data-pan-<attribute>` and the reading pane puts it back
# only when the reader asks (#316). `cid:` and `data:` images come from the
# mail itself and stay. `//host` is remote too: it inherits the page's scheme.
REMOTE_URL = re.compile(r'^\s*(?:https?:)?//', re.IGNORECASE)
REMOTE_SRCSET = re.compile(r'(?:^|,)\s*(?:https?:)?//', re.IGNORECASE)
REMOTE_CSS_URL = re.compile(
    r'''url\(\s*(["']?)\s*(?:https?:)?//[^)]*\)''', re.IGNORECASE)
# The attributes a browser fetches an image from on its own.
REMOTE_IMAGE_ATTRIBUTES = ('src', 'background', 'poster')
HELD_PREFIX = 'data-pan-'


def hold_remote_images(body):
    """`body` with every remote image held back, and how many were.

    An element counts once, however many of its attributes pointed out:
    `src`, `background` and `poster` move to `data-pan-<name>`, a `srcset`
    with any remote candidate moves whole, and a `style` that loads a remote
    `url()` moves whole with `none` left in each place. A body with nothing to
    hold comes back as it was, byte for byte.
    """
    if not body or '//' not in body:
        return body, 0
    try:
        root = lxml_html.fragment_fromstring(str(body), create_parent='div')
    except (etree.ParserError, ValueError):
        return body, 0
    held = 0
    for element in root.iter(etree.Element):
        moved = False
        for attribute in REMOTE_IMAGE_ATTRIBUTES:
            value = element.get(attribute)
            if value and REMOTE_URL.match(value):
                element.set(HELD_PREFIX + attribute, value)
                del element.attrib[attribute]
                moved = True
        srcset = element.get('srcset')
        if srcset and REMOTE_SRCSET.search(srcset):
            element.set(HELD_PREFIX + 'srcset', srcset)
            del element.attrib['srcset']
            moved = True
        style = element.get('style')
        if style and REMOTE_CSS_URL.search(style):
            element.set(HELD_PREFIX + 'style', style)
            element.set('style', REMOTE_CSS_URL.sub('none', style))
            moved = True
        held += moved
    if not held:
        return body, 0
    return ''.join(
        [html.escape(root.text or '', quote=False)]
        + [etree.tostring(child, encoding='unicode', method='html') for child in root]
    ), held


# Stop counting a folder here and say "99+". Nobody reads the exact number of
# conversations in a busy mailbox, and counting it exactly means aggregating
# every row the reader can see, once per folder, on every click.
COUNT_CAP = 99

# How many rows either step of the link picker hands back. Both steps have a
# search box, so the list is the head of an answer and not the answer: a
# database with four hundred models or ten thousand quotes shows twelve and
# lets the reader type.
MAX_LINK_TARGETS = 12
# Records by name per kind of record, under a search in the link picker.
MAX_RECORDS_PER_KIND = 3

# How many thread links door 1 reads to count the threads on one record. The
# number decides one thing -- open the conversation, or let the reader pick --
# and "more than this" and "more than two" lead to the same answer.
THREAD_CAP = 50

# How much of a body the one-line preview looks at. A real mail carries a
# signature, an inline stylesheet and the whole quoted history; the preview is
# 140 characters.
PREVIEW_SOURCE = 8000
# How many mails the chevron unfolds under a conversation. A thread past
# this is one you read in the conversation pane, not one you scan in a list.
THREAD_ROWS = 50
# Where the quoted history starts, as the mail clients people write to us
# from mark it. The same list the conversation pane folds, so the snippet and
# the open message end "what they wrote" at the same place.
QUOTE_START = re.compile(
    r'<blockquote\b|class="[^"]*\b(?:gmail_quote|moz-cite-prefix|OutlookMessageHeader)\b'
    r'|data-o-mail-quote|id="(?:divRplyFwdMsg|appendonsend)"',
    re.IGNORECASE)

# The mailbox list, in the order it is drawn. A mailbox and the three folders
# every mail client has, because that pane is the part of this screen people
# already know how to read. Our own states are not folders and do not belong here;
# they filter the list, one pane to the right.
#
# Drafts is the third, and it is the one folder that is not mail: it lists
# `pan.mail.draft` rows, which nobody but their author can see. It sits in the
# mailbox list anyway, because that is where a mail client keeps unsent mail
# and a Drafts folder somewhere else is a Drafts folder nobody opens.
MAILBOX_FOLDERS = [
    ('inbox', 'Inbox'),
    ('sent', 'Sent'),
    ('drafts', 'Drafts'),
]

# The folders of your own mailbox that are read from the provider rather
# than from `mail.message`. Inbox and Sent replace the imported ones of the
# same name; Archive and Deleted exist only here, because Odoo imports
# neither and a mail you archived is the one you otherwise go back to the
# mail client for. Kept in step with `LIVE_FOLDERS` in `conversation_view.js`.
LIVE_FOLDERS = (FOLDER_INBOX, FOLDER_SENT, FOLDER_ARCHIVE, FOLDER_TRASH)

# What `live_mark` may do to one message in your own mailbox: the buttons a
# mail client puts beside it. Delete is not here; Trash is a folder you can
# read, not a button this screen offers.
LIVE_ACTIONS = ('read', 'unread', 'flag', 'unflag', 'archive')

# The folder that is read from another table. Every query in this file is a
# `WHERE` over `mail.message`; this one is not, so each entry point says so
# once at the top rather than growing a branch halfway down.
DRAFTS = 'drafts'

# The search bar over the list is Odoo's own, so every state worth filtering a
# folder down to is a `<filter>` in `views/pan_mail_conversation_views.xml`
# rather than a list here: it produces a domain over `mail.message`, and a
# domain is the whole contract between that bar and this file.

KINDS = {value: 'folder' for value, _label in MAILBOX_FOLDERS}

# The matcher's rule names, in words: one label per rule `_match_rules()`
# can return, in the vocabulary of the screen that shows it (a conversation is
# *linked*, never filed). The "Why?" line under an unlinked conversation reads
# these, and a rule without a label would show its code there instead.
# `tests/test_linking.py` keeps the two lists the same length.
ROUTING_RULES = {
    'chosen': _lt('Chosen when it was added to Odoo'),
    'odoo_headers': _lt('Our own headers on a reply'),
    'references': _lt('The reply headers of this conversation'),
    'thread_link': _lt('A conversation already linked to this record'),
    'thread_link_legacy': _lt('An older conversation id for this record'),
    'record_reference': _lt('A document number in the subject'),
    'only_open_record': _lt("The one open record of this contact"),
    'subject_participants': _lt('The same subject and the same people'),
}

# The chatter posts that are correspondence once they have gone out. A reply
# written on this screen is Odoo's own chatter post, so it is a `comment`, or
# an `auto_comment` when a template wrote it. Nothing else a chatter produces
# is a mail somebody typed.
SENT_TYPES = ('comment', 'auto_comment')
# A notification in one of these did not reach its recipient: Odoo's own
# `mail.message.has_error`, spelled out so the domain reads the same on every
# series.
FAILED_STATUSES = ('bounce', 'exception')
# A mail notification in one of these has not gone out yet: queued for the
# mail queue, or being retried after the provider was out of reach.
PENDING_STATUSES = ('ready', 'process')


class PanMailConversation(models.AbstractModel):
    """Queries behind the conversation view. No table, no stored fact."""

    _name = 'pan.mail.conversation'
    _description = 'Conversation View'

    # ------------------------------------------------------------------
    # The domain every folder is built from
    # ------------------------------------------------------------------

    def _mail_domain(self):
        """What this screen counts as correspondence.

        `message_type = 'email'` is the mail the sync imported, and it is what
        keeps internal notes out of the list and out of the Mail tab. They are
        one tab away, in Everything, which is where the chatter's history went
        when the record pane lost it.

        It is not the whole answer, because a reply written here never gets
        that type: it is a chatter post, and Odoo types every chatter post
        `comment` (or `auto_comment` for a template). The only column that
        says it left the building is `x_direction`, which `mail.mail` stamps
        once the provider accepted it. Asking for the type alone hid every
        answer this module sent from the conversation it was sent in, from the
        Sent folder, and from every count on this screen.

        `is_internal` is what keeps the notes out of the second branch: a note
        posted to followers is mailed to them, so it is outgoing too, and it
        is not correspondence.

        A reply whose send failed never got `x_direction`, because nothing
        accepted it, and it is still the last thing its author did on this
        conversation. So a public post with a failed notification behind it
        (`bounce` or `exception`, Odoo's own `has_error`) counts too: it shows
        in the Mail tab as a mail that was not sent (#189), instead of once in
        an error dialog and then nowhere on this screen.

        A reply still waiting to go out (queued, or retried while the
        provider is out of reach) has neither, and it is the one its author
        looks for right after pressing Send. Left out, it read as an internal
        note and the author sent it again. So a public post with an email
        notification still pending counts as well.

        The second half is whose: `_whose_domain` says what a colleague's
        personal mailbox shows, and it rides on every query this file makes
        because this is the one domain they all start from.
        """
        return ['|', ('message_type', '=', 'email'),
                '&', '&', ('message_type', 'in', SENT_TYPES),
                ('is_internal', '=', False),
                '|', '|', ('x_direction', '=', 'outgoing'),
                ('notification_ids.notification_status', 'in', FAILED_STATUSES),
                ('notification_ids', 'any', [
                    ('notification_type', '=', 'email'),
                    ('notification_status', 'in', PENDING_STATUSES)]),
                ] + self._whose_domain()

    def _whose_domain(self):
        """A colleague's personal mailbox shows its linked mail, nothing else.

        Odoo's own rule on `mail.message` answers "may this person read the
        document this mail is on", and the Inbox leans on it for every record
        but one. The fallback home of a mail the matcher could not place is
        the sender's contact, and a contact is readable by every internal
        user -- so under that rule alone, every unplaced mail in a personal
        mailbox was on screen for every mailbox manager in the company. That
        is the opposite of what the screen promises: a mail linked to its
        contact is the one the matcher could not place (the Linked to a
        contact filter, the coverage report, the suggestion), and mail
        nobody has placed in somebody else's mailbox is theirs to read, not
        yours.

        So the owner of a personal mailbox sees the whole of what the sync
        imported from it, the unlinked mail included. Everyone else sees the
        mail of it that is linked to a record, and then only on the records
        Odoo lets them open. A shared mailbox has no owner and is the team's:
        its contact-only mail stays on screen for every manager, because that
        is the pile somebody has to work through. Mail in no mailbox at all --
        what the chatter sent before this module was installed -- is door 1's
        and passes.

        The positive form on purpose. `not any` and a dotted `!=` leave the
        row with no mailbox to the ORM's reading of a negative operator, and
        that is the one row this clause must never drop. The `any` subquery
        runs as the reader, which is right: the mailbox rule hides a
        colleague's personal mailbox from a plain user, and a mailbox this
        branch cannot see is one whose contact-only mail they may not read
        anyway; its linked mail still passes on the third branch, under
        Odoo's own rule on the record.

        A recipient passes too. The dedup files a mail two colleagues received
        in one of their mailboxes, and the other one's copy puts its owner on
        `partner_ids` (`pan.mail.fetcher._note_copy`): mail that reached you
        is yours to read, whichever mailbox the sync filed it under (#435).

        A team mailbox ticked as the notification mailbox is the team's
        still, though `mailbox_type` calls it personal
        (`_listed_team_notification_mailbox`).
        """
        whose = ['|', '|', '|',
                 ('x_mailbox_id', '=', False),
                 ('x_mailbox_id', 'any', ['|', ('mailbox_type', '!=', 'personal'),
                                          ('owner_user_id', '=', self.env.user.id)]),
                 ('model', '!=', 'res.partner'),
                 ('partner_ids', 'in', self.env.user.partner_id.ids)]
        team = self._listed_team_notification_mailbox()
        if team:
            whose = ['|', ('x_mailbox_id', '=', team.id)] + whose
        return whose

    def _base_domain(self, mailbox_id=None, partner_id=None, domain=None,
                     in_a_mailbox=False):
        """Mail this user may read, optionally narrowed to one mailbox.

        `domain` is the search bar's, and it is the only thing the bar hands
        over: a facet, a typed word and a filter all arrive here as clauses on
        `mail.message`.

        `in_a_mailbox` is the All mailboxes folder asking for what its own
        label promises: the mail that is *in* a mailbox, all of them at once.
        Without it the query also returns mail no mailbox owns -- what the
        chatter sent before this module was installed, and Odoo's own -- which
        under a row that says "All mailboxes" is neither true nor useful.

        "All of them" is the ones the mailbox list shows (`inbox_mailboxes`),
        so a colleague's personal mailbox is not in it, for an administrator
        either.

        It is off by default, because the other caller of "no mailbox" wants
        exactly the opposite: door 1 opens the Inbox on one record's mail
        wherever it arrived, and mail this module never handled is still that
        record's correspondence.
        """
        base = self._mail_domain()
        if mailbox_id:
            base.append(('x_mailbox_id', '=', mailbox_id))
        elif in_a_mailbox:
            listed = [('x_mailbox_id', 'any', self._listed_mailbox_domain())]
            team = self._listed_team_notification_mailbox()
            if team:
                listed = ['|', ('x_mailbox_id', '=', team.id)] + listed
            base += listed
        if partner_id:
            partner = self.env['res.partner'].browse(partner_id)
            # The company, not the person: jan@acme and inkoop@acme are one
            # correspondence, and `commercial_partner_id` is how Odoo says so.
            # Written as a dotted path so the ORM emits a subquery. Fetching
            # the sibling contacts first pastes a few thousand ids into every
            # clause of every query a large customer's timeline makes.
            company = partner.commercial_partner_id or partner
            base += ['|',
                     ('author_id.commercial_partner_id', '=', company.id),
                     ('partner_ids.commercial_partner_id', '=', company.id)]
        if domain:
            # What the search bar asked for, over `mail.message`. Parsed
            # rather than pasted: `Domain` refuses anything that is not a
            # domain, and what a domain may ask of this model is what a
            # `search_read` from the same session may ask of it anyway.
            base += list(Domain(domain))
        return base

    def _listed_mailbox_domain(self):
        """The mailboxes the mailbox list shows: your own and the team's.

        Not the mailbox rule's answer. The rule lets a Mailbox Manager see
        every mailbox, which is what configuring them needs, and an
        administrator is always one. In the Inbox that put every colleague's
        personal address in the list, holding the mail of it that is linked
        to a record. That mail is on the record's chatter anyway, so the row
        added nothing but the feeling of reading somebody else's inbox. It
        is a screen decision, not an access rule: the record still shows
        that mail, and the Settings screens still list every mailbox.

        A team mailbox ticked as the notification mailbox is listed beside
        these: see `_listed_team_notification_mailbox`.
        """
        return ['|', ('mailbox_type', '!=', 'personal'),
                ('owner_user_id', '=', self.env.user.id)]

    def _listed_team_notification_mailbox(self):
        """The team mailbox that carries the system email, if one does.

        `mailbox_type` calls every ticked mailbox personal (it sends with its
        owner's credentials), and the mailbox rule and the list both read
        it, so `sales@` left the list, and All mailboxes, the moment it was
        ticked, and came back when unticked. The tick says where Odoo's own
        mail leaves from, not whose mailbox it is: the owner rule
        (`_owner_rule_type`) says that, and for a team mailbox it says the
        team's. It is not stored and at most one mailbox is ticked, so that
        one is asked here, as the system: the rule would hide it. Its mail
        is still read as the caller, under `mail.message`'s own rules.
        """
        return self.env['pan.mail.mailbox'].sudo().search(
            [('is_notification_mailbox', '=', True)], limit=1).filtered(
            lambda mailbox: mailbox._owner_rule_type() == 'shared')

    @api.model
    def inbox_mailboxes(self):
        """The mailbox list: active, no colleague's personal one, and not a
        dedicated notification mailbox that holds no mail.

        A shared notification mailbox (`notifications@`) is the one the module
        sends *from*, and while nothing is in it nobody reads it: opening the
        Inbox on it shows an empty screen. One that holds mail is a mailbox
        people read (`sales@` ticked to carry the system email), so it stays
        listed, whoever reads. A personal one is somebody's own mail that
        also carries the system email (#387), and it syncs like any other.
        """
        self._check_caller()
        mailboxes = self.env['pan.mail.mailbox'].search(
            self._listed_mailbox_domain(), limit=50, order='sequence, email')
        team = self._listed_team_notification_mailbox()
        if team and team.active and team not in mailboxes.sudo():
            mailboxes = (mailboxes.sudo() | team).sorted(
                lambda m: (m.sequence, m.email or ''))
        # The owner rule, not `mailbox_type`: the sending policy calls every
        # notification mailbox personal. At most one is ticked, so this is
        # one existence query at most.
        Message = self.env['mail.message'].sudo()
        return mailboxes.filtered(
            lambda m: not m.is_notification_mailbox
            or m._owner_rule_type() == 'personal'
            or Message.search_count([('x_mailbox_id', '=', m.id)], limit=1)
        ).sudo().read(['email', 'status_message'])

    def _folder_domain(self, folder):
        """The extra clauses the chosen folder adds to the grouping query.

        Sent is "this conversation was written in", not "we spoke last": a
        thread the customer answered is still one you sent in, which is what
        the word means in the mail client open next to this one.
        """
        if folder == 'sent':
            return [('x_direction', '=', 'outgoing')]
        return []

    def _may_read_model(self, model):
        """Whether the reader may read records of `model` at all.

        A conversation pinned to a model the reader has no access to is a
        closed door: no message, no chip, no count. 18 and 19 answered that
        by filtering the search; 20's mail.message search raises an
        AccessError for the model instead, so the question is asked first and
        the closed answer is built without touching the model.
        """
        return model in self.env and self.env[model].has_access('read')

    def _conversation_domain(self, model, res_id, message_id=None,
                             mailbox_id=None):
        """The mail of one conversation, however the caller named it.

        Reading it and marking it read ask the same method rather than each
        building the clauses again. The one difference is `read_conversation`,
        which drops the mailbox for a record: see there.
        """
        base = self._base_domain(mailbox_id)
        if model:
            if not self._may_read_model(model):
                return [(0, '=', 1)]
            return base + [('model', '=', model), ('res_id', '=', res_id)]
        if message_id:
            return base + [('id', '=', int(message_id))]
        # `= 0` does not match a NULL res_id, so a conversation linked to
        # nothing, asked for by key rather than by message, has to say False.
        return base + [('model', '=', False), ('res_id', 'in', (False, 0))]

    # ------------------------------------------------------------------
    # Public read methods, the whole API the client has
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Who may call this, and how much they may ask for
    # ------------------------------------------------------------------

    def _check_caller(self):
        """This layer is for people who read a mailbox: every internal user.

        What each of them sees is the ORM's answer, not this method's. Every
        read here searches `mail.message` as the caller, the mailbox list is
        the shared ones and the personal one you own (`inbox_mailboxes`), and
        a reply offers the mailboxes `_is_sendable_by` allows. Until
        19.0.27.0.0 the whole screen was the Mailbox Manager group's, which
        made the Inbox a screen for the people who configure mail rather than
        the people who answer it.

        The menu carries the group, but a menu is not an ACL: the action is
        reachable by URL and every method here is reachable over `call_kw`.
        A portal user is refused here; a rule on `mail.message` is what keeps
        the rest honest.
        """
        if not self.env.user._is_internal():
            raise AccessError(_("Mail Pro's inbox is for internal users."))
        # The screen refuses too, before it draws (`session.pan_mail_connected`),
        # and this is what makes that refusal a rule rather than a courtesy:
        # every read the Inbox makes comes through here.
        if not self.env['pan.mail.license'].sync_allowed():
            raise AccessError(_('Connect this Odoo to Pantalytics first: Settings, '
                                'Mail Pro, Connect to Pantalytics.'))

    def _page(self, limit, offset, default=DEFAULT_LIMIT):
        """Clamp what the client asked for.

        `limit` arrives over RPC, and the queries underneath it materialise
        every row the reader may see. A page is a page.
        """
        try:
            limit = int(limit or default)
        except (TypeError, ValueError):
            limit = default
        try:
            offset = int(offset or 0)
        except (TypeError, ValueError):
            offset = 0
        return max(min(limit, MAX_LIMIT), 1), max(offset, 0)

    # ------------------------------------------------------------------
    # Public read methods, the whole API the client has
    # ------------------------------------------------------------------

    @api.model
    def failure_remedy(self):
        """What to do about the read that just failed, in one sentence.

        The banner can repeat what the server said; it cannot know what to do
        about it, and "Could not load your conversations" sends the reader to
        a log for a line the browser already had. One cause is common enough
        to be worth naming: code deployed without the module being upgraded.
        The registry then holds fields the database has no columns for, every
        query in here fails on a missing column, and nothing on screen says
        so. Cloudpepper restarts on a push and never upgrades (issue #134),
        so this is the normal shape of an inbox that broke by itself.

        Nothing here reads a `pan_mail_*` table. This method has to answer on
        exactly the databases where those are what is broken.
        """
        self._check_caller()
        module = self.env['ir.module.module'].sudo().search(
            [('name', '=', 'pan_mail_pro')], limit=1)
        # Odoo's two version fields are named the other way round from how
        # they read: `installed_version` is computed from the manifest on
        # disk, `latest_version` is the string the last upgrade wrote into
        # the database. The gap between them is the whole diagnosis.
        on_disk = module.installed_version or ''
        in_database = module.latest_version or ''
        if module.state == 'to upgrade' or (on_disk and in_database and on_disk != in_database):
            return _(
                "Mail Pro %(on_disk)s is on the server, this database still "
                "runs %(in_database)s. Open Apps, search for Mail Pro and "
                "press Upgrade.",
                on_disk=on_disk, in_database=in_database,
            )
        # Every other failure: the line the server gave is what there is. A
        # remedy we cannot name is worse than none, because it sends the
        # reader somewhere that is not where the problem is.
        return ''

    @api.model
    def inbox_has_mailbox(self):
        """Is there any mailbox on this database at all?

        Without one the Inbox has nothing of its own to show, and what it
        would show instead is chatter mail: OdooBot's "Welcome to Odoo!" in
        #general, on a fresh database (3 Nov). So it shows the way to step 4
        instead. The whole database, not the reader's list: a colleague's
        personal mailbox is still a mailbox, and "none yet" would be false.
        """
        self._check_caller()
        # A copy archived every mailbox it came with (`data/neutralize.sql`)
        # and still shows their mail: those count.
        Mailbox = self.env['pan.mail.mailbox'].sudo().with_context(
            active_test=not database_is_neutralized(self.env))
        return bool(Mailbox.search_count([], limit=1))

    @api.model
    def inbox_search_view_id(self):
        """The search view the Inbox's search bar is built from.

        The bar is Odoo's own `SearchBar` over `mail.message`, and a search
        bar needs the id of a view rather than a name. Asked for here rather
        than pinned in the client action's context so an inherited view is all
        it takes to add a filter of your own.
        """
        self._check_caller()
        return self.env['ir.model.data']._xmlid_to_res_id(
            'pan_mail_pro.view_pan_mail_inbox_search')

    @api.model
    def folder_counts(self, mailbox_id=None, partner_id=None,
                      domain=None, search=None, in_a_mailbox=False):
        """The numbers on the mailbox list, one per folder.

        Counted on every read, capped at `COUNT_CAP`. A stored counter would be
        one more fact that can disagree with the messages; an exact count means
        aggregating every row the reader can see, once per entry, on every
        click. The cap costs a "+" on the label and saves the scan.

        It takes the same `partner_id`, `domain` and `search` the list takes,
        so the two panes always describe the same mail: narrow the search and
        the numbers beside Inbox, Sent and Drafts narrow with it.

        The search bar's filters are counted nowhere. Odoo's own filter menu
        carries no numbers either, and a count per filter is a grouping query
        per filter on every click.
        """
        self._check_caller()
        base = self._base_domain(mailbox_id, partner_id, domain, in_a_mailbox)
        totals = self._folder_totals(base)
        return [self._count_entry(value, label, totals[value])
                if value != DRAFTS
                else self._draft_entry(value, label, mailbox_id, search)
                for value, label in MAILBOX_FOLDERS]

    def _folder_totals(self, domain):
        """Inbox and Sent, from one grouping query over the mailbox's mail.

        Inbox is every conversation the domain finds. Sent is the subset
        that holds a mail we wrote, which is what `_folder_domain('sent')`
        says in clauses: a thread the customer answered is still one you
        sent in. Two queries used to answer that, one per folder, and each
        one aggregated the mailbox's whole mail on every click.

        One does both. Grouped per conversation with the direction that
        sorts last in each, which is `outgoing` -- the selection has two
        values and `mail_message.py` says so beside it, because this is the
        one place that leans on it. Sent conversations are ordered first so
        the cap holds for both numbers at once: when more than `COUNT_CAP`
        rows come back, Inbox is capped, and the Sent rows among them are
        either all of Sent or more than the cap.

        Returns:
            dict: the uncapped total per folder, `inbox` and `sent`.
        """
        Message = self.env['mail.message']
        groups = Message._read_group(
            domain, groupby=['model', 'res_id'],
            aggregates=['x_direction:max'],
            order='x_direction:max DESC NULLS LAST, model ASC, res_id ASC',
            limit=COUNT_CAP + 1,
        )
        return {
            'inbox': len(groups),
            'sent': sum(1 for _model, _res_id, direction in groups
                        if direction == 'outgoing'),
        }

    def _count_entry(self, value, label, total):
        """One number beside a folder in the mailbox list, capped."""
        return {
            'id': value,
            'name': label,
            'kind': KINDS[value],
            'count': min(total, COUNT_CAP),
            'capped': total > COUNT_CAP,
        }

    def _draft_entry(self, value, label, mailbox_id, search):
        """The Drafts number, counted in the table that holds them."""
        counted = self.env['pan.mail.draft'].folder_count(
            mailbox_id=mailbox_id, search=search, cap=COUNT_CAP)
        return {
            'id': value,
            'name': label,
            'kind': KINDS[value],
            'count': counted['count'],
            'capped': counted['capped'],
        }

    @api.model
    def search_conversations(self, mailbox_id=None, folder='inbox',
                             partner_id=None, domain=None, search=None,
                             record_model=None, record_id=None,
                             limit=DEFAULT_LIMIT, offset=0, in_a_mailbox=False):
        """One page of conversations, newest first.

        Two dimensions: the folder from the mailbox list, and whatever the
        search bar asks on top of it. A folder is a place mail is, a search is
        a question about it, and the screen keeps them apart because the
        mailbox list is the part people already know how to read.

        `domain` is the search bar's, over `mail.message`. `search` is the
        words the reader typed, which is the only part of that bar Drafts can
        use: those live in a table of their own, so a domain over
        `mail.message` means nothing to them.

        `record_model` / `record_id` narrow the list to one record. That is
        door 1 arriving from a chatter: the reader came from a record rather
        than from a mailbox, so the list says what is on it and the mailbox
        is not the question.

        A fixed number of queries, whatever the page size: the grouping, the
        newest message of each group, the message counts, and the display
        names of the records. The newest messages come back as one
        recordset on purpose, so the ORM prefetches their authors, mailboxes
        and document names for the whole page instead of once per row.

        `limit` and `offset` are a page, and the page is the unit of every
        query here: the grouping takes both, and the two batch queries after
        it are built over the groups it returned and nothing before them.
        Loading page two is the cost of page two, not of pages one and two.
        Both arrive over RPC and go through `_page`: a limit past `MAX_LIMIT`
        is `MAX_LIMIT`, a negative offset is 0, an offset past the end is an
        empty list.
        """
        self._check_caller()
        limit, offset = self._page(limit, offset)
        if folder == DRAFTS:
            # Another table, the same row shape. A draft is on a record from
            # the moment it is saved, so it needs no grouping: there is one
            # draft per row and it already knows where it belongs.
            #
            # It takes `search` and not `domain`: the search bar's domain is
            # over `mail.message`, and a draft is not one. What carries across
            # the two tables is the words somebody typed, so that is what the
            # client sends beside the domain.
            return self.env['pan.mail.draft'].folder_rows(
                mailbox_id=mailbox_id, search=search,
                record_model=record_model, record_id=record_id,
                limit=limit, offset=offset)
        base = self._base_domain(mailbox_id, partner_id, domain, in_a_mailbox)
        if record_model and record_id:
            base = base + [('model', '=', record_model),
                           ('res_id', '=', int(record_id))]
        narrowed = base + self._folder_domain(folder)

        Message = self.env['mail.message']

        groups = Message._read_group(
            narrowed,
            groupby=['model', 'res_id'],
            aggregates=['__count', 'date:max'],
            # The tiebreaker is not decoration: LIMIT/OFFSET over an ambiguous
            # ORDER BY may return the same conversation on two pages and never
            # return another one.
            order='date:max DESC, model ASC, res_id ASC',
            limit=limit,
            offset=offset,
        )
        if not groups:
            return []

        # The newest message and the message count come from the *base*
        # domain, never from the narrowed one: the row describes the whole
        # conversation, not the folder's slice of it.
        newest = self._newest_per_group(base, groups)
        if not newest:
            return []

        counts, unread = self._counts_per_group(base, newest)
        return [
            self._conversation_row(
                message, counts.get((message.model, message.res_id), 1),
                unread=(message.model, message.res_id) in unread)
            for message in newest
        ]

    @api.model
    def read_conversation(self, model, res_id, mailbox_id=None,
                          message_id=None, limit=50, offset=0, scope='mail'):
        """One conversation, and everything the four tabs over it draw.

        `messages` is the thread, newest first. `records` is the chip row:
        every record this thread touched, newest first. `rejected` is what the
        matcher considered and turned down, and it is only looked up when
        nothing was filed, because that is the only case anybody wants to read
        it. `files` and `activities` are the two other lists.

        `scope` is which reading of the thread the reader asked for: `mail` is
        the correspondence and nothing else, `all` interleaves the internal
        notes and the record's own events. It changes `messages` and nothing
        else -- a tab count that moves when you open another tab reads as a
        bug -- so `files` and `activities` are the same on every tab.

        A conversation linked to nothing has no record to key on, so it is
        addressed by `message_id` instead.

        **The whole record's correspondence, never one mailbox's half of it.**
        The list says which mail reached the mailbox you have open; the pane
        says what the correspondence on this record is. A thread two
        colleagues are on is synced by both mailboxes, and the Message-ID
        dedup leaves each message in whichever one fetched it first, so a pane
        filtered by mailbox cut the thread along a line the reader cannot see,
        and the missing half held the newest reply (#206). Nothing is widened:
        this runs without `sudo()` and `_whose_domain` still applies, so every
        message it adds is one the reader may read anyway. Marking read keeps
        the mailbox (`set_read`): a provider's read state belongs to one
        mailbox, and opening a thread must not mark a colleague's mail read.
        """
        self._check_caller()
        limit, offset = self._page(limit, offset, default=50)
        Message = self.env['mail.message']
        domain = Domain(self._conversation_domain(
            model, res_id, message_id, None if model else mailbox_id))
        if model and scope == 'all':
            # A note and a stage change belong to the record, not to a
            # mailbox, and carry no direction. Running them through the
            # correspondence clauses would empty the tab that exists to
            # show them.
            domain = Domain.OR([domain, Domain(
                [('model', '=', model), ('res_id', '=', res_id),
                 ('message_type', 'in', ('comment', 'notification'))])])

        # Newest first, on the screen as well as in the query. The message
        # you came for is the last one, so it belongs where the eye lands and
        # not at the far end of a thread nobody scrolls to. It is also the
        # one the pane opens, and an open message below fifty collapsed
        # headers is an open message nobody sees.
        messages = Message.search(
            domain, order='date desc, id desc', limit=limit, offset=offset,
        )
        records = self._records_for(messages)
        return {
            'messages': [self._message_row(m) for m in messages],
            'records': records,
            'rejected': [] if model else self._rejected_for(messages),
            'suggestion': self._suggestion_for(messages),
            'files': self._files_for(model, res_id, messages),
            'activities': self._activities_for(records),
            # Your own unsent answers on this record, above the thread. Yours
            # only: the record rule on `pan.mail.draft` is what decides that,
            # and nothing here lifts it.
            'drafts': self.env['pan.mail.draft'].rows_for(model, res_id),
            # Whether Reply and Log note may show at all. Reading a record's
            # mail is not posting on it: Odoo wants write access for that
            # (or what the model's `_mail_post_access` says), and a Send that
            # finds out afterwards is an error dialog over a lost answer.
            'can_post': self._can_post(model, res_id),
        }

    def _can_post(self, model, res_id):
        """Whether the reader may post a message on this record."""
        if not model or model not in self.env or not res_id:
            return False
        record = self.env[model].browse(int(res_id)).exists()
        if not record or not hasattr(record, 'message_post'):
            return False
        operation = getattr(type(record), '_mail_post_access', 'write')
        return record.has_access(operation)

    @api.model
    def conversation_messages(self, model, res_id, message_id=None,
                              mailbox_id=None, limit=THREAD_ROWS, offset=0):
        """The mails inside one conversation, one line each, newest first.

        What the chevron in the conversation list unfolds. It is the same set of
        messages `read_conversation` returns for the `mail` tab, and deliberately
        not the same rows: a line in a list needs a sender, a date and a
        snippet, and a body per message would send the whole thread over the
        wire to draw twenty lines of text. Asking `read_conversation` and
        throwing the bodies away is the version of this that looks like reuse
        and costs a thread's worth of HTML per chevron.

        No `scope`: the list is correspondence. An internal note is not a mail
        the conversation had, and the tab strip over the open conversation is
        where that reading lives.
        """
        self._check_caller()
        limit, offset = self._page(limit, offset, default=THREAD_ROWS)
        messages = self.env['mail.message'].search(
            self._conversation_domain(model, res_id, message_id, mailbox_id),
            order='date desc, id desc', limit=limit, offset=offset,
        )
        return [self._thread_row(message) for message in messages]

    @api.model
    def set_read(self, model, res_id, read=True, message_id=None,
                 mailbox_id=None):
        """Mark one conversation read or unread, the way Gmail and Outlook do.

        A conversation and a message are not the same thing to mark:

        - **Read** marks every message in it. Nobody reads the fourth message
          of a thread and not the fifth; both clients do the same.
        - **Unread** marks the newest mail that came *in*, and nothing else.
          The row is unread when any message is, so one is enough to put the
          dot back, and the mailbox then says which mail wants you -- not that
          the whole history of the thread went unread overnight. Gmail's list
          does this; Outlook marks all of them, which is the case dropped.

        Single messages, and many at once, go through `mail.message.mark_read`
        / `mark_unread`. Either way the provider hears about it from
        `mail.message.write`, best effort (see `push_read_state`), and a
        refresh settles any disagreement in favour of the provider.

        Only what has to move is read. The Inbox asks this on every open, and
        a conversation of three hundred read mails used to be three hundred
        rows searched, access-checked and filtered to find that nothing had
        changed. Read asks for the mails the mailbox still calls unread, and
        for the ones the reader's own bell still rings for (`needaction` is
        Odoo's search over their unread notification rows); unread asks for
        the newest incoming mail, and nothing else. On Graph every message
        that changes state is one synchronous PATCH inside this request, so
        the rows this touches are the rows the provider hears about.

        Returns:
            dict: `read` as it now stands, `count` the messages that changed,
                and `message_ids` the ids of exactly those, so the unfolded
                rows under the conversation can follow without a reload. A
                mail that was already in the asked-for state is in neither.
        """
        self._check_caller()
        read = bool(read)
        Message = self.env['mail.message']
        # Searched as the caller, so a conversation they may not read is a
        # conversation they cannot mark. Odoo's own rules over `mail.message`
        # do that work and this must not step around them.
        domain = self._conversation_domain(model, res_id, message_id, mailbox_id)
        if read:
            # The unread ones, plus the ones the bell still rings for: the
            # reader's own Odoo Inbox rows are cleared on read, and the bell
            # can still be ringing for a mail the mailbox already calls read.
            # Neither set is ever the size of the thread.
            messages = Message.search(
                domain + ['|', ('x_is_read', '=', False),
                          ('needaction', '=', True)],
                order='date desc, id desc')
        else:
            # The newest mail that came in, whatever its state: if it is
            # unread already, nothing moves, and an older one must not be
            # marked in its place. A thread we only ever wrote in has no
            # incoming mail, so its newest mail is the one.
            messages = Message.search(
                domain + [('x_direction', '!=', 'outgoing')],
                order='date desc, id desc', limit=1,
            ) or Message.search(domain, order='date desc, id desc', limit=1)
        moving = messages.filtered(lambda m: m.x_is_read != read)
        count = messages._mark_read_state(read) if messages else 0
        return {'read': read, 'count': count, 'message_ids': moving.ids}

    @api.model
    def refresh_read_state(self, mailbox_id=None):
        """Ask the provider which mail is unread, for one mailbox or all.

        The Inbox calls this when it opens a mailbox. It is throttled per
        mailbox (`READ_STATE_TTL`), so clicking between folders costs one
        provider call a minute and not one a click, and it never raises: a
        provider that is unreachable leaves the mirror as it was.

        Returns:
            int: how many messages changed, so the client knows whether the
                list it already drew is now wrong.
        """
        self._check_caller()
        # Searched, not browsed: the mailbox rule decides which mailboxes
        # this reader may ask about, and a `browse()` would step around it.
        Mailbox = self.env['pan.mail.mailbox']
        domain = [('id', '=', int(mailbox_id))] if mailbox_id else []
        mailboxes = list(Mailbox.search(domain))
        # The ticked team mailbox the list shows past the rule
        # (`inbox_mailboxes`): its mirror is refreshed the same way.
        team = self._listed_team_notification_mailbox()
        if (team and team.active and team.id not in {m.id for m in mailboxes}
                and (not mailbox_id or team.id == int(mailbox_id))):
            mailboxes.append(team)
        with interactive():
            return sum(mailbox.refresh_read_state() for mailbox in mailboxes)

    @api.model
    def record_conversations(self, model, res_id):
        """What the chatter's door needs: is there mail, and is it all here.

        `elsewhere` is the reason the extra line exists. When it is zero the
        client draws nothing, because a line that says "everything is already
        on this page" is noise.

        `threads` and `conversations` count two different things and the
        button needs the first. `threads` is how many email threads are filed
        *on this record*, which is what decides whether Open in mail can open
        one; `conversations` is how many records the recent mail touched,
        which is what the messages-elsewhere line talks about.
        """
        self._check_caller()
        Message = self.env['mail.message']
        base = self._mail_domain() + [
            ('model', '=', model),
            ('res_id', '=', res_id),
        ]
        here_count = Message.search_count(base) if self._may_read_model(model) else 0
        if not here_count:
            return {'conversations': 0, 'threads': 0, 'here': 0, 'elsewhere': 0,
                    'partner_id': False, 'partner_name': ''}

        # Enough of the thread to find the records it touched, not all of it.
        # A record carrying ten thousand mails still has to open in one query.
        here = Message.search(base, order='date desc, id desc', limit=50)
        records = self._records_for(here)

        # A contact chip would drag that contact's entire correspondence into
        # the count, which is not what "the rest of this conversation" means.
        others = [row for row in records
                  if (row['model'], row['res_id']) != (model, res_id)
                  and row['model'] != 'res.partner']
        elsewhere = self._count_on_records(others) if others else 0

        return {
            'conversations': len(records) or 1,
            'threads': self._thread_count(model, res_id),
            'here': here_count,
            'elsewhere': elsewhere,
            'partner_id': self._correspondent(here).id or False,
            'partner_name': self._correspondent(here).display_name or '',
        }

    def _thread_count(self, model, res_id):
        """How many email threads are filed on this record. At least one.

        Counted on the References root, the key that means the same thing in
        every mailbox: one conversation seen by sales@ and support@ is one
        thread, not two. `pan.mail.thread.link` writes a row per handle a
        conversation carries, so the provider's own handle is skipped here --
        it is the same conversation under its mailbox-local name. A provider
        that mints no handle of its own (IMAP) stores the root as its
        provider key, and those rows are the fallback when there is no `rfc`
        row at all.

        `sudo` buys the lookup and not the answer, as everywhere in this
        file: the caller already read messages on this record, so the count
        says nothing the reader could not see by scrolling the chatter.
        """
        links = self.env['pan.mail.thread.link'].sudo().search(
            [('model', '=', model), ('res_id', '=', res_id)], limit=THREAD_CAP)
        keys = {link.thread_id for link in links if link.key_type == 'rfc'}
        if not keys:
            keys = {link.thread_id for link in links}
        return len(keys) or 1

    # ------------------------------------------------------------------
    # Your own mailbox, read from the provider
    #
    # The design is in `docs/research/personal-mailbox.md`. Two rules, and they
    # are the whole of why this is allowed to exist:
    #
    # **Nothing is stored.** These methods read the mailbox through the client
    # contract and return rows. There is no mirror table, no flag of ours on a
    # provider message and no cursor, so there is nothing to keep correct and
    # nothing that outlives the request. The privacy boundary does not move
    # because no mail crosses it.
    #
    # **Ownership is the access rule.** A group says "may read a mailbox";
    # the question here is "may read *this* mailbox in full", and only its
    # owner may. A shared mailbox has no owner and is refused outright, which
    # is also the answer to "can a colleague read my mail this way": no, and
    # not because of a menu.
    #
    # **And ownership is not enough.** An Odoo session as the owner is minted
    # by a hoster's "log in as", by an administrator who resets the password,
    # and by the owner. Odoo cannot tell them apart, so the live read also
    # wants the provider to have said, in *this* session, that the person at
    # the keyboard is the sign-in behind the mailbox: one Microsoft or Google
    # round trip with the account's stable id compared on the way back, or
    # one IMAP login with a password typed rather than stored. The proof is
    # written into `request.session`, which is a file in the filestore and
    # not a row: nothing an ACL can be widened to reach, and a fresh session
    # (which is what every impersonation is) starts without it. What Odoo
    # already imported is not behind this; it was readable to the same
    # people before.
    # ------------------------------------------------------------------

    # The session key, and what is under it: `{'uid': the user it was
    # written for, 'accounts': {account id: when}}`. The uid is belt and
    # braces for a session that changes user without rotating.
    VERIFIED_SESSION_KEY = 'pan_mail_verified'

    def _own_mailbox(self, mailbox_id, verified=True):
        """The mailbox, if it is the caller's own personal one and, unless
        `verified` is off, the session has the provider's word for it.

        Deliberately not `_is_sendable_by`: that one lets anybody send through
        the notification mailbox, which is right for sending and would be a
        hole here. `verified=False` is for the two callers that *produce* the
        proof and for the list that says whether it is there.
        """
        self._check_caller()
        try:
            mailbox = self.env['pan.mail.mailbox'].browse(int(mailbox_id)).exists()
        except (TypeError, ValueError):
            mailbox = self.env['pan.mail.mailbox'].browse()
        if not mailbox:
            raise AccessError(_('No such mailbox.'))
        if (mailbox.mailbox_type != 'personal'
                or mailbox.owner_user_id != self.env.user):
            raise AccessError(
                _('Reading a mailbox in full is for its own owner. A shared '
                  'mailbox is read through what the sync imported.'))
        if verified and not self._session_verified(self._live_account(mailbox)):
            raise AccessError(_(
                'Confirm it is you first: sign in at your mail provider from '
                'the Inbox, then this mailbox opens here.'))
        return mailbox

    def _live_account(self, mailbox):
        """The credentials the live read uses, which is what the proof is for."""
        return mailbox._get_client().resolve_receiving_account(mailbox)

    @api.model
    def _session_verified(self, account):
        """Has this session proven the sign-in behind `account`?

        No request -- a cron, a shell, a Python test -- is no session, and the
        answer is no: the live read is for a person in a browser.
        """
        if not account or not request:
            return False
        proof = request.session.get(self.VERIFIED_SESSION_KEY) or {}
        return (proof.get('uid') == self.env.user.id
                and str(account.id) in (proof.get('accounts') or {}))

    @api.model
    def _mark_session_verified(self, account):
        """The provider said yes for `account`: remember it for this session."""
        proof = dict(request.session.get(self.VERIFIED_SESSION_KEY) or {})
        if proof.get('uid') != self.env.user.id:
            proof = {'uid': self.env.user.id, 'accounts': {}}
        accounts = dict(proof.get('accounts') or {})
        accounts[str(account.id)] = fields.Datetime.to_string(fields.Datetime.now())
        proof['accounts'] = accounts
        request.session[self.VERIFIED_SESSION_KEY] = proof

    @api.model
    def live_mailboxes(self):
        """The mailboxes this user may read in full: their own, if any.

        `verified` says whether this session may read it yet; the rest is
        what the Inbox needs to ask for the proof: which provider, and
        whether that means a sign-in screen or a password.
        """
        self._check_caller()
        if database_is_copy(self.env):
            # A copy reads no mailbox (ARCHITECTURE.md §9.9): a live folder
            # would only ask for a sign-in the copy then refuses.
            return []
        mailboxes = self.env['pan.mail.mailbox'].search([
            ('mailbox_type', '=', 'personal'),
            ('owner_user_id', '=', self.env.user.id),
        ])
        rows = []
        for mailbox in mailboxes:
            if not mailbox._has_working_credentials():
                continue
            client = mailbox._get_client()
            rows.append({
                'id': mailbox.id,
                'email': mailbox.email,
                'verified': self._session_verified(self._live_account(mailbox)),
                'provider_label': client.provider_label(),
                'uses_oauth': client.uses_oauth,
            })
        return rows

    @api.model
    def verify_mailbox_password(self, mailbox_id, password):
        """The confirm-it's-you round for a mailbox with no sign-in screen.

        One IMAP login with `password`, which is neither stored nor compared
        with what is stored. Returns whether the session now holds the proof;
        a wrong password is False, so the dialog can say so without a
        traceback. An OAuth mailbox is refused here: its proof comes back
        through the consent callback.
        """
        mailbox = self._own_mailbox(mailbox_id, verified=False)
        client = mailbox._get_client()
        if client.uses_oauth:
            raise UserError(_('This mailbox is confirmed by signing in at %s.')
                            % client.provider_label())
        account = self._live_account(mailbox)
        if not account:
            return False
        with interactive():
            verified = client.verify_password(account, password or '')
        if verified and request:
            self._mark_session_verified(account)
        return bool(verified and request)

    @api.model
    def live_messages(self, mailbox_id, folder=FOLDER_INBOX, linked=None,
                      search=None, unread=None, flagged=False,
                      limit=LIVE_LIMIT):
        """One page of your own mailbox, newest first, straight from the provider.

        `linked` is the filter the whole feature is for: `False` asks for the
        mail Odoo does not have, `True` for the mail it does, `None` for the
        mailbox as it is. It is applied after the provider answers, because no
        provider can be asked "is this in Odoo" -- which also means a page of
        50 filtered down may show fewer than 50 rows, and says so with
        `scanned`.

        `unread` and `flagged` are the search bar's Unread / Read and Flagged
        filters, which no domain can carry to a provider's answer. Unread and
        flagged go to the provider as its own terms, so they search the whole
        folder; read has no provider term and narrows the page instead.

        Not paged: `search_messages` takes a limit and no offset. Older mail
        is a search term rather than a scroll, which is how anybody finds a
        mail from March anyway.
        """
        mailbox = self._own_mailbox(mailbox_id)
        if folder not in LIVE_FOLDERS:
            raise AccessError(_('That folder is not one this screen reads.'))
        limit, _offset = self._page(limit, 0, default=LIVE_LIMIT)
        client = mailbox._get_client()
        account = client.resolve_receiving_account(mailbox)
        if not account.connected:
            return {'rows': [], 'scanned': 0, 'connected': False}
        try:
            with interactive():
                messages = client.search_messages(
                    account=account, mailbox=mailbox, folder=folder,
                    query=search or None, unread_only=unread is True,
                    flagged_only=bool(flagged), limit=limit,
                )
        except Exception:
            # A provider that cannot be reached right now -- an expired grant,
            # a network that is down, a mailbox that moved -- is this folder
            # being unavailable, not this screen breaking. The imported
            # folders next to it still read, because they never leave the
            # database.
            _logger.warning(
                "[Mail Pro] Live read failed for mailbox %s", mailbox.id,
                exc_info=True)
            return {'rows': [], 'scanned': 0, 'connected': False}
        links = self._links_for_live(messages)
        rows = []
        for message in messages:
            link = links.get(message.get('message_id') or '')
            if linked is not None and bool(link) != bool(linked):
                continue
            if unread is False and not message.get('is_read'):
                continue
            rows.append(self._live_row(mailbox, message, link))
        return {'rows': rows, 'scanned': len(messages), 'connected': True}

    @api.model
    def read_live_message(self, mailbox_id, provider_message_id):
        """One live message in full, for the reading pane.

        A read and nothing else: it does not mark the message seen. The Inbox
        marks it with `live_mark` once the reader has actually opened it,
        the way Outlook does, so a read that only fills a preview or fails
        half-way cannot mark a mail nobody saw.
        """
        mailbox = self._own_mailbox(mailbox_id)
        client = mailbox._get_client()
        account = client.resolve_receiving_account(mailbox)
        with interactive():
            message = client.get_message(
                account=account, mailbox=mailbox,
                provider_message_id=provider_message_id,
            )
        if not message:
            raise AccessError(_('That message is no longer in this mailbox.'))
        link = self._links_for_live([message]).get(message.get('message_id') or '')
        row = self._live_row(mailbox, message, link)
        # Sanitized here, and this is the one body in the module that is not.
        # Every other body on this screen reached `mail.message` through
        # `message_post`, where the Html field sanitizes it on write; this one
        # comes straight off the provider and is rendered in an Odoo session.
        # Same call, one step earlier. And the same question `message_post`
        # answers for the imported bodies: text is text until something turns
        # its newlines into line breaks, or the mail arrives as one block.
        body = message.get('body_html') or ''
        with interactive():
            row['body'] = self._embed_inline_images(
                client, account, mailbox, message,
                html_sanitize(body if message.get('body_is_html') else plaintext2html(body)))
        # After the embedding: a cid: is a data: URI by now and stays.
        row['body'], row['blocked_images'] = hold_remote_images(row['body'])
        row['linked_record'] = link or False
        # Whose mail this is, for the head start of the picker Add to Odoo
        # opens. One message, so one lookup; the list rows go without.
        partner = self.env['pan.mail.fetcher']._find_partner(row['email'])
        row['partner_id'] = partner.id if partner else False
        row['to'] = [a.get('email') for a in (message.get('to') or []) if a.get('email')]
        return row

    def _embed_inline_images(self, client, account, mailbox, message, body):
        """Show the images a mail carries inside itself.

        The import path gets this from Odoo: `message_post` turns a `cid:` it
        has the part for into `/web/image/`. Nothing is stored here, so the
        parts go into the answer as data: URIs instead. Asked only when the
        body names a `cid:`, because Graph reports `hasAttachments=false` for
        a mail whose only parts are inline images.
        """
        if 'cid:' not in body:
            return body
        images = {}
        for part in client.get_message_attachments(
                account=account, mailbox=mailbox,
                provider_message_id=message.get('provider_message_id'),
                full_message=message):
            mimetype = (part.get('mimetype') or '').lower()
            content = part.get('content')
            if (part.get('content_id') and content
                    and mimetype in INLINE_IMAGE_TYPES
                    and len(content) <= MAX_INLINE_IMAGE_BYTES):
                images[part['content_id']] = 'data:%s;base64,%s' % (
                    mimetype, base64.b64encode(content).decode())

        def swap(match):
            uri = images.get(match.group(2).strip('<>'))
            return 'src=%s%s%s' % (match.group(1), uri, match.group(1)) if uri else match.group(0)
        return CID_SRC.sub(swap, body)

    @api.model
    def import_live_message(self, mailbox_id, provider_message_id, model=None, res_id=None):
        """File one live message in Odoo, on the record the reader picked.

        This is the moment a private read becomes Odoo data, so it is an
        explicit act with its own button and never a side effect of opening a
        message. It runs the ordinary fetcher with `pan_mail_force_import`,
        which lifts the sync-level and internal-domain filters and lifts
        neither the duplicate guard nor the contact block list.

        The fetcher runs as the system, the way the cron runs it: filing a
        mail creates a contact, posts on a record and writes a routing log,
        and a person reading their own mailbox has rights to none of those.
        The authorisation is `_own_mailbox` above -- you may only file a
        message that is in a mailbox you own -- and what happens next is the
        import this module already does, triggered by hand instead of by the
        clock. The gates run either way, so the block list still holds.

        `model` and `res_id` are the answer to the link picker the button
        opens first. They reach the matcher as its first rule, so the mail
        lands there and its conversation is linked there for the next reply.
        The reader must be able to write that record: the import itself runs
        as the system, so this is the check that stops it posting somebody's
        mail on a record they may not touch. Without them the matcher decides,
        as it does for the cron.
        """
        mailbox = self._own_mailbox(mailbox_id)
        target = None
        if model:
            record = self._link_model(model).browse(int(res_id or 0)).exists()
            if not record:
                raise UserError(_('That record no longer exists.'))
            record.check_access('write')
            target = (record._name, record.id)
        client = mailbox._get_client()
        account = client.resolve_receiving_account(mailbox)
        # One session for the read and the import behind it: on IMAP the
        # fetcher reads the body and the attachments over the connection this
        # opened, rather than dialling in once per read.
        with interactive(), client.receiving_session(account):
            message = client.get_message(
                account=account, mailbox=mailbox,
                provider_message_id=provider_message_id,
            )
            if not message:
                raise AccessError(_('That message is no longer in this mailbox.'))
            folder = FOLDER_SENT if self._is_own_address(mailbox, message) else FOLDER_INBOX
            imported = self.env['pan.mail.fetcher'].sudo().with_context(
                pan_mail_force_import=True,
                pan_mail_link_target=target,
            )._process_message(mailbox, message, folder)
        link = self._links_for_live([message]).get(message.get('message_id') or '')
        return {'imported': bool(imported), 'linked': link or False}

    @api.model
    def live_mark(self, mailbox_id, provider_message_id, action):
        """Read, unread, flag, unflag or archive one message in your own mailbox.

        What the buttons beside a message do in Outlook, done to the same
        message at the provider, so the two screens never disagree. Opening a
        message is a separate `read_live_message` that changes nothing; the
        Inbox calls this with `read` right after, the way a mail client marks
        what you open.

        Odoo's copy follows: a mail the sync imported carries the same handle,
        so its read mirror is written without a second provider call, and an
        archive moves the handle with the message (a move mints a new one on
        every provider).

        Returns:
            dict: `live_id`, the handle the message has now.
        """
        mailbox = self._own_mailbox(mailbox_id)
        if action not in LIVE_ACTIONS:
            raise AccessError(_('That is not something this screen does to a mail.'))
        client = mailbox._get_client()
        account = client.resolve_receiving_account(mailbox)
        handles = [provider_message_id]
        imported = self.env['mail.message'].sudo().search([
            ('x_mailbox_id', '=', mailbox.id),
            ('x_provider_message_id', '=', provider_message_id),
        ])
        if action in ('read', 'unread'):
            read = action == 'read'
            with interactive():
                client.set_seen(account, mailbox, handles, seen=read)
            imported.with_context(**READ_MIRROR_CTX).write({'x_is_read': read})
            return {'live_id': provider_message_id}
        if action in ('flag', 'unflag'):
            with interactive():
                client.set_flagged(account, mailbox, handles, flagged=action == 'flag')
            return {'live_id': provider_message_id}
        with interactive():
            new_ids = client.move_messages(account, mailbox, handles, FOLDER_ARCHIVE)
        new_id = (new_ids or [None])[0] or provider_message_id
        imported.write({'x_provider_message_id': new_id})
        return {'live_id': new_id}

    # ------------------------------------------------------------------
    # Live helpers
    # ------------------------------------------------------------------

    def _is_own_address(self, mailbox, message):
        """Did this mailbox write the message? Which decides Inbox or Sent."""
        sender = (message.get('from') or {}).get('email') or ''
        return address_key(sender) == address_key(mailbox.email)

    def _links_for_live(self, messages):
        """Message-ID -> the record it is filed on, for a page of live rows.

        Two places to look, for the reason `pan.mail.matcher._resolve_message_id`
        gives: Odoo's own `message_id`, which is where `message_post` puts the
        id on import, and the ref index, which carries every *other* id a
        message was seen under -- the one the provider minted when we sent it
        included. The index alone answers "no" for most imported mail, because
        `_index_message` writes nothing when the two agree, which is the normal
        case. Batched rather than per row: this runs once per page.

        Both reads are sudo, so they can answer for a record the reader may not
        open. That is deliberate and bounded: the answer is "yes, Odoo has
        this", never the record's name, which is filled in below only for
        records the reader can actually read. Telling somebody their own email
        is already filed is not a leak; telling them what it is filed on can be.
        """
        wanted = [m.get('message_id').strip()
                  for m in messages if m.get('message_id')]
        if not wanted:
            return {}
        found = {}
        own = self.env['mail.message'].sudo().search(
            [('message_id', 'in', wanted)], order='id desc')
        for message in own:
            if not message.model or not message.res_id:
                continue
            found.setdefault(message.message_id, (message.model, message.res_id))
        missing = [message_id for message_id in wanted if message_id not in found]
        refs = self.env['pan.mail.message.ref'].sudo().search(
            [('message_id', 'in', missing)]) if missing else []
        for ref in refs:
            message = ref.mail_message_id
            if not message.model or not message.res_id:
                continue
            found.setdefault(ref.message_id, (message.model, message.res_id))
        names = self._readable_names(found.values())
        return {
            message_id: {
                'model': model,
                'res_id': res_id,
                'name': names.get((model, res_id)) or '',
            }
            for message_id, (model, res_id) in found.items()
        }

    def _readable_names(self, pairs):
        """Display names for the records in this page the reader may open."""
        names = {}
        by_model = {}
        for model, res_id in pairs:
            by_model.setdefault(model, set()).add(res_id)
        for model, res_ids in by_model.items():
            if model not in self.env:
                continue
            records = self.env[model].browse(sorted(res_ids)).exists()
            for record in records._filtered_access('read'):
                names[(model, record.id)] = record.display_name
        return names

    def _live_row(self, mailbox, message, link):
        """One row of the live list, in the shape the list already draws.

        Deliberately the same keys as `_conversation_row`: the list is one
        component, and a second row shape would be a second template, a second
        empty state and a second way to be selected. What a live row adds is
        `live_id` -- the provider's own handle, which is the only way back to
        this message -- and `linked`, which is the whole point of the screen.
        A live row has no `message_id` because Odoo has no message for it,
        which is also how the client tells the two apart.
        """
        sender = message.get('from') or {}
        # Mail you wrote is listed under who it went to, the way Sent reads in
        # every mail client: a column of your own name says nothing.
        if self._is_own_address(mailbox, message) and message.get('to'):
            sender = message['to'][0] or {}
        return {
            'model': (link or {}).get('model') or False,
            'res_id': (link or {}).get('res_id') or 0,
            'message_id': False,
            'live': True,
            'live_id': message.get('provider_message_id'),
            'linked': bool(link),
            'subject': message.get('subject') or _('(no subject)'),
            'preview': self._live_preview(message),
            'correspondent': sender.get('name') or sender.get('email') or '',
            'email': sender.get('email') or '',
            'partner_id': False,
            'date': message.get('date') or False,
            'count': 1,
            'record_name': (link or {}).get('name') or '',
            'unread': not message.get('is_read'),
            'flagged': bool(message.get('is_flagged')),
            'mailbox': mailbox.email or '',
        }

    def _live_preview(self, message):
        """The one-line snippet, from whatever the list form gave us."""
        body = (message.get('body_html') or '')[:PREVIEW_SOURCE]
        if not body:
            return ''
        cut = QUOTE_START.search(body)
        if cut:
            body = body[:cut.start()]
        text = html2plaintext(body) if message.get('body_is_html') else body
        return ' '.join(text.split())[:140]

    # ------------------------------------------------------------------
    # Batch helpers: one query for the page, never one per row
    # ------------------------------------------------------------------

    def _newest_per_group(self, domain, groups):
        """The newest message of each group, as one recordset.

        One query. The groups already know their newest date, so this asks for
        the messages at exactly those dates and keeps the last one per group,
        which also settles two mails sharing a timestamp to the second. One
        recordset rather than thirty is what lets the ORM prefetch the authors
        and mailboxes for the whole page.
        """
        Message = self.env['mail.message']
        if not groups:
            return Message.browse()
        # The groups' dates come from the folder's slice: in Sent that is our
        # own last mail, and a customer's later reply is the newest. So the
        # dates are asked again of `domain`, which is the whole conversation.
        pairs = Domain.OR(
            Domain([('model', '=', model or False),
                    ('res_id', '=', res_id or False)])
            for model, res_id, _count, _date in groups
        )
        latest = Message._read_group(
            Domain.AND([Domain(domain), pairs]),
            groupby=['model', 'res_id'], aggregates=['date:max'])
        keys = Domain.OR(
            Domain([('model', '=', model or False),
                    ('res_id', '=', res_id or False),
                    ('date', '=', date)])
            for model, res_id, date in latest
        )
        candidates = Message.search(Domain.AND([Domain(domain), keys]),
                                    order='date desc, id desc')
        chosen = {}
        for message in candidates:
            chosen.setdefault((message.model, message.res_id), message.id)

        # Keep the order the grouping query decided.
        ordered = [chosen[(model, res_id)]
                   for model, res_id, _count, _date in groups
                   if (model, res_id) in chosen]
        return Message.browse(ordered)

    def _counts_per_group(self, base, messages):
        """How many messages each of these conversations holds, and which of
        them still hold an unread one, in one query.

        Counted over the base domain, so "3 messages" is the size of the
        conversation rather than the size of the folder's slice of it.
        """
        if not messages:
            return {}, set()
        keys = Domain.OR(
            Domain([('model', '=', message.model or False),
                    ('res_id', '=', message.res_id or False)])
            for message in messages
        )
        groups = self.env['mail.message']._read_group(
            Domain.AND([Domain(base), keys]),
            groupby=['model', 'res_id'], aggregates=['__count', 'x_is_read:bool_and'],
        )
        counts = {(model, res_id): count for model, res_id, count, _read in groups}
        unread = {(model, res_id) for model, res_id, _count, all_read in groups
                  if not all_read}
        return counts, unread

    def _count_on_records(self, records):
        """How many emails sit on these records, in one grouped query."""
        wanted = {(row['model'], row['res_id']) for row in records}
        groups = self.env['mail.message']._read_group(
            self._mail_domain() + [
                ('model', 'in', list({row['model'] for row in records})),
                ('res_id', 'in', list({row['res_id'] for row in records}))],
            groupby=['model', 'res_id'], aggregates=['__count'],
        )
        # The two `in` clauses are a cross product, so only the pairs actually
        # asked for count.
        return sum(count for model, res_id, count in groups
                   if (model, res_id) in wanted)

    def _correspondent(self, messages):
        """The customer on this thread, which is not whoever wrote last.

        Reply to a customer and the newest message is yours, so asking the
        newest message who it is from offers your own company as the contact.
        """
        for message in messages:
            if message.x_direction == 'incoming' and message.author_id:
                return message.author_id.commercial_partner_id
        return messages[:1].author_id.commercial_partner_id

    # ------------------------------------------------------------------
    # Row builders
    # ------------------------------------------------------------------

    def _mailbox_on_row(self, message):
        """(id, address) of the mailbox a row shows `message` under.

        Reading a mail and reading the mailbox it came through are two
        rights. A thread on a record holds the half that reached a
        colleague's personal mailbox, whose row the mailbox rule keeps from a
        plain user, so nothing here may read it as the caller. Such a mailbox
        has no id for them (they cannot answer from it: the reply falls back
        to their own sender), and its address only where the mail itself
        already says it. A team mailbox is everybody's, the ticked one that
        `mailbox_type` calls personal included.
        """
        mailbox = message.x_mailbox_id
        if not mailbox:
            return False, ''
        if mailbox.has_access('read'):
            return mailbox.id, mailbox.email or ''
        mailbox = mailbox.sudo()
        on_mail = {address_key(address) for value in (
            message.email_from, message.x_email_to, message.x_email_cc)
            for address in email_split(value or '')}
        if mailbox._owner_rule_type() == 'shared' or address_key(mailbox.email) in on_mail:
            return False, mailbox.email or ''
        return False, ''

    def _conversation_row(self, newest, count, unread=None):
        """One line in the list, built from the newest message of the group."""
        mailbox_id, mailbox = self._mailbox_on_row(newest)
        record_name = newest.x_document_name or newest.record_name or ''
        return {
            'model': newest.model or False,
            'res_id': newest.res_id or 0,
            'message_id': newest.id,
            'subject': newest.subject or _('(no subject)'),
            'preview': self._preview(newest.body),
            'correspondent': (newest.author_id.display_name
                              or newest.email_from or ''),
            'partner_id': newest.author_id.commercial_partner_id.id or False,
            'date': newest.date,
            'count': count,
            'record_name': record_name,
            # Unread while any message in it is, which is what Gmail and
            # Outlook both draw, and what the Unread filter already finds: a
            # row that filter lists must not then be drawn read. `unread` is
            # that answer from the grouping; a one-message row is its own.
            'unread': (not newest.x_is_read) if unread is None else unread,
            'mailbox': mailbox,
            # Which mailbox this conversation arrived on, beside the address
            # the row draws. It is what the reply sends from: under All
            # mailboxes the screen has no mailbox of its own, and answering
            # from whichever address `_resolve_route()` picks is a mail the
            # customer never wrote to.
            'mailbox_id': mailbox_id,
        }

    def _thread_row(self, message):
        """One mail under an unfolded conversation: who, when, one line.

        The same three things the conversation row above it carries, about one
        message instead of the newest. Everything else -- the body, the
        recipients, the attachments -- belongs to the conversation pane, which
        is what clicking this row opens.
        """
        return {
            'id': message.id,
            'author': message.author_id.display_name or message.email_from or '',
            'author_id': message.author_id.id or False,
            'date': message.date,
            'preview': self._preview(message.body),
            'unread': not message.x_is_read,
        }

    def _message_row(self, message):
        mailbox_id, mailbox = self._mailbox_on_row(message)
        row = {
            'id': message.id,
            'kind': self._kind_of(message),
            'date': message.date,
            'subject': message.subject or '',
            'author': message.author_id.display_name or message.email_from or '',
            'author_id': message.author_id.id or False,
            # The address behind the name, for the header's From line. The
            # contact's own when there is one; otherwise what the wire said.
            'author_email': (message.author_id.email
                             or self._first_address(message.email_from)),
            'direction': message.x_direction or '',
            'model': message.model or False,
            'res_id': message.res_id or 0,
            'record_name': message.x_document_name or message.record_name or '',
            'mailbox': mailbox,
            # Which mailbox this one arrived in: the pane shows it once a
            # thread spans more than one, and a reply leaves from the mailbox
            # of the message it answers.
            'mailbox_id': mailbox_id,
            # The mail's own To/Cc when the sync or the send path wrote them,
            # and Odoo's notified partners for everything else (mail posted
            # from the chatter, and every message that predates the two
            # columns). An incoming mail with neither still arrived somewhere:
            # the mailbox it came in on is the one To that is always true.
            'recipients': message.x_email_to or ', '.join(
                p.email or p.display_name for p in message.partner_ids
            ) or (message.x_direction == 'incoming' and mailbox or ''),
            'cc': message.x_email_cc or '',
            # Why this one did not go out, or '' for every mail that did.
            'failure': self._failure_of(message),
            # Written and not out yet: the badge says so instead of nothing.
            'sending': self._is_sending(message),
        }
        # Held back and tried again later: why, instead of a Sending that
        # never changes for hours.
        row['waiting'] = self._waiting_reason(message) if row['sending'] else ''
        row['body'], row['blocked_images'] = hold_remote_images(message.body or '')
        if row['kind'] == 'event':
            # A record event usually has no body at all: what happened is in
            # the tracking values, and without them the row is a blank line.
            row['tracking'] = self._tracking_rows(message)
        return row

    def _failure_of(self, message):
        """The sentence a failed send left behind, or ''.

        Read off the failed `mail.notification` rows, where `mail.mail._fail`
        and Odoo's own send both write it; sudo because those rows are the
        recipients' and the rule on them reads only your own. The message is
        one the reader may already read, and the sentence names the mailbox,
        never the mail. A failed send with no sentence still says so.
        """
        if message.message_type not in SENT_TYPES:
            return ''
        failed = message.sudo().notification_ids.filtered(
            lambda notification: notification.notification_status in FAILED_STATUSES)
        if not failed:
            return ''
        return next((n.failure_reason for n in failed if n.failure_reason),
                    '') or _('The mail was not sent.')

    def _is_sending(self, message):
        """Whether this reply is still on its way out.

        A public chatter post with no direction yet and an email notification
        still queued. Sudo for the same reason as `_failure_of`.
        """
        if (message.message_type not in SENT_TYPES or message.x_direction
                or message.is_internal):
            return False
        return any(
            n.notification_type == 'email'
            and n.notification_status in PENDING_STATUSES
            for n in message.sudo().notification_ids)

    def _waiting_reason(self, message):
        """The sentence a send that is waiting for another try left on its
        queued mail, or ''. Sudo for the same reason as `_failure_of`."""
        mail = self.env['mail.mail'].sudo().search([
            ('mail_message_id', '=', message.id), ('state', '=', 'outgoing'),
            ('failure_reason', '!=', False)], limit=1)
        return mail.failure_reason or ''

    @staticmethod
    def _first_address(value):
        """The bare address out of `Name <addr>`, or '' when there is none."""
        addresses = email_split(value or "")
        return addresses[0] if addresses else ''

    def _kind_of(self, message):
        """Mail, an internal note, or something the record did to itself.

        Direction decides first. A reply this module sent through the chatter
        is a `comment` that went out over the wire, and calling it a note
        would put correspondence behind the "internal" marker -- which is the
        one mistake on this screen a customer eventually reads about.
        """
        if message.x_direction or message.message_type == 'email':
            return 'mail'
        if not message.is_internal and (
                self._failure_of(message) or self._is_sending(message)):
            # A reply that failed, or that has not gone out yet, has no
            # direction, and it is still the mail its author meant to send,
            # not a note.
            return 'mail'
        if message.message_type == 'notification':
            return 'event'
        return 'note'

    def _tracking_rows(self, message):
        """What changed, in three strings the client draws on one line.

        A change of a field the reader may not see is left out, the answer
        Odoo's chatter gives too (`tracking_values`).
        """
        rows = []
        for value in tracking_values(message):
            rows.append({
                'field': value.field_id.field_description or value.field_id.name or '',
                'old': self._tracking_text(value, 'old'),
                'new': self._tracking_text(value, 'new'),
            })
        return rows

    def _tracking_text(self, value, side):
        """One side of a tracked change, whichever typed column holds it."""
        for suffix in ('char', 'text', 'datetime', 'date',
                       'monetary', 'float', 'integer'):
            name = f'{side}_value_{suffix}'
            if name not in value._fields:
                continue
            raw = value[name]
            if raw is False or raw is None or raw == '':
                continue
            return str(raw)
        return ''

    def _files_for(self, model, res_id, messages):
        """Every file on this conversation, newest first.

        The same list the chatter draws, from the same two places: the
        attachments on the record itself -- which is what Odoo's own file box
        shows, uploads included -- and the attachments that arrived on the
        mail. A file somebody attaches here is a file on the record, so
        reading only the messages would have made an upload disappear on the
        next read.

        The rows are Odoo's own `ir.attachment` store format, because the tab
        is Odoo's own `AttachmentList`: the same cards, the same preview, the
        same download and delete. `ids` carries the order -- the store payload
        is keyed by model and says nothing about it.

        The `sudo()` is the one `mail.message` takes for its own
        `attachment_ids`: the messages came out of an access-checked search,
        and an attachment on a message somebody may read is one they may read.
        The record's own files are asked for with the reader's rights, which
        is what the chatter would have done.
        """
        attachments = self.env['ir.attachment'].sudo()
        if model and res_id:
            record = self.env[model].browse(res_id).exists()
            if record and record.has_access('read') and hasattr(
                    record, '_get_mail_thread_data_attachments'):
                attachments |= record._get_mail_thread_data_attachments().sudo()
        if model and not self._may_read_model(model):
            source = self.env['mail.message']
        elif model:
            source = self.env['mail.message'].search(
                [('model', '=', model), ('res_id', '=', res_id),
                 ('attachment_ids', '!=', False)],
                order='date desc, id desc', limit=50,
            )
        else:
            source = messages
        for message in source:
            attachments |= message.sudo().attachment_ids
        # One order for two sources, and it is the chatter's: newest first.
        # Capped, because a tab is not a document management system: a record
        # with a thousand files is one somebody opens the record for.
        attachments = attachments.sorted('id', reverse=True)[:FILE_PAGE]
        return {
            'ids': attachments.ids,
            'store': attachments_store_payload(attachments) if attachments else {},
        }

    @api.model
    def activity_store(self, ids):
        """The store payload for these activities, the ones the reader may
        read. One name for the Activities tab on every series: the method
        Odoo's own list called is `activity_format` up to 19 and a Store
        field list on 20 (compat.activities_store_payload)."""
        self._check_caller()
        activities = self.env['mail.activity'].search([('id', 'in', list(ids))])
        return activities_store_payload(activities) if activities else {}

    def _activities_for(self, records):
        """What is still open on the records this conversation touched.

        The chip row has already been through `_filtered_access`, so this asks
        about records the reader may open and no others.
        """
        by_model = {}
        for row in records:
            by_model.setdefault(row['model'], []).append(row['res_id'])
        activities = self.env['mail.activity']
        for model, ids in by_model.items():
            activities |= activities.search(
                [('res_model', '=', model), ('res_id', 'in', ids)],
                order='date_deadline asc', limit=20,
            )
        return self._activity_rows(
            activities.sorted(lambda a: a.date_deadline or datetime.max.date())[:20])

    def _records_for(self, messages):
        """Every record this conversation touched, newest first.

        The messages come first and the index second. `pan.mail.thread.link` is
        not access controlled, so it may only ever widen a name, never a
        result: a record whose messages this user cannot read was never in
        `messages` to begin with. Reading it takes `sudo()` because the ACL on
        the index is mailbox-manager only, and every row it yields is then put
        back through `_filtered_access`, so the sudo buys the lookup and not
        the answer.

        Batched by model. The alternative is four queries per linked record,
        and a thread that crossed a quote, a ticket and an invoice is the
        normal case rather than the exotic one.
        """
        seen = {}
        for message in messages:
            if not message.model or not message.res_id:
                continue
            # `messages` is ordered newest first, so the first date wins.
            seen.setdefault((message.model, message.res_id), message.date)

        for model, res_id, date in self._linked_records(messages):
            seen.setdefault((model, res_id), date)

        by_model = {}
        for (model, res_id) in seen:
            by_model.setdefault(model, []).append(res_id)

        names, labels, icons = {}, {}, {}
        for model, ids in by_model.items():
            # A link outlives the module that wrote it: Helpdesk is Enterprise,
            # and a community database can hold rows naming a model it has not
            # got.
            if model not in self.env:
                continue
            records = self.env[model].browse(ids).exists()
            for record in records._filtered_access('read'):
                names[(model, record.id)] = record.display_name
            labels[model] = self.env['ir.model']._get(model).name or model
            icons[model] = self._model_icon(model)

        rows = sorted(seen.items(),
                      key=lambda item: item[1] or datetime.min, reverse=True)
        return [{
            'model': model,
            'res_id': res_id,
            'name': names[(model, res_id)],
            'model_label': labels.get(model, model),
            'icon': icons.get(model, False),
        } for (model, res_id), _date in rows if (model, res_id) in names]

    def _model_icon(self, model):
        """The icon of the app a record belongs to, as a URL, or False.

        The app is the one whose menu opens the model: the tile the reader
        knows from the app switcher. That is not always the module that
        defined the model. `res.partner` is base's, and base's own tile is a
        teal cube nobody recognises, while the Contacts app is what shows a
        contact; `sale.order` is sale's, and the Sales tile is
        sale_management's. When several apps open the model, the first in
        the switcher wins (Contacts before Sales for a contact). A model no
        menu opens falls back to the module that defined it, except base,
        whose cube is worse than no icon at all.
        """
        if model not in self.env:
            return False
        icon = self._app_icon_by_menu(model)
        if icon:
            return icon
        module = self.env[model]._original_module
        if not module or module == 'base':
            return False
        return '/%s/static/description/icon.png' % module

    @ormcache('model_name')
    def _app_icon_by_menu(self, model_name):
        """The `web_icon` of the first app whose menu opens `model_name`, or False.

        `sudo` because the question is which tile, not whether the reader
        may open it: the chip carries the name of a record they can already
        read. An archived root (Sales without sale_management) is skipped,
        which is what the search does on its own.

        Cached per registry: the answer is three searches over actions and
        menus, asked once per model on every read of a conversation, and it
        only changes when an app is installed or a menu moves -- both of
        which signal the registry, which clears the cache. The value is a
        plain string or False, never a recordset, because a cached recordset
        would carry the environment of whoever asked first.
        """
        actions = self.env['ir.actions.act_window'].sudo().search(
            [('res_model', '=', model_name)])
        if not actions:
            return False
        Menu = self.env['ir.ui.menu'].sudo()
        menus = Menu.search([
            ('action', 'in', ['ir.actions.act_window,%d' % a.id for a in actions]),
        ])
        root_ids = {int(menu.parent_path.split('/')[0]) for menu in menus}
        roots = Menu.search([('id', 'in', list(root_ids)), ('web_icon', '!=', False)],
                            order='sequence, id', limit=1)
        module, _sep, path = (roots.web_icon or '').partition(',')
        if not module or not path:
            return False
        return '/%s/%s' % (module, path)

    def _linked_records(self, messages):
        """The other records this thread touched, from the thread index.

        Resolved from the records the messages sit on, not from
        `x_provider_thread_id`: that field is legacy and no longer written, so
        reading it would quietly return nothing for every mail synced since.

        Which keys may cross a mailbox is the whole question here, and the
        index already answers it. A provider handle is mailbox-local -- Graph
        mints a `conversationId` per mailbox -- so the same string in another
        mailbox is a different conversation, and matching it would pull a
        stranger's record into the chip row. The `references` root is the RFC
        Message-ID every participant carries, so it means the same thing
        everywhere. Provider keys stay inside their mailbox; reference keys do
        not have to, and that is what lets a thread sales@ and support@ both
        saw show up as one conversation on two records.
        """
        Link = self.env['pan.mail.thread.link'].sudo()
        here = [(m.model, m.res_id) for m in messages if m.model and m.res_id]
        if not here:
            return []
        own = Link.search([
            ('model', 'in', [model for model, _res_id in here]),
            ('res_id', 'in', [res_id for _model, res_id in here]),
        ], limit=50)
        own = own.filtered(lambda link: (link.model, link.res_id) in here)
        if not own:
            return []

        by_reference = own.filtered(lambda link: link.key_type == 'rfc')
        by_provider = own - by_reference
        clauses = []
        if by_reference:
            clauses.append(Domain([('key_type', '=', 'rfc'),
                                   ('thread_id', 'in', by_reference.mapped('thread_id'))]))
        if by_provider:
            clauses.append(Domain([('thread_id', 'in', by_provider.mapped('thread_id')),
                                   ('mailbox_id', 'in', by_provider.mailbox_id.ids)]))
        if not clauses:
            return []

        siblings = Link.search(Domain.OR(clauses), limit=50)
        return [(link.model, link.res_id, link.last_seen)
                for link in siblings if link.model and link.res_id]

    def _rejected_for(self, messages):
        """What the matcher turned down, for a conversation nobody filed.

        No target name: the log captured it with sudo at ingest, and the person
        reading this screen is not necessarily allowed to know that a record of
        that name exists.
        """
        if not messages:
            return []
        logs = self.env['pan.mail.routing.log'].sudo().search([
            ('mail_message_id', 'in', messages.ids),
        ], limit=5)
        return [{
            'id': log.id,
            'outcome': log.outcome,
            'rule': log.rule or '',
            # `str()` because the label is a lazy translation and the row
            # goes over the wire: JSON knows strings, not translations.
            'rule_label': str(ROUTING_RULES.get(log.rule) or log.rule or _('No rule')),
            'reason': log.reason or '',
            'candidates': log.candidate_count,
        } for log in logs]

    def _suggestion_for(self, messages):
        """The one record the ladder nearly picked, if the reader may see it.

        One, not a list. A screen that offers five possibilities asks the
        reader to do the matching we failed to do; a screen that offers one
        asks them to confirm or ignore, which is a decision a person makes in
        a second.

        Filtered through `_filtered_access` for the same reason `_rejected_for`
        carries no target name: the suggestion was computed with sudo at
        ingest, and naming a record somebody cannot open would tell them it
        exists.
        """
        if not messages:
            return False
        logs = self.env['pan.mail.routing.log'].sudo().search([
            ('mail_message_id', 'in', messages.ids),
            ('suggested_model', '!=', False),
        ], limit=5)
        for log in logs:
            if log.suggested_model not in self.env or not log.suggested_res_id:
                continue
            record = self.env[log.suggested_model].browse(log.suggested_res_id).exists()
            if not record or not record._filtered_access('read'):
                continue
            return {
                'model': log.suggested_model,
                'res_id': log.suggested_res_id,
                'name': record.display_name,
                'reason': log.suggested_reason or '',
                'model_label': self.env['ir.model']._get(log.suggested_model).name
                or log.suggested_model,
            }
        return False

    @api.model
    def link_targets(self, search=None, current_model=None, partner_id=None):
        """Step one of the picker: which kind of record this mail belongs to.

        What this database already links mail to comes first -- the mailboxes'
        own routing targets and the models the log has seen, plus the contact,
        which is where unmatched mail lands anyway. That list is the whole
        answer on a database with a history and almost empty on a fresh one,
        which is the day the picker is needed most, so the rest of the page is
        filled with the other models that carry a chatter. Twelve rows either
        way, because both steps have a search box and a list longer than the
        dialog is a list nobody reads to the end.

        A search widens to every model with a chatter, matched on its label,
        the already-linked ones still first: a search for "lead" should offer
        the model the log knows before the ones nobody has filed a mail on.

        Two rows about *this* conversation sit above all of that when the
        caller says where it is now. Its current kind of record comes first,
        marked as such, because a correction from a real record is mostly
        "the other quote of the same customer" and that row should cost one
        click. Then, on a conversation that is on something other than its
        contact, an **unlink** row: *Unlink, back to <contact>*, which skips
        step two and links the conversation back to the contact. Not to
        nothing -- a message with no model is readable by its author and
        nobody else -- but to where the fetcher puts mail it could not place.
        A contact is a record, so on screen that conversation is "Linked to
        <contact>" and the filter is Linked to a contact (#422); the coverage
        report still counts it apart from mail linked to a document.
        Neither row shows under a search: a search is a question about the
        rest of the list.
        """
        self._check_caller()
        known = self._known_link_models()
        # Spaces are no search: stripped to nothing, `ilike` matched every
        # model with a chatter, the plumbing included.
        search = (search or '').strip()
        if not search:
            rows = self._link_target_rows(
                ([current_model] if current_model else []) + known
                + self._other_mail_models())
            if rows and current_model and rows[0]['model'] == current_model:
                rows[0]['current'] = True
            unlink = self._unlink_row(current_model, partner_id)
            if unlink:
                rows.insert(1 if rows and rows[0].get('current') else 0, unlink)
            return rows

        # Only the kinds the list offers without a search: a search narrows
        # that list, it does not open the plumbing (a blacklist, a server
        # action) that `_other_mail_models` keeps out.
        offered = set(known) | set(self._other_mail_models())
        found = [name for name in self.env['ir.model'].sudo().search([
            ('is_mail_thread', '=', True),
            ('transient', '=', False),
            ('name', 'ilike', search),
        ], limit=60).mapped('model') if name in offered]
        ordered = ([name for name in known if name in found]
                   + [name for name in found if name not in known])
        kinds = self._link_target_rows(ordered)
        return kinds + self._link_record_rows(search, known)

    def _link_record_rows(self, search, known):
        """Records whose name matches, for a search that names a customer.

        Somebody who opens New email types the customer's name, not "Contact".
        So a search also asks the kinds of record step one offers by default
        for records by that name, a few each, and a row found here answers
        both steps at once. Only records the reader may write, the same test
        `_link_target_rows` makes of the model.
        """
        if len(search) < 2:
            return []
        rows, read_only = [], False
        names = list(dict.fromkeys(known + self._other_mail_models()))
        for name in names:
            if name not in self.env:
                continue
            Model = self.env[name]
            if not Model.has_access('read'):
                continue
            records = Model.search(
                [('display_name', 'ilike', search)], limit=MAX_RECORDS_PER_KIND)
            writable = records._filtered_access('write')
            read_only = read_only or len(writable) < len(records)
            if not writable:
                continue
            kinds = self._link_target_rows([name])
            if not kinds:
                continue
            kind = kinds[0]
            for record in writable:
                rows.append({
                    'model': kind['model'],
                    'res_id': record.id,
                    'label': record.display_name,
                    'model_label': kind['label'],
                    'icon': kind['icon'],
                    'record': True,
                })
            if len(rows) >= MAX_LINK_TARGETS:
                break
        if not rows and read_only:
            # Found, but not theirs to change: say why the list is empty
            # instead of "Nothing matches that".
            return [{'model': 'notice', 'notice': True,
                     'label': _("You can't link mail to these records. "
                                "Ask an admin for access.")}]
        return rows[:MAX_LINK_TARGETS]

    def _unlink_row(self, current_model, partner_id):
        """Unlink: the way back to the contact, or nothing.

        Nothing on a conversation that is linked to a contact already (there
        is nothing to unlink to) and nothing without a contact to go back
        to: the option is absent rather than refused. The row carries a `res_id`,
        which is what tells the client it answers both steps at once.
        """
        if not partner_id or not current_model or current_model == 'res.partner':
            return None
        partner = self.env['res.partner'].browse(int(partner_id)).exists()
        if not partner or not partner.has_access('write'):
            return None
        return {
            'model': 'res.partner',
            'res_id': partner.id,
            'label': _("Unlink, back to %s", partner.display_name),
            'icon': self._model_icon('res.partner'),
            'unlink': True,
        }

    def _known_link_models(self):
        """The models this database already files mail on, best first."""
        names = ['res.partner']
        names += self.env['pan.mail.mailbox'].sudo().search(
            [('alias_id.alias_model_id', '!=', False)]
        ).mapped('alias_id.alias_model_id.model')
        # `_read_group` with one groupby and no aggregate yields one-tuples.
        names += [
            group[0]
            for group in self.env['pan.mail.routing.log'].sudo()._read_group(
                [('model', '!=', False)], groupby=['model'], limit=20)
            if group[0]
        ]
        return names

    def _other_mail_models(self):
        """The filler under what this database already links mail to.

        A chatter is not enough: a mail blacklist and a scheduled action have
        one, and offering them is how a picker turns into a directory. The
        rule is the same one step two runs on -- the model has to know whose
        record it is, so a `partner_id` at a contact -- which leaves quotes,
        leads, tasks and tickets and drops the plumbing. Alphabetical, because
        it is a list somebody scans and not a ranking we can honestly make.
        """
        names = self.env['ir.model'].sudo().search([
            ('is_mail_thread', '=', True),
            ('transient', '=', False),
        ], order='name', limit=MAX_LINK_TARGETS * 20).mapped('model')
        keep = []
        for name in names:
            if name not in self.env:
                continue
            field = self.env[name]._fields.get('partner_id')
            if field and field.type == 'many2one' and field.comodel_name == 'res.partner':
                keep.append(name)
        return keep

    def _link_target_rows(self, names):
        """Names to picker rows, dropping what this reader may not write.

        `write` is the right question: putting somebody's correspondence on a
        record is a change to that record, and a model the reader may only
        read is not a place they may put mail.
        """
        rows, seen = [], set()
        for name in names:
            if name in seen or name not in self.env:
                continue
            seen.add(name)
            Model = self.env[name]
            if not hasattr(Model, 'message_post') or not Model.has_access('write'):
                continue
            rows.append({
                'model': name,
                'label': self.env['ir.model']._get(name).name or name,
                # The app's tile, the same one the Linked-to chips wear, so
                # "Lead" in this list looks like Lead in the app switcher.
                'icon': self._model_icon(name),
            })
            if len(rows) >= MAX_LINK_TARGETS:
                break
        return rows

    @api.model
    def link_scope(self, model, partner_id=None, new_mail=False):
        """Step two: the head start for Odoo's own record picker.

        The picker itself is Odoo's `SelectCreateDialog` over the model's own
        list view, with its search bar, its filters and its paging: the same
        control every many2one on this database opens, so a quote is found
        here the way people already find quotes everywhere else. What this
        method adds is whose records to open on. Mail from
        bart@vandermolen.test, on a quote, opens on Vandermolen's quotes
        rather than on every quote in the database. Two ways in, and only
        two: a `partner_id` pointing at a contact, or an `email_from`. A
        model that relates to a contact through anything else -- a
        `partner_ids`, a field of its own -- opens on the plain list.
        Guessing at a third relation would be a rule nobody could predict
        from the screen.

        The answer is a domain and a name, and the client hands both to the
        dialog as a filter facet: on by default, one click to remove, so the
        seeding is a head start and never a filter somebody has to escape.

        Two more keys are about the dialog's New button. `can_create` says
        whether it is there at all: the reader may create on the model, and
        the model is not the contact, because the fetcher already made a
        contact for every sender and a second one is a duplicate. `defaults`
        is the form's context when it opens: the correspondent, through the
        same two relations the facet is built from, so a lead made from a
        mail opens with its sender filled in and the reader types a title.

        `new_mail` is New email's picker, which has no sender behind it: a
        contact made there is the person the mail is for, not a duplicate of
        one the fetcher made, so its New is there on contacts too (3 Nov).
        """
        self._check_caller()
        Model = self._link_model(model)
        partner = self.env['res.partner']
        if partner_id:
            partner = partner.browse(int(partner_id)).exists()
        scope = {
            'can_create': (bool(new_mail) or Model._name != 'res.partner')
                          and Model.has_access('create'),
            'defaults': self._create_defaults(Model, partner),
        }
        domain = self._candidate_domain(Model, partner)
        if domain is None:
            return {'domain': False, 'partner': '', **scope}
        # The company, not the person who wrote: it is whose records these are,
        # and a facet reading one employee's name over the company's quotes
        # reads as a mistake.
        family = partner.commercial_partner_id or partner
        return {'domain': domain, 'partner': family.display_name, **scope}

    def _create_defaults(self, Model, partner):
        """What a record created from the picker starts with.

        The same two relations `_candidate_domain` reads and nothing cleverer:
        a `partner_id` gets the correspondent, an `email_from` gets their
        address (and `contact_name` their name, where the model has one).
        """
        if not partner or Model._name == 'res.partner':
            return {}
        fields_ = Model._fields
        field = fields_.get('partner_id')
        if field and field.type == 'many2one' and field.comodel_name == 'res.partner':
            return {'default_partner_id': partner.id}
        defaults = {}
        if 'email_from' in fields_ and partner.email:
            defaults['default_email_from'] = partner.email
        if 'contact_name' in fields_ and partner.name:
            defaults['default_contact_name'] = partner.name
        return defaults

    @api.model
    def new_mail_recipients(self, model, res_id):
        """Who a new mail on this record goes to: the record's own contact.

        The composer fills "To" from nothing on its own -- the chatter asks the
        record for its suggested recipients and hands them over, and the pane
        has to do the same or a new mail opens addressed to nobody. The answer
        is Odoo's own: `_message_get_default_recipients`, the rule every mail
        template sends by. A contact is its own recipient, a quote or a ticket
        gives its `partner_id`, a lead with only an `email_from` gives that
        address, and that address becomes a contact the way it does when the
        chatter's suggestion is accepted, through the same find-or-create.
        Followers are not asked: `message_post` reaches them on its own, and
        a "To" that repeats the follower list is the note-versus-mail
        confusion the composer exists to avoid.
        """
        self._check_caller()
        try:
            res_id = int(res_id)
        except (TypeError, ValueError):
            return []
        record = self._link_model(model).browse(res_id).exists()
        if not record:
            return []
        record.check_access('read')
        defaults = record._message_get_default_recipients()[record.id]
        if defaults['partner_ids']:
            return defaults['partner_ids']
        if defaults['email_to']:
            return partner_ids_from_emails(
                record, defaults['email_to'].split(','))
        return []

    def _link_model(self, model):
        """The model step two may read, or an error.

        `model` arrives over RPC and nothing stops a caller skipping step one,
        so the question step one answers is asked again here: mail goes where
        a chatter can carry it and the reader may write.
        """
        if not model or model not in self.env:
            raise AccessError(_("Mail cannot be linked to %s.", model))
        Model = self.env[model]
        if not hasattr(Model, 'message_post') or not Model.has_access('write'):
            raise AccessError(_("Mail cannot be linked to %s.", model))
        return Model

    def _candidate_domain(self, Model, partner):
        """What this correspondent already has on that model, or nothing.

        `child_of` the commercial partner rather than the partner itself: mail
        from one employee is about the company's quotes, and a contact person
        rarely carries the records.
        """
        if not partner:
            return None
        family = partner.commercial_partner_id or partner
        if Model._name == 'res.partner':
            return [('id', 'child_of', family.id)]
        field = Model._fields.get('partner_id')
        if field and field.type == 'many2one' and field.comodel_name == 'res.partner':
            return [('partner_id', 'child_of', family.id)]
        if 'email_from' in Model._fields and partner.email:
            # The address bare or in `"Name" <address>`, never a substring:
            # jan@ is in marjan@, and `_` is a wildcard to `ilike`.
            address = escape_like(partner.email_normalized or partner.email.strip())
            return ['|', ('email_from', '=ilike', address),
                    ('email_from', 'ilike', f'<{address}>')]
        return None

    def _activity_rows(self, activities):
        """One shape for an open activity, wherever it is listed."""
        return [{
            'id': activity.id,
            'summary': activity.summary or activity.activity_type_id.name or '',
            'type': activity.activity_type_id.name or '',
            'deadline': activity.date_deadline,
            'state': activity.state,
            'user': activity.user_id.display_name or '',
            'model': activity.res_model,
            'res_id': activity.res_id,
            'record_name': activity.res_name or '',
            'mine': activity.user_id == self.env.user,
        } for activity in activities]

    def _preview(self, body):
        """The snippet line: a body as text, cut to one line.

        Takes the html rather than the message, because a draft has a body and
        no message: the Drafts folder previews what was typed the way the
        other folders preview what arrived.

        The slice comes first. A real mail carries a signature, an inline
        stylesheet and the whole quoted history, and stripping all of that
        character by character to produce 140 characters is work nobody reads.
        `html2plaintext` also drops what is *inside* a `<style>` block, which
        hand-rolled tag stripping leaves behind as a line of CSS.
        """
        body = str(body or '')[:PREVIEW_SOURCE]
        # A short answer on top of a long quote previews as the answer and
        # then the quote's first line, which reads as if the customer wrote
        # both. Cut at the first quote marker; the conversation pane folds the same
        # markers (QUOTE_MARKERS in conversation_view.js), so the line here
        # and the open message agree on where "what they wrote" ends.
        quote = QUOTE_START.search(body)
        if quote:
            body = body[:quote.start()]
        return ' '.join(html2plaintext(body).split())[:140]
