# -*- coding: utf-8 -*-
"""
Internal domain configuration — the fail-closed half of incoming sync.

Everything that has to answer "is this address one of ours?" asks this model, so
there is exactly one definition of an internal domain in the module.

Why this is not `mail.alias.domain`
-----------------------------------
That model is Odoo's *inbound* alias / catchall domain. It is auto-created on
install (usually `yourcompany.com`), it does not have to match the domains a
company actually sends mail from, and one alias domain can sit in front of
several sending domains. Reading it as "our domains" made the filter look
configured when it was not — and an empty list used to mean "nothing is
internal", so a database without alias domains synced every internal mail into
Odoo. That is a data leak, not a missing feature.

The rule now: no mailbox exists until the domains are configured, and mail
between them is never synced. There is no opt-out, global or per mailbox --
see ARCHITECTURE.md §9.12. Alias domains still feed `suggest_domains()`, they
just no longer decide anything by themselves.
"""
import logging
import re
from urllib.parse import urlparse

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from ..compat import Constraint

_logger = logging.getLogger(__name__)

# Config parameters live under the module's existing namespace.
# The pre-19.0.6.4.0 home of this list. Only the migration reads it.
PARAM_DOMAINS = 'pan_mail_pro.internal_domains'

_SPLIT_RE = re.compile(r'[\s,;]+')
# A host name: labels of letters, digits and inner hyphens, at most 63 each,
# a top-level label of letters, 253 characters in all (RFC 1035, 1123).
# An internationalised name is matched in its ASCII form (`ascii_host`), so
# the top-level label may also be punycode: `xn--p1ai` is .рф.
_LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
HOST_RE = re.compile(r'^(?:%s\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$' % _LABEL)
MAX_DOMAIN_LENGTH = 253


try:  # Ships with `requests`, so on every image Odoo runs on.
    import idna as _idna
except ImportError:  # pragma: no cover - the fallback below refuses instead
    _idna = None

# The full stops UTS #46 treats as a label separator: ideographic, fullwidth
# and halfwidth. An address typed on a Japanese or Chinese keyboard carries
# them, and read as letters they made `ascii_host` answer '' -- which in
# `is_internal` is "not ours", the open side of a gate meant to fail closed.
_IDNA_DOTS = str.maketrans({'\u3002': '.', '\uff0e': '.', '\uff61': '.'})
# The characters IDNA2003 and IDNA2008 disagree on: Python's own `idna`
# codec (2003) maps `straße.de` to `strasse.de`, somebody else's domain.
# Without the `idna` package nothing here can encode them right, so a host
# that carries one is refused rather than compared as another one.
_DEVIATIONS = frozenset('\u00df\u03c2\u200c\u200d')


def ascii_host(host):
    """`host` lower-cased, in its ASCII (punycode) form: `bücher.de` is
    `xn--bcher-kva.de`, which is how it travels in a mail header and the
    one form the list stores and compares on.

    IDNA2008 with the UTS #46 mapping, non-transitional, the way browsers
    and mail servers resolve a name today: `straße.de` is
    `xn--strae-oqa.de`, never `strasse.de`. The ideographic full stops
    (`。．｡`) are dots. '' when it cannot be a host name: a label that is
    no letters or digits (an emoji), an empty or overlong label. Whether the
    result is a host name is `HOST_RE`'s question."""
    host = (host or '').translate(_IDNA_DOTS).strip().lower().strip('.')
    if host.isascii():
        return host
    if _idna is not None:
        try:
            return _idna.encode(host, uts46=True, transitional=False).decode('ascii').lower()
        except (UnicodeError, ValueError):
            return ''
    if _DEVIATIONS & set(host) or not all(ch.isalnum() or ch in '.-' for ch in host):
        return ''
    try:
        return host.encode('idna').decode('ascii')
    except UnicodeError:
        return ''


