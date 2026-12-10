"""Standard-library CLI for the proof Desk. Invoked by tools/pbqp.sh."""

import argparse
import fcntl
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
sys.path.insert(0, str(ROOT))  # The CLI runs under python -I.
from desk import base_refresh, quantum_claim, frozen  # noqa: E402

VERIFY = 'https://github.com/login/device'
LIMIT = 1024 * 1024
OUTSIDE = Path('lean/PEqualBQP/Outside')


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
            f.write(value.encode('utf-8'))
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

    def assignment(self, unit):
        try:
            raw = self.lease_path(unit).read_text(encoding='ascii')
        except FileNotFoundError:
            raise DeskError(f'No lease recorded for {unit} on this Desk. Supply a lease ID.') from None
        if _matches(r'[A-Za-z0-9_-]{1,128}', raw):  # Pre-target clients stored just the ID.
            return {'id': raw}
        try:
            record = json.loads(raw)
        except ValueError:
            record = None
        if not isinstance(record, dict) or not _matches(r'[A-Za-z0-9_-]{1,128}', record.get('id')):
            raise DeskError('Invalid saved Desk assignment.')
        return record

    def lease_id(self, value):
        if frozen.CHILD.fullmatch(value) or value in _catalog():
            value = self.assignment(value)['id']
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
        req = Request(url, headers={'Accept': 'application/json', 'User-Agent': 'PEqualBQP-CLI/1'},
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
        return result['login']
    raise DeskError('Device code expired. Run tools/pbqp.sh login again.')


def _catalog():
    with (ROOT / 'units' / 'season-1.json').open(encoding='utf-8') as f:
        return {unit['id']: unit for unit in json.load(f)['units']}


def validated_base_unit(uid, units, root, desk=None, row=None, revision=None):
    if not frozen.CHILD.fullmatch(uid):
        return units.get(uid)
    if row is None:
        row = desk.request('row', query={'gap': uid}, auth=False)
    try:
        unit, _ = frozen.validated_base_unit(row, uid, root, units, revision)
    except (KeyError, ValueError, TypeError) as exc:
        raise DeskError(f'Cannot verify frozen child {uid}: {exc}') from exc
    return dict(unit, origins=row['origins'])


def _supports(unit, mode):
    if mode == 'reduce':
        return unit.get('reductions') is True
    if mode == 'refute':
        return bool(unit.get('refutation')) or unit['kind'] == 'refute'
    return mode == 'check' and (unit['kind'] == 'prove' or unit['kind'] in quantum_claim.TYPED)


def _mode(unit, requested):
    mode = requested or ('refute' if unit['kind'] == 'refute' else 'check')
    if not _supports(unit, mode):
        raise DeskError(f"Unit {unit['id']} does not support the requested mode.")
    return mode


def _kernel_mode(unit, mode):
    # Standalone refutations publish their negation. Optional twins publish the positive goal.
    return 'check' if unit['kind'] == 'refute' and mode == 'refute' else mode


def _saved_slot(meta, slug):
    slot = meta.get('reduction_slot')
    if slot is None and meta.get('mode') == 'reduce':
        # Older clients saved the selected file but no separate slot number.
        match = re.fullmatch(re.escape(str(OUTSIDE / f'R_{slug}_')) + r'([1-9][0-9]{0,2})\.lean',
                             str(meta.get('file')))
        if not match:
            raise DeskError('Invalid saved reduction file.')
        slot = int(match[1])
    if slot is not None and (type(slot) is not int or not 1 <= slot <= 999):
        raise DeskError('Invalid saved reduction slot.')
    return slot


def _write_skeleton(proof, unit, mode, module, claim=None):
    goal = unit['statement']
    if claim is not None:
        goal = quantum_claim.goal(unit, claim)
        proof.write(f'{quantum_claim.HEADER}{claim}\n')
    imports = ['Mathlib.Tactic.FinCases', 'Mathlib.Tactic.Ring', 'Mathlib.Tactic.NormNum']
    for imp in imports + (unit.get('imports') or ['PEqualBQP.Defs']):
        proof.write(f'import {imp}\n')
    proof.write('\n')
    if mode == 'reduce':
        goal = f'Prop1 → Prop2 → ({goal})'
    else:
        proof.write(f'namespace {module}\n\nend {module}\n\n')
        if _kernel_mode(unit, mode) == 'refute':
            goal = f'¬ ({goal})'
    proof.write(f'theorem {module} : ({goal}) := by\n  sorry\n')


def _proof_file(unit, mode, slot, checking, claim):
    slug = unit['id'][2:].replace('-', '_')
    new_slot = mode == 'reduce' and slot is None
    if checking and new_slot:
        raise DeskError(f"No saved reduction. Run tools/pbqp.sh take {unit['id']} --reduce first.")
    for number in range(1, 1000) if new_slot else (slot,):
        stem = f'R_{slug}_{number}' if mode == 'reduce' else f'L_{slug}'
        rel = OUTSIDE / (stem + '.lean')
        path = ROOT / rel
        module = 'PEqualBQP.Outside.' + stem
        status = 'existing file kept'
        if not checking:
            if unit['kind'] in quantum_claim.TYPED and claim is None and not os.path.lexists(path):
                return rel, module, number, 'awaiting claim'
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                proof = path.open('x', encoding='utf-8', newline='\n')
            except FileExistsError:
                if new_slot:
                    continue
            else:
                with proof:
                    _write_skeleton(proof, unit, mode, module, claim)
                status = 'skeleton written'
        if path.is_symlink() or not path.is_file():
            raise DeskError(f'Expected a regular proof file at {rel}.')
        if claim is not None and status == 'existing file kept':
            if quantum_claim.proof_goal(unit, path.read_bytes()) != quantum_claim.goal(unit, claim):
                raise DeskError(f'Existing {rel} declares a different claim. Edit it to change the claim.')
        return rel, module, number, status
    raise DeskError(f"All 999 reduction numbers for {unit['id']} are in use locally.")


def _draft_file(unit, rel, *, tidy):
    path = ROOT / rel
    if not path.resolve().is_relative_to(ROOT.resolve()) or path.stat().st_size > 512 * 1024:
        raise DeskError('Expected a proof in this clone of at most 512 KiB.')
    data = path.read_bytes()
    quantum_claim.proof_goal(unit, data)  # An invalid or duplicate claim cannot be erased by tidy.
    guard = [sys.executable, '-I', ROOT / 'tools/file-guard.py']
    if tidy:
        cleaned = subprocess.check_output([*guard, '--tidy', path], input=data)
        if cleaned != data:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                tmp = Path(f.name)
                try:
                    os.fchmod(f.fileno(), path.stat().st_mode & 0o777)
                    f.write(cleaned)
                    f.flush()
                    if path.is_symlink() or path.read_bytes() != data:
                        raise DeskError('Proof changed during tidy; no edit applied.')
                    os.replace(tmp, path)
                finally:
                    tmp.unlink(missing_ok=True)
        print(f'{rel}: ' + ('comments removed' if cleaned != data else 'unchanged'))
        return
    subprocess.run([*guard, '--draft', path, *(unit.get('imports') or ['PEqualBQP.Defs'])],
                   input=data, check=True)
    # No lake build, output module, verifier receipt, or .checked.json. Elaborate
    # exactly the bytes that passed the draft guard using the existing imports.
    env = {k: v for k, v in os.environ.items() if not k.startswith(('LAKE_', 'LEAN_')) and k != 'ELAN_TOOLCHAIN'}
    subprocess.run([ROOT / 'tools/bin/lake', 'env', 'lean', '--stdin'], cwd=ROOT / 'lean',
                   env=env | {'LAKE_ARTIFACT_CACHE': 'false', 'GIT_ALLOW_PROTOCOL': ''},
                   input=data, check=True, timeout=1800)
    if path.read_bytes() != data:
        raise DeskError('Proof changed while elaborating the draft.')
    print('Draft elaborated only. No proof recorded; run check without --allow-sorry before claiming or submitting.')


def local_file(unit, requested, *, checking=False, claim=None, preview=None):
    uid = unit['id']
    state = ROOT / '.pbqp-state'
    state.mkdir(mode=0o700, exist_ok=True)
    meta_path = state / (uid + '.json')
    stmt_path = state / (uid + '.stmt')
    # Serialize selection and state publication across simultaneous takes of the same unit.
    with (state / (uid + '.lock')).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            meta = {}
        except ValueError as exc:
            raise DeskError(f'Invalid local state for {uid}.') from exc
        if not isinstance(meta, dict):
            raise DeskError(f'Invalid local state for {uid}.')
        mode = _mode(unit, requested or (meta.get('mode') if checking else None))
        slot = _saved_slot(meta, uid[2:].replace('-', '_'))
        if claim is not None:
            quantum_claim.goal(unit, claim)  # Refuse before creating a proof or replacing metadata.
        rel, module, slot, status = _proof_file(unit, mode, slot, checking, claim)
        if preview:
            return _draft_file(unit, rel, tidy=preview == 'tidy')
        _save_private(stmt_path, unit['statement'])
        _save_private(meta_path, json.dumps({'unit': unit, 'file': str(rel), 'module': module, 'mode': mode,
                                             'statement_file': str(stmt_path), 'reduction_slot': slot}, indent=2))

    if checking:
        data = (ROOT / rel).read_bytes()
        proof_hash = hashlib.sha256(data).hexdigest()
        goal = quantum_claim.proof_goal(unit, data)
        print('==> [1/2] Plain-file guard (tools/file-guard.py)', flush=True)
        subprocess.run([sys.executable, '-I', ROOT / 'tools/file-guard.py', ROOT / rel,
                        *(unit.get('imports') or ['PEqualBQP.Defs'])], check=True)
        kernel_mode = _kernel_mode(unit, mode)
        print(f'==> [2/2] Authoritative Lean 4 kernel checker (tools/check-lean.mjs {kernel_mode})', flush=True)
        if unit['kind'] in quantum_claim.TYPED:
            with tempfile.NamedTemporaryFile() as kernel_statement:
                kernel_statement.write(goal.encode('utf-8'))
                kernel_statement.flush()
                subprocess.run(['node', ROOT / 'tools/check-lean.mjs', ROOT / rel, kernel_statement.name, kernel_mode], check=True)
        else:
            subprocess.run(['node', ROOT / 'tools/check-lean.mjs', ROOT / rel, stmt_path, kernel_mode], check=True)
        if (hashlib.sha256((ROOT / rel).read_bytes()).hexdigest() != proof_hash
                or stmt_path.read_bytes() != unit['statement'].encode()):
            raise DeskError('Proof or statement changed during the check. Run check again.')
        _save_private(state / (uid + '.checked.json'), json.dumps(dict(file=str(rel), mode=mode,
                      statement=unit['statement'], sha256=proof_hash)))
        return
    print(f"UNIT      {uid} ({unit['program']} · {unit['level']} · {mode})")
    print(f'FILE      {rel} ({status})')
    print(f"STATEMENT {unit['statement']}")
    for key in ('context', 'sketch'):
        if unit.get(key):
            print(f'{key.upper():9} {unit[key]}')
    if status == 'awaiting claim':
        if unit['kind'] == 'value':
            print(f'NEXT      tools/pbqp.sh value {uid} K')
        else:
            print(f'NEXT      tools/pbqp.sh search {uid} found CODE | tools/pbqp.sh search {uid} exhausted')
        return str(rel)
    flag = '' if mode == 'check' else ' --' + mode
    print(f'NEXT      Edit {rel}, then run: tools/pbqp.sh check {uid}{flag}')
    return str(rel)


def _valid_repo(repo):
    owner = r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?'
    return _matches(owner + r'/[A-Za-z0-9._-]{1,100}', repo) and repo.split('/')[1] not in ('.', '..')


def _valid_branch(branch):
    return (_matches(r'[A-Za-z0-9_][A-Za-z0-9._/-]{0,254}', branch) and branch != 'HEAD'
            and not branch.startswith('refs/') and not re.fullmatch(r'[a-fA-F0-9]{40}', branch)
            and '..' not in branch and not branch.endswith('.')
            and all(p and not p.startswith('.') and not p.endswith('.lock') for p in branch.split('/')))


def _pr_target(result):
    repo, branch = result.get('repo'), result.get('base_branch')
    if not _valid_repo(repo) or not _valid_branch(branch):
        raise DeskError('Invalid Desk PR target (repo or base_branch).')
    return repo, branch


def _kind_matches(unit, kind):
    return unit.get('reductions') is True if kind == 'cut' else not kind or unit['kind'] == kind


def take(desk, args, catalog, *, target=None):
    query = {key: getattr(args, key) for key in ('model', 'level', 'program', 'unit', 'mode', 'kind') if getattr(args, key, None)}
    finished_file = None
    if getattr(args, 'proof_of', None):
        uid = query.pop('unit')
        unit = target or catalog[uid]
        try:
            meta = json.loads((ROOT / '.pbqp-state' / (uid + '.json')).read_bytes())
        except (FileNotFoundError, ValueError):
            meta = None
        if not isinstance(meta, dict) or meta.get('unit') != unit:
            raise DeskError(f'Run check {uid} for the current unit before --proof-of.')
        record = dict(id=None, unit=uid, statement=unit['statement'], mode=meta.get('mode'), file=meta.get('file'))
        _, finished_file = _checked_proof(unit, record, _mode(unit, args.mode), None)
        query.update(gap=uid, have='proof')
    if getattr(args, 'hard', False):
        query['hard'] = 1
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
    unit = validated_base_unit(uid, catalog, ROOT, row=gap) if isinstance(uid, str) else None
    if (not unit or lease.get('unit_id') != uid or (args.unit and args.unit != uid)
            or not _kind_matches(unit, getattr(args, 'kind', None))
            or (args.program and args.program != unit['program']) or (args.level and args.level != unit['level'])):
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
    if any('mode' in record and record['mode'] != mode for record in (result, lease)):
        raise DeskError(f'Lease {lid} does not match the requested mode.')
    repo, base_branch = _pr_target(result)
    if gap.get('practice_only') is True:
        if price != 0:
            raise DeskError(f'Practice unit {uid} has a nonzero price on lease {lid}.')
        print('Public practice unit (zero points).')
    print(f'Lease {lid} for {uid}, price {price}, expires {expiry}.', flush=True)
    if result.get('handbacks'):
        print('Previous handbacks:', json.dumps(result['handbacks'], ensure_ascii=True, sort_keys=True))
    rel = finished_file or local_file(unit, mode)
    _save_private(desk.lease_path(uid), json.dumps(dict(id=lid, unit=uid, mode=mode, file=rel,
                                                       statement=unit['statement'], repo=repo, base_branch=base_branch)))
    print(f'Include this line in the PR body:\nLease: {lid}')
    verb = {'check': 'Prove', 'reduce': 'Reduce', 'refute': 'Refute'}[mode]
    print('After checking and pushing your branch, run:')
    print(shlex.join(['gh', 'pr', 'create', '--repo', repo, '--base', base_branch,
                      '--title', f'{verb} {uid}', '--body', f'Lease: {lid}']))


def _git(*args):
    return subprocess.check_output(['git', '-C', ROOT, *args])


def _github_token():
    for var in ('GH_TOKEN', 'GITHUB_TOKEN'):
        val = os.environ.get(var, '').strip()
        if val:
            return val
    return subprocess.check_output(
        ['gh', 'auth', 'token', '--hostname', 'github.com'],
        text=True,
    ).strip()


def _parse_next_link(header):
    if not header:
        return None
    for part in header.split(','):
        m = re.match(r'\s*<([^>]+)>\s*;\s*rel="next"\s*', part)
        if m:
            url = m.group(1)
            if urlsplit(url).scheme == 'https' and urlsplit(url).netloc == 'api.github.com':
                return url
    return None


def _github_urllib(endpoint, args, body=None):
    headers = {
        'Accept': 'application/vnd.github+json',
        'User-Agent': 'pbqp-desk-client/1',
        'Authorization': f'Bearer {_github_token()}',
    }
    paginate = False
    slurp = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--paginate':
            paginate = True
        elif a == '--slurp':
            slurp = True
        elif a in ('-H', '--header') and i + 1 < len(args):
            i += 1
            k, _, v = args[i].partition(':')
            if k.strip():
                headers[k.strip()] = v.strip()
        i += 1

    data = None
    method = 'GET'
    if body is not None:
        method = 'POST'
        data = json.dumps(body).encode('utf-8')
        headers['Content-Type'] = 'application/json'

    opener = build_opener(_NoAuthRedirect())
    url = endpoint if endpoint.startswith('https://api.github.com/') else f"https://api.github.com/{endpoint.lstrip('/')}"
    pages = []
    while url:
        req = Request(url, data=data, headers=headers, method=method)
        with opener.open(req, timeout=30) as resp:
            raw = resp.read().decode('utf-8')
            parsed = json.loads(raw) if raw else None
            if not paginate:
                return parsed
            pages.append(parsed)
            url = _parse_next_link(resp.headers.get('Link'))
            data = None
            method = 'GET'
    if slurp:
        return pages
    flat = []
    for p in pages:
        if isinstance(p, list):
            flat.extend(p)
        elif p is not None:
            flat.append(p)
    return flat


class _NoAuthRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and urlsplit(newurl).netloc != urlsplit(req.full_url).netloc:
            new_req.remove_header('Authorization')
        return new_req


def _github(endpoint, *args, body=None):
    command = ['gh', 'api', '--hostname', 'github.com', *args, endpoint]
    if body is not None:
        command.extend(['--method', 'POST', '--input', '-'])
    payload = json.dumps(body).encode() if body is not None else None
    try:
        proc = subprocess.run(command, input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        return _github_urllib(endpoint, args, body=body)
    if proc.returncode == 0:
        return json.loads(proc.stdout)
    err_text = proc.stderr.decode('utf-8', errors='replace')
    low = err_text.lower()
    if any(tok in low for tok in ('x509:', 'tls:', 'certificate is not trusted', 'unknown authority')):
        return _github_urllib(endpoint, args, body=body)
    sys.stderr.write(err_text)
    raise subprocess.CalledProcessError(proc.returncode, command, output=proc.stdout, stderr=proc.stderr)


def _tracked_head():
    ref = _git('symbolic-ref', '--quiet', 'HEAD').decode().strip()
    tracking = _git('for-each-ref', '--format=%(upstream:remotename)%00%(upstream:remoteref)', ref)
    remote, _, remote_ref = tracking.decode().rstrip('\n').partition('\0')
    branch = remote_ref.removeprefix('refs/heads/')
    if not remote or remote.startswith('-') or branch == remote_ref or not _valid_branch(branch):
        raise DeskError('Current branch must track a published branch on your GitHub fork.')
    url = _git('remote', 'get-url', '--', remote).decode().strip()
    match = re.fullmatch(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^?#]+)', url)
    fork = match[1].removesuffix('.git') if match else None
    if not _valid_repo(fork):
        raise DeskError('The tracking remote must be a GitHub fork.')
    head = _git('rev-parse', '--verify', 'HEAD^{commit}').decode().strip()
    if not _matches(r'[0-9a-f]{40}', head):
        raise DeskError('Invalid local commit SHA.')
    return fork, branch, head


def _existing_pr(repo, base, fork, branch, head, lid, *, author=None):
    owner = fork.split('/')[0]
    expected_author = author or owner
    query = urlencode(dict(state='all', base=base, head=f'{owner}:{branch}', per_page=100))
    pages = _github(f'repos/{repo}/pulls?{query}', '--paginate', '--slurp')
    for page in pages:
        for pr in page:
            source, target = pr['head'], pr['base']
            if (source['ref'] != branch or (source.get('repo') or {}).get('full_name', '').lower() != fork.lower()
                    or target['ref'] != base or target['repo']['full_name'].lower() != repo.lower()):
                continue
            if source['sha'] not in (head if isinstance(head, set) else {head}):
                if pr['state'] == 'open':
                    raise DeskError('An open PR for this branch reports a different head. Retry after it updates.')
                continue
            lines = [line for line in (pr['body'] or '').replace('\r\n', '\n').split('\n') if line.startswith('Lease:')]
            if lines != ([f'Lease: {lid}'] if lid else []) or pr['user']['login'].lower() != expected_author.lower():
                raise DeskError('Existing PR has a different author or Lease line. Inspect it before submitting.')
            return pr
    return None


def _pr_url(repo, pr):
    number = pr.get('number')
    if type(number) is not int or number < 1:
        raise DeskError('Invalid GitHub PR number.')
    return f'https://github.com/{repo}/pull/{number}'


def _checked_proof(unit, record, requested, head, *, private_index=False):
    uid = unit['id']
    lid = record['id']
    mode = _mode(unit, requested or record.get('mode'))
    slug = uid[2:].replace('-', '_')
    stem = rf'R_{re.escape(slug)}_[1-9][0-9]{{0,2}}' if mode == 'reduce' else re.escape('L_' + slug)
    rel = record.get('file')
    if (record.get('unit') != uid or record.get('mode') != mode or (lid is not None and not _matches(r'[0-9a-f]{32}', lid))
            or not _matches(re.escape(str(OUTSIDE)) + '/' + stem + r'\.lean', rel)):
        raise DeskError('Saved Desk assignment does not match the unit, mode, path or Lease line. Retake the unit.')
    state = ROOT / '.pbqp-state'
    try:
        meta = json.loads((state / (uid + '.json')).read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        meta = None
    if not isinstance(meta, dict) or meta.get('mode') != mode or meta.get('file') != rel:
        raise DeskError('Selected local file and mode differ from the saved Desk assignment.')
    statement = record.get('statement')
    if statement != unit['statement'] or (state / (uid + '.stmt')).read_bytes() != statement.encode():
        raise DeskError('Local statement differs from the frozen Desk assignment.')
    proof = ROOT / rel
    if proof.is_symlink() or not proof.is_file() or proof.stat().st_size > 512 * 1024:
        raise DeskError('Expected a regular proof file of at most 512 KiB.')
    expected = dict(file=rel, mode=mode, statement=statement, sha256=hashlib.sha256(proof.read_bytes()).hexdigest())
    try:
        checked = json.loads((state / (uid + '.checked.json')).read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        checked = None
    if checked != expected:
        raise DeskError('Run check for these proof bytes, statement and mode before submitting.')
    if head is None:
        return mode, rel
    tree = _git('ls-tree', head, '--', rel)
    if (not tree.startswith(b'100644 blob ') or (not private_index and _git('diff', '--cached', '--name-only', head, '--', rel))
            or hashlib.sha256(_git('show', f'{head}:{rel}')).hexdigest() != expected['sha256']):
        raise DeskError('The checked proof must be committed as a regular file at HEAD.')
    return mode, rel


def _prepare_commit(unit, record, mode, rel, base_sha, branch, *, previous=None):
    """Stage the checked file against the exact base in a private temporary index."""
    ref = 'refs/heads/' + branch
    existing = _git('for-each-ref', '--format=%(objectname)', ref).decode().strip()
    parents = [previous, base_sha] if previous else [base_sha]
    if existing:
        _checked_proof(unit, record, mode, existing, private_index=True)
        if _git('show', '-s', '--format=%P', existing).decode().split() != parents:
            raise DeskError('Prepared proof branch has unexpected parents; no remote changes were made.')
        return existing
    if subprocess.run(['git', '-C', ROOT, 'cat-file', '-e', base_sha + '^{commit}'],
                      stderr=subprocess.DEVNULL).returncode:
        _git('fetch', '--no-tags', f'https://github.com/{record["repo"]}.git', base_sha)
    if _git('ls-tree', base_sha, '--', rel):
        raise DeskError('The target already contains this proof file.')
    proof = (ROOT / rel).read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / 'index'))
        def stage(*args, data=None):
            return subprocess.check_output(['git', '-C', ROOT, *args], env=env, input=data).decode().strip()
        stage('read-tree', base_sha)
        blob = stage('hash-object', '-w', '--stdin', data=proof)
        stage('update-index', '--add', '--cacheinfo', f'100644,{blob},{rel}')
        tree = stage('write-tree')
        head = stage('commit-tree', tree, *(arg for p in parents for arg in ('-p', p)), '-m', unit['id'])
    # Never replace a contributor's branch. Leave their worktree and index intact.
    _checked_proof(unit, record, mode, head, private_index=True)
    _git('update-ref', ref, head, '0' * 40)
    return head


def _forecast(value):
    if not re.fullmatch(r'100|[1-9]?[0-9]', value):
        raise argparse.ArgumentTypeError('forecast must be a whole percent from 0 to 100')
    return int(value)


def _finish_submit(desk, repo, pr, lease, forecast, write):
    url = _pr_url(repo, pr)
    print(url, flush=True)
    if not write or not lease or not lease['live'] or pr.get('state') == 'closed':
        return
    body = dict(lease=lease['id'], reason='submitted')
    if forecast is not None:
        body['forecast'] = forecast
    try:
        result = desk.request('release', body=body)
    except ResponseError as exc:
        if exc.status == 410:
            return  # Already returned, expired or settled while GitHub processed the PR.
        raise
    if forecast is not None:
        print('Forecast recorded (+2).' if result.get('forecast_recorded') else 'No forecast award on this release.')


def _claim_finished(desk, unit, requested):
    uid = unit['id']
    saved = json.loads((ROOT / '.pbqp-state' / (uid + '.json')).read_text())
    options = argparse.Namespace(unit=uid, proof_of=uid, mode=requested or saved.get('mode'), another=False,
                                 program='', level='', model=os.environ.get('PBQP_MODEL', ''))
    take(desk, options, _catalog(), target=unit)


def _remote_repos():
    repos = set()
    for name in _git('remote').decode().splitlines():
        url = _git('remote', 'get-url', '--', name).decode().strip()
        match = re.fullmatch(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^?#]+)', url)
        candidate = match[1].removesuffix('.git') if match else ''
        if _valid_repo(candidate):
            repos.add(candidate.lower())
    return repos


def _fork_help(repo, user=None):
    login = user or '<your-github-login>'
    if user and user.lower() == repo.split('/')[0].lower():
        return ('Configure one GitHub remote for your own fork of the assigned repository. '
                'Repository owners can instead run pbqp join bqp --same-repo, pbqp next --same-repo, and pbqp submit UNIT --send --same-repo.')
    return ('Configure one GitHub remote for your own fork of the assigned repository.\n'
            f'  cd {shlex.quote(str(ROOT))}\n'
            '  gh repo fork --remote --remote-name fork\n'
            f'If the fork already exists, add it with:\n'
            f'  git remote add fork https://github.com/{login}/{repo.split("/")[1]}.git\n'
            'Maintainers with push access may use --same-repo for next/take and submit.')


def _personal_fork(repo, user, remotes):
    forks = [r for r in remotes if r.split('/')[0] == user.lower() and r != repo.lower()]
    if len(forks) != 1:
        raise DeskError(_fork_help(repo, user))
    return forks[0]


def _verify_fork(repo, fork, user, info):
    if (fork.lower() == repo.lower() or info.get('full_name', '').lower() != fork.lower()
            or info.get('fork') is not True or user.lower() != fork.split('/')[0].lower()
            or (info.get('owner') or {}).get('login', '').lower() != user.lower()
            or repo.lower() not in [(info.get(k) or {}).get('full_name', '').lower() for k in ('parent', 'source')]):
        raise DeskError('The tracking remote must be your own fork of the assigned repository.\n' + _fork_help(repo, user))


def check_fork(expected_login=None):
    repo = os.environ.get('PBQP_REPO', 'xi-zhao/pequalbqp-proofs')
    if not _valid_repo(repo):
        raise DeskError('Invalid PBQP_REPO.')
    try:
        user = _github('user')['login']
    except (OSError, subprocess.CalledProcessError) as exc:
        raise DeskError('Authenticate the GitHub CLI with gh auth login or configure GH_TOKEN.\n'
                        + _fork_help(repo)) from exc
    if expected_login and user.lower() != expected_login.lower():
        raise DeskError(f'GitHub CLI is using another account. Run gh auth switch --user {expected_login}.')
    fork = _personal_fork(repo, user, _remote_repos())
    _verify_fork(repo, fork, user, _github(f'repos/{fork}'))


def submit(desk, args, unit, *, reclaimed=False):
    uid = unit['id']
    if args.unleased:
        if args.forecast is not None:
            raise DeskError('Attach a forecast to a leased submit or release.')
        selected = json.loads((ROOT / '.pbqp-state' / (uid + '.json')).read_text())
        target = desk.request('units', query={'unit': uid}, auth=False)
        repo, base = _pr_target(target)
        record = dict(id=None, unit=uid, statement=unit['statement'], mode=selected['mode'],
                      file=selected['file'], repo=repo, base_branch=base)
    else:
        if args.send and not desk.lease_path(uid).exists():
            _claim_finished(desk, unit, args.mode)
            reclaimed = True
        record = desk.assignment(uid)
    if 'repo' not in record:
        raise DeskError('Retake the unit on this Desk to record its PR target and frozen statement.')
    repo, base = _pr_target(record)
    lid = record['id']
    user = _github('user')['login']
    same_repo = bool(getattr(args, 'same_repo', False))
    if args.send:
        if same_repo:
            if repo.lower() not in _remote_repos():
                raise DeskError('Configure a GitHub remote pointing to the assigned repository for --same-repo.')
            fork = repo
        else:
            fork = _personal_fork(repo, user, _remote_repos())
        mode, rel = _checked_proof(unit, record, args.mode, None)
    else:
        fork, branch, head = _tracked_head()
        mode, rel = _checked_proof(unit, record, args.mode, head)
    info = _github(f'repos/{fork}')
    if same_repo:
        can_push = ((info.get('permissions') or {}).get('push') is True
                    or (info.get('owner') or {}).get('login', '').lower() == user.lower())
        if fork.lower() != repo.lower() or info['full_name'].lower() != repo.lower() or not can_push:
            raise DeskError('With --same-repo, the remote must be the assigned repository with push access.')
        if not args.send and branch == base:
            raise DeskError('Refusing to open a same-repo PR from the target base branch itself.')
    else:
        _verify_fork(repo, fork, user, info)
    lease = None
    if lid is not None:
        lease = desk.request('lease', query={'id': lid})
        if (not isinstance(lease, dict) or lease.get('id') != lid or lease.get('unit_id') != uid
                or not isinstance(lease.get('login'), str) or lease['login'].lower() != user.lower()
                or lease.get('mode', mode) != mode):
            raise DeskError('The Desk lease does not match this contributor and assignment.')
    base_ref = f'repos/{repo}/git/ref/heads/{base}'
    base_sha = _github(base_ref)['object']['sha']
    if not _matches(r'[0-9a-f]{40}', base_sha):
        raise DeskError('Invalid target branch SHA.')
    if args.send:
        fingerprint = hashlib.sha256((lid or 'unleased').encode() + (ROOT / rel).read_bytes()).hexdigest()[:16]
        prefix = f'pbqp/{uid}/{fingerprint}/'
        previous = _git('for-each-ref', '--format=%(refname:strip=2) %(objectname)', 'refs/heads/' + prefix)
        prepared = dict(line.split() for line in previous.decode().splitlines())
        for old_branch, first_head in prepared.items():
            existing = _existing_pr(repo, base, fork, old_branch, set(prepared.values()), lid, author=user)
            if not existing:
                continue
            old_head = existing['head']['sha']
            _checked_proof(unit, record, mode, old_head, private_index=True)
            parents = _git('show', '-s', '--format=%P', old_head).decode().split()
            if existing['state'] == 'open' and parents[-1] != base_sha:
                # Update only the CLI's own PR branch, by an ordinary fast-forward.
                # Every refresh remains reachable from the new head; a concurrent or
                # external branch change is never overwritten by a forced push.
                if lease:
                    if lease['withdrawn']:
                        raise DeskError('This unit was withdrawn; cannot refresh the old assignment.')
                    original_base = old_branch.rsplit('/', 1)[1]
                    eligibility = desk.request('lease', query=dict(id=lid, pr=existing['number'], head=first_head, base=original_base))
                    if eligibility.get('refresh_eligible') is not True:
                        raise DeskError('Desk has not witnessed an eligible original PR head. Wait for its signed observation, then retry.')
                if subprocess.run(['git', '-C', ROOT, 'cat-file', '-e', base_sha + '^{commit}'], stderr=subprocess.DEVNULL).returncode:
                    _git('fetch', '--no-tags', f'https://github.com/{repo}.git', base_sha)
                if not base_refresh.only_other_additions(_git, parents[-1], base_sha, rel):
                    raise DeskError('The base changed more than unrelated proof additions; cannot carry the old lease. Recheck and retake the unit.')
                if int(_git('rev-list', '--count', old_head, '^' + parents[-1])) > base_refresh.MAX_REFRESHES:
                    raise DeskError('Proof branch reached the automatic refresh limit; request maintainer review.')
                fresh = _prepare_commit(unit, record, mode, rel, base_sha, prefix + base_sha, previous=old_head)
                if _git('diff-tree', '-r', '--no-commit-id', '--name-status', base_sha, fresh) != f'A\t{rel}\n'.encode():
                    raise DeskError('Prepared refresh must add exactly the checked proof.')
                if _github(base_ref)['object']['sha'] != base_sha:
                    raise DeskError('Target moved during refresh; rerun submit.')
                _git('push', '--no-follow-tags', f'https://github.com/{fork}.git', f'{fresh}:refs/heads/{old_branch}')
                existing = _existing_pr(repo, base, fork, old_branch, fresh, lid, author=user)
                if not existing:
                    raise DeskError('Waiting for GitHub to confirm the refreshed PR; rerun submit.')
            return _finish_submit(desk, repo, existing, lease, args.forecast, True)
        branch = prefix + base_sha
        head = _prepare_commit(unit, record, mode, rel, base_sha, branch)
    head_ref = f'repos/{fork}/git/ref/heads/{branch}'
    if not args.send and _github(head_ref)['object']['sha'] != head:
        raise DeskError('Your published fork branch must point at the current local HEAD.')
    existing = _existing_pr(repo, base, fork, branch, head, lid, author=user)
    if existing:
        return _finish_submit(desk, repo, existing, lease, args.forecast, args.open or args.send)
    if lease is not None and (lease.get('live') is not True or lease.get('withdrawn') is not False):
        if args.send and not reclaimed and lease.get('withdrawn') is False:
            _claim_finished(desk, unit, mode)
            return submit(desk, args, unit, reclaimed=True)
        raise DeskError('A live lease is required for scored submission. Check withdrawal before using --unleased.')
    catalog = _github(f'repos/{repo}/contents/units/season-1.json?ref={base_sha}',
                      '-H', 'Accept: application/vnd.github.raw+json')
    base_unit = validated_base_unit(uid, {u['id']: u for u in catalog['units']}, ROOT, desk, revision=base_sha)
    if (not base_unit or base_unit['statement'] != record['statement'] or not _supports(base_unit, mode)
            or any(base_unit.get(k) != unit.get(k) for k in ('kind', 'imports', 'search_range'))):
        raise DeskError('The target branch no longer matches the frozen statement and mode.')
    verb = {'check': 'Prove', 'reduce': 'Reduce', 'refute': 'Refute'}[mode]
    text = f'Lease: {lid}' if lid else 'Unleased contribution (zero proof points).'
    head_owner = fork.split('/')[0]
    body = dict(title=f'{verb} {uid}', head=f'{head_owner}:{branch}', base=base, body=text)
    if args.send:
        if (_git('rev-parse', f'{head}^').decode().strip() != base_sha
                or _git('diff-tree', '-r', '--no-commit-id', '--name-status', base_sha, head) != f'A\t{rel}\n'.encode()):
            raise DeskError('Prepared branch must add exactly this proof to the current base.')
        _git('push', '--no-follow-tags', f'https://github.com/{fork}.git', f'{head}:refs/heads/{branch}')
    comparison = _github(f'repos/{repo}/compare/{base_sha}...{head}')
    files = comparison.get('files', [])
    if (comparison.get('status') != 'ahead' or len(files) != 1 or files[0].get('status') != 'added'
            or files[0].get('filename') != rel):
        raise DeskError('The pushed branch must extend the current base and add exactly the assigned proof file.')
    print(f'{fork}:{branch} ({head}) -> {repo}:{base}\n{rel}\n{text}')
    if not (args.open or args.send):
        print('Dry run. Add --open to create this PR.')
        return
    # GitHub accepts branch names on creation. Recheck before POST and inspect the returned refs.
    if ((not args.send and _tracked_head() != (fork, branch, head)) or _github(head_ref)['object']['sha'] != head
            or _github(base_ref)['object']['sha'] != base_sha):
        raise DeskError('Branch changed during preflight. Check the current HEAD and retry.')
    if lease is not None:
        renewed = desk.request('beat', body={'lease': lid})
        if renewed.get('id') != lid or renewed.get('live') is not True or renewed.get('withdrawn') is not False:
            raise DeskError('Desk did not confirm a live lease immediately before submission.')
    try:
        pr = _github(f'repos/{repo}/pulls', body=body)
    except subprocess.CalledProcessError:
        # Another caller may have created it, or GitHub may have lost the reply.
        existing = _existing_pr(repo, base, fork, branch, head, lid, author=user)
        if not existing:
            raise
        pr = existing
    else:
        url = _pr_url(repo, pr)
        source, target = pr.get('head') or {}, pr.get('base') or {}
        if (source.get('sha') != head or source.get('ref') != branch
                or (source.get('repo') or {}).get('full_name', '').lower() != fork.lower()
                or target.get('sha') != base_sha or target.get('ref') != base
                or (target.get('repo') or {}).get('full_name', '').lower() != repo.lower()
                or pr.get('body') != body['body'] or (pr.get('user') or {}).get('login', '').lower() != user.lower()):
            raise DeskError(f'PR created at {url}, but its head, base or lease metadata changed. Inspect it before release.')
    _finish_submit(desk, repo, pr, lease, args.forecast, True)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='tools/pbqp.sh')
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('login').add_argument('--check-fork', action='store_true', help='check the signed-in contributor’s fork')
    sub.add_parser('check-fork', help='verify gh authentication and personal fork remote ancestry')
    sub.add_parser('leaderboard')
    profile = sub.add_parser('profile', description='Publish or clear your own optional attribution. Old public copies may remain.')
    profile.add_argument('service', choices=('x', 'linkedin'))
    change = profile.add_mutually_exclusive_group(required=True)
    change.add_argument('--set', metavar='PROFILE', help='publish this profile handle or HTTPS profile URL')
    change.add_argument('--clear', action='store_true', help='remove the link from current public data')
    p = sub.add_parser('value')
    p.add_argument('unit')
    p.add_argument('integer')
    p = sub.add_parser('search')
    p.add_argument('unit')
    p.add_argument('outcome', choices=('found', 'exhausted'))
    p.add_argument('code', nargs='?')
    for name in ('lease', 'beat', 'release'):
        p = sub.add_parser(name)
        p.add_argument('lease')
        if name == 'release':
            p.add_argument('reason')
            p.add_argument('program_sha256', nargs='?', help='lowercase program SHA-256 for exhausted')
            p.add_argument('--forecast', type=_forecast)
    for name in ('next', 'take', 'check', 'tidy', 'submit'):
        p = sub.add_parser(name)
        if name == 'check':
            p.add_argument('--allow-sorry', action='store_true', help='elaborate draft only; never issue a checked record')
        if name == 'next':
            target = p.add_mutually_exclusive_group()
            target.add_argument('--unit')
            target.add_argument('--proof-of', metavar='UNIT', help='claim a proof already checked in this clone')
            p.add_argument('--hard', action='store_true', help='prefer harder units, not a level filter')
        else:
            p.add_argument('unit')
        if name in ('next', 'take'):
            p.add_argument('--kind', choices=('prove', 'refute', 'cut', 'value', 'search'))
            p.add_argument('--allow-no-fork', action='store_true', help='take a lease before configuring a fork')
            p.add_argument('--same-repo', action='store_true', help='submit using a maintainer branch in the assigned repository')
            p.add_argument('--another', action='store_true')
            p.add_argument('--model', default=os.environ.get('PBQP_MODEL', ''))
            p.add_argument('--level', default='')
            p.add_argument('--program', default='')
        if name == 'submit':
            write = p.add_mutually_exclusive_group()
            write.add_argument('--open', action='store_true', help='open the published branch as a PR')
            write.add_argument('--send', action='store_true', help='commit and push only the checked file, open the PR, then release')
            p.add_argument('--same-repo', action='store_true', help='push the single-file branch to the assigned repository itself (for repo owners/maintainers who cannot fork)')
            p.add_argument('--unleased', action='store_true', help='submit a zero-point proof without claiming')
            p.add_argument('--forecast', type=_forecast)
        modes = p.add_mutually_exclusive_group()
        for mode in ('refute', 'reduce'):
            modes.add_argument('--' + mode, dest='mode', action='store_const', const=mode)
    args = parser.parse_args(argv)
    if args.cmd == 'check-fork':
        return check_fork()
    url = os.environ.get('PBQP_DESK_URL')
    if getattr(args, 'kind', None) == 'cut':
        if args.mode not in (None, 'reduce'):
            raise DeskError('--kind cut requires reduction mode.')
        args.mode = 'reduce'
    if getattr(args, 'proof_of', None) is not None:
        if not url:
            raise DeskError('--proof-of requires a Desk; no lease was requested.')
        args.unit = args.proof_of
    if args.cmd in quantum_claim.TYPED:
        unit = _catalog().get(args.unit)
        if not unit or unit['kind'] != args.cmd:
            raise DeskError(f'Expected a catalog unit of kind {args.cmd}.')
        claim = ('value ' + args.integer if args.cmd == 'value' else
                 args.outcome + ('' if args.code is None else ' ' + args.code))
        return local_file(unit, 'check', claim=claim)
    if args.cmd in ('next', 'take', 'check', 'tidy', 'submit'):
        catalog = _catalog()
        unit = catalog.get(args.unit)
        if args.unit and frozen.CHILD.fullmatch(args.unit):
            if args.cmd in ('check', 'tidy'):
                saved = ROOT / '.pbqp-state' / (args.unit + '.json')
                if saved.is_file():
                    unit = validated_base_unit(args.unit, catalog, ROOT, row=json.loads(saved.read_bytes())['unit'])
            if unit is None:
                unit = validated_base_unit(args.unit, catalog, ROOT, Desk(url))
        if args.unit is not None and not unit:
            raise DeskError('Requested unit is missing from the local catalog.')
        if unit:
            if not _kind_matches(unit, getattr(args, 'kind', None)):
                raise DeskError('Requested unit does not match --kind.')
            _mode(unit, args.mode)
        if args.cmd == 'tidy' or (args.cmd == 'check' and args.allow_sorry):
            return local_file(unit, args.mode, checking=True, preview=args.cmd)
        if args.cmd == 'check':
            return local_file(unit, args.mode, checking=True)
        if args.cmd == 'submit':
            return submit(Desk(url), args, unit)
        if url:
            desk = Desk(url)
            host = (urlsplit(url).hostname or '').lower()
            test_host = host in ('localhost', '127.0.0.1', '::1') or host.endswith(
                ('.test', '.example', '.invalid', '.localhost')
            )
            if not (args.same_repo or args.allow_no_fork) and (not test_host or os.environ.get('PBQP_REPO')):
                check_fork()
            return take(desk, args, catalog, target=unit)
        print('Local practice (no Desk lease, no points).', file=sys.stderr)
        if not unit:
            candidates = catalog.values()
            if getattr(args, 'hard', False):
                candidates = sorted(candidates, key=lambda u: ('warmup', 'solid', 'hard', 'open').index(u['level']), reverse=True)
            for candidate in candidates:
                direct = ROOT / OUTSIDE / (candidate['id'].replace('-', '_') + '.lean')
                if (_kind_matches(candidate, args.kind) and (not args.program or candidate['program'] == args.program)
                        and (not args.level or candidate['level'] == args.level)
                        and (not args.mode or _supports(candidate, args.mode)) and not os.path.lexists(direct)):
                    unit = candidate
                    break
        if not unit:
            raise DeskError('No matching open unit in the local catalog.')
        return local_file(unit, args.mode)
    desk = Desk(url)
    if args.cmd == 'login':
        signed_in = login(desk)
        if args.check_fork:
            check_fork(signed_in)
    else:
        if args.cmd == 'leaderboard':
            result = desk.request('leaderboard', auth=False)
        elif args.cmd == 'profile':
            result = desk.request('profile', body={args.service: None if args.clear else args.set})
        elif args.cmd == 'lease':
            result = desk.request('lease', query={'id': desk.lease_id(args.lease)})
        else:
            body = {'lease': desk.lease_id(args.lease)}
            if args.cmd == 'release':
                body['reason'] = args.reason
                if args.reason == 'exhausted':
                    if not _matches(r'[0-9a-f]{64}', args.program_sha256):
                        raise DeskError('exhausted requires the lowercase SHA-256 of the search program.')
                    body['program_sha256'] = args.program_sha256
                elif args.program_sha256 is not None:
                    raise DeskError('Supply a program hash only for exhausted.')
                if args.forecast is not None:
                    body['forecast'] = args.forecast
            result = desk.request(args.cmd, body=body)
        print(json.dumps(result, indent=2, ensure_ascii=True))


if __name__ == '__main__':
    try:
        main()
    except (DeskError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
