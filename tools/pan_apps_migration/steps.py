"""The checks of tools/ci_pan_apps_migration.sh, run inside `odoo shell`.

    echo "exec(open('steps.py').read()); run('seed')" | odoo shell -d DB ...

`env` comes from the shell. Each phase prints one `REHEARSAL <phase> PASS|FAIL
<what>` line per assertion and ends with `REHEARSAL-DONE <phase> <failures>`;
the shell script counts those, because `odoo shell` exits 0 whatever a piped
script raised.
"""
import json
import os
import traceback
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

PLATFORM_LOG = os.environ.get('PAN_STUB_LOG', '/mnt/out/platform.jsonl')
OWN_HEARTBEAT = '/api/v1/license/heartbeat'
APPS_HEARTBEAT = '/api/v1/apps/heartbeat'
FAILURES = []


def check(phase, what, ok, detail=''):
    print(f"REHEARSAL {phase} {'PASS' if ok else 'FAIL'} {what}"
          + (f' -- {detail}' if detail and not ok else ''), flush=True)
    if not ok:
        FAILURES.append(what)


def calls():
    if not os.path.exists(PLATFORM_LOG):
        return []
    with open(PLATFORM_LOG) as log:
        return [json.loads(line) for line in log if line.strip()]


def calls_since(mark, path):
    return [c for c in calls()[mark:] if c['path'] == path]


@contextmanager
def graph_stub():
    """Every outbound Graph call answered, the way tests/common.py's
    mock_graph does it: (draft payload, send url) are captured."""
    seen = {'urls': [], 'draft': None}

    def fake_post(url, headers=None, json=None, data=None, timeout=None, **kw):
        seen['urls'].append(url)
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.status_code = 202
        if url.endswith('/messages'):
            seen['draft'] = json
            resp.status_code = 201
            resp.json.return_value = {'id': 'DRAFT', 'internetMessageId': '<rehearsal@test>',
                                      'conversationId': 'CONV'}
        else:
            resp.json.return_value = {}
        return resp

    Client = type(env['microsoft.graph.client'])  # noqa: F821 - odoo shell
    module = 'odoo.addons.pan_mail_pro.models.providers.microsoft.graph_client'
    with patch.object(Client, 'get_valid_token', return_value='fake-bearer'), \
            patch(f'{module}.requests.post', side_effect=fake_post), \
            patch(f'{module}.requests.put', side_effect=fake_post), \
            patch(f'{module}.requests.get', side_effect=fake_post):
        yield seen


def send_one(phase, env):
    sales = env['res.users'].search([('login', '=', 'sales@company.test')])
    mailbox = env['pan.mail.mailbox'].search([('email', '=', 'sales@company.test')])
    mail = env['mail.mail'].with_user(sales).sudo().create({
        'subject': f'Rehearsal {phase}',
        'body_html': '<p>Hello</p>',
        'email_to': 'customer@example.com',
        'author_id': sales.partner_id.id,
        'email_from': 'sales@company.test',
    })
    with graph_stub() as seen:
        mail.send(raise_exception=False)
    check(phase, 'outgoing mail sent', mail.state == 'sent',
          f'state={mail.state} reason={mail.failure_reason}')
    via = [u for u in seen['urls'] if u.endswith('/messages')]
    check(phase, 'outgoing mail went through the mailbox on Graph',
          bool(via) and 'sales@company.test' in via[0], f'urls={seen["urls"]}')
    return mailbox


def settings_rows(phase, env):
    try:
        settings = env['res.config.settings'].create({})
        rows = json.loads(settings.x_setup_rows or '[]')
        check(phase, 'Settings rows render', bool(rows), repr(settings.x_setup_rows)[:200])
        flat = json.dumps(rows)
        check(phase, 'Settings: account row says connected',
              settings.x_license_state == 'connected', settings.x_license_state)
        print(f'REHEARSAL {phase} INFO setup rows: {flat[:600]}')
        link = env['pan.mail.license'].current()
        account_rows = json.loads(link.rows or '[]')
        check(phase, 'account page rows render', bool(account_rows))
        print(f'REHEARSAL {phase} INFO account rows: {json.dumps(account_rows)[:600]}')
        mailbox = env['pan.mail.mailbox'].search([('email', '=', 'sales@company.test')])
        for name in ('level_rows', 'rows'):
            if name in mailbox._fields:
                mailbox.invalidate_recordset()
                check(phase, f'mailbox {name} render', bool(mailbox[name]))
                break
    except Exception:  # noqa: BLE001
        check(phase, 'Settings rows render', False, traceback.format_exc())


# ---------------------------------------------------------------------------
# Phase 1, on 19.0.54.0.0: a customer database as it stands.
# ---------------------------------------------------------------------------

