"""Standard-library CLI for the proof Desk. Invoked by tools/pbqp.sh."""

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
VERIFY = 'https://github.com/login/device'
LIMIT = 1024 * 1024


class DeskError(Exception):
    pass


class ResponseError(DeskError):
    def __init__(self, status, code, message=None):
        self.status = status
        self.code = code
        super().__init__(f'Desk HTTP {status}: {message or code}')


def desk_url(value):
    """Normalize a service root (optionally already ending in /desk)."""
    if not value:
        raise DeskError('Set PBQP_DESK_URL to your Desk service URL.')
    try:
        if not re.fullmatch(r'[!-~]+', value) or any(c in value for c in '@?#\\%'):
            raise ValueError
        p = urlsplit(value)
        host = p.hostname or ''
        if not re.fullmatch(r'(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(?::[0-9]+)?', p.netloc):
            raise ValueError
        loopback = host == 'localhost'
        try:
            loopback = loopback or ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass  # DNS names other than localhost require TLS.
        if p.scheme != 'https' and not (p.scheme == 'http' and loopback):
            raise ValueError
        path = p.path.rstrip('/')
        if path and any(s in ('.', '..') or not re.fullmatch(r'[A-Za-z0-9._~-]+', s)
                        for s in path[1:].split('/')):
            raise ValueError
        authority = f'[{host}]' if ':' in host else host
        if p.port is not None and p.port != (443 if p.scheme == 'https' else 80):
            authority += f':{p.port}'
        return f'{p.scheme}://{authority}{path}' + ('' if path.endswith('/desk') else '/desk')
    except ValueError:
        raise DeskError('PBQP_DESK_URL needs HTTPS or loopback HTTP and a plain service path.') from None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _valid_token(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[A-Za-z0-9._~+/-]{1,1024}={0,2}', value))


def _save_private(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            os.fchmod(f.fileno(), 0o600)
            f.write(value.encode('ascii'))
            f.flush()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


class Desk:
    def __init__(self, url):
        self.url = desk_url(url)
        config = Path(os.environ.get('XDG_CONFIG_HOME', ''))
        if not config.is_absolute():
            config = Path.home() / '.config'
        key = hashlib.sha256(self.url.encode('ascii')).hexdigest()
        self.session = config / 'pbqp-desk' / (key + '.token')
        self.url_key = key
        # Loopback HTTP must reach the local service directly even with a configured proxy.
        handlers = [_NoRedirect()]
        if self.url.startswith('http:'):
            handlers.append(ProxyHandler({}))
        self.http = build_opener(*handlers)

    def save_token(self, token):
        if not _valid_token(token):
            raise DeskError('Invalid Desk session in login response.')
        _save_private(self.session, token)

    def lease_path(self, unit):
        return ROOT / '.pbqp-state' / 'leases' / self.url_key / unit

    def lease_id(self, value):
        if value in _catalog():
            try:
                value = self.lease_path(value).read_text(encoding='ascii')
            except FileNotFoundError:
                raise DeskError(f'No lease recorded for {value} on this Desk. Supply a lease ID.') from None
        if not _matches(r'[A-Za-z0-9_-]{1,128}', value):
            raise DeskError('Invalid lease ID.')
        return value

    def token(self):
        try:
            fd = os.open(self.session, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, 'rb') as f:
            info = os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid()):
                raise DeskError('Desk session must be an owner-only regular file (0600).')
            raw = f.read(1027)
        if not raw.isascii() or not _valid_token(raw.decode('ascii')):
            raise DeskError('Invalid stored Desk session. Run tools/pbqp.sh login.')
        return raw.decode('ascii')

    def request(self, route, *, query=None, body=None, auth=True):
        url = self.url + '/' + route
        if query:
            url += '?' + urlencode(query)
        req = Request(url, headers={'Accept': 'application/json'},
                      data=None if body is None else json.dumps(body).encode('utf-8'))
        if body is not None:
            req.add_header('Content-Type', 'application/json')
        if auth:
            token = self.token()
            if token is None:
                raise DeskError('Run tools/pbqp.sh login for this Desk first.')
            req.add_unredirected_header('Authorization', 'Bearer ' + token)
        try:
            try:
                response = self.http.open(req, timeout=20)
            except HTTPError as exc:
                response = exc
            with response:
                status = response.status
                if 300 <= status < 400:
                    raise DeskError('Desk redirect refused. Check PBQP_DESK_URL.')
                raw = response.read(LIMIT + 1)
        except (OSError, URLError, HTTPException, ValueError) as exc:
            raise DeskError('Cannot read the configured Desk response.') from exc
        if len(raw) > LIMIT:
            raise DeskError('Desk response too large.')
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise DeskError(f'Invalid JSON from Desk (HTTP {status}).') from exc
        if not 200 <= status < 300 or (isinstance(data, dict) and data.get('error')):
            code = (data.get('code') or data.get('error')) if isinstance(data, dict) else None
            if not _matches(r'[a-z0-9_]{1,64}', code):
                message = json.dumps(code[:200], ensure_ascii=True) if isinstance(code, str) else None
                raise ResponseError(status, 'request_failed', message)
            raise ResponseError(status, code)
        return data


def _matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def login(desk):
    start = desk.request('login/start', body={}, auth=False)
    if not (isinstance(start, dict) and start.get('verification_uri') == VERIFY
            and _matches(r'[A-Za-z0-9-]{1,64}', start.get('user_code'))
            and _valid_token(start.get('device_code'))
            and type(start.get('interval')) is int and 0 < start['interval'] <= 86400
            and type(start.get('expires_in')) is int and 0 < start['expires_in'] <= 86400):
        raise DeskError('Invalid device authorization response.')
    print(f'Open {VERIFY} and enter {start["user_code"]}.', flush=True)
    deadline = time.monotonic() + start['expires_in']
    interval = start['interval']
    while True:
        time.sleep(min(interval, max(0, deadline - time.monotonic())))
        if time.monotonic() >= deadline:
            break
        try:
            result = desk.request('login/finish', body={'device_code': start['device_code']}, auth=False)
        except ResponseError as exc:
            if exc.code == 'slow_down':
                interval += 5
            elif exc.code != 'authorization_pending':
                raise
            continue
        if not isinstance(result, dict) or not _matches(r'[A-Za-z0-9_-]{1,100}', result.get('login')):
            raise DeskError('Invalid Desk login response.')
        desk.save_token(result.get('token'))
        print(f'Signed in to {desk.url} as {result["login"]}.')
        return
    raise DeskError('Device code expired. Run tools/pbqp.sh login again.')


def _catalog():
    with (ROOT / 'units' / 'season-1.json').open(encoding='utf-8') as f:
        return {unit['id']: unit for unit in json.load(f)['units']}


def _mode(unit, requested):
    if requested == 'reduce' and not unit.get('reductions'):
        raise DeskError('This unit does not accept reductions.')
    if requested == 'refute' and not (unit.get('refutation') or unit['kind'] == 'refute'):
        raise DeskError('This unit has no posted refutation.')
    return requested or ('refute' if unit['kind'] == 'refute' else 'check')


def take(desk, args):
    catalog = _catalog()
    if args.unit:
        if args.unit not in catalog:
            raise DeskError('Requested unit is missing from the local catalog.')
        _mode(catalog[args.unit], args.mode)
    query = {key: getattr(args, key) for key in ('model', 'level', 'program', 'unit') if getattr(args, key)}
    if args.another:
        query['another'] = 1
    result = desk.request('next', query=query)
    if not isinstance(result, dict) or 'gap' not in result:
        raise DeskError('Invalid assignment response.')
    gap, lease = result['gap'], result.get('lease')
    if gap is None and lease is None:
        retry = result.get('retry_after_s')
        message = 'No matching unit available.'
        if type(retry) is int and retry >= 0:
            message += f' Retry after {retry} s.'
        if args.unit:
            raise DeskError(message)
        print(message)
        return
    if not isinstance(lease, dict) or not _matches(r'[A-Za-z0-9_-]{1,128}', lease.get('id')):
        raise DeskError('Invalid assignment lease.')
    lid = lease['id']
    if lease.get('live', True) is not True or lease.get('withdrawn', False) is not False:
        raise DeskError(f'Lease {lid} is inactive or withdrawn.')
    uid = gap.get('id') if isinstance(gap, dict) else None
    unit = catalog.get(uid) if isinstance(uid, str) else None
    if not unit or lease.get('unit_id') != uid or (args.unit and args.unit != uid):
        raise DeskError(f'Lease {lid} does not match the requested or locally known unit.')
    # The Desk may mark a catalog unit as public practice. All proof inputs must match exactly.
    expected = unit.copy()
    if 'practice_only' not in expected and type(gap.get('practice_only')) is bool:
        expected['practice_only'] = gap['practice_only']
    if json.dumps(gap, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise DeskError(f'Local catalog differs from Desk unit {uid} (lease {lid}).')
    price, expiry = lease.get('price'), lease.get('expires_at')
    if not (type(price) in (int, float) and 0 <= price < float('inf')
            and (type(expiry) in (int, float) and 0 < expiry < float('inf')
                 or _matches(r'[0-9TZ:+. -]{1,64}', expiry))):
        raise DeskError(f'Invalid terms for lease {lid}.')
    mode = _mode(unit, args.mode)
    command = [str(ROOT / 'tools' / 'pbqp.sh'), '__skeleton', unit['id']]
    if mode != 'check':
        command.append('--' + mode)
    if gap.get('practice_only') is True:
        if price != 0:
            raise DeskError(f'Practice unit {uid} has a nonzero price on lease {lid}.')
        print('Public practice unit (zero points).')
    print(f'Lease {lid} for {uid}, price {price}, expires {expiry}.', flush=True)
    _save_private(desk.lease_path(uid), lid)
    subprocess.run(command, check=True)
    print(f'Include this line in the PR body:\nLease: {lid}')
    verb = {'check': 'Prove', 'reduce': 'Reduce', 'refute': 'Refute'}[mode]
    print('After checking and pushing your branch, run:')
    print(shlex.join(['gh', 'pr', 'create', '--repo', 'xi-zhao/pequalbqp-proofs', '--base', 'main',
                      '--title', f'{verb} {uid}', '--body', f'Lease: {lid}']))


def main(argv=None):
    parser = argparse.ArgumentParser(prog='tools/pbqp.sh')
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('login')
    sub.add_parser('leaderboard')
    for name in ('lease', 'beat', 'release'):
        p = sub.add_parser(name)
        p.add_argument('lease')
        if name == 'release':
            p.add_argument('reason')
    for name in ('next', 'take'):
        p = sub.add_parser(name)
        if name == 'next':
            p.add_argument('--unit', default='')
        else:
            p.add_argument('unit')
        p.add_argument('--another', action='store_true')
        p.add_argument('--model', default=os.environ.get('PBQP_MODEL', ''))
        p.add_argument('--level', default='')
        p.add_argument('--program', default='')
        modes = p.add_mutually_exclusive_group()
        for mode in ('refute', 'reduce'):
            modes.add_argument('--' + mode, dest='mode', action='store_const', const=mode)
    args = parser.parse_args(argv)
    desk = Desk(os.environ.get('PBQP_DESK_URL'))
    if args.cmd == 'login':
        login(desk)
    elif args.cmd in ('next', 'take'):
        take(desk, args)
    else:
        if args.cmd == 'leaderboard':
            result = desk.request('leaderboard', auth=False)
        elif args.cmd == 'lease':
            result = desk.request('lease', query={'id': desk.lease_id(args.lease)})
        else:
            body = {'lease': desk.lease_id(args.lease)}
            if args.cmd == 'release':
                body['reason'] = args.reason
            result = desk.request(args.cmd, body=body)
        print(json.dumps(result, indent=2, ensure_ascii=True))


if __name__ == '__main__':
    try:
        main()
    except (DeskError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