def display_host(host):
    """The Unicode form of a stored host, for reading: `xn--bcher-kva.de`
    reads `bücher.de`. The input unchanged when it does not decode, so a
    screen never shows less than what is stored."""
    if not host:
        return host or ''
    try:
        if _idna is not None:
            return _idna.decode(host)
        return host.encode('ascii').decode('idna')
    except (UnicodeError, ValueError):
        return host


def normalize_address(email: str) -> str:
    """An address in the one form two of them are compared in: stripped,
    the local part as written (it is the mailbox's to interpret), the
    domain lower-cased and in its ASCII form (`ascii_host`), so a provider
    that reports `jan@xn--bcher-kva.de` matches a row stored as
    `jan@bücher.de` and the other way round. '' for nothing; an address
    without `@`, or whose domain is no host name, comes back stripped
    with only its case changed, so it still compares equal to itself."""
    if not email:
        return ''
    email = email.strip()
    local, at, domain = email.rpartition('@')
    if not at:
        return email
    return '%s@%s' % (local, ascii_host(domain) or domain.translate(_IDNA_DOTS).lower())


def address_key(email: str) -> str:
    """The key two addresses are compared on: `normalize_address`, then
    lower case whole. `jan@bücher.de` and `JAN@xn--bcher-kva.de` are one
    key; a comparison on `.strip().lower()` alone told them apart, and an
    owner signed in on the Unicode spelling then read as somebody else."""
    return normalize_address(email).lower()


def address_spellings(email: str) -> list:
    """The spellings one address may be stored under: as given, in the
    ASCII form and in the Unicode form, for an `=ilike` pre-filter before
    `address_key` decides in Python."""
    email = (email or '').strip()
    if not email:
        return []
    ascii_form = normalize_address(email)
    local, at, domain = ascii_form.rpartition('@')
    unicode_form = '%s@%s' % (local, display_host(domain)) if at else ascii_form
    return list(dict.fromkeys((email, ascii_form, unicode_form)))


def escape_like(value: str) -> str:
    """`value` as itself inside a `like`: `_` and `%` are wildcards there.
    Spelled out, because Odoo's own helper is not on every series."""
    return value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def address_domain(field: str, email: str) -> list:
    """A search domain matching `field` against every spelling of `email`,
    whole and whatever its case. Escaped: to `=ilike` an underscore is "any
    character", and jan_smit@ is not jan.smit@."""
    spellings = address_spellings(email)
    if not spellings:
        return [(field, '=', False)]
    return ['|'] * (len(spellings) - 1) + [
        (field, '=ilike', escape_like(s)) for s in spellings]

# Domains that belong to a mail provider rather than to a company.
#
# A colleague whose Odoo login is a personal address would otherwise put one of
# these on the internal list, and the consequence of that is not a warning: an
# internal domain stops mail being synced, so marking gmail.com internal
# silently stops logging every customer who happens to use Gmail. The false
# positive is worse than the miss it prevents.
#
# The case being dropped: a company that genuinely runs on a public domain --
# a two-person shop whose only address is a gmail.com one -- gets no help from
# the suggestion and must type its domain in. Rare, loud when it happens, and
# recoverable in one field. The reverse error is silent and affects customers.
PUBLIC_MAIL_DOMAINS = frozenset({
    'aol.com', 'gmail.com', 'googlemail.com', 'gmx.com', 'gmx.de', 'gmx.net',
    'hotmail.co.uk', 'hotmail.com', 'icloud.com', 'live.com', 'live.nl',
    'mac.com', 'me.com', 'msn.com', 'outlook.com', 'pm.me', 'proton.me',
    'protonmail.com', 'yahoo.co.uk', 'yahoo.com', 'ymail.com', 'zoho.com',
})

# RFC 2606 reserves these for documentation, and Odoo seeds placeholders on
# them: OdooBot is odoobot@example.com on every database, and 18 ships the
# admin as admin@example.com before any demo data. A user's address there is
# Odoo's placeholder, not the company's domain; a mailbox configured on one
# is a deliberate choice (a test database) and counts.
RESERVED_DOMAINS = frozenset({'example.com', 'example.net', 'example.org'})

