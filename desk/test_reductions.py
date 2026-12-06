"""Receipt projection and dispatch regressions. The real checker loop is test_reduction_loop.py."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from desk import frozen, reductions
from desk.ledger import Ledger, DeskError, digest
from desk.public import public_read


class ReductionLedger(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.parent = dict(
            id="L-test-parent",
            program="test",
            kind="prove",
            level="solid",
            reductions=True,
            imports=["PEqualBQP.Defs"],
            statement="True ∧ True",
        )
        self.env = "1" * 64
        self.ledger = Ledger(
            Path(self.temp) / "desk", [self.parent], "test/proofs", clock=lambda: 1, environment=self.env
        )
        self.uid = self.parent["id"]

    def events(self, pr, actor, goal, uid, slot=None, children=None, lid=None, merged=None):
        stem = uid.replace("-", "_") if slot is None else f"R_{uid[2:].replace('-', '_')}_{slot}"
        common = dict(
            repo=self.ledger.repo,
            pr=pr,
            actor_id=actor,
            login=f"user{actor}",
            head=f"{pr:040x}",
            base="b" * 40,
            path=frozen.OUTSIDE + stem + ".lean",
            sha256=f"{pr:064x}",
            run_id=pr,
        )
        a = dict(
            common,
            kind="accepted",
            unit=uid,
            environment=self.env,
            statement_sha256=digest(goal),
            head_seen_at=pr + 10,
        )
        if children is not None:
            a["reduction"] = dict(
                environment=self.env,
                imports=self.parent["imports"],
                children=list(children),
                statement=goal,
                practice_only=False,
            )
        m = dict(
            common,
            kind="merged",
            opened_at=pr + 10,
            merged_at=merged or pr + 100,
            merge_sha=f"{pr + 50:040x}",
            lease_id=lid,
        )
        return a, m

    def cut(self, pr, actor, kids, **kw):
        return self.events(pr, actor, self.parent["statement"], self.uid, slot=pr, children=kids, **kw)

    def child(self, pr, text, **kw):
        k = frozen.child(text, self.parent["imports"], self.env, False)
        return self.events(pr, pr, text, k["id"], **kw)

    def send(self, event):
        with self.ledger.tx() as c:
            return self.ledger.receipt(c, event)

    def read(self, path, **query):
        return public_read(self.ledger, "/desk/" + path, query, 10)

    def lease(self, uid, actor):
        with self.ledger.tx() as c:
            return self.ledger.next(c, dict(id=actor, login=f"user{actor}"), 10, unit=uid)["lease"]

    def cert(self, plan):
        return dict(
            kind="composed",
            repo=self.ledger.repo,
            plan=frozen.fingerprint(plan),
            revision="c" * 40,
            run_id=77,
            proof_sha256=frozen.sha(reductions.composition(plan, self.parent["statement"])[1]),
        )

    def test_out_of_order_cert_missing_child_replay_and_disputed_source(self):
        lid = self.lease(self.uid, 1)["id"]
        cut = self.cut(1, 1, ["True", "1 = 1"], lid=lid)
        children = [self.child(2, "True"), self.child(3, "1 = 1")]
        plan = dict(
            parent=self.uid,
            goal=digest(self.parent["statement"]),
            environment=self.env,
            inputs=[reductions.input_ref(a, m) for a, m in (cut, *children)],
        )
        cert = self.cert(plan)
        self.send(cert)
        self.send(children[0][1])
        self.send(children[0][0])
        self.send(cut[1])
        self.assertNotIn("reduction", [u["program"] for u in self.read("board")["units"]])
        self.assertEqual(self.send(cut[0])["points"], 0)
        self.send(children[1][0])
        self.assertEqual(self.read("leaderboard")["compositions"], {})
        self.assertEqual(self.read("row", gap=self.uid)["status"], "leased")
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(self.send, [children[1][1], cert, children[1][1]]))
        self.assertEqual(self.read("leaderboard")["total_points"], 11)
        self.assertEqual(self.read("leaderboard")["compositions"][self.uid]["plan"], cert["plan"])
        self.assertEqual(self.read("row", gap=self.uid)["status"], "landed")
        with self.assertRaises(DeskError):
            self.lease(self.uid, 4)
        self.assertEqual(self.send(children[0][0] | {"sha256": "f" * 64})["state"], "conflict")
        self.assertEqual(self.read("leaderboard")["total_points"], 0)
        self.assertEqual(self.read("leaderboard")["compositions"], {})

    def test_dedup_actor_and_unordered_set_independent_of_paid_slots(self):
        events = [
            self.cut(i, author, kids)
            for i, (author, kids) in enumerate(
                [
                    (1, ["True", "P"]),
                    (1, ["Q", "R"]),
                    (2, ["P", "True"]),
                    (3, ["P", "S"]),
                    (4, ["T", "U"]),
                    (5, ["V", "W"]),
                ],
                1,
            )
        ]
        for a, m in reversed(events):
            self.send(a)
            self.send(m)
        rows = self.read("board", program="reduction")["units"]
        self.assertEqual({k["statement"] for k in rows}, {"True", "P", "S", "T", "U"})
        self.assertEqual(len(next(k for k in rows if k["statement"] == "P")["origins"]), 2)
        uid = rows[0]["id"]
        self.assertEqual(self.lease(uid, 21)["unit_id"], uid)
        with self.ledger.tx() as c:
            self.assertIsNone(
                self.ledger.next(c, dict(id=22, login="other"), 10, unit=uid, mode="reduce")["gap"]
            )
        self.assertEqual(self.read("leaderboard")["total_points"], 0)

    def test_direct_proof_and_two_compositions_compete_in_merge_order(self):
        for pair in [
            self.cut(1, 1, ["P", "Q"]),
            self.cut(2, 2, ["P", "R"]),
            self.child(3, "P"),
            self.child(5, "R"),
            self.child(4, "Q"),
        ]:
            for e in pair:
                self.send(e)
        keys = self.read("compositions")
        plans = sorted((self.read("compositions", plan=k) for k in keys), key=lambda p: p["inputs"][0]["pr"])
        self.assertEqual(len(plans), 2)
        self.send(self.cert(plans[1]))
        self.send(self.cert(plans[0]))
        self.assertEqual(self.read("leaderboard")["compositions"][self.uid]["authors"][0]["pr"], 1)
        direct = self.events(8, 8, self.parent["statement"], self.uid, merged=103)
        self.send(direct[1])
        self.send(direct[0])
        self.assertEqual(self.read("leaderboard")["compositions"], {})
        self.assertEqual(self.read("compositions"), [])

    def test_new_environment_reopens_parent_without_rewriting_earned_credit(self):
        cut = self.cut(1, 1, ["P", "Q"], lid=self.lease(self.uid, 1)["id"])
        for pair in (cut, self.child(2, "P"), self.child(3, "Q")):
            for event in pair:
                self.send(event)
        (key,) = self.read("compositions")
        cert = self.cert(self.read("compositions", plan=key))
        self.send(cert | {"proof_sha256": "e" * 64, "run_id": 78})
        self.assertEqual(self.read("leaderboard")["total_points"], 0)
        self.assertEqual(self.read("compositions"), [key])
        self.send(cert)
        self.ledger = Ledger(self.ledger.db, [self.parent], self.ledger.repo, environment="3" * 64)
        self.send(cert)
        board = self.read("leaderboard")
        self.assertEqual(board["total_points"], 11)
        self.assertEqual(board["compositions"], {})
        self.assertIn(key, board["archived_compositions"])
        self.assertEqual(self.read("board", program="reduction")["units"], [])
        self.assertEqual(self.read("row", gap=self.uid)["status"], "open")

    def test_later_direct_award_and_disputed_composition_are_reprojected(self):
        lid = self.lease(self.uid, 9)["id"]
        direct = self.events(9, 9, self.parent["statement"], self.uid, lid=lid)
        for pair in (direct, self.child(2, "P"), self.child(3, "Q"), self.cut(1, 1, ["P", "Q"])):
            for e in pair:
                self.send(e)
        self.assertEqual(self.read("leaderboard")["total_points"], 45)
        (key,) = self.read("compositions")
        cert = self.cert(self.read("compositions", plan=key))
        self.send(cert)
        self.assertEqual(self.send(direct[1])["reason"], "already_composed")
        self.assertEqual(self.read("leaderboard")["total_points"], 0)
        self.assertEqual(self.send(cert | {"proof_sha256": "d" * 64})["state"], "conflict")
        self.assertEqual(self.read("leaderboard")["total_points"], 45)
        self.send(cert | {"run_id": 88})
        self.assertEqual(self.read("leaderboard")["total_points"], 0)

    def test_child_pending_pr_on_losing_route_withdraws_after_parent_completion(self):
        for pair in (self.cut(1, 1, ['P', 'Q']), self.cut(2, 2, ['P', 'R']), self.child(3, 'P'), self.child(4, 'Q')):
            for event in pair:
                self.send(event)
        uid = frozen.child('R', self.parent['imports'], self.env, False)['id']
        lid = self.lease(uid, 6)['id']
        late, merge = self.child(6, 'R', lid=lid)
        seen = {k: late[k] for k in ('repo', 'pr', 'head', 'actor_id', 'login', 'run_id')}
        self.send(dict(seen, kind='seen', seen_at=16, pending=dict(path=late['path'], lease_id=lid, opened_at=16)))
        self.assertEqual(public_read(self.ledger, '/desk/row', {'gap': uid}, 16)['status'], 'pr_pending')
        key, = self.read('compositions')
        self.send(self.cert(self.read('compositions', plan=key)))
        self.assertEqual(self.read('row', gap=uid)['status'], 'withdrawn')
        self.send(late)
        result = self.send(merge)
        self.assertEqual((result['points'], result['reason']), (0, 'parent_already_solved'))

    def test_full_length_unicode_receipt_fits_its_route(self):
        import hmac
        import io
        import json
        from desk.server import Application

        kids = ["𝛼" * 1999 + str(i) for i in range(4)]
        a, m = self.cut(1, 1, kids)
        data = json.dumps(a).encode()
        self.assertGreater(len(data), 90000)
        key = b"x" * 32
        env = dict(
            PATH_INFO="/desk/receipts",
            REQUEST_METHOD="POST",
            CONTENT_LENGTH=str(len(data)),
            CONTENT_TYPE="application/json",
            HTTP_X_PBQP_TIMESTAMP="10",
            HTTP_X_PBQP_SIGNATURE="sha256=" + hmac.digest(key, b"10." + data, "sha256").hex(),
        )
        env["wsgi.input"] = io.BytesIO(data)
        app = Application(self.ledger, "test", key, lambda: 10)
        self.assertEqual(app.route(env)["state"], "awaiting_merge")
        self.send(m)
        self.assertEqual(
            {u["statement"] for u in self.read("board", program="reduction")["units"]}, set(kids)
        )
        with self.assertRaises(DeskError) as err:
            app.route(env | {"PATH_INFO": "/desk/beat"})
        self.assertEqual(err.exception.status, 413)

    def test_legacy_cut_stale_environment_statement_and_malformed_children(self):
        a, m = self.cut(1, 1, ["P", "Q"], lid=self.lease(self.uid, 1)["id"])
        for kids in ([], ["P"], ["P", "P"], ["P", "Q", "R", "S", "T"], ["a\nb", "Q"]):
            with self.assertRaises(DeskError):
                self.send(a | {"reduction": a["reduction"] | {"children": kids}})
        for pr, overrides in [(2, {"environment": "2" * 64}), (3, {"imports": []})]:
            x, y = self.cut(pr, pr, ["P", "Q"])
            self.send(
                x
                | {
                    "environment": overrides.get("environment", self.env),
                    "reduction": x["reduction"] | overrides,
                }
            )
            self.send(y)
        x, y = self.cut(4, 4, ["P", "Q"])
        with self.assertRaises(DeskError):
            self.send(x | {"statement_sha256": "f" * 64})
        self.send(y)
        del a["reduction"]
        self.send(a)
        self.assertEqual(self.send(m)["points"], 11)
        self.assertEqual(self.read("board", program="reduction")["units"], [])
