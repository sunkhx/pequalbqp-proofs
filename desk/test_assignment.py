"""Regression tests for Desk assignment at the HTTP/SQLite transaction boundary."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import hmac
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from desk import auth, pending
from desk.ledger import Ledger, PREFIX, WINDOW, digest
from desk.server import Application, configured

A = {"id": 1, "login": "alice"}
B = {"id": 2, "login": "bob"}
START = 1_800_000_000
REPO = "fork/proofs"
KEY = b"k" * 32
UNITS = [
    dict(
        id="L-a-1",
        program="a",
        level="warmup",
        kind="prove",
        reductions=False,
        statement="A",
    ),
    dict(
        id="L-b-1",
        program="b",
        level="hard",
        kind="refute",
        reductions=True,
        statement="B",
    ),
    dict(
        id="L-c-1",
        program="c",
        level="solid",
        kind="prove",
        refutation=True,
        reductions=False,
        statement="C",
    ),
    dict(
        id="L-d-1",
        program="d",
        level="solid",
        kind="prove",
        reductions=False,
        statement="D",
    ),
]


class AssignmentTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "desk.sqlite"
        self.now = START
        self.ledger = Ledger(self.db, UNITS, REPO, clock=lambda: self.now)
        self.app = Application(self.ledger, "client", KEY, clock=lambda: self.now)
        with self.ledger.tx() as c:
            self.token = auth.mint(c, A, self.now)

    def request(self, path, body=None, *, signed=False, stream=io.BytesIO):
        raw = json.dumps(body).encode() if body is not None else b""
        route, _, query = path.partition("?")
        env = dict(
            PATH_INFO="/desk/" + route,
            QUERY_STRING=query,
            REQUEST_METHOD="POST" if body is not None else "GET",
            HTTP_AUTHORIZATION="Bearer " + self.token,
            CONTENT_TYPE="application/json",
            CONTENT_LENGTH=str(len(raw)),
        )
        env["wsgi.input"] = stream(raw)
        if signed:
            stamp = str(self.now)
            env["HTTP_X_PBQP_TIMESTAMP"] = stamp
            env["HTTP_X_PBQP_SIGNATURE"] = (
                "sha256="
                + hmac.digest(KEY, stamp.encode() + b"." + raw, "sha256").hex()
            )
        status = []
        res = json.loads(b"".join(self.app(env, lambda s, h: status.append(s))))
        return int(status[0][:3]), res

    def next(self, query=""):
        status, result = self.request("next?" + query)
        self.assertEqual(status, 200, result)
        return result["lease"]

    def test_retries_match_all_filters_and_extra_work_requires_another(self):
        first = self.next("unit=L-a-1")
        filters = (
            "program=b",
            "level=hard",
            "kind=refute",
            "mode=reduce",
            "mode=refute",
            "unit=L-b-1",
        )
        for query in filters:
            with self.subTest(query=query):
                status, error = self.request("next?" + query)
                self.assertEqual(status, 409)
                self.assertIn("--another", error["error"])
        self.assertEqual(self.request("next?unit=L-a-1&mode=reduce")[0], 409)
        self.assertIsNone(self.next("unit=L-a-1&mode=reduce&another=1"))
        self.assertEqual(self.next(), first)
        second = self.next("another=1&mode=reduce")
        self.assertEqual(second["unit_id"], "L-b-1")
        for query in filters:
            with self.subTest(recovery=query):
                self.assertEqual(self.next(query), second)
        self.assertEqual(self.next("unit=L-b-1&mode=reduce&another=1"), second)
        self.assertEqual(self.next("mode=check"), first)
        self.assertEqual(self.request("next?another=1")[1]["capacity"], 2)
        with self.ledger.tx() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM leases").fetchone()[0], 2)

    def reopen(self, units):
        self.app.ledger = self.ledger = Ledger(self.db, units, REPO)

    def submission(self, uid, lid):
        return dict(
            kind="seen",
            repo=REPO,
            pr=99,
            run_id=99,
            head="f" * 40,
            actor_id=A["id"],
            login=A["login"],
            seen_at=self.now,
            pending=dict(
                path=PREFIX + uid.replace("-", "_") + ".lean",
                opened_at=self.now,
                lease_id=lid,
            ),
        )

    def test_each_quantum_family_has_a_ranked_unit_distinct_from_its_fixture(self):
        units = json.loads((Path(__file__).resolve().parents[1] / 'units/season-1.json').read_bytes())['units']
        self.reopen(units)
        practice = {u['statement'] for u in units if u.get('practice_only')}
        for kind, level, uid, price in [('value', 'hard', 'L-deq-7', 140), ('refute', 'hard', 'L-bar-2', 140),
                                       ('search', 'solid', 'L-deq-8', 45)]:
            result = self.next(f'kind={kind}&level={level}')
            self.assertEqual((result['unit_id'], result['price']), (uid, price))
            self.assertNotIn(self.ledger.units[uid]['statement'], practice)
            if kind == 'search':
                later = self.next('kind=search&level=solid&another=1')
                self.assertEqual((later['unit_id'], later['price']), ('L-deq-9', 45))
                shards = [self.ledger.units[row['unit_id']] for row in (result, later)]
                self.assertEqual([u['search_range'] for u in shards], [[0, 512], [512, 4**5]])
                self.assertEqual(*[u['statement'].split(' ∧ ', 2)[2] for u in shards])
            self.assertEqual(self.request('release', {'lease': result['id'], 'reason': 'other'})[0], 200)

    def test_search_range_matches_its_frozen_lean_predicate(self):
        units = json.loads((Path(__file__).resolve().parents[1] / 'units/season-1.json').read_bytes())['units']
        u = next(u for u in units if u['kind'] == 'search')
        for bounds in (None, [], [0], [0, 0], [1, 0], [False, 2], ['0', 2], [-1, 2], [0, 10001], [0, 3]):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, 'search range'):
                self.reopen([dict(u, search_range=bounds)])

    def test_search_shards_and_exhausted_reports(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / 'units/season-1.json').read_bytes())['units']
        self.reopen(catalog)
        status, first = self.request('next?kind=search&mode=check')
        self.assertEqual(status, 200)
        self.assertEqual(first['gap']['search_range'], [0, 2])
        lid = first['lease']['id']
        self.assertEqual(self.next('kind=search')['id'], lid)
        second = self.next('another=1&kind=search')
        self.assertEqual(self.ledger.units[second['unit_id']]['search_range'], [2, 4])
        self.assertEqual(self.request('release', {'lease': second['id'], 'reason': 'missing_lemma'})[0], 200)
        report = {'lease': lid, 'reason': 'exhausted'}
        # Run an exact integer-matrix search over the two assigned shards. Its hash
        # identifies the reported program; the independent Lean cases establish the result.
        program = b'''import sys
I = ((1,0),(0,1))
X = ((0,1),(1,0))
Z = ((1,0),(0,-1))
words = [[], [Z], [X], [X,Z]]
for code in range(int(sys.argv[1]), int(sys.argv[2])):
    matrix = I
    for gate in words[code]:
        matrix = tuple(tuple(sum(gate[i][k]*matrix[k][j] for k in range(2))
                             for j in range(2)) for i in range(2))
    if matrix == X:
        print(code)
'''
        for bounds, output in [(first['gap']['search_range'], b''), ([2, 4], b'2\n')]:
            self.assertEqual(subprocess.check_output([sys.executable, '-I', '-', *map(str, bounds)], input=program), output)
        sha = sha256(program).hexdigest()
        for fields in ({}, {'program_sha256': None}, {'program_sha256': 5}, {'program_sha256': sha.upper()},
                       {'program_sha256': sha[:-1]}, {'program_sha256': sha, 'search_range': [0, 4]},
                       {'program_sha256': sha, 'reason': 'other'}):
            with self.subTest(fields=fields):
                self.assertEqual(self.request('release', report | fields)[0], 400)
                self.assertTrue(self.request('lease?id=' + lid)[1]['live'])
        status, evidence = self.request('release', report | {'program_sha256': sha})
        self.assertEqual(status, 200)
        self.assertEqual((evidence['evidence'], evidence['search_range'], evidence['program_sha256']),
                         ('self_reported', [0, 2], sha))
        self.reopen(catalog)
        self.assertEqual(self.request('lease?id=' + lid)[1], evidence)
        self.assertEqual(self.request('row?gap=' + first['gap']['id'])[1]['status'], 'open')
        self.assertEqual(self.next('kind=search')['unit_id'], second['unit_id'])
        with self.ledger.tx() as c:
            other = self.ledger.next(c, B, self.now, kind='search')
            self.assertEqual(other['gap']['search_range'], [0, 2])
            self.assertEqual(c.execute('SELECT count(*) FROM contributions').fetchone()[0], 0)
        value = self.next('kind=value&another=1')
        self.assertEqual(self.request('release', dict(report, lease=value['id'], program_sha256=sha))[0], 400)

    def test_capacity_counts_checked_direct_work_minus_only_recent_natural_expiry(self):
        other = [
            UNITS[0] | {"id": f"L-z-{i}", "practice_only": i == 5} for i in range(1, 6)
        ]
        self.reopen(UNITS + other)
        with self.ledger.tx() as c:
            for i, u in enumerate(other, 1):
                for event in self.proof(u["id"], A, None, i):
                    self.ledger.receipt(c, event)
            # Four unleased verified direct proofs count, not the public practice proof.
            self.assertEqual(self.ledger.capacity(c, A, self.now), 6)
        self.next("unit=L-a-1")
        self.next("unit=L-b-1&another=1")
        submitted = self.next("unit=L-c-1&another=1")["id"]
        released = self.next("unit=L-d-1&another=1")["id"]
        seen = self.submission("L-c-1", submitted)
        self.assertEqual(self.request("receipts", seen, signed=True)[0], 200)
        self.assertEqual(
            self.request(
                "receipts",
                seen | dict(kind="closed", closed_at=self.now, run_id=100),
                signed=True,
            )[0],
            200,
        )
        self.assertEqual(
            self.request("release", {"lease": released, "reason": "other"})[0], 200
        )
        self.reopen([u for u in UNITS + other if u["id"] != "L-b-1"])
        self.now += WINDOW
        with self.ledger.tx() as c:
            self.assertEqual(self.ledger.capacity(c, A, self.now), 5)
            self.ledger.next(
                c, B, self.now, program="a"
            )  # Normal reuse does not forgive abandonment.
            self.assertEqual(self.ledger.capacity(c, A, self.now + 3599), 5)
            self.assertEqual(self.ledger.capacity(c, A, self.now + 3600), 6)
            self.assertEqual(self.ledger.capacity(c, B, self.now + 3599), 2)

    def test_pending_blocks_new_dispatch_not_recovery_and_expires_on_boundary(self):
        uid = "L-a-1"
        old = self.next("unit=" + uid)
        self.assertEqual(
            self.request("receipts", self.submission(uid, old["id"]), signed=True)[0],
            200,
        )
        self.assertEqual(self.next("program=a"), old)
        self.now += WINDOW
        status, empty = self.request("next?program=a")
        self.assertEqual(
            (status, empty["lease"], empty["retry_after_s"]),
            (200, None, pending.WAIT - WINDOW),
        )
        self.assertNotIn(uid, [r["unit"] for r in empty["nearest"]])
        self.now = START + pending.WAIT
        self.assertNotEqual(self.next("program=a")["id"], old["id"])

    def test_nearest_is_bounded_available_ranked_advice_not_an_assignment(self):
        # Two solid proofs at different prices; a refute-only warmup must not displace either.
        catalog = [
            UNITS[0],
            UNITS[1] | {"level": "warmup"},
            *UNITS[2:],
            UNITS[0] | {"id": "L-e-1"},
            UNITS[0] | {"id": "L-f-1", "level": "hard", "depends_on": ["L-d-1"]},
            UNITS[0] | {"id": "L-g-1", "level": "open"},
        ]
        self.reopen(catalog)
        with self.ledger.tx() as c:
            self.ledger.next(c, B, self.now, unit="L-a-1")
        status, empty = self.request("next?unit=L-a-1")
        self.assertEqual((status, empty["gap"], empty["lease"]), (200, None, None))
        self.assertEqual(
            empty["nearest"],
            [
                dict(unit="L-e-1", level="warmup", price=15),
                dict(unit="L-d-1", level="solid", price=65),
                dict(unit="L-c-1", level="solid", price=45),
            ],
        )
        with self.ledger.tx() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM leases").fetchone()[0], 1)

    def test_legacy_settlement_requires_offline_reconciliation(self):
        lid = self.next()["id"]
        with self.ledger.tx() as c:
            c.execute(
                "UPDATE leases SET ended=?,reason='settled' WHERE id=?", (self.now, lid)
            )
        with self.assertRaisesRegex(ValueError, "preserve the database.*offline"):
            Ledger(self.db, UNITS, REPO)
        with self.ledger.tx() as c:
            self.assertEqual(
                tuple(
                    c.execute(
                        "SELECT ended,reason FROM leases WHERE id=?", (lid,)
                    ).fetchone()
                ),
                (self.now, "settled"),
            )

    def test_modes_match_the_kernel_routes_before_any_grant(self):
        self.assertEqual(self.request("next?mode=unknown")[0], 400)
        for query in (
            "mode=check&kind=refute",
            "mode=reduce&unit=L-a-1",
            "mode=refute&program=a",
        ):
            self.assertIsNone(self.next(query))
        self.assertEqual(self.next("mode=refute&kind=prove")["unit_id"], "L-c-1")

    def test_catalog_restart_with_replaced_and_removed_statements(self):
        changed = self.next("unit=L-a-1")["id"]
        removed = self.next("unit=L-b-1&another=1")["id"]
        catalog = [UNITS[0] | {"statement": "A revised"}, *UNITS[2:]]
        self.app.ledger = self.ledger = Ledger(self.db, catalog, REPO)
        for uid, lid in (("L-a-1", changed), ("L-b-1", removed)):
            status, view = self.request("lease?id=" + lid)
            self.assertEqual(
                (status, view["live"], view["withdrawn"]), (200, False, True)
            )
            for path, body in (("beat", {"lease": lid}), ("next?unit=" + uid, None)):
                status, res = self.request(path, body)
                self.assertEqual((status, res["withdrawn"]), (410, True))
        # Neither a stale busy interval nor its priority window reserves a revised goal.
        with self.ledger.tx() as c:
            new = self.ledger.next(c, B, self.now, unit="L-a-1")
            self.assertEqual(new["gap"]["statement"], "A revised")
            self.assertNotEqual(new["lease"]["id"], changed)
        self.assertEqual(self.next()["unit_id"], "L-c-1")
        self.assertEqual(self.next("another=1")["unit_id"], "L-d-1")

    def test_waiting_writer_cannot_renew_using_prelock_time(self):
        lid = self.next("unit=L-a-1")["id"]
        self.now += WINDOW - 1
        begin = Event()
        connect = self.ledger.connect

        def traced_connect():
            conn = connect()
            conn.set_trace_callback(
                lambda sql: begin.set() if sql == "BEGIN IMMEDIATE" else None
            )
            return conn

        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.ledger.tx(), patch.object(self.ledger, "connect", traced_connect):
                pending = pool.submit(self.request, "beat", {"lease": lid})
                self.assertTrue(begin.wait(5), "request never reached the write lock")
                self.now += 1
            status, res = pending.result(timeout=5)
        self.assertEqual((status, res["withdrawn"]), (410, False))
        self.assertEqual(self.request("lease?id=" + lid)[1]["expires_at"], self.now)

    def test_slow_request_cannot_revive_a_lease_after_reassignment(self):
        lid = self.next("unit=L-a-1")["id"]
        self.now += WINDOW - 1
        test = self

        class SlowBody(io.BytesIO):
            def read(self, size):
                test.now += 1
                with test.ledger.tx() as c:
                    new = test.ledger.next(c, B, test.now, program="a")
                    test.assertEqual(new["lease"]["unit_id"], "L-a-1")
                return super().read(size)

        self.assertEqual(self.request("beat", {"lease": lid}, stream=SlowBody)[0], 410)
        self.assertFalse(self.request("lease?id=" + lid)[1]["live"])
        self.assertIsNone(self.next("program=a"))

    def proof(self, uid, actor, lid, pr, cut=False):
        name = uid.replace("-", "_")
        if cut:
            name = "R" + name[1:] + "_" + str(pr)
        common = dict(
            repo=REPO,
            pr=pr,
            head=f"{pr:040x}",
            base="b" * 40,
            path=PREFIX + name + ".lean",
            actor_id=actor["id"],
            login=actor["login"],
            sha256="f" * 64,
            run_id=pr,
        )
        return (
            dict(
                common,
                kind="accepted",
                environment=self.ledger.environment,
                unit=uid,
                statement_sha256=digest(self.ledger.units[uid]["statement"]),
                head_seen_at=self.now,
            ),
            dict(
                common,
                kind="merged",
                lease_id=lid,
                merge_sha="c" * 40,
                opened_at=self.now,
                merged_at=self.now,
            ),
        )

    def test_reprojected_reduction_cannot_revive_a_superseded_grant(self):
        uid = "L-b-1"
        delayed = []
        for i in range(3):
            rival = {"id": 10 + i, "login": f"rival{i}"}
            with self.ledger.tx() as c:
                lid = self.ledger.next(c, rival, self.now, program="b")["lease"]["id"]
                delayed.extend(self.proof(uid, rival, lid, i + 1, cut=True))
                self.ledger.update(c, rival, self.now, lid, "submitted")
            self.now += 1
        old = self.next("program=b")["id"]
        self.next("another=1&unit=L-a-1")  # Now at capacity.
        self.assertEqual(self.request("next?another=1")[0], 409)
        with self.ledger.tx() as c:
            accepted, merged = self.proof(uid, A, old, 4, cut=True)
            self.ledger.receipt(c, accepted)
            self.assertGreater(self.ledger.receipt(c, merged)["points"], 0)
        view = self.request("lease?id=" + old)[1]
        self.assertEqual(
            (view["live"], view["withdrawn"], view["reason"]), (False, False, "settled")
        )
        self.assertEqual(self.request("beat", {"lease": old})[0], 410)
        self.assertEqual(self.next("another=1&unit=L-c-1")["unit_id"], "L-c-1")
        with self.ledger.tx() as c:
            # A different owner can reserve the just-paid unit in the same second.
            new = self.ledger.next(c, B, self.now, program="b")["lease"]["id"]
            for event in delayed:
                self.ledger.receipt(c, event)
            self.assertEqual(
                c.execute("SELECT points FROM contributions WHERE pr=4").fetchone()[0],
                0,
            )
            self.assertEqual(
                tuple(
                    c.execute(
                        "SELECT ended,reason FROM leases WHERE id=?", (old,)
                    ).fetchone()
                ),
                (None, None),
            )
            self.assertTrue(self.ledger.lease(c, new, B, self.now)["live"])
        self.assertFalse(self.request("lease?id=" + old)[1]["live"])
        self.assertEqual(self.request("beat", {"lease": old})[0], 410)
        self.assertEqual(self.request("next?program=b")[0], 409)

    def test_conflict_commits_signed_merge_before_http_409(self):
        uid = "L-a-1"
        lid = self.next("unit=" + uid)["id"]
        accepted, merged = self.proof(uid, A, lid, 7)
        self.assertEqual(self.request("receipts", accepted, signed=True)[0], 200)
        status, res = self.request(
            "receipts", merged | {"sha256": "d" * 64}, signed=True
        )
        self.assertEqual((status, res["state"]), (409, "conflict"))
        with self.ledger.tx() as c:
            self.assertTrue(self.ledger.closed(c, uid))
            self.assertEqual(
                c.execute("SELECT count(*) FROM contributions").fetchone()[0], 0
            )
        self.assertTrue(self.request("lease?id=" + lid)[1]["withdrawn"])

    def test_configured_next_advertises_fork_target_on_grant_and_retry(self):
        env = dict(
            PBQP_DESK_DB=str(self.db),
            PBQP_DESK_REPO=REPO,
            PBQP_GITHUB_CLIENT_ID="client",
            PBQP_DESK_RECEIPT_KEY=KEY.decode(),
        )
        with patch.dict(os.environ, env):
            for branch in (None, "trunk"):
                if branch is None:
                    os.environ.pop("PBQP_DESK_BASE_BRANCH", None)
                else:
                    os.environ["PBQP_DESK_BASE_BRANCH"] = branch
                self.app = configured()
                self.app.clock = lambda: self.now
                for _ in range(2):
                    status, res = self.request("next")
                    self.assertEqual(
                        (status, res["repo"], res["base_branch"]),
                        (200, REPO, branch or "main"),
                    )
                    self.assertTrue(res["lease"]["live"])
