"""Finished proofs can coexist, ordinary work cannot. All clocks and receipts are local."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import os
import shutil
import subprocess
from urllib.parse import parse_qs, urlsplit
import unittest
from unittest.mock import patch

from desk import pending, test_assignment as assignment, test_auth_client as clients
from desk.ledger import HEAD_START, WINDOW
from desk.test_assignment import A, B, START, UNITS
from tools import desk_client as client

UID = 'L-a-1'
FINISHED = 'gap=' + UID + '&have=proof'


class FinishedClaimsTests(unittest.TestCase):
    setUp = assignment.AssignmentTests.setUp
    request = assignment.AssignmentTests.request
    next = assignment.AssignmentTests.next
    proof = assignment.AssignmentTests.proof
    reopen = assignment.AssignmentTests.reopen
    submission = assignment.AssignmentTests.submission

    def incumbent(self):
        with self.ledger.tx() as c:
            lid = self.ledger.next(c, B, START, unit=UID)['lease']['id']
            for t in (900, 1799):
                self.ledger.update(c, B, START + t, lid)
        self.now = START + HEAD_START - 1
        return lid

    def test_boundary_two_live_holders_capacity_and_idempotent_recovery(self):
        old = self.incumbent()
        self.next('unit=L-b-1')  # Finished proofs request extra work without --another.
        status, wait = self.request('next?' + FINISHED)
        self.assertEqual((status, wait['lease'], wait['retry_after_s']), (200, None, 1))
        self.now += 1
        self.assertIsNone(self.next('unit=' + UID + '&another=1'))
        new = self.next(FINISHED)
        self.assertEqual(self.next(FINISHED + '&another=1'), new)
        self.assertEqual(self.request('next?gap=L-d-1&have=proof')[1]['capacity'], 2)
        with self.ledger.tx() as c:
            self.assertTrue(self.ledger.update(c, B, self.now, old)['live'])
            self.assertEqual(self.ledger.next(c, B, self.now, proof_of=UID)['lease']['id'], old)
            self.assertIsNone(self.ledger.next(c, {'id': 3, 'login': 'third'}, self.now, unit=UID)['gap'])
            self.ledger.update(c, A, self.now, new['id'], 'submitted')
            self.assertTrue(self.ledger.lease(c, old, B, self.now)['live'])
            self.assertIsNone(self.ledger.next(c, {'id': 3, 'login': 'third'}, self.now, unit=UID)['gap'])
            self.assertEqual(c.execute('SELECT count(*) FROM leases').fetchone()[0], 3)

    def test_actual_reassignment_after_release_is_not_a_parallel_grant(self):
        with self.ledger.tx() as c:
            old = self.ledger.next(c, B, START, unit=UID)['lease']['id']
            self.ledger.update(c, B, START + 1, old, 'submitted')
        self.now += 2
        self.assertIsNotNone(self.next(FINISHED))
        with self.ledger.tx() as c:
            self.assertFalse(self.ledger.lease(c, old, B, self.now)['live'])
            self.assertEqual(c.execute('SELECT count(*) FROM parallel_claims').fetchone()[0], 0)

    def test_competing_writers_get_one_new_grant_and_cannot_park_a_third(self):
        incumbent = self.incumbent()
        self.now += 1
        def take(i):
            with self.ledger.tx() as c:
                return self.ledger.next(c, {'id': i, 'login': f'worker{i}'}, self.now, proof_of=UID)
        with ThreadPoolExecutor(2) as pool:
            grants = list(pool.map(take, (3, 4)))
        self.assertEqual(sum(bool(r['lease']) for r in grants), 1)
        wait = next(r for r in grants if not r['lease'])
        self.assertEqual(wait['retry_after_s'], HEAD_START)
        with self.ledger.tx() as c:
            self.assertTrue(self.ledger.lease(c, incumbent, B, self.now)['live'])

    def test_post_overlap_incumbent_witness_blocks_new_claims_but_never_scores(self):
        old = self.incumbent()
        self.now += 1
        new = self.next(FINISHED)
        self.now += 1
        event = self.submission(UID, old) | dict(actor_id=B['id'], login=B['login'])
        self.assertEqual(self.request('receipts', event, signed=True)[0], 200)
        self.assertEqual(self.next(FINISHED), new)  # A waiting PR does not void a held lease.
        self.now += WINDOW
        status, wait = self.request('next?' + FINISHED)
        self.assertEqual((status, wait['lease'], wait['retry_after_s']), (200, None, pending.WAIT - WINDOW))
        self.assertEqual(self.request('leaderboard')[1]['total_points'], 0)
        self.now += pending.WAIT - WINDOW
        self.assertNotEqual(self.next(FINISHED)['id'], new['id'])

    def test_frozen_price_for_either_winning_holder_survives_restart_and_callback_replay(self):
        old = self.incumbent()
        self.now += 1
        self.reopen([UNITS[0] | {'level': 'solid'}, *UNITS[1:]])
        new = self.next(FINISHED)['id']
        self.now += 1
        self.reopen(UNITS)
        with self.ledger.tx() as c:
            for actor, lid, points in [(B, old, 15), (A, new, 45)]:
                accepted, merged = self.proof(UID, actor, lid, 1)
                for first, second in [(accepted, merged), (merged, accepted)]:
                    with self.subTest(actor=actor, first=first['kind']):
                        c.execute('SAVEPOINT callbacks')
                        self.ledger.receipt(c, first)
                        self.assertEqual(self.ledger.leaderboard(c)['total_points'], 0)
                        for event in (second, first, second):
                            self.assertEqual(self.ledger.receipt(c, event)['points'], points)
                        board = self.ledger.leaderboard(c)
                        self.assertEqual((len(board['contributions']), board['total_points']), (1, points))
                        self.assertFalse(self.ledger.lease(c, old, B, self.now)['live'])
                        self.assertFalse(self.ledger.lease(c, new, A, self.now)['live'])
                        c.execute('ROLLBACK TO callbacks')
                        c.execute('RELEASE callbacks')

    def test_hard_prefers_open_then_hard_but_filters_and_recovery_take_precedence(self):
        self.reopen(UNITS + [UNITS[0] | dict(id='L-test-open', level='open')])
        first = self.next('hard=1')
        self.assertEqual(first['unit_id'], 'L-test-open')
        self.assertEqual(self.next('hard=1'), first)
        second = self.next('hard=1&another=1')
        self.assertEqual(second['unit_id'], 'L-b-1')
        with self.ledger.tx() as c:
            fallback = self.ledger.next(c, B, self.now, hard=True)
            self.assertEqual(fallback['gap']['level'], 'solid')
            exact = self.ledger.next(c, B, self.now, hard=True, level='warmup', another=True)
            self.assertEqual(exact['gap']['level'], 'warmup')

    def test_wire_validation_and_kind_dispatch(self):
        for q in ('hard=true', 'have=proof', 'gap=&have=proof', 'unit=L-a-1&gap=L-a-1',
                  'gap=L-a-1&have=maybe', 'have=proof&have=proof', 'kind=bogus', 'kind=cut&mode=refute'):
            self.assertEqual(self.request('next?' + q)[0], 400, q)
        with self.ledger.tx() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM leases').fetchone()[0], 0)
        search = UNITS[0] | dict(id='L-test-search', kind='search', search_range=[0, 1],
                                  statement='fun i : ℕ => 0 ≤ i ∧ i < 1 ∧ True')
        self.reopen(UNITS + [UNITS[0] | dict(id='L-test-value', kind='value'), search])
        for kind, expected in [('cut', 'L-b-1'), ('value', 'L-test-value'), ('search', 'L-test-search'),
                               ('refute', 'L-b-1'), ('prove', UID)]:
            lease = self.next('kind=' + kind)
            self.assertEqual(lease['unit_id'], expected)
            self.request('release', {'lease': lease['id'], 'reason': 'submitted'})
            self.now += 1


class SelectionClientTests(unittest.TestCase):
    setUp = clients.ClientTests.setUp
    enter_patch = clients.ClientTests.enter_patch
    copy_repo = clients.ClientTests.copy_repo
    cli = clients.ClientTests.cli
    replies = clients.ClientTests.replies

    def test_finished_cli_checks_before_request_and_never_edits_the_proof(self):
        root = self.copy_repo()
        unit = client._catalog()['L-fnd-1']
        uid = unit['id']
        self.desk.save_token('desk-secret')
        empty = {'gap': None, 'lease': None, 'retry_after_s': 7}
        result = {**clients.TARGET, 'gap': unit, 'lease': dict(id='1' * 32, unit_id=uid, expires_at=12345, price=45)}
        calls = self.replies((200, empty), (200, result))
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            self.cli('next', '--unit', uid, '--proof-of', uid)
        with self.assertRaisesRegex(client.DeskError, 'check'):
            self.cli('next', '--proof-of', uid)
        with patch.dict('os.environ', {'PBQP_DESK_URL': ''}), redirect_stderr(StringIO()):
            self.cli('take', uid)
        path = root / client.OUTSIDE / 'L_fnd_1.lean'
        checked_bytes = b'checked proof fixture\n'
        path.write_bytes(checked_bytes)
        with patch.object(client.subprocess, 'run'):
            self.cli('check', uid)
        path.write_bytes(b'changed')
        with self.assertRaisesRegex(client.DeskError, 'check'):
            self.cli('next', '--proof-of', uid)
        self.assertFalse(calls)
        path.write_bytes(checked_bytes)
        with self.assertRaisesRegex(client.DeskError, 'Retry after 7 s'):
            self.cli('next', '--proof-of', uid)
        self.assertFalse(self.desk.lease_path(uid).exists())
        self.cli('next', '--proof-of', uid, '--hard', '--kind', 'prove')
        self.assertEqual(parse_qs(urlsplit(calls[-1].full_url).query),
                         {'gap': [uid], 'have': ['proof'], 'hard': ['1'], 'kind': ['prove']})
        self.assertEqual(path.read_bytes(), checked_bytes)
        self.assertTrue(self.desk.lease_path(uid).exists())
        # Submit's automatic reclaim uses the identical checked bytes and wire mode.
        calls = self.replies((200, result))
        with redirect_stdout(StringIO()):
            client._claim_finished(self.desk, unit, None)
        self.assertEqual(parse_qs(urlsplit(calls[0].full_url).query),
                         {'gap': [uid], 'have': ['proof'], 'mode': ['check']})

    def test_tidy_preserves_claim_tokens_literals_and_line_endings(self):
        root = self.copy_repo()
        uid = 'L-deq-4'
        self.cli('value', uid, '1')
        path = root / client.OUTSIDE / 'L_deq_4.lean'
        literals = '''def sample' := ("-- /-", r##"/- literal --"##, '"', «x--/-» )'''
        header = '-- PBQP value 1\r\n'
        block = '/- outer /- inner -/ end -/'
        source = header + literals + ' -- gone\r\n' + 'x' + block + 'y\r\n'
        path.write_bytes(source.encode())
        self.cli('tidy', uid)
        expected = (header + literals + ' \r\n' + 'x' + ' ' * len(block) + 'y\r\n').encode()
        self.assertEqual(path.read_bytes(), expected)
        stamp = path.stat().st_mtime_ns
        self.cli('tidy', uid)
        self.assertEqual(path.stat().st_mtime_ns, stamp)
        invalid = expected + b'-- PBQP value 2\n'
        path.write_bytes(invalid)
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            self.cli('tidy', uid)
        self.assertEqual(path.read_bytes(), invalid)
        path.write_bytes(expected + b'/- unfinished')
        with self.assertRaises(subprocess.CalledProcessError):
            self.cli('tidy', uid)
        self.assertEqual(path.read_bytes(), expected + b'/- unfinished')

    def test_draft_elaboration_only_with_installed_lean(self):
        # No dependency download/build: a fresh package imports only Lean core.
        original = client.ROOT
        toolchain = (original / 'lean/lean-toolchain').read_text().strip()
        elan = Path(os.environ.get('ELAN_HOME') or Path.home() / '.elan')
        if not (elan / 'toolchains' / toolchain.replace('/', '--').replace(':', '---') / 'bin/lean').exists():
            self.skipTest('pinned Lean toolchain not installed')
        root = self.copy_repo()
        uid = 'L-fnd-1'
        with patch.dict(os.environ, {'PBQP_DESK_URL': ''}), redirect_stderr(StringIO()):
            self.cli('take', uid)
        (root / 'tools/bin').mkdir()
        for rel in ('tools/bin/lake', 'tools/build.sh', 'lean/lean-toolchain'):
            shutil.copy2(original / rel, root / rel)
        (root / 'lean/lakefile.toml').write_text('name = "draft_test"\n')
        path = root / client.OUTSIDE / 'L_fnd_1.lean'
        path.write_text('theorem PEqualBQP.Outside.L_fnd_1 : True := by\n  sorry\n')
        marker = root / '.pbqp-state' / (uid + '.checked.json')
        self.enter_patch(patch.dict(os.environ, {'PEQUALBQP_HOME': str(self.tmp / 'slots'),
                                                  'PATH': str(elan / 'bin') + os.pathsep + os.environ['PATH']}))
        self.assertIn('No proof recorded', self.cli('check', uid, '--allow-sorry'))
        self.assertFalse(marker.exists())
        with patch.object(self.desk, 'request') as req, self.assertRaisesRegex(client.DeskError, 'check'):
            client._claim_finished(self.desk, client._catalog()[uid], None)
        req.assert_not_called()
        marker.write_bytes(b'previous accepted result')
        path.write_text(path.read_text().replace('sorry', 'trivial'))
        self.cli('check', uid, '--allow-sorry')
        self.assertEqual(marker.read_bytes(), b'previous accepted result')
        for bad in ('exact False.elim True.intro', 'admit'):
            path.write_text('theorem PEqualBQP.Outside.L_fnd_1 : True := by\n  ' + bad + '\n')
            with self.assertRaises(subprocess.CalledProcessError):
                self.cli('check', uid, '--allow-sorry')
            self.assertEqual(marker.read_bytes(), b'previous accepted result')
        self.assertFalse(list((root / 'lean').rglob('L_fnd_1.olean')))
        path.write_text('theorem PEqualBQP.Outside.L_fnd_1 : True := by\n  sorry\n')
        with self.assertRaises(subprocess.CalledProcessError):
            self.cli('check', uid)  # Strict guard still refuses sorry.
        self.assertEqual(marker.read_bytes(), b'previous accepted result')

    def test_cut_checks_returned_capability_before_writing_and_selects_reduction_mode(self):
        root = self.copy_repo()
        units = client._catalog()
        self.desk.save_token('desk-secret')
        def grant(unit):
            return 200, {**clients.TARGET, 'gap': unit, 'lease': dict(id='1' * 32, unit_id=unit['id'], expires_at=12345, price=45)}
        calls = self.replies(grant(units['L-sep-1']), grant(units['L-fnd-1']))
        with self.assertRaises(client.DeskError):
            self.cli('next', '--kind', 'cut')
        self.assertFalse((root / client.OUTSIDE).exists())
        self.cli('next', '--kind', 'cut')
        self.assertEqual(parse_qs(urlsplit(calls[-1].full_url).query), {'kind': ['cut'], 'mode': ['reduce']})
        self.assertTrue((root / client.OUTSIDE / 'R_fnd_1_1.lean').is_file())
