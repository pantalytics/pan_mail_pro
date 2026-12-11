"""A stand-in for the Pantalytics platform, for tools/ci_pan_apps_migration.sh.

Answers the calls Mail Pro (its own pairing and heartbeat, up to 19.0.54) and
pan_apps (its pairing and the heartbeat that carries `mail_pro`) make, signs
every entitlement with a key of its own, and appends each call it received to
a JSON-lines log the rehearsal reads back. The shapes are the platform's own
(odoo-mcp-pro-admin `apps/entitlement.py`, `apps/pan_apps.py`,
`apps/pan_apps_carried.py`); the logic behind them is not.

    python3 platform_stub.py keygen            # prints the public key
    python3 platform_stub.py serve PORT LOG    # PAN_STUB_PRIVATE_KEY in env

Runs inside the Odoo container (stdlib + cryptography), on 127.0.0.1: both
modules accept a plain-http stand-in only on a local address.
"""
import base64
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

MAIL_PRO_KEY = 'mp_rehearsal_mail_pro_own_key'
PAN_APPS_KEY = 'mp_rehearsal_pan_apps_key'


def _iso(value):
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _private_key():
    raw = base64.b64decode(os.environ['PAN_STUB_PRIVATE_KEY'])
    return Ed25519PrivateKey.from_private_bytes(raw)


def _sign(payload):
    data = json.dumps(payload, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False).encode('utf-8')
    return base64.b64encode(_private_key().sign(data)).decode()


def mail_pro_entitlement(db_uuid, plan):
    """apps/entitlement.py's build_entitlement, with a plan that says which
    door the answer came through (`own` or `carried`)."""
    now = datetime.now(timezone.utc)
    return {
        'version': 1, 'installation_id': 1, 'db_uuid': db_uuid,
        'status': 'active', 'plan': plan, 'daily_send_limit': 1000,
        'mails_included': 0, 'mails_used_month': 0, 'card': True,
        'issued_at': _iso(now), 'valid_until': _iso(now + timedelta(days=7)),
        'latest_version': '', 'message': '', 'improve': False,
        'improve_host': '', 'improve_token': '', 'replay_sample': 0.0,
        'staging': False, 'workspace_name': 'Rehearsal Workspace',
    }


def pan_apps_entitlement(db_uuid):
    now = datetime.now(timezone.utc)
    return {
        'version': 1, 'app': 'pan_apps', 'installation_id': 2,
        'db_uuid': db_uuid, 'status': 'active', 'staging': False,
        'issued_at': _iso(now), 'valid_until': _iso(now + timedelta(days=7)),
    }


class Handler(BaseHTTPRequestHandler):
    log_path = None

    def log_message(self, *args):  # quiet: the JSON log is the record
        pass

    def _answer(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.do_POST()

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length) if length else b''
        try:
            body = json.loads(raw or b'{}')
        except ValueError:
            body = {}
        auth = self.headers.get('Authorization') or ''
        with open(self.log_path, 'a') as log:
            log.write(json.dumps({'path': self.path, 'auth': auth, 'body': body}) + '\n')
        path = self.path.split('?')[0]
        db_uuid = body.get('db_uuid', '') if isinstance(body, dict) else ''

        # Mail Pro's own pairing and heartbeat (19.0.54 and before).
        if path == '/api/v1/link/start':
            return self._answer(200, {
                'status': 'started', 'user_code': 'REHE-0054',
                'device_token': 'dt-mail-pro', 'verify_url': 'http://127.0.0.1/approve',
                'verify_url_complete': 'http://127.0.0.1/approve?code=REHE-0054',
                'expires_at': _iso(datetime.now(timezone.utc) + timedelta(minutes=15)),
            })
        if path == '/api/v1/link/poll':
            return self._answer(200, {'status': 'linked', 'key': MAIL_PRO_KEY,
                                      'account_email': 'rehearsal@example.com'})
        if path == '/api/v1/license/heartbeat':
            if auth != f'Bearer {MAIL_PRO_KEY}':
                return self._answer(401, {'status': 'invalid'})
            payload = mail_pro_entitlement(db_uuid, 'own')
            return self._answer(200, {'entitlement': payload, 'signature': _sign(payload)})

        # pan_apps' pairing and heartbeat.
        if path == '/api/v1/apps/link/start':
            return self._answer(200, {
                'status': 'started', 'user_code': 'REHE-APPS',
                'device_token': 'dt-pan-apps', 'verify_url': 'http://127.0.0.1/approve',
                'verify_url_complete': 'http://127.0.0.1/approve?code=REHE-APPS',
            })
        if path == '/api/v1/apps/link/poll':
            return self._answer(200, {'status': 'linked', 'key': PAN_APPS_KEY})
        if path == '/api/v1/apps/heartbeat':
            if auth != f'Bearer {PAN_APPS_KEY}':
                return self._answer(401, {'status': 'invalid'})
            payload = pan_apps_entitlement(db_uuid)
            answer = {'entitlement': payload, 'signature': _sign(payload)}
            apps = {}
            for code, section in (body.get('apps') or {}).items():
                if code != 'mail_pro':
                    apps[code] = {'status': 'unknown_app'}
                    continue
                # The carried body is Mail Pro's own, db_uuid included.
                carried = mail_pro_entitlement(section.get('db_uuid', ''), 'carried')
                apps[code] = {'entitlement': carried, 'signature': _sign(carried)}
            if apps:
                answer['apps'] = apps
            return self._answer(200, answer)

        # The store's state, catalog and the rest: nothing to say.
        return self._answer(200, {})


def main():
    if sys.argv[1] == 'keygen':
        key = Ed25519PrivateKey.generate()
        private = key.private_bytes(serialization.Encoding.Raw,
                                    serialization.PrivateFormat.Raw,
                                    serialization.NoEncryption())
        public = key.public_key().public_bytes(serialization.Encoding.Raw,
                                               serialization.PublicFormat.Raw)
        print(base64.b64encode(private).decode(), base64.b64encode(public).decode())
        return
    port, Handler.log_path = int(sys.argv[2]), sys.argv[3]
    ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()


if __name__ == '__main__':
    main()