def seed(env):
    phase = 'seed'
    env['pan.mail.domain'].set_domains(['company.test'])
    # Paired first, as on a real database: an account needs a connected
    # instance. The pairing as 19.0.54 makes it: start, poll (the key), first heartbeat
    # (a signed entitlement), all against the stand-in.
    License = env['pan.mail.license']
    License.action_connect()
    License.current().action_check_approval()
    link = License.current()
    check(phase, 'own key stored', bool(link.sudo().key_encrypted))
    check(phase, 'signed entitlement stored', bool(link.signature and link.entitlement_json))
    check(phase, 'license entitled (plan own)', link.is_entitled() and link.plan == 'own',
          f'status={link.status} plan={link.plan} err={link.last_error}')
    check(phase, 'sync_allowed on 19.0.54', License.sync_allowed())
    User = env['res.users'].with_context(no_reset_password=True, tracking_disable=True)
    sales = User.create({
        'name': 'Sales Person', 'login': 'sales@company.test',
        'email': 'sales@company.test', 'notification_type': 'email',
    })
    admin = env.ref('base.user_admin')
    admin.write({'email': 'admin@company.test'})
    env['pan.mail.provider'].current() or env['pan.mail.provider'].create(
        {'provider': 'outlook'})
    Account = env['pan.mail.account'].sudo()
    for user in (admin, sales):
        Account.create({
            'email': user.email, 'provider': 'outlook', 'user_id': user.id,
            'refresh_token': 'fake-refresh', 'access_token': 'fake-access',
        })
    Mailbox = env['pan.mail.mailbox']
    Mailbox.create({'email': 'notifications@company.test',
                    'is_notification_mailbox': True, 'owner_user_id': admin.id})
    personal = Mailbox.create({'email': 'sales@company.test', 'owner_user_id': sales.id})
    sales.x_default_mailbox_id = personal

    send_one(phase, env)
    env.cr.commit()


# ---------------------------------------------------------------------------
# Phase 2, right after `-u pan_mail_pro` to the branch head, pan_apps unpaired.
# ---------------------------------------------------------------------------

def after_upgrade(env):
    phase = 'upgrade'
    Module = env['ir.module.module']
    apps = Module.search([('name', '=', 'pan_apps')])
    mp = Module.search([('name', '=', 'pan_mail_pro')])
    check(phase, 'pan_apps installed', apps.state == 'installed',
          f'{apps.state} {apps.latest_version}')
    print(f'REHEARSAL {phase} INFO pan_apps {apps.latest_version}, pan_mail_pro {mp.latest_version}')
    # The version on disk, not a number written here: a bump must not turn
    # the rehearsal red (19.0.57.0.1 did).
    from odoo.modules.module import get_manifest
    want = get_manifest('pan_mail_pro')['version']
    check(phase, f'pan_mail_pro installed at {want}',
          mp.state == 'installed' and mp.latest_version == want,
          f'{mp.state} {mp.latest_version}')
    License = env['pan.mail.license']
    link = License.current()
    apps_link = env['pan.apps.link'].current()
    check(phase, 'pan_apps not paired yet', not apps_link or apps_link.status != 'active',
          apps_link.status)
    check(phase, 'own key kept', bool(link.sudo().key_encrypted))
    check(phase, 'own signed entitlement kept', bool(link.signature) and link.plan == 'own')
    check(phase, 'not carried yet', not License.carried())
    check(phase, 'sync_allowed() still yes', License.sync_allowed())
    gate = License.inbox_gate()
    check(phase, 'Inbox gate open', gate.get('connected') is True, gate)
    check(phase, 'Inbox gate offers no new pairing', gate.get('pairs') is False, gate)
    check(phase, 'Pantalytics connected for the Microsoft start',
          env['pan.mail.provider']._pantalytics_connected())
    settings_rows(phase, env)
    send_one(phase, env)

    # The own heartbeat still goes, with the own key, while pan_apps is not paired.
    mark = len(calls())
    link.write({'last_check': False})
    License._cron_heartbeat()
    own = calls_since(mark, OWN_HEARTBEAT)
    check(phase, 'own daily heartbeat still sent before pan_apps pairs', len(own) == 1,
          f'{[c["path"] for c in calls()[mark:]]}')
    link.invalidate_recordset()
    check(phase, 'own heartbeat answer stored', link.is_entitled() and bool(link.signature),
          f'{link.status} {link.last_error}')
    env.cr.commit()


# ---------------------------------------------------------------------------
# Phase 3: pan_apps pairs, one heartbeat carries mail_pro.
# ---------------------------------------------------------------------------

