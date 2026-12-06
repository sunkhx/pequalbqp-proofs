"""A base-only refresh carries the original lease, never another proof's timestamp."""
from contextlib import chdir
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_desk_receipt as sender
import test_proof_pr as intake
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from desk import test_assignment as assignment  # noqa: E402
from desk.ledger import digest  # noqa: E402


class BaseRefresh(unittest.TestCase):
    def test_two_contributors_one_base_with_signed_reordered_receipts(self):
        desk = assignment.AssignmentTests()
        desk.setUp()
        self.addCleanup(desk.doCleanups)
        fixture = intake.ProofPR()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        if os.getenv('PBQP_TEST_KERNEL'):
            fixture.isolate_kernel()
        self.enterContext(chdir(fixture.repo))

        def git(*args):
            return subprocess.check_output(['git', *args], text=True).strip()

        def commit(paths, *parents):
            if parents:
                git('read-tree', parents[-1])
            for name, contents in paths.items():
                path = Path(name)
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_text(contents)
                git('add', '--', name)
            return git('commit-tree', git('write-tree'), '-m', 'fixture', *(v for p in parents for v in ('-p', p)))

        def deliver(e):
            status, r = desk.request('receipts', e, signed=True)
            self.assertEqual(status, 200, r)
            return r

        desk.ledger.units = {k: dict(v, statement='True', imports=['PEqualBQP.Defs']) for k, v in desk.ledger.units.items()}
        base = commit({'units/season-1.json': json.dumps({'units': list(desk.ledger.units.values())})}, fixture.base)
        outside = 'lean/PEqualBQP/Outside/'
        first, second = outside + 'L_a_1.lean', outside + 'L_d_1.lean'
        alice, bob = assignment.A, assignment.B
        ua, ub = 'L-a-1', 'L-d-1'
        da, db = [f'import PEqualBQP.Defs\ntheorem PEqualBQP.Outside.{Path(path).stem} : True := by trivial\n' for path in (first, second)]
        ha, hb = commit({first: da}, base), commit({second: db}, base)
        with desk.ledger.tx() as c:
            la = desk.ledger.next(c, alice, desk.now, unit=ua)['lease']['id']
            lb = desk.ledger.next(c, bob, desk.now, unit=ub)['lease']['id']
        opened = desk.now + 2
        def event(actor, pr, lease, h, b, now, merge=None):
            def iso(t):
                return datetime.fromtimestamp(t, timezone.utc).isoformat()
            return dict(number=pr, repository=dict(default_branch='main', full_name=desk.ledger.repo),
                        action='closed' if merge else 'opened' if now == opened else 'synchronize',
                        pull_request=dict(base=dict(ref='main', sha=b), head=dict(sha=h), user=actor,
                                          created_at=iso(opened), updated_at=iso(now), merged_at=iso(now),
                                          merged=bool(merge), merge_commit_sha=merge, body='Lease: ' + lease))

        def env(uid, path, data, run):
            return dict(GITHUB_RUN_ID=str(run), UNIT=uid, PROOF_PATH=path, PROOF_ENVIRONMENT=desk.ledger.environment,
                        PROOF_SHA256=hashlib.sha256(data.encode()).hexdigest(), STATEMENT_SHA256=digest(desk.ledger.units[uid]['statement']))

        def verify(current, head, path, proofenv):
            if not os.getenv('PBQP_TEST_KERNEL'):
                return  # The fast suite injects a kernel result; hosted research CI runs both real checks.
            fixture.base, fixture.head, fixture.rel = current, head, Path(path)
            git('checkout', '-q', '-f', '--detach', current)
            self.assertFalse(git('ls-tree', current, '--', path))
            # commit() may have left a fixture file that is not tracked by current.
            Path(path).unlink(missing_ok=True)
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                intake.pr.prepare(work, current, head, api=fixture.api, root=fixture.repo)
                meta = json.loads((work / 'input.json').read_bytes())
                intake.pr.judge(work, meta, root=fixture.repo)
                self.assertEqual((meta['sha256'], digest((work / 'statement').read_text()), (work / 'environment').read_text()),
                                 (proofenv['PROOF_SHA256'], proofenv['STATEMENT_SHA256'], proofenv['PROOF_ENVIRONMENT']))

        ea, eb = env(ua, first, da, 100), env(ub, second, db, 101)
        a, b = event(alice, 1, la, ha, base, opened), event(bob, 2, lb, hb, base, opened)
        receipt = sender.desk.receipt
        witness = receipt('seen', b, eb)
        desk.now += 5
        with desk.ledger.tx() as c:
            for who, lid in [(alice, la), (bob, lb)]:
                desk.ledger.update(c, who, desk.now, lid, 'submitted')
        verify(base, ha, first, ea)
        deliver(receipt('accepted', a, ea))
        am = commit({}, base, ha)  # A conventional merge has base as first parent.
        self.assertEqual(deliver(receipt('merged', event(alice, 1, la, ha, base, desk.now+1, am), ea))['points'], 15)
        fresh = commit({second: db}, hb, am)
        landed = commit({}, am, fresh)
        verify(am, fresh, second, eb)
        accepted = receipt('accepted', event(bob, 2, lb, fresh, am, desk.now+10), eb)
        self.assertEqual(accepted['refresh_of'], dict(head=hb, base=base))
        merged = receipt('merged', event(bob, 2, lb, fresh, am, desk.now+20, landed), eb)
        deliver(merged)
        self.assertEqual(deliver(accepted)['points'], 0)
        for wrong in [dict(witness, pr=3), dict(witness, actor_id=alice['id']), dict(witness, head=ha),
                      dict(witness, submission=dict(witness['submission'], base=am)),
                      dict(witness, submission=dict(witness['submission'], lease_id=la)),
                      dict(witness, seen_at=desk.now+1)]:
            deliver(wrong)
            self.assertEqual(deliver(accepted)['points'], 0)
        deliver(witness)
        self.assertEqual(deliver(accepted)['points'], 45)
        deliver(merged)
        deliver(witness)
        self.assertEqual(desk.request('leaderboard')[1]['total_points'], 60)

        for path in ['catalog', 'lean/lean-toolchain', 'lean/PEqualBQP/Defs.lean', outside + 'R_d_1_1.lean']:
            other = commit({path: 'changed'}, am)
            bad = commit({second: db}, hb, other)
            with self.assertRaisesRegex(ValueError, 'frozen base input'):
                receipt('accepted', event(bob, 2, lb, bad, other, desk.now+11), eb)
        bad = commit({second: db + '-- changed\n'}, hb, am)
        with self.assertRaisesRegex(ValueError, 'proof bytes'):
            receipt('accepted', event(bob, 2, lb, bad, am, desk.now+11), env(ub, second, db + '-- changed\n', 250))
        third = commit({outside + 'L_e_1.lean': 'third'}, am)
        refreshed_again = commit({second: db}, fresh, third)
        latest = event(bob, 2, lb, refreshed_again, third, desk.now+12)
        self.assertEqual(receipt('accepted', latest, eb)['refresh_of'], accepted['refresh_of'])
        # Match authoritative.yml: the accepted job gets PR_COMMITS + 1 levels,
        # not the full repository. Root witness verification must still work.
        git('update-ref', 'refs/heads/fixture-proof', refreshed_again)
        count = int(git('rev-list', '--count', refreshed_again, '^' + third))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path.cwd()
            with chdir(tmp):
                git('init', '-q')
                git('fetch', '-q', '--no-tags', '--depth=' + str(count+1), root.as_uri(), 'refs/heads/fixture-proof')
                self.assertEqual(receipt('accepted', latest, eb)['refresh_of'], accepted['refresh_of'])
