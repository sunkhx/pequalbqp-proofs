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
        if value in _catalog():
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


def _supports(unit, mode):
    if mode == 'reduce':
        return unit.get('reductions') is True
    if mode == 'refute':
        return bool(unit.get('refutation')) or unit['kind'] == 'refute'
    return mode == 'check' and unit['kind'] == 'prove'


def _mode(unit, requested):
    mode = requested or ('refute' if unit['kind'] == 'refute' else 'check')
    if not _supports(unit, mode):
        raise DeskError(f"Unit {unit['id']} does not support the requested mode.")
    return mode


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


def _write_skeleton(proof, unit, mode, module):
    imports = ['Mathlib.Tactic.FinCases', 'Mathlib.Tactic.Ring', 'Mathlib.Tactic.NormNum']
    for imp in imports + (unit.get('imports') or ['PEqualBQP.Defs']):
        proof.write(f'import {imp}\n')
    proof.write('\n')
    goal = unit['statement']
    if mode == 'reduce':
        goal = f'Prop1 → Prop2 → ({goal})'
    else:
        proof.write(f'namespace {module}\n\nend {module}\n\n')
        if mode == 'refute':
            goal = f'¬ ({goal})'
    proof.write(f'theorem {module} : ({goal}) := by\n  sorry\n')


def _proof_file(unit, mode, slot, checking):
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
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                proof = path.open('x', encoding='utf-8', newline='\n')
            except FileExistsError:
                if new_slot:
                    continue
            else:
                with proof:
                    _write_skeleton(proof, unit, mode, module)
                status = 'skeleton written'
        if path.is_symlink() or not path.is_file():
            raise DeskError(f'Expected a regular proof file at {rel}.')
        return rel, module, number, status
    raise DeskError(f"All 999 reduction numbers for {unit['id']} are in use locally.")


def local_file(unit, requested, *, checking=False):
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
        rel, module, slot, status = _proof_file(unit, mode, slot, checking)
        _save_private(stmt_path, unit['statement'])
        _save_private(meta_path, json.dumps({'unit': unit, 'file': str(rel), 'module': module, 'mode': mode,
                                             'statement_file': str(stmt_path), 'reduction_slot': slot}, indent=2))

    if checking:
        proof_hash = hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()
        print('==> [1/2] Plain-file guard (tools/file-guard.py)', flush=True)
        subprocess.run([sys.executable, '-I', ROOT / 'tools/file-guard.py', ROOT / rel,
                        *(unit.get('imports') or ['PEqualBQP.Defs'])], check=True)
        print(f'==> [2/2] Authoritative Lean 4 kernel checker (tools/check-lean.mjs {mode})', flush=True)
        subprocess.run(['node', ROOT / 'tools/check-lean.mjs', ROOT / rel, stmt_path, mode], check=True)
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