def pair_pan_apps(env):
    phase = 'carried'
    License = env['pan.mail.license']
    Apps = env['pan.apps.link']
    mark = len(calls())
    Apps.action_connect()
    Apps.current().action_check_approval()   # collects the key, then heartbeats
    apps_link = Apps.current()
    check(phase, 'pan_apps active', apps_link.status == 'active',
          f'{apps_link.status} {apps_link.last_error}')
    beats = calls_since(mark, APPS_HEARTBEAT)
    check(phase, 'pan_apps heartbeat sent', bool(beats))
    section = (beats[-1]['body'].get('apps') or {}).get('mail_pro') if beats else None
    check(phase, 'heartbeat carried the mail_pro section', isinstance(section, dict),
          json.dumps(beats[-1]['body'])[:300] if beats else 'none')
    if isinstance(section, dict):
        check(phase, 'carried section is Mail Pro\'s own body (db_uuid, setup)',
              section.get('db_uuid') == Apps._db_uuid() and 'setup' in section,
              sorted(section))
    check(phase, 'no own heartbeat during the pairing',
          not calls_since(mark, OWN_HEARTBEAT))
    row = env['pan.apps.entitlement'].sudo().search([('code', '=', 'mail_pro')])
    check(phase, 'pan_apps stored the mail_pro entitlement',
          bool(row.entitlement_json), f'{row.status} {row.last_error}')
    link = License.current()
    link.invalidate_recordset()
    check(phase, 'carried() yes', License.carried())
    check(phase, 'carried answer on the license row (plan carried)',
          link.plan == 'carried' and link.is_entitled(),
          f'plan={link.plan} status={link.status} valid={link.valid_until}')
    check(phase, 'sync_allowed() still yes', License.sync_allowed())
    gate = License.inbox_gate()
    check(phase, 'Inbox gate open', gate.get('connected') is True, gate)

    # Mail Pro's own heartbeat stops.
    mark = len(calls())
    link.write({'last_check': False})
    License._cron_heartbeat()
    check(phase, 'own daily heartbeat not sent while carried',
          not calls_since(mark, OWN_HEARTBEAT), [c['path'] for c in calls()[mark:]])
    # The minute pushes go through pan_apps.
    mark = len(calls())
    link.write({'last_check': False, 'setup_reported': 'stale'})
    License._report_setup_if_changed()
    check(phase, 'setup push goes through pan_apps, not the own door',
          bool(calls_since(mark, APPS_HEARTBEAT)) and not calls_since(mark, OWN_HEARTBEAT),
          [c['path'] for c in calls()[mark:]])
    settings_rows(phase, env)
    send_one(phase, env)
    env.cr.commit()

    # Disconnecting pan_apps hands back to the own key.
    mark = len(calls())
    Apps.current().action_disconnect()
    link.invalidate_recordset()
    check(phase, 'after pan_apps disconnect: own heartbeat resumes',
          len(calls_since(mark, OWN_HEARTBEAT)) == 1 and link.plan == 'own'
          and License.sync_allowed(),
          f'plan={link.plan} {[c["path"] for c in calls()[mark:]]}')
    env.cr.rollback()


# ---------------------------------------------------------------------------
# Phase 4: the head code without pan_apps on the addons path, no -u.
# ---------------------------------------------------------------------------

def without_pan_apps(env):
    """What a database looks like with Mail Pro skipped from the graph:
    recorded for the runbook, not asserted."""
    phase = 'no-pan-apps'

    def info(text):
        print(f'REHEARSAL {phase} INFO {text}', flush=True)

    mp = env['ir.module.module'].search([('name', '=', 'pan_mail_pro')])
    info(f'pan_mail_pro state={mp.state} latest_version={mp.latest_version}')
    info(f'pan.mail.license in registry: {"pan.mail.license" in env.registry}')
    info(f'mail.mail._resolve_route present: '
         f'{hasattr(type(env["mail.mail"]), "_resolve_route")}')
    for model in ('res.users', 'res.config.settings', 'mail.compose.message',
                  'crm.lead', 'res.partner'):
        try:
            env[model].get_views([(False, 'form'), (False, 'list')])
            info(f'{model} views: render')
        except Exception as error:  # noqa: BLE001
            info(f'{model} views: {type(error).__name__}: {str(error)[:300]}')
    servers = env['ir.mail_server'].with_context(active_test=False).search([])
    info(f'ir.mail_server rows: {[(s.name, s.active) for s in servers]}')
    sent = []

    def fake_send(self, message, *args, **kwargs):
        sent.append((message['From'], kwargs.get('mail_server_id')))
        return '<fake@smtp>'

    sales = env['res.users'].search([('login', '=', 'sales@company.test')])
    mail = env['mail.mail'].sudo().create({
        'subject': 'Skipped graph', 'body_html': '<p>Hello</p>',
        'email_to': 'customer@example.com', 'author_id': sales.partner_id.id,
        'email_from': 'sales@company.test',
    })
    with patch.object(type(env['ir.mail_server']), 'send_email', fake_send):
        mail.send(raise_exception=False)
    info(f'a mail sent now: state={mail.state} reason={mail.failure_reason!r} '
         f'via Odoo SMTP={sent}')
    env.cr.rollback()


def run(name):
    try:
        globals()[name](env)  # noqa: F821 - odoo shell
    except Exception:  # noqa: BLE001
        check(name, 'phase ran without an exception', False, traceback.format_exc())
    print(f'REHEARSAL-DONE {name} {len(FAILURES)}', flush=True)
