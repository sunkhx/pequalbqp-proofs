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
        for file in ('tools/pbqp.sh', 'tools/desk_client.py', 'units/season-1.json'):
            (root / file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / file, root / file)
        self.enter_patch(patch.object(client, 'ROOT', root))
        return root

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

    def test_assignment_creates_local_skeleton_and_manual_pr_line(self):
        root = self.copy_repo()
        unit = client._catalog()['L-fnd-1']
        lease = {'id': 'lease-1', 'unit_id': unit['id'], 'price': 0, 'expires_at': 12345}
        assignment = {'gap': {**unit, 'practice_only': True}, 'lease': lease}
        self.desk.save_token('desk-secret')
        calls = self.replies((200, assignment), (200, assignment), (200, lease))
        out = self.cli('next', '--another', '--program', unit['program'], '--level', unit['level'], '--model', 'a+b')
        self.assertIn('zero points', out)
        self.assertIn('\nLease: lease-1\n', out)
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
            self.replies((200, {'gap': gap, 'lease': assigned}))
            with self.assertRaises(client.DeskError):
                self.cli('take', unit['id'])
        empty = {'gap': None, 'lease': None, 'retry_after_s': 25}
        self.replies((200, empty), (200, empty))
        self.assertIn('Retry after 25 s', self.cli('next'))
        with self.assertRaisesRegex(client.DeskError, 'Retry after 25 s'):
            self.cli('take', unit['id'])
        self.assertFalse((root / 'lean').exists())
        self.assertFalse((root / '.pbqp-state').exists())

    def test_shell_local_practice_and_remote_failure(self):
        root = self.copy_repo()
        script = root / 'tools/pbqp.sh'
        env = {**os.environ, 'PBQP_DESK_URL': ''}
        p = subprocess.run([script, 'next', '--program', 'sim'], env=env, capture_output=True, text=True, check=True)
        self.assertIn('no points', p.stderr)
        self.assertIn('L-sim-', p.stdout)
        p = subprocess.run([script, 'take', 'L-fnd-1', '--reduce'], env=env, capture_output=True, text=True, check=True)
        self.assertIn('R_fnd_1_1.lean', p.stdout)
        env['PBQP_DESK_URL'] = 'http://elsewhere.test'
        p = subprocess.run([script, 'take', 'L-fnd-2'], env=env, capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('loopback', p.stderr)
        self.assertFalse((root / 'lean/PEqualBQP/Outside/L_fnd_2.lean').exists())


if __name__ == '__main__':
    unittest.main()
