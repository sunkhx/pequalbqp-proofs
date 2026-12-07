"""Offline tests for device flow, the Desk wire protocol, and local skeletons."""

from contextlib import closing, redirect_stdout
from email.message import Message
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPHandler, HTTPSHandler, ProxyHandler, build_opener
from urllib.response import addinfourl

from desk import auth
from tools import desk_client as client

ROOT = Path(__file__).resolve().parents[1]


class Wire(HTTPHandler, HTTPSHandler):
    """Replace both transports, retaining urllib's real HTTP error/redirect processing."""
    def __init__(self, replies):
        super().__init__()
        self.replies = iter(replies)
        self.calls = []

    def http_open(self, req):
        self.calls.append(req)
        status, data, *location = next(self.replies)
        headers = Message()
        headers['Content-Type'] = 'application/json'
        if location:
            headers['Location'] = location[0]
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        response = addinfourl(BytesIO(raw), headers, req.full_url, status)
        response.msg = 'fixture response'
        return response

    https_open = http_open

    def opener(self, *handlers):
        return build_opener(ProxyHandler({}), self, *handlers)


START = {'device_code': 'private-device-code', 'user_code': 'ABCD-EFGH',
         'verification_uri': 'https://github.com/login/device', 'expires_in': 900, 'interval': 5}
ACTOR = {'id': 123, 'login': 'proof-tester'}
TARGET = {'repo': 'example-lab/proofs.v2', 'base_branch': 'season/2.x'}


class AuthTests(unittest.TestCase):
    def test_exchange_uses_only_fixed_origins_and_returns_only_identity(self):
        token = {'access_token': 'github-test-secret', 'scope': '', 'token_type': 'bearer'}
        wire = Wire([(200, {**START, 'extra': 'hidden'}), (200, token), (200, {**ACTOR, 'private': 'hidden'})])
        with patch.object(auth, 'build_opener', wire.opener), patch.dict(os.environ, {'GH_TOKEN': 'unrelated'}):
            self.assertEqual(auth.start('desk-client'), START)
            self.assertEqual(auth.finish('desk-client', START['device_code']), ACTOR)
        start, finish, user = wire.calls
        self.assertEqual([r.full_url for r in wire.calls], ['https://github.com/login/device/code',
                         'https://github.com/login/oauth/access_token', 'https://api.github.com/user'])
        self.assertEqual([r.get_method() for r in wire.calls], ['POST', 'POST', 'GET'])
        self.assertEqual(parse_qs(start.data.decode()), {'client_id': ['desk-client']})
        self.assertEqual(parse_qs(finish.data.decode()), {'client_id': ['desk-client'],
                         'device_code': [START['device_code']],
                         'grant_type': ['urn:ietf:params:oauth:grant-type:device_code']})
        for r in (start, finish):
            self.assertIsNone(r.get_header('Authorization'))
        self.assertEqual(user.get_header('Authorization'), 'Bearer github-test-secret')

    def test_github_errors_keep_protocol_code(self):
        for status, code, expected in [(200, 'authorization_pending', 428), (400, 'slow_down', 429),
                                       (200, 'expired_token', 410), (403, 'access_denied', 403),
                                       (400, 'device_flow_disabled', 503)]:
            with self.subTest(code=code):
                wire = Wire([(status, {'error': code})])
                with patch.object(auth, 'build_opener', wire.opener), self.assertRaises(auth.AuthError) as err:
                    auth.finish('desk-client', 'device-code')
                self.assertEqual((err.exception.status, err.exception.code), (expected, code))

    def test_invalid_provider_responses_and_scoped_tokens_fail_closed(self):
        for reply in [b'not JSON', [], {**START, 'verification_uri': 'https://elsewhere.test'},
                      {**START, 'interval': True}]:
            with self.subTest(reply=reply):
                wire = Wire([(200, reply)])
                with patch.object(auth, 'build_opener', wire.opener), self.assertRaises(auth.AuthError):
                    auth.start('desk-client')
        wire = Wire([(200, {'token_type': 'bearer', 'scope': 'repo', 'access_token': 'secret'})])
        with patch.object(auth, 'build_opener', wire.opener), self.assertRaises(auth.AuthError):
            auth.finish('desk-client', 'device-code')
        self.assertEqual(len(wire.calls), 1)

    def test_github_redirects_never_replay_device_or_bearer(self):
        redirect = (302, {}, 'https://elsewhere.test/never')
        for replies in [[redirect], [(200, {'token_type': 'bearer', 'access_token': 'secret'}), redirect]]:
            with self.subTest(replies=replies):
                wire = Wire(replies)
                with patch.object(auth, 'build_opener', wire.opener), self.assertRaises(auth.AuthError) as err:
                    auth.finish('desk-client', 'device-code')
                self.assertEqual(err.exception.code, 'github_redirect')
                self.assertNotIn('elsewhere.test', [r.host for r in wire.calls])

    def test_sessions_are_random_hashed_expiring_and_transactional(self):
        with closing(sqlite3.connect(':memory:')) as conn:
            conn.execute('BEGIN')
            token = auth.mint(conn, ACTOR, 10)
            other = auth.mint(conn, ACTOR, 10)
            self.assertNotEqual(token, other)
            self.assertEqual(auth.identify(conn, token, 10 + auth.SESSION_TTL - 1), ACTOR)
            dump = '\n'.join(conn.iterdump())
            self.assertNotIn(token, dump)
            self.assertNotIn(other, dump)
            self.assertTrue(conn.in_transaction)
            for invalid, now in [(token, 10 + auth.SESSION_TTL), ('bogus', 20), (None, 20)]:
                with self.assertRaises(auth.AuthError) as err:
                    auth.identify(conn, invalid, now)
                self.assertEqual(err.exception.status, 401)
            conn.rollback()
            with self.assertRaises(auth.AuthError):
                auth.identify(conn, token, 11)


class ClientTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.url = 'https://desk.example.test/prefix'
        self.enter_patch(patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.tmp / 'config'),
                                                'PBQP_DESK_URL': self.url, 'PBQP_MODEL': ''}))
        self.desk = client.Desk(self.url)

    def enter_patch(self, p):
        result = p.start()
        self.addCleanup(p.stop)
        return result

    def replies(self, *items):
        wire = Wire(items)
        self.desk.http = wire.opener(client._NoRedirect())
        return wire.calls

    def cli(self, *args):
        out = StringIO()
        with redirect_stdout(out), patch.object(client, 'Desk', return_value=self.desk):
            client.main(args)
        return out.getvalue()

    def copy_repo(self):
        root = self.tmp / 'proofs'
        for file in ('tools/pbqp.sh', 'tools/desk_client.py', 'tools/file-guard.py', 'desk/quantum_claim.py', 'desk/frozen.py', 'desk/base_refresh.py', 'units/season-1.json'):
            (root / file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / file, root / file)
        self.enter_patch(patch.object(client, 'ROOT', root))
        return root

    def test_refute_unit_proves_its_published_goal_and_twin_negates_it(self):
        root = self.copy_repo()
        unit = client._catalog()['L-bar-1']
        for u, expected, kernel_mode in [(unit, unit['statement'], 'check'),
                (dict(unit, id='L-twin-1', kind='prove', statement='P', refutation=True), '¬ (P)', 'refute')]:
            with self.subTest(uid=u['id']), redirect_stdout(StringIO()):
                rel = client.local_file(u, 'refute')
                self.assertIn(f' : ({expected}) := by', (root / rel).read_text())
                self.assertEqual((root / '.pbqp-state' / (u['id'] + '.stmt')).read_text(), u['statement'])
                self.assertEqual(client._kernel_mode(u, 'refute'), kernel_mode)

    def test_typed_claim_commands_bind_the_integer_and_shard(self):
        root = self.copy_repo()
        cli = root / 'tools/pbqp.sh'
        env = dict(os.environ, PBQP_DESK_URL='')
        def run(*args):
            return subprocess.run([cli, *args], env=env, text=True, capture_output=True)
        for uid, command, claim in [('L-deq-4', ['value', 'L-deq-4', '1'], 'value 1'),
                                    ('L-deq-5', ['search', 'L-deq-5', 'exhausted'], 'exhausted'),
                                    ('L-deq-6', ['search', 'L-deq-6', 'found', '2'], 'found 2')]:
            with self.subTest(uid=uid):
                target = root / client.OUTSIDE / (uid.replace('-', '_') + '.lean')
                self.assertIn('awaiting claim', run('take', uid).stdout)
                self.assertFalse(target.exists())
                result = run(*command)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(target.read_text().splitlines()[0], '-- PBQP ' + claim)
                self.assertIn('existing file kept', run(*command).stdout)
        target = root / client.OUTSIDE / 'L_deq_6.lean'
        original = target.read_bytes()
        for args in [('value', 'L-deq-6', '2'), ('value', 'L-deq-4', '01'),
                     ('value', 'L-deq-4', '+2'), ('value', 'L-deq-4', '1.0'), ('value', 'L-deq-4', '10000'),
                     ('search', 'L-deq-6', 'found'), ('search', 'L-deq-6', 'found', '1'),
                     ('search', 'L-deq-6', 'found', '3'), ('search', 'L-deq-6', 'found', '4'),
                     ('search', 'L-deq-6', 'exhausted', '2'), ('search', 'L-unknown', 'exhausted')]:
            with self.subTest(args=args):
                self.assertNotEqual(run(*args).returncode, 0)
                self.assertEqual(target.read_bytes(), original)

    def test_url_and_scoped_secret_storage(self):
        for url in ('http://localhost', 'http://127.0.0.2:8123', 'http://[::1]:9', self.url):
            self.assertTrue(client.desk_url(url).endswith('/desk'))
        for url in ('http://desk.example.test', 'http://localhost.example.test', 'file:///here',
                    'https://a@b', 'https://a/../b', 'https://a/?b', 'https://a/#f', 'https://a\\b',
                    'http://localhost:70000', 'https://x%2fy', 'https://a\n/b'):
            with self.subTest(url=url), self.assertRaises(client.DeskError):
                client.desk_url(url)
        self.desk.save_token('original')
        self.desk.save_token('replacement')
        self.assertEqual(stat.S_IMODE(self.desk.session.stat().st_mode), 0o600)
        self.assertEqual(client.Desk(self.url + '/desk/').token(), 'replacement')
        for url in ('https://desk.example.test/other', 'https://desk.example.test:8443/prefix',
                    'https://other.example.test/prefix'):
            self.assertIsNone(client.Desk(url).token())
        self.desk.session.chmod(0o644)
        with self.assertRaises(client.DeskError):
            self.desk.token()

    def test_login_pending_and_slow_down_then_save_only_desk_session(self):
        calls = self.replies((200, START), (428, {'error': 'authorization_pending'}),
                             (429, {'error': 'slow_down'}), (428, {'error': 'authorization_pending'}),
                             (200, {'token': 'desk-secret', 'login': ACTOR['login']}))
        clock = [100]
        with patch.object(client.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(client.time, 'sleep', side_effect=lambda s: clock.__setitem__(0, clock[0] + s)) as sleep:
            out = self.cli('login')
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [5, 5, 10, 10])
        self.assertIn(START['user_code'], out)
        for secret in ('desk-secret', START['device_code']):
            self.assertNotIn(secret, out)
        self.assertEqual(self.desk.token(), 'desk-secret')
        self.assertEqual(json.loads(calls[0].data), {})
        self.assertTrue(calls[0].full_url.endswith('/desk/login/start'))
        for req in calls[1:]:
            self.assertTrue(req.full_url.endswith('/desk/login/finish'))
            self.assertEqual(json.loads(req.data), {'device_code': START['device_code']})
        self.assertTrue(all(r.get_method() == 'POST' and not r.get_header('Authorization') for r in calls))

    def test_login_expiry_and_wrong_verification_origin(self):
        for challenge in [{**START, 'expires_in': 3}, {**START, 'verification_uri': 'https://other.test'}]:
            calls = self.replies((200, challenge))
            with patch.object(client.time, 'monotonic', side_effect=[0, 0, 3]), patch.object(client.time, 'sleep'), \
                 self.assertRaises(client.DeskError):
                self.cli('login')
            self.assertEqual(len(calls), 1)
            self.assertIsNone(self.desk.token())

    def test_redirect_refused_for_session_and_login(self):
        self.desk.save_token('desk-secret')
        for args in [('login',), ('beat', 'lid')]:
            calls = self.replies((302, {}, 'https://elsewhere.test/never'))
            with self.assertRaisesRegex(client.DeskError, 'redirect'):
                self.cli(*args)
            self.assertEqual(len(calls), 1)

    def test_lease_commands_use_direct_objects_and_public_board(self):
        self.desk.save_token('desk-secret')
        lease = {'id': 'lease-1', 'unit_id': 'L-fnd-1', 'price': 10, 'expires_at': 1234}
        calls = self.replies((200, lease), (200, lease), (200, lease), (200, {'contributors': []}))
        for args in [('lease', 'lease-1'), ('beat', 'lease-1'), ('release', 'lease-1', 'out_of_time')]:
            self.assertEqual(json.loads(self.cli(*args)), lease)
        self.assertEqual(json.loads(self.cli('leaderboard')), {'contributors': []})
        self.assertEqual([r.get_method() for r in calls], ['GET', 'POST', 'POST', 'GET'])
        self.assertEqual([urlsplit(r.full_url).path for r in calls],
                         ['/prefix/desk/' + p for p in ('lease', 'beat', 'release', 'leaderboard')])
        self.assertEqual(parse_qs(urlsplit(calls[0].full_url).query), {'id': ['lease-1']})
        self.assertEqual(json.loads(calls[1].data), {'lease': 'lease-1'})
        self.assertEqual(json.loads(calls[2].data), {'lease': 'lease-1', 'reason': 'out_of_time'})
        self.assertTrue(all(r.get_header('Authorization') == 'Bearer desk-secret' for r in calls[:3]))
        self.assertIsNone(calls[3].get_header('Authorization'))

    def test_exhausted_release_arguments(self):
        self.desk.save_token('desk-secret')
        sha = 'ab' * 32
        calls = self.replies((200, {'live': False}))
        for args in [('exhausted',), ('exhausted', 'ab'), ('exhausted', sha.upper()), ('other', sha)]:
            with self.subTest(args=args), self.assertRaises(client.DeskError):
                self.cli('release', 'lease-1', *args)
        self.assertEqual(calls, [])
        self.cli('release', 'lease-1', 'exhausted', sha, '--forecast', '42')
        self.assertEqual(json.loads(calls[0].data), {'lease': 'lease-1', 'reason': 'exhausted',
                                                     'program_sha256': sha, 'forecast': 42})

    def test_assignment_creates_local_skeleton_and_manual_pr_line(self):
        root = self.copy_repo()
        unit = client._catalog()['L-fnd-1']
        lease = {'id': 'lease-1', 'unit_id': unit['id'], 'price': 0, 'expires_at': 12345}
        assignment = {**TARGET, 'gap': {**unit, 'practice_only': True}, 'lease': lease}
        self.desk.save_token('desk-secret')
        calls = self.replies((200, assignment), (200, assignment), (200, lease))
        out = self.cli('next', '--another', '--program', unit['program'], '--level', unit['level'], '--model', 'a+b')
        self.assertIn('zero points', out)
        self.assertIn('\nLease: lease-1\n', out)
        self.assertIn("gh pr create --repo example-lab/proofs.v2 --base season/2.x", out)
        self.assertIn("--body 'Lease: lease-1'", out)
        req = calls[0]
        self.assertEqual(req.get_method(), 'GET')
        self.assertEqual(req.get_header('Authorization'), 'Bearer desk-secret')
        self.assertEqual(urlsplit(req.full_url).path, '/prefix/desk/next')
        self.assertEqual(parse_qs(urlsplit(req.full_url).query, keep_blank_values=True),
                         {'another': ['1'], 'level': [unit['level']], 'program': [unit['program']], 'model': ['a+b']})
        proof = root / 'lean/PEqualBQP/Outside/L_fnd_1.lean'
        self.assertIn('theorem PEqualBQP.Outside.L_fnd_1 : (' + unit['statement'] + ')', proof.read_text())
        proof.write_text('-- in progress\n')
        self.cli('take', unit['id'])
        self.assertEqual(parse_qs(urlsplit(calls[1].full_url).query), {'unit': [unit['id']]})
        self.assertEqual(proof.read_text(), '-- in progress\n')
        self.assertEqual((root / '.pbqp-state/L-fnd-1.stmt').read_text(), unit['statement'])
        self.cli('beat', unit['id'])
        self.assertEqual(json.loads(calls[2].data), {'lease': 'lease-1'})
        with self.assertRaisesRegex(client.DeskError, 'No lease recorded'):
            client.Desk(self.url + '/other').lease_id(unit['id'])

    def test_drift_mismatch_and_empty_assignment_do_not_write(self):
        root = self.copy_repo()
        catalog = client._catalog()
        unit = catalog['L-fnd-1']
        lease = {'id': 'lease-1', 'unit_id': unit['id'], 'price': 20, 'expires_at': 12345}
        self.desk.save_token('desk-secret')
        for gap, assigned in [({**unit, 'statement': 'True'}, lease), ({**unit, 'imports': ['Fake']}, lease),
                              ({**unit, 'command': 'touch file'}, lease), (unit, {**lease, 'unit_id': 'other'}),
                              (unit, {**lease, 'live': False}), (unit, {**lease, 'withdrawn': True}),
                              (unit, {**lease, 'id': 'x\ncommand'}), ({**unit, 'practice_only': True}, lease),
                              (catalog['L-sim-1'], {**lease, 'unit_id': 'L-sim-1'})]:
            self.replies((200, {**TARGET, 'gap': gap, 'lease': assigned}))
            with self.assertRaises(client.DeskError):
                self.cli('take', unit['id'])
        empty = {'gap': None, 'lease': None, 'retry_after_s': 25}
        self.replies((200, empty), (200, empty))
        self.assertIn('Retry after 25 s', self.cli('next'))
        with self.assertRaisesRegex(client.DeskError, 'Retry after 25 s'):
            self.cli('take', unit['id'])
        self.assertFalse((root / 'lean').exists())
        self.assertFalse((root / '.pbqp-state').exists())

    def test_assignment_mode_query_and_mismatch(self):
        root = self.copy_repo()
        path = root / 'units/season-1.json'
        catalog = json.loads(path.read_text())
        reducible = catalog['units'][0]
        refutable = next(u for u in catalog['units'] if not u['reductions'] and not u.get('practice_only'))
        refutable['kind'] = 'refute'
        path.write_text(json.dumps(catalog))
        self.desk.save_token('desk-secret')
        for mode, unit, wrong in [('reduce', reducible, refutable), ('refute', refutable, reducible)]:
            with self.subTest(mode=mode):
                lease = {'id': 'lease-1', 'unit_id': unit['id'], 'price': 10, 'expires_at': 12345}
                result = {**TARGET, 'gap': unit, 'lease': lease}
                for bad in [{**result, 'gap': wrong, 'lease': {**lease, 'unit_id': wrong['id']}},
                            {**result, 'mode': 'check'}, {**result, 'lease': {**lease, 'mode': 'check'}}]:
                    calls = self.replies((200, bad))
                    with self.assertRaisesRegex(client.DeskError, 'mode'):
                        self.cli('next', '--' + mode)
                    self.assertEqual(parse_qs(urlsplit(calls[0].full_url).query), {'mode': [mode]})
                    self.assertFalse(self.desk.lease_path(unit['id']).exists())
                calls = self.replies((200, result))
                out = self.cli('take', unit['id'], '--' + mode)
                self.assertEqual(parse_qs(urlsplit(calls[0].full_url).query), {'mode': [mode], 'unit': [unit['id']]})
                self.assertIn(mode.title() + ' ' + unit['id'], out)

    def test_invalid_pr_target_fails_before_writing(self):
        root = self.copy_repo()
        unit = client._catalog()['L-fnd-1']
        lease = dict(id='lease-1', unit_id=unit['id'], price=5, expires_at=12345)
        self.desk.save_token('desk-secret')
        for field, values in [('repo', [None, '../other', 'a/..', '--a/r', 'a/r/x', 'a/r\nrun', 'a/r;run']),
                              ('base_branch', [None, '-b', 'a//b', 'a..b', 'a/.b', 'a.lock/b', 'x.lock',
                                               'end.', 'HEAD', 'x y', 'a/$(id)', 'x\nrun'])]:
            for value in values:
                with self.subTest(field=field, value=value):
                    result = {**TARGET, 'gap': unit, 'lease': lease}
                    if value is None:
                        del result[field]
                    else:
                        result[field] = value
                    self.replies((200, result))
                    with self.assertRaisesRegex(client.DeskError, 'PR target'):
                        self.cli('next')
        self.assertFalse((root / '.pbqp-state').exists())
        self.assertFalse((root / 'lean').exists())

    def test_new_and_resumed_reductions_follow_the_unit_through_check(self):
        root = self.copy_repo()
        outside = root / client.OUTSIDE
        outside.mkdir(parents=True)
        self.enter_patch(patch.dict(os.environ, {'PBQP_DESK_URL': ''}))
        for index in (1, 2):
            uid, stem = f'L-fnd-{index}', f'R_fnd_{index}'
            for n in range(1, index + 1):
                (outside / f'{stem}_{n}.lean').write_text('landed proof')
            self.cli('take', uid, '--reduce')
            path = outside / f'{stem}_{index + 1}.lean'
            self.assertIn('theorem PEqualBQP.Outside.' + path.stem, path.read_text())
            path.write_text('my edits ' + uid)
        for index in (1, 2):
            uid, stem = f'L-fnd-{index}', f'R_fnd_{index}'
            path = outside / f'{stem}_{index + 1}.lean'
            # A lower number becomes free while the selected file is being edited.
            (outside / f'{stem}_1.lean').unlink()
            self.cli('take', uid)
            self.cli('take', uid, '--reduce')
            with patch.object(client.subprocess, 'run') as run:
                self.cli('check', uid)
                self.cli('check', uid, '--reduce')
            self.assertEqual([c.args[0][-3:] for c in run.call_args_list[1::2]],
                             [[path, root / f'.pbqp-state/{uid}.stmt', 'reduce']] * 2)
            self.assertEqual(path.read_text(), 'my edits ' + uid)
            self.assertFalse((outside / f'{stem}_1.lean').exists())
        self.assertEqual((outside / 'R_fnd_2_2.lean').read_text(), 'landed proof')

    def test_legacy_slot_and_exhaustion(self):
        root = self.copy_repo()
        self.enter_patch(patch.dict(os.environ, {'PBQP_DESK_URL': ''}))
        uid = 'L-fnd-1'
        self.cli('take', uid, '--reduce')
        meta = root / '.pbqp-state/L-fnd-1.json'
        old = json.loads(meta.read_text())
        del old['reduction_slot']
        meta.write_text(json.dumps(old))
        path = root / old['file']
        path.write_text('legacy draft')
        self.cli('take', uid, '--reduce')
        self.assertEqual(path.read_text(), 'legacy draft')
        self.assertEqual(json.loads(meta.read_text())['file'], old['file'])
        for n in range(1, 1000):
            (path.parent / f'R_fnd_2_{n}.lean').touch()
        with self.assertRaisesRegex(client.DeskError, '999'):
            self.cli('take', 'L-fnd-2', '--reduce')
        self.assertFalse((path.parent / 'R_fnd_2_1000.lean').exists())
        self.assertFalse((meta.parent / 'L-fnd-2.json').exists())

    def submit_fixture(self):
        root = self.copy_repo()
        self.enter_patch(patch.dict(os.environ, {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                                                'GIT_AUTHOR_NAME': 'Tester', 'GIT_COMMITTER_NAME': 'Tester',
                                                'GIT_AUTHOR_EMAIL': 'tester@example.test',
                                                'GIT_COMMITTER_EMAIL': 'tester@example.test'}))
        def git(*args):
            return subprocess.check_output(['git', '-C', root, *args], text=True).strip()

        git('init', '-q', '-b', 'my-topic')
        git('add', 'units/season-1.json')
        git('commit', '-qm', 'fixture base')
        self.base_sha = git('rev-parse', 'HEAD')
        self.uid, self.lid = 'L-fnd-1', 'a' * 32
        self.login, self.repo, self.base = ACTOR['login'], TARGET['repo'], TARGET['base_branch']
        self.fork = self.login + '/renamed-fork'
        self.lease = dict(id=self.lid, unit_id=self.uid, price=10, expires_at=12345,
                          login=self.login, live=True, withdrawn=False)
        self.desk.save_token('desk-secret')
        self.replies((200, {**TARGET, 'lease': self.lease, 'gap': client._catalog()[self.uid]}))
        self.cli('take', self.uid, '--reduce')
        self.rel = str(client.OUTSIDE / 'R_fnd_1_1.lean')
        self.proof = root / self.rel
        self.proof.write_text('-- fixture for the mocked checker\n')
        with patch.object(client.subprocess, 'run'):
            self.cli('check', self.uid)
        git('add', self.rel)
        git('commit', '-qm', 'fixture proof')
        self.head = git('rev-parse', 'HEAD')
        git('remote', 'add', 'my-fork', f'git@github.com:{self.fork}.git')
        git('update-ref', 'refs/remotes/my-fork/published/topic', self.head)
        git('branch', '--set-upstream-to=my-fork/published/topic')
        self.payloads, self.pulls = [], []
        self.pr = dict(number=17, state='open', head=dict(ref='published/topic', sha=self.head,
                       repo={'full_name': self.fork}), base=dict(ref=self.base, sha=self.base_sha, repo={'full_name': self.repo}),
                       body=f'Lease: {self.lid}', user={'login': self.login})
        self.fork_ref = f'repos/{self.fork}/git/ref/heads/published/topic'
        self.compare = f'repos/{self.repo}/compare/{self.base_sha}...{self.head}'
        self.base_catalog = f'repos/{self.repo}/contents/units/season-1.json?ref={self.base_sha}'
        self.responses = {
            'user': {'login': self.login},
            f'repos/{self.fork}': dict(full_name=self.fork, fork=True, owner={'login': self.login},
                                       parent={'full_name': self.repo}),
            self.fork_ref: {'object': {'sha': self.head}},
            f'repos/{self.repo}/git/ref/heads/{self.base}': {'object': {'sha': self.base_sha}},
            self.compare: {'status': 'ahead', 'files': [{'status': 'added', 'filename': self.rel}]},
            self.base_catalog: {'units': list(client._catalog().values())},
        }
        def github(endpoint, *args, body=None):
            if body is not None:
                self.assertEqual(endpoint, f'repos/{self.repo}/pulls')
                self.payloads.append(body)
                self.pulls.append(self.pr)
                return self.pr
            if endpoint.startswith(f'repos/{self.repo}/pulls?'):
                self.assertEqual(parse_qs(urlsplit(endpoint).query), {'state': ['all'], 'base': [self.base],
                                 'head': [f'{self.login}:published/topic'], 'per_page': ['100']})
                return [self.pulls]
            return self.responses[endpoint]

        self.enter_patch(patch.object(client, '_github', side_effect=github))
        self.enter_patch(patch.object(self.desk, 'request', return_value=self.lease))
        return git

    def test_submit_previews_opens_and_returns_existing_even_after_release(self):
        self.submit_fixture()
        self.assertIn('Dry run', self.cli('submit', self.uid, '--reduce'))
        self.assertEqual(self.payloads, [])
        url = f'https://github.com/{self.repo}/pull/17'
        self.assertIn(url, self.cli('submit', self.uid, '--open'))
        self.assertEqual(self.payloads, [dict(title='Reduce ' + self.uid, head=self.login + ':published/topic',
                                             base=self.base, body='Lease: ' + self.lid)])
        self.lease['live'] = False
        self.pr['state'] = 'closed'
        self.assertEqual(self.cli('submit', self.uid, '--open').strip(), url)
        self.pr['body'] += '\nLease: ' + self.lid
        with self.assertRaisesRegex(client.DeskError, 'Lease line'):
            self.cli('submit', self.uid, '--open')
        self.assertEqual(len(self.payloads), 1)

    def test_send_from_a_draft_preserves_index_and_recovers_after_lost_release(self):
        git = self.submit_fixture()
        # Start from a checked, uncommitted proof and an unrelated staged edit.
        git('reset', '--mixed', self.base_sha)
        root = self.proof.parents[3]
        (root / 'unrelated').write_text('private draft')
        git('add', 'unrelated')
        before = git('write-tree')
        remote = root.parent / 'published.git'
        subprocess.check_call(['git', 'init', '--bare', '--quiet', remote])
        real_git, github = client._git, client._github.side_effect
        pushed = {}

        def local_git(*args):
            if args[0] == 'push':
                _, _, url, spec = args
                self.assertEqual(url, f'https://github.com/{self.fork}.git')
                pushed['head'], _, ref = spec.partition(':')
                pushed['branch'] = ref.removeprefix('refs/heads/')
                return real_git('push', str(remote), spec)
            return real_git(*args)

        def api(endpoint, *args, body=None):
            if endpoint.startswith(f'repos/{self.repo}/pulls?'):
                return [self.pulls]
            if endpoint.startswith(f'repos/{self.fork}/git/ref/'):
                return {'object': {'sha': pushed['head']}}
            if endpoint.startswith(f'repos/{self.repo}/compare/'):
                return self.responses[self.compare]
            if body:
                self.pr['head'].update(ref=pushed['branch'], sha=pushed['head'])
            return github(endpoint, *args, body=body)

        releases = []
        def desk_response(route, **kwargs):
            if route == 'release':
                releases.append(kwargs['body'])
                if len(releases) == 1:
                    raise client.DeskError('connection lost')
                return dict(forecast_recorded=True)
            return self.lease

        with patch.object(client, '_git', side_effect=local_git), patch.object(client, '_github', side_effect=api), \
                patch.object(self.desk, 'request', side_effect=desk_response):
            with self.assertRaisesRegex(client.DeskError, 'connection lost'):
                self.cli('submit', self.uid, '--send', '--forecast', '0')
            self.assertIn('Forecast recorded', self.cli('submit', self.uid, '--send', '--forecast', '0'))
        self.assertEqual(len(self.payloads), 1)
        self.assertEqual(releases, [dict(lease=self.lid, reason='submitted', forecast=0)] * 2)
        self.assertEqual((git('write-tree'), git('rev-parse', 'HEAD')), (before, self.base_sha))
        self.assertEqual(git('diff', '--name-status', self.base_sha, pushed['head']), 'A\t' + self.rel)

        # Another author's different unit lands. --send fast-forwards the SAME
        # PR after release, with the checked bytes and untouched local index.
        original, branch = pushed['head'], pushed['branch']
        with patch.dict(os.environ, GIT_INDEX_FILE=str(self.tmp / 'other-index')):
            git('read-tree', self.base_sha)
            unrelated = root / client.OUTSIDE / 'L_sim_1.lean'
            unrelated.write_text('unrelated proof')
            git('add', '--', str(unrelated))
            advanced = git('commit-tree', git('write-tree'), '-p', self.base_sha, '-m', 'first author')
        self.lease['live'] = False
        self.responses[f'repos/{self.repo}/git/ref/heads/{self.base}'] = {'object': {'sha': advanced}}
        self.pr['base']['sha'] = advanced
        ready = False
        def check_original(route, **opts):
            self.assertEqual(route, 'lease')  # No second release/beat/forecast.
            if 'pr' in opts['query']:
                self.assertEqual(opts['query'], dict(id=self.lid, pr=17, head=original, base=self.base_sha))
                return dict(self.lease, refresh_eligible=ready)
            return self.lease
        def refresh_git(*args):
            result = local_git(*args)
            if args[0] == 'push':
                self.pr['head'].update(ref=pushed['branch'], sha=pushed['head'])
            return result
        with patch.object(client, '_git', side_effect=refresh_git), patch.object(client, '_github', side_effect=api), \
                patch.object(self.desk, 'request', side_effect=check_original):
            with self.assertRaisesRegex(client.DeskError, 'witness'):
                self.cli('submit', self.uid, '--send')
            self.assertEqual(pushed['head'], original)
            ready = True
            for _ in range(2):
                self.assertIn('/pull/17', self.cli('submit', self.uid, '--send'))
        self.assertEqual((pushed['branch'], len(self.payloads)), (branch, 1))
        self.assertEqual(git('show', '-s', '--format=%P', pushed['head']), original + ' ' + advanced)
        self.assertEqual(git('diff', '--name-status', advanced, pushed['head']), 'A\t' + self.rel)
        self.assertEqual((git('write-tree'), git('rev-parse', 'HEAD')), (before, self.base_sha))

    def test_unleased_submission_publishes_without_claiming_or_returning_a_lease(self):
        self.submit_fixture()
        self.pr['body'] = 'Unleased contribution (zero proof points).'
        self.desk.request.side_effect = lambda route, **opts: TARGET if route == 'units' and opts.get('auth') is False else self.fail(route)
        self.desk.lease_path(self.uid).unlink()
        url = self.cli('submit', self.uid, '--unleased', '--open')
        self.assertIn(f'https://github.com/{self.repo}/pull/17', url)
        self.assertEqual(self.payloads[0]['body'], self.pr['body'])
        self.assertEqual(len(self.desk.request.call_args_list), 1)
        with self.assertRaisesRegex(client.DeskError, 'forecast'):
            self.cli('submit', self.uid, '--unleased', '--open', '--forecast', '0')

    def test_submit_detects_branch_motion_before_and_during_create(self):
        self.submit_fixture()
        github = client._github.side_effect
        refs = iter([self.head, self.base_sha])
        def moving_ref(endpoint, *args, **kwargs):
            if endpoint == self.fork_ref:
                return {'object': {'sha': next(refs)}}
            return github(endpoint, *args, **kwargs)

        with patch.object(client, '_github', side_effect=moving_ref), self.assertRaisesRegex(client.DeskError, 'changed'):
            self.cli('submit', self.uid, '--open')
        self.assertEqual(self.payloads, [])
        self.pr['head']['sha'] = self.base_sha
        with self.assertRaisesRegex(client.DeskError, 'PR created at https://github.com/.*/pull/17'):
            self.cli('submit', self.uid, '--open')
        self.assertEqual(len(self.payloads), 1)
        self.assertEqual([call.args[0] for call in self.desk.request.call_args_list], ['lease', 'lease', 'beat'])

    def test_submit_recovers_the_existing_pr_after_a_lost_creation_reply(self):
        self.submit_fixture()
        github = client._github.side_effect
        def lost_response(endpoint, *args, **kwargs):
            result = github(endpoint, *args, **kwargs)
            if kwargs.get('body'):
                raise subprocess.CalledProcessError(1, ['gh', 'api'])
            return result

        with patch.object(client, '_github', side_effect=lost_response):
            self.assertIn(f'https://github.com/{self.repo}/pull/17', self.cli('submit', self.uid, '--open'))
        self.assertEqual(len(self.payloads), 1)

    def test_submit_rejects_wrong_target_head_diff_statement_and_lease(self):
        self.submit_fixture()
        for key, value, error in [
                ('user', {'login': 'other'}, 'your own fork'),
                (f'repos/{self.fork}', {**self.responses[f'repos/{self.fork}'], 'parent': {'full_name': 'a/b'}},
                 'your own fork'),
                (self.fork_ref, {'object': {'sha': self.base_sha}}, 'published fork'),
                (self.compare, {'status': 'ahead', 'files': [{'status': 'modified', 'filename': self.rel}]},
                 'exactly the assigned'),
                (self.compare, {'status': 'ahead', 'files': self.responses[self.compare]['files'] * 2},
                 'exactly the assigned'),
                (self.base_catalog, {'units': [{**client._catalog()[self.uid], 'statement': 'changed'}]}, 'frozen')]:
            with self.subTest(key=key, error=error), patch.dict(self.responses, {key: value}), \
                    self.assertRaisesRegex(client.DeskError, error):
                self.cli('submit', self.uid, '--open')
        for fields, error in [({'login': 'other'}, 'contributor'), ({'unit_id': 'L-sim-1'}, 'contributor'),
                              ({'live': False}, 'live lease'), ({'withdrawn': True}, 'live lease')]:
            with patch.dict(self.lease, fields), self.assertRaisesRegex(client.DeskError, error):
                self.cli('submit', self.uid, '--open')
        self.assertEqual(self.payloads, [])

    def test_submit_rejects_untracked_branch_staged_or_unchecked_bytes_and_wrong_mode(self):
        git = self.submit_fixture()
        git('branch', '--unset-upstream')
        with self.assertRaisesRegex(client.DeskError, 'must track'):
            self.cli('submit', self.uid, '--open')
        git('branch', '--set-upstream-to=my-fork/published/topic')
        git('rm', '--cached', self.rel)
        with self.assertRaisesRegex(client.DeskError, 'committed'):
            self.cli('submit', self.uid, '--open')
        git('add', self.rel)
        self.proof.write_text('more edits')
        with self.assertRaisesRegex(client.DeskError, 'Run check'):
            self.cli('submit', self.uid, '--open')
        with self.assertRaisesRegex(client.DeskError, 'mode'):
            self.cli('submit', self.uid, '--refute', '--open')
        with patch.object(client.subprocess, 'run'):
            self.cli('check', self.uid)
        with self.assertRaisesRegex(client.DeskError, 'committed'):
            self.cli('submit', self.uid, '--open')
        (client.ROOT / f'.pbqp-state/{self.uid}.stmt').write_text('changed')
        with self.assertRaisesRegex(client.DeskError, 'frozen'):
            self.cli('submit', self.uid, '--open')
        self.assertEqual(self.payloads, [])

    def test_shell_local_practice_and_remote_failure(self):
        root = self.copy_repo()
        script = root / 'tools/pbqp.sh'
        env = {**os.environ, 'PBQP_DESK_URL': ''}
        p = subprocess.run([script, 'next', '--program', 'sim'], env=env, capture_output=True, text=True, check=True)
        self.assertIn('no points', p.stderr)
        self.assertIn('L-sim-', p.stdout)
        p = subprocess.run([script, 'take', 'L-fnd-1', '--reduce'], env=env, capture_output=True, text=True, check=True)
        self.assertIn('R_fnd_1_1.lean', p.stdout)
        p = subprocess.run([script, 'check', 'L-fnd-1'], env=env, capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('REFUSED', p.stderr)
        self.assertIn('sorry', p.stderr)
        self.assertFalse((root / '.pbqp-state/L-fnd-1.checked.json').exists())
        env['PBQP_DESK_URL'] = 'http://elsewhere.test'
        p = subprocess.run([script, 'take', 'L-fnd-2'], env=env, capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('loopback', p.stderr)
        self.assertFalse((root / 'lean/PEqualBQP/Outside/L_fnd_2.lean').exists())

    def test_desk_request_sets_explicit_user_agent(self):
        wire = Wire([(200, {'ok': True})])
        with patch.object(client, 'build_opener', wire.opener):
            desk = client.Desk('https://desk.example')
            self.assertEqual(desk.request('stats', auth=False), {'ok': True})
        self.assertEqual(wire.calls[0].get_header('User-agent'), 'PEqualBQP-CLI/1')


if __name__ == '__main__':
    unittest.main()