def take(desk, args, catalog):
    query = {key: getattr(args, key) for key in ('model', 'level', 'program', 'unit', 'mode') if getattr(args, key)}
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
    if (not unit or lease.get('unit_id') != uid or (args.unit and args.unit != uid)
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
    rel = local_file(unit, mode)
    _save_private(desk.lease_path(uid), json.dumps(dict(id=lid, unit=uid, mode=mode, file=rel,
                                                       statement=unit['statement'], repo=repo, base_branch=base_branch)))
    print(f'Include this line in the PR body:\nLease: {lid}')
    verb = {'check': 'Prove', 'reduce': 'Reduce', 'refute': 'Refute'}[mode]
    print('After checking and pushing your branch, run:')
    print(shlex.join(['gh', 'pr', 'create', '--repo', repo, '--base', base_branch,
                      '--title', f'{verb} {uid}', '--body', f'Lease: {lid}']))


def _git(*args):
    return subprocess.check_output(['git', '-C', ROOT, *args])


def _github(endpoint, *args, body=None):
    command = ['gh', 'api', '--hostname', 'github.com', *args, endpoint]
    if body is not None:
        command.extend(['--method', 'POST', '--input', '-'])
    return json.loads(subprocess.check_output(command, input=json.dumps(body).encode() if body else None))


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


def _existing_pr(repo, base, fork, branch, head, lid):
    owner = fork.split('/')[0]
    query = urlencode(dict(state='all', base=base, head=f'{owner}:{branch}', per_page=100))
    pages = _github(f'repos/{repo}/pulls?{query}', '--paginate', '--slurp')
    for page in pages:
        for pr in page:
            source, target = pr['head'], pr['base']
            if (source['ref'] != branch or (source.get('repo') or {}).get('full_name', '').lower() != fork.lower()
                    or target['ref'] != base or target['repo']['full_name'].lower() != repo.lower()):
                continue
            if source['sha'] != head:
                if pr['state'] == 'open':
                    raise DeskError('An open PR for this branch reports a different head. Retry after it updates.')
                continue
            lines = [line for line in (pr['body'] or '').replace('\r\n', '\n').split('\n') if line.startswith('Lease:')]
            if lines != [f'Lease: {lid}'] or pr['user']['login'].lower() != owner.lower():
                raise DeskError('Existing PR has a different author or Lease line. Inspect it before submitting.')
            return _pr_url(repo, pr)
    return None


def _pr_url(repo, pr):
    number = pr.get('number')
    if type(number) is not int or number < 1:
        raise DeskError('Invalid GitHub PR number.')
    return f'https://github.com/{repo}/pull/{number}'


def _checked_proof(unit, record, requested, head):
    uid = unit['id']
    lid = record['id']
    mode = _mode(unit, requested or record.get('mode'))
    slug = uid[2:].replace('-', '_')
    stem = rf'R_{re.escape(slug)}_[1-9][0-9]{{0,2}}' if mode == 'reduce' else re.escape('L_' + slug)
    rel = record.get('file')
    if (record.get('unit') != uid or record.get('mode') != mode or not _matches(r'[0-9a-f]{32}', lid)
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
    tree = _git('ls-tree', head, '--', rel)
    if (not tree.startswith(b'100644 blob ') or _git('diff', '--cached', '--name-only', head, '--', rel)
            or hashlib.sha256(_git('show', f'{head}:{rel}')).hexdigest() != expected['sha256']):
        raise DeskError('The checked proof must be committed as a regular file at HEAD.')
    return mode, rel


def submit(desk, args, unit):
    uid = unit['id']
    record = desk.assignment(uid)
    if 'repo' not in record:
        raise DeskError('Retake the unit on this Desk to record its PR target and frozen statement.')
    repo, base = _pr_target(record)
    lid = record['id']
    fork, branch, head = _tracked_head()
    mode, rel = _checked_proof(unit, record, args.mode, head)
    user = _github('user')['login']
    info = _github(f'repos/{fork}')
    if (fork.lower() == repo.lower() or info['full_name'].lower() != fork.lower() or info['fork'] is not True
            or user.lower() != fork.split('/')[0].lower() or info['owner']['login'].lower() != user.lower()
            or repo.lower() not in [(info.get(key) or {}).get('full_name', '').lower() for key in ('parent', 'source')]):
        raise DeskError('The tracking remote must be your own fork of the assigned repository.')
    head_ref = f'repos/{fork}/git/ref/heads/{branch}'
    if _github(head_ref)['object']['sha'] != head:
        raise DeskError('Your published fork branch must point at the current local HEAD.')
    lease = desk.request('lease', query={'id': lid})
    if (not isinstance(lease, dict) or lease.get('id') != lid or lease.get('unit_id') != uid
            or not isinstance(lease.get('login'), str) or lease['login'].lower() != user.lower()
            or lease.get('mode', mode) != mode):
        raise DeskError('The Desk lease does not match this contributor and assignment.')
    existing = _existing_pr(repo, base, fork, branch, head, lid)
    if existing:
        print(existing)
        return
    if lease.get('live') is not True or lease.get('withdrawn') is not False:
        raise DeskError('A live lease is required to open the PR.')
    base_ref = f'repos/{repo}/git/ref/heads/{base}'
    base_sha = _github(base_ref)['object']['sha']
    if not _matches(r'[0-9a-f]{40}', base_sha):
        raise DeskError('Invalid target branch SHA.')
    comparison = _github(f'repos/{repo}/compare/{base_sha}...{head}')
    files = comparison.get('files', [])
    if (comparison.get('status') != 'ahead' or len(files) != 1 or files[0].get('status') != 'added'
            or files[0].get('filename') != rel):
        raise DeskError('The pushed branch must extend the current base and add exactly the assigned proof file.')
    catalog = _github(f'repos/{repo}/contents/units/season-1.json?ref={base_sha}',
                      '-H', 'Accept: application/vnd.github.raw+json')
    base_unit = next((u for u in catalog['units'] if u['id'] == uid), None)
    if not base_unit or base_unit['statement'] != record['statement'] or not _supports(base_unit, mode):
        raise DeskError('The target branch no longer matches the frozen statement and mode.')
    verb = {'check': 'Prove', 'reduce': 'Reduce', 'refute': 'Refute'}[mode]
    body = dict(title=f'{verb} {uid}', head=f'{user}:{branch}', base=base, body=f'Lease: {lid}')
    print(f'{fork}:{branch} ({head}) -> {repo}:{base}\n{rel}\nLease: {lid}')
    if not args.open:
        print('Dry run. Add --open to create this PR.')
        return
    # GitHub accepts branch names on creation. Recheck before POST and inspect the returned refs.
    if (_tracked_head() != (fork, branch, head) or _github(head_ref)['object']['sha'] != head
            or _github(base_ref)['object']['sha'] != base_sha):
        raise DeskError('Branch changed during preflight. Check the current HEAD and retry.')
    try:
        pr = _github(f'repos/{repo}/pulls', body=body)
    except subprocess.CalledProcessError:
        # Another caller may have created it, or GitHub may have lost the reply.
        existing = _existing_pr(repo, base, fork, branch, head, lid)
        if not existing:
            raise
        print(existing)
    else:
        url = _pr_url(repo, pr)
        source, target = pr.get('head') or {}, pr.get('base') or {}
        if (source.get('sha') != head or source.get('ref') != branch
                or (source.get('repo') or {}).get('full_name', '').lower() != fork.lower()
                or target.get('sha') != base_sha or target.get('ref') != base
                or (target.get('repo') or {}).get('full_name', '').lower() != repo.lower()
                or pr.get('body') != body['body'] or (pr.get('user') or {}).get('login', '').lower() != user.lower()):
            raise DeskError(f'PR created at {url}, but its head, base or lease metadata changed. Inspect it before release.')
        print(url)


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
    for name in ('next', 'take', 'check', 'submit'):
        p = sub.add_parser(name)
        if name == 'next':
            p.add_argument('--unit')
        else:
            p.add_argument('unit')
        if name in ('next', 'take'):
            p.add_argument('--another', action='store_true')
            p.add_argument('--model', default=os.environ.get('PBQP_MODEL', ''))
            p.add_argument('--level', default='')
            p.add_argument('--program', default='')
        if name == 'submit':
            p.add_argument('--open', action='store_true', help='create the PR after preflight (default: dry run)')
        modes = p.add_mutually_exclusive_group()
        for mode in ('refute', 'reduce'):
            modes.add_argument('--' + mode, dest='mode', action='store_const', const=mode)
    args = parser.parse_args(argv)
    url = os.environ.get('PBQP_DESK_URL')
    if args.cmd in ('next', 'take', 'check', 'submit'):
        catalog = _catalog()
        unit = catalog.get(args.unit)
        if args.unit is not None and not unit:
            raise DeskError('Requested unit is missing from the local catalog.')
        if unit:
            _mode(unit, args.mode)
        if args.cmd == 'check':
            return local_file(unit, args.mode, checking=True)
        if args.cmd == 'submit':
            return submit(Desk(url), args, unit)
        if url:
            return take(Desk(url), args, catalog)
        print('Local practice (no Desk lease, no points).', file=sys.stderr)
        if not unit:
            for candidate in catalog.values():
                direct = ROOT / OUTSIDE / (candidate['id'].replace('-', '_') + '.lean')
                if ((not args.program or candidate['program'] == args.program)
                        and (not args.level or candidate['level'] == args.level)
                        and (not args.mode or _supports(candidate, args.mode)) and not os.path.lexists(direct)):
                    unit = candidate
                    break
        if not unit:
            raise DeskError('No matching open unit in the local catalog.')
        return local_file(unit, args.mode)
    desk = Desk(url)
    if args.cmd == 'login':
        login(desk)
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
