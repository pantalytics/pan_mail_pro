# -*- coding: utf-8 -*-
"""Building an RFC 5322 message out of a `mail.mail`.

Two providers send mail as MIME rather than as JSON: Gmail (base64url RFC822 in
its send endpoint) and IMAP/SMTP (MIME is the wire). Both need exactly the same
message built from the same Odoo record, so it is built once here.

This is not a third abstraction layer. It is a function that turns Odoo fields
into an `EmailMessage`, used *by* provider implementations; it decides nothing
about credentials, routing or folders. Microsoft does not build MIME here --
Graph takes a JSON body, and pretending otherwise would mean building MIME
only to take it apart again -- but it does share the two halves that are
Odoo's rather than the wire's: who the recipients are
(`collect_recipient_pairs`) and which X-Odoo-* headers go on
(`odoo_headers`), so the three senders cannot disagree about either.
"""
import mimetypes
import re
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, make_msgid, parseaddr

from ..mail_provider_client import DB_MARKER_HEADER, odoo_db_marker, tidy_address
from ...compat import attachment_bytes


def collect_recipient_pairs(raw_list, partners=None):
    """Merge a comma-separated address string and Odoo partners into a
    de-duplicated list of `(name, address)` pairs, in the order first seen.

    The address decides what is a duplicate, tidied (see `tidy_address`); the
    name is the first one seen for it. Pairs rather than formatted strings
    because Graph wants the two apart as JSON, and a display name that went
    through `formataddr` comes back out of `parseaddr` as an encoded word.
    """
    seen = set()
    result = []

    def _add(name, address):
        address = tidy_address(address)
        if address and address not in seen:
            seen.add(address)
            result.append((name or '', address))

    for raw in _split_addresses(raw_list):
        raw = raw.strip()
        if raw:
            name, address = parseaddr(raw)
            _add(name, address)
    for partner in (partners or []):
        if partner.email:
            _add(partner.name, partner.email)
    return result


def _split_addresses(raw_list):
    """On the commas between addresses, not the one in `"Jansen, Jan" <...>`."""
    return re.split(r',(?=(?:[^"]*"[^"]*")*[^"]*$)', raw_list or '')


def dropped_recipients(raw_list):
    """The addresses in a comma-separated string that `parseaddr` reads as
    nobody (`klant@@customer.nl`, `a@x.nl; b@x.nl`). `collect_recipient_pairs`
    leaves them out, so a mail to one of them and to somebody else would go to
    somebody else alone and read as sent."""
    return [raw.strip() for raw in _split_addresses(raw_list)
            if '@' in raw and not parseaddr(raw.strip())[1]]


def is_malformed(address):
    """Can this not be an email address, whoever is asked?

    `email_normalize` finds an address *in* a text, so `klant@@customer` is
    `@customer` to it. Here the text has to be one: something, one @, a
    domain without empty parts or spaces. Lenient on everything else; the
    provider stays the judge.
    """
    bracketed = re.search(r'<([^<>]*)>', address or '')
    local, _at, domain = (bracketed.group(1) if bracketed else address or '').rpartition('@')
    quoted = len(local) > 1 and local[0] == local[-1] == '"'
    if not local or (not quoted and re.search(r'[@\s]', local)):
        return True
    return bool(re.search(r'\s', domain)) or not all(domain.split('.'))


def collect_recipients(raw_list, partners=None):
    """`collect_recipient_pairs`, formatted as RFC 5322 addresses for a header."""
    return [formataddr((name, address)) if name else address
            for name, address in collect_recipient_pairs(raw_list, partners)]


def bare_addresses(formatted):
    """Strip display names — what an SMTP envelope wants."""
    return [parseaddr(address)[1] for address in formatted if parseaddr(address)[1]]


def envelope(msg):
    """The SMTP envelope of a message built here: exactly To plus Cc.

    Read off the headers rather than carried beside the message, so the
    envelope cannot name anybody the headers do not -- an address in the
    envelope and in no header is a blind copy by another name.
    """
    return [address for _name, address in getaddresses(
        (msg.get_all('To') or []) + (msg.get_all('Cc') or [])) if address]


def new_message_id(from_email):
    """A Message-ID anchored to the sending domain.

    We generate it rather than receive it because both MIME senders set their
    own: having it up front is what lets dedup and reply-threading key on it.
    """
    domain = from_email.split('@')[-1] if from_email and '@' in from_email else None
    return make_msgid(domain=domain)