# Domains that are Odoo's hosting rather than a company's mail. Odoo.sh names
# every database `<name>.odoo.com` and creates its alias domain on that host,
# so on Odoo.sh the alias source alone suggested the database's own address
# as "your domain" (3 Nov, on a test database). Nobody's mail lives there,
# and an Odoo S.A. consultant with an odoo.com login is not a colleague.
# The instance's own host (`web.base.url`) is refused the same way, wherever
# it runs: the address Odoo answers on is not a domain the company mails from.
HOSTED_ODOO_DOMAINS = ('odoo.com',)


class PanMailDomain(models.Model):
    _name = 'pan.mail.domain'
    _description = 'Internal Email Domain'
    _order = 'name'
    _rec_name = 'name'

    name = fields.Char(
        string='Domain',
        required=True,
        index=True,
        help='A domain your company owns, like company.com. Email between your '
             'domains stays out of Odoo.',
    )

    @api.depends('name')
    def _compute_display_name(self):
        """Stored in ASCII, read in Unicode: `bücher.de`, not its punycode."""
        for record in self:
            record.display_name = display_host(record.name)

    _name_unique = Constraint(
        'UNIQUE(name)',
        'That domain is already on the list.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        """Clean on the way in, so nothing downstream has to.

        An admin types `@Company.COM` or pastes a whole address; both are the
        domain `company.com`, and storing the raw text would put the parsing
        back at every read.
        """
        for vals in vals_list:
            vals['name'] = self._clean_one(vals.get('name'))
        return super().create(vals_list)

    def write(self, vals):
        if 'name' in vals:
            vals['name'] = self._clean_one(vals['name'])
        return super().write(vals)

    @api.model
    def _clean_one(self, raw):
        """One row is one domain: every word typed has to be part of it,
        so `my company.com` is refused rather than stored as half of it."""
        chunks = [chunk for chunk in _SPLIT_RE.split(raw or '') if chunk.strip()]
        hosts = {self._host(chunk) for chunk in chunks}
        if len(chunks) < 1 or '' in hosts or len(hosts) != 1:
            raise ValidationError(_('Enter a domain such as company.com.'))
        return hosts.pop()

    # -------------------------------------------------------------------------
    # Reading / writing the configuration
    # -------------------------------------------------------------------------
    @api.model
    def _host(self, chunk):
        """One typed chunk as a bare host, or '' when it is not one.

        What an admin pastes: `@Company.COM`, a whole address, the company's
        website (`https://www.company.com/contact`). All of them are the
        domain `company.com`; an emoji, a sentence or a 500-character string
        is no domain at all, and an empty answer is what refuses it. The list
        fails closed on what it lets in: a domain that is not one matches no
        address, and reads as configured while protecting nothing.
        """
        chunk = (chunk or '').strip().lower()
        if '://' in chunk:
            chunk = urlparse(chunk).hostname or ''
        chunk = chunk.lstrip('@')
        if '@' in chunk:  # somebody pasted a whole address
            chunk = chunk.rsplit('@', 1)[1]
        chunk = chunk.split('/', 1)[0].split(':', 1)[0].strip('.')
        if chunk.startswith('www.') and chunk.count('.') > 1:
            chunk = chunk[4:]
        chunk = ascii_host(chunk)
        if len(chunk) > MAX_DOMAIN_LENGTH or not HOST_RE.match(chunk):
            return ''
        return chunk

    @api.model
    def _parse(self, raw):
        """Turn free text into a clean, de-duplicated list of domains.

        Accepts what an admin actually types: commas, semicolons, newlines,
        `@domain.com`, `Domain.COM`, a full address or a website pasted by
        accident (`_host`). What is no host name is left out.
        """
        domains = []
        for chunk in _SPLIT_RE.split(raw or ''):
            host = self._host(chunk)
            if host and host not in domains:
                domains.append(host)
        return domains

    @api.model
    def get_domains(self):
        """The configured internal domains, for whoever may read the list.

        Reachable over RPC, so the caller's own access decides: an employee
        reads it, a portal user is refused. The rules below are asked as
        whoever sends or receives the mail, and read `_get_domains`.
        """
        return self.search([]).mapped('name')

    @api.model
    def _get_domains(self):
        """The configured internal domains, lowercase, no duplicates."""
        return self.sudo().search([]).mapped('name')

    @api.model
    def set_domains(self, domains):
        """Replace the whole list. The one writer that is not a person.

        A manager's act, whoever calls it: the method is reachable over RPC
        by any logged-in user and every write below runs as sudo, so without
        this line a plain user could remove the company's own domain and let
        internal mail into Odoo, which is the leak this list exists to stop.
        """
        if not self.env.su and not self.env.user.has_group(
                'pan_mail_pro.group_mail_mailbox_manager'):
            raise AccessError(_('Only a mailbox manager can change the internal domains.'))
        wanted = self._parse(', '.join(domains))
        existing = self.sudo().search([])
        (existing.filtered(lambda d: d.name not in wanted)).unlink()
        have = set(existing.exists().mapped('name'))
        self.sudo().create([{'name': d} for d in wanted if d not in have])

    @api.model
    def is_configured(self):
        return bool(self._get_domains())

    # -------------------------------------------------------------------------
    # The gate
    # -------------------------------------------------------------------------
    @api.model
    def configuration_error(self):
        """Why Mail Pro must not be used yet, or None when it may.

        Returned rather than raised so each caller can pick its own exception
        type (ValidationError when saving a mailbox, UserError during a sync).

        This gates the first mailbox, not just incoming sync. Creating a mailbox
        is the moment Mail Pro takes over the company's mail, and a database
        that reaches that moment without knowing which domains are its own
        cannot tell a colleague from a customer. Not at install, though: an
        empty database has no domains to derive and nobody to protect, and the
        SMTP takeover waits for the same moment for the same reason.
        """
        if self.is_configured():
            return None
        return _(
            'No internal email domains are configured. Mail Pro cannot be used '
            'yet, because without them it cannot tell your colleagues from your '
            'customers — and every internal email, confidential ones included, '
            'would be copied into Odoo.\n\n'
            'Go to Settings → Mail Pro → Internal domains and enter your company '
            'domains.'
        )

    # -------------------------------------------------------------------------
    # The question everything else asks
    # -------------------------------------------------------------------------
    @api.model
    def is_internal(self, email, domains=None):
        """Is this address one of our own domains?

        Purely about the domain list. Whether the caller should *act* on that is
        a separate question — see `should_skip()`.

        `domains` is the list as the caller already read it, for a caller that
        asks many times in one run: the fetcher reads it once per sync and
        asks once per party of every message. None reads the list. An empty
        set passed in answers the way an empty list does: nothing is internal,
        which is why the sync refuses to run at all on an empty list rather
        than relying on this answer (`configuration_error`).
        """
        if not email or '@' not in email:
            return False
        # The list is stored in ASCII form, so an address whose domain
        # arrives in Unicode (SMTPUTF8) is compared in the same form.
        domain = ascii_host(email.rsplit('@', 1)[1])
        if domains is None:
            domains = self._get_domains()
        return bool(domain) and domain in domains

    @api.model
    def should_skip(self, email, mailbox=None, domains=None):
        """Should this incoming message be skipped as internal?

        One answer, for every mailbox: our own domains are never synced. The
        `mailbox` argument is kept because every caller has one and a future
        rule may need it, but nothing about a mailbox can turn the filter off
        any more — see ARCHITECTURE.md §9.12. `domains` is passed through to
        `is_internal`.
        """
        return self.is_internal(email, domains=domains)

    # -------------------------------------------------------------------------
    # Helping the admin fill it in
    # -------------------------------------------------------------------------
    @api.model
    def _own_addresses(self):
        """Every address this database can demonstrate belongs to the company.

        Two sources, and the second is the one that matters. A configured
        mailbox is ours by definition. So is an internal user's own address --
        and that is the source that catches a second domain, because a company
        that acquired another one has colleagues on it long before it has
        mailboxes on it. One customer runs every mailbox on one domain and
        has a colleague on a second; a list built from mailboxes
        alone reads as complete and treats that colleague as an outsider.

        Portal and public users are excluded: a customer with a login is not
        the company, and folding their domain in would mark a customer's mail
        internal and stop syncing it.

        So are archived users and the system user. Every Odoo database ever
        created ships OdooBot on `odoobot@example.com`, so reading inactive
        users put `example.com` in every derived list. The effect was pollution
        rather than a leak -- no real mail comes from there -- but this list is
        shown to the admin as "your domains", and one visibly wrong entry makes
        the whole derivation look untrustworthy.
        """
        mailboxes = self.env['pan.mail.mailbox'].sudo().with_context(
            active_test=False
        ).search([])
        users = self.env['res.users'].sudo().search([
            ('share', '=', False),
            ('id', '!=', SUPERUSER_ID),
        ])
        addresses = [address for address in mailboxes.mapped('email') if address] + [
            address for address in users.mapped('email')
            if address and not set(self._parse(address)) & RESERVED_DOMAINS
        ]
        return [address for address in addresses if self._parse(address)]

    @api.model
    def _odoo_host(self):
        """The host this Odoo answers on, lowercase, or ''."""
        url = self.env['ir.config_parameter'].sudo().get_param('web.base.url') or ''
        return (urlparse(url).hostname or '').lower().strip('.')

    @api.model
    def _is_hosting_domain(self, domain, host=None):
        """Is this the Odoo instance's own address rather than a mail domain?

        `host` is `_odoo_host()` as the caller already read it.
        """
        if host is None:
            host = self._odoo_host()
        return domain == host or any(
            domain == hosted or domain.endswith('.' + hosted)
            for hosted in HOSTED_ODOO_DOMAINS)

    @api.model
    def suggest_domains(self):
        """Domains we can derive from what is already in the database.

        The company's own addresses first (see `_own_addresses`), then the
        companies' own email addresses and Odoo's alias domains. Never a
        public mail domain and never the Odoo host (`_is_hosting_domain`).

        A mailbox manager's to ask: it reads users, mailboxes and companies
        as sudo, and only a manager can add what it answers.
        """
        if not self.env.su and not self.env.user.has_group(
                'pan_mail_pro.group_mail_mailbox_manager'):
            raise AccessError(_('Only a mailbox manager can see the suggested domains.'))
        candidates = list(self._own_addresses())

        companies = self.env['res.company'].sudo().search([])
        candidates += [c.email for c in companies if c.email]

        alias_domains = self.env['mail.alias.domain'].sudo().search([])
        candidates += [d.name for d in alias_domains if d.name]

        # Filtered once, at the end, so every source passes through it: a
        # company whose own address is on gmail.com must not have every Gmail
        # user's mail marked internal and dropped, and an alias domain on the
        # Odoo.sh host is not where anybody's mail lives.
        host = self._odoo_host()
        return [
            domain for domain in self._parse(', '.join(filter(None, candidates)))
            if domain not in PUBLIC_MAIL_DOMAINS
            and not self._is_hosting_domain(domain, host)
        ]

    @api.model
    def action_add_suggested(self):
        """Add every suggested domain that is not on the list yet.

        The Add button on the Internal domains list, which only shows it
        while the list is empty: the settings checklist reports step 3 and
        this page is where it is answered. A mailbox manager's act, for the
        reason `set_domains` gives.
        """
        if not self.env.su and not self.env.user.has_group(
                'pan_mail_pro.group_mail_mailbox_manager'):
            raise AccessError(_('Only a mailbox manager can change the internal domains.'))
        have = set(self._get_domains())
        return self.sudo().create(
            [{'name': d} for d in self.suggest_domains() if d not in have]).ids

