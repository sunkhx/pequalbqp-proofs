"""GitHub device authorization and SQLite-backed, opaque Desk sessions.

Supply the Desk's dedicated, device-flow-enabled OAuth app client ID on the
server. `now` is Unix time in seconds. The caller owns the SQLite transaction.
"""

import hashlib
import json
import re
import secrets
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

_DEVICE = 'https://github.com/login/device/code'
_EXCHANGE = 'https://github.com/login/oauth/access_token'
_USER = 'https://api.github.com/user'
_VERIFICATION_URI = 'https://github.com/login/device'
SESSION_TTL = 30 * 24 * 60 * 60
_LIMIT = 64 * 1024


class AuthError(Exception):
    def __init__(self, status, code):
        self.status = status
        self.code = code
        super().__init__(code)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _github(url, *, form=None, bearer=None):
    headers = {'Accept': 'application/json', 'User-Agent': 'Proof-Desk'}
    body = None if form is None else urlencode(form).encode('ascii')
    req = Request(url, data=body, headers=headers)
    if bearer is not None:
        req.add_unredirected_header('Authorization', 'Bearer ' + bearer)
    try:
        try:
            response = build_opener(_NoRedirect()).open(req, timeout=15)
        except HTTPError as exc:
            response = exc
        with response:
            status = response.status
            if 300 <= status < 400:
                raise AuthError(502, 'github_redirect')
            raw = response.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise AuthError(502, 'invalid_github_response')
        data = json.loads(raw)
    except (OSError, URLError, HTTPException) as exc:
        raise AuthError(502, 'github_unavailable') from exc
    except (ValueError, RecursionError) as exc:
        raise AuthError(502, 'invalid_github_response') from exc
    if not isinstance(data, dict):
        raise AuthError(502, 'invalid_github_response')
    code = data.get('error')
    if isinstance(code, str) and re.fullmatch(r'[a-z_]{1,64}', code):
        statuses = {'authorization_pending': 428, 'slow_down': 429,
                    'expired_token': 410, 'token_expired': 410, 'access_denied': 403,
                    'incorrect_device_code': 400, 'device_flow_disabled': 503,
                    'incorrect_client_credentials': 503, 'bad_verification_code': 400}
        raise AuthError(statuses.get(code, 502), code)
    if 'error' in data or not 200 <= status < 300:
        raise AuthError(502, 'github_request_failed')
    return data


def _opaque(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[A-Za-z0-9._~+/=-]{1,1024}', value))


def _positive(value):
    return type(value) is int and value > 0


def start(client_id):
    if not _opaque(client_id):
        raise AuthError(503, 'invalid_client_id')
    data = _github(_DEVICE, form={'client_id': client_id})
    if not (_opaque(data.get('device_code')) and _opaque(data.get('user_code'))
            and data.get('verification_uri') == _VERIFICATION_URI
            and _positive(data.get('expires_in')) and _positive(data.get('interval'))):
        raise AuthError(502, 'invalid_github_response')
    return {k: data[k] for k in ('device_code', 'user_code', 'verification_uri', 'expires_in', 'interval')}


def _identity(data):
    if not (isinstance(data, dict) and _positive(data.get('id')) and data['id'] < 2**63
            and isinstance(data.get('login'), str)
            and re.fullmatch(r'[A-Za-z0-9_-]{1,100}', data['login'])):
        raise AuthError(502, 'invalid_github_identity')
    return {'id': data['id'], 'login': data['login']}


def finish(client_id, device_code):
    if not _opaque(client_id):
        raise AuthError(503, 'invalid_client_id')
    if not _opaque(device_code):
        raise AuthError(400, 'incorrect_device_code')
    exchange = _github(_EXCHANGE, form={'client_id': client_id, 'device_code': device_code,
                                        'grant_type': 'urn:ietf:params:oauth:grant-type:device_code'})
    token = exchange.pop('access_token', None)
    if not _opaque(token) or str(exchange.get('token_type', '')).lower() != 'bearer' or exchange.get('scope'):
        raise AuthError(502, 'invalid_github_token')
    return _identity(_github(_USER, bearer=token))


def _sessions(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS desk_auth_sessions (
        token_hash BLOB PRIMARY KEY NOT NULL, github_id INTEGER NOT NULL,
        login TEXT NOT NULL, expires_at INTEGER NOT NULL)''')


def _digest(token):
    return hashlib.sha256(token.encode('ascii')).digest()


def mint(conn, identity, now):
    actor = _identity(identity)
    _sessions(conn)
    token = secrets.token_urlsafe(32)
    conn.execute('DELETE FROM desk_auth_sessions WHERE expires_at <= ?', (now,))
    conn.execute('INSERT INTO desk_auth_sessions (token_hash, github_id, login, expires_at) VALUES (?, ?, ?, ?)',
                 (_digest(token), actor['id'], actor['login'], now + SESSION_TTL))
    return token


def identify(conn, token, now):
    if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        raise AuthError(401, 'invalid_session')
    _sessions(conn)
    row = conn.execute('SELECT github_id, login FROM desk_auth_sessions WHERE token_hash = ? AND expires_at > ?',
                       (_digest(token), now)).fetchone()
    if row is None:
        raise AuthError(401, 'invalid_session')
    return {'id': row[0], 'login': row[1]}