def build_message(mail_record, from_email, to_addrs, cc_addrs, message_id,
                  reply_context=None):
    """Build the outgoing `EmailMessage` for one `mail.mail`.

    Includes the X-Odoo-* loop guard the incoming sync keys on, so our own sent
    mail is never re-imported, and the In-Reply-To / References pair, which is
    the only threading signal a plain IMAP mailbox has.

    `reply_context` (see `mail.mail._build_reply_context`) wins over
    `mail.mail.references` when present, and the difference matters: Odoo's own
    field holds the Message-IDs *Odoo* generated, while the id that actually
    went on the wire is the one from `new_message_id()` here, or the one the
    provider minted for us. A chain built from Odoo's ids names messages the
    recipient never saw, so their reply comes back pointing at something we
    cannot resolve. The reply context is built from what was really sent.
    """
    msg = EmailMessage()
    msg['Subject'] = mail_record.subject or '(No Subject)'
    msg['From'] = from_email
    if to_addrs:
        msg['To'] = ', '.join(to_addrs)
    if cc_addrs:
        msg['Cc'] = ', '.join(cc_addrs)
    msg['Message-ID'] = message_id

    reply_context = reply_context or {}
    references = list(reply_context.get('references') or []) or _references(mail_record)
    in_reply_to = reply_context.get('in_reply_to') or (references[-1] if references else None)
    if references:
        msg['References'] = ' '.join(references)
    if in_reply_to:
        msg['In-Reply-To'] = in_reply_to

    for name, value in odoo_headers(mail_record, mail_record.env):
        msg[name] = value

    body_html = mail_record.body_html or mail_record.body or ''
    # What Odoo's own SMTP path does before sending: a pasted image is
    # `src="/web/image/..."`, which no recipient can resolve. Graph turns those
    # into inline attachments; MIME takes Odoo's answer, an absolute URL.
    if body_html:
        body_html = mail_record.env['mail.render.mixin']._replace_local_links(body_html)
    # Plain-text part first so set_content makes this the multipart/alternative
    # root; the HTML is the alternative clients actually render.
    msg.set_content('This email requires an HTML-capable client.')
    msg.add_alternative(body_html, subtype='html')

    attach_files(msg, mail_record.attachment_ids)
    return msg


def odoo_headers(mail_record, env):
    """The X-Odoo-* headers one outgoing mail carries, as `(name, value)` pairs.

    The loop guard the incoming sync reads: a mail carrying these under our
    own `X-Odoo-Db` marker is our sent copy coming back and is refused, and so
    is one in Sent with the headers and no marker, which is the pre-marker
    copy of a mail this database sent. The same four headers under another
    marker are another Mail Pro writing to us, and go in as ordinary mail.

    One list for all three senders: the two MIME senders write it onto the
    message in `build_message`, Graph hands it over as
    `internetMessageHeaders`. Graph also caps that list at five, which is
    exactly a record-bound reply's full house, so a new header here has to
    replace one of these rather than join them.
    """
    headers = []
    if mail_record.model and mail_record.res_id:
        headers.append(('X-Odoo-Model', mail_record.model))
        headers.append(('X-Odoo-Record-Id', str(mail_record.res_id)))
    headers.append(('X-Odoo-Mail-Id', str(mail_record.id)))
    if mail_record.mail_message_id:
        headers.append(('X-Odoo-Message-Id', str(mail_record.mail_message_id.id)))
    # Which database stamped the ones above. Without it the loop guard would
    # take another Mail Pro customer's mail for our own sent copy; see
    # `mail_provider_client.odoo_db_marker`.
    db_marker = odoo_db_marker(env)
    if db_marker:
        headers.append((DB_MARKER_HEADER, db_marker))
    return headers


def attach_files(msg, attachments):
    for attachment in attachments:
        content = attachment_bytes(attachment)  # decoded bytes, not base64
        if not content:
            continue
        content_type = (attachment.mimetype
                        or mimetypes.guess_type(attachment.name or '')[0]
                        or 'application/octet-stream')
        maintype, _, subtype = content_type.partition('/')
        msg.add_attachment(
            content, maintype=maintype, subtype=subtype or 'octet-stream',
            filename=attachment.name or 'attachment',
        )


def thread_key(msg, message_id):
    """The conversation handle for a MIME message.

    Graph has conversationId and Gmail has threadId; MIME has neither, so the
    root of the References chain stands in — every message in a thread carries
    the same root, which is exactly the property the caller needs. A message
    that starts a thread is its own root.
    """
    references = _header_ids(msg.get('References')) or _header_ids(msg.get('In-Reply-To'))
    return references[0] if references else message_id


def _references(mail_record):
    """Message-IDs this mail is a reply to, oldest first.

    `mail.mail.references` is Odoo's own field for the header of the same name —
    it fills it in for a notification on a threaded message and leaves it empty
    for a new thread.
    """
    return _header_ids(mail_record.references)


def _header_ids(value):
    return [token for token in (value or '').split() if token.startswith('<')]
