import copy
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import hmac
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from desk.ledger import COOLDOWN, DeskError, Ledger, MAX_AGE, PREFIX, WINDOW, digest

ROOT = Path(__file__).resolve().parents[1]
CATALOG = json.loads((ROOT / "units/season-1.json").read_text())["units"]
ALICE = {"id": 12, "login": "alice"}
BOB = {"id": 18, "login": "bob"}
REPO = "example/proofs"
KEY = b"x" * 32
START = 1_800_000_000


class DeskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "desk.sqlite"
        self.ledger = Ledger(
            self.db, copy.deepcopy(CATALOG), REPO, clock=lambda: START - 3600
        )
        self.now = START

    def take(self, actor=ALICE, unit=None, **kw):
        with self.ledger.tx() as c:
            return self.ledger.next(c, actor, self.now, unit=unit, **kw)

    def update(self, actor, lid, reason=None):
        with self.ledger.tx() as c:
            return self.ledger.update(c, actor, self.now, lid, reason)

    def receipts(self, uid, lid, actor=ALICE, pr=1, cut=None, opened=START + 3):
        stem = uid.replace("-", "_")
        filename = stem if cut is None else "R" + stem[1:] + "_" + str(cut)
        common = dict(
            repo=REPO,
            pr=pr,
            head=f"{pr:040x}",
            base="b" * 40,
            actor_id=actor["id"],
            login=actor["login"],
            path=PREFIX + filename + ".lean",
            sha256="f" * 64,
        )
        return (
            dict(
                common,
                kind="accepted",
                unit=uid,
                run_id=100 + pr,
                head_seen_at=opened,
                statement_sha256=digest(self.ledger.units[uid]["statement"]),
            ),
            dict(
                common,
                kind="merged",
                merge_sha="c" * 40,
                opened_at=opened,
                merged_at=opened + 9999,
                lease_id=lid,
                run_id=200 + pr,
            ),
        )

    def receipt(self, event):
        with self.ledger.tx() as c:
            return self.ledger.receipt(c, event)

    def board(self):
        with self.ledger.tx() as c:
            return self.ledger.leaderboard(c)

    def test_grants_exclusive_across_connections_and_recover_after_restart(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda a: self.take(a, "L-deq-1"), [ALICE, BOB]))
        self.assertEqual(sum(r["gap"] is not None for r in results), 1)
        winner = ALICE if results[0]["gap"] else BOB
        original = next(r["lease"] for r in results if r["gap"])
        self.ledger = Ledger(self.db, CATALOG, REPO)
        self.assertEqual(self.take(winner)["lease"], original)
        self.take(winner, another=True)
        with self.assertRaises(DeskError) as busy:
            self.take(winner, another=True)
        self.assertEqual(busy.exception.details["capacity"], 2)

    def test_owner_expiry_6h_cap_cooldown_and_stop(self):
        lid = self.take(ALICE, "L-sep-1")["lease"]["id"]
        with self.assertRaises(DeskError) as foreign:
            self.update(BOB, lid, "submitted")
        self.assertEqual(foreign.exception.status, 404)
        for t in range(600, MAX_AGE, 600):
            self.now = START + t
            self.update(ALICE, lid)
        self.now = START + MAX_AGE
        with self.assertRaises(DeskError) as expired:
            self.update(ALICE, lid)
        self.assertEqual(
            (expired.exception.status, expired.exception.details["withdrawn"]),
            (410, False),
        )
        newer = self.take(unit="L-sep-1")["lease"]
        self.update(ALICE, newer["id"], "out_of_time")
        self.assertEqual(self.take(unit="L-sep-1")["retry_after_s"], COOLDOWN)
        self.now += COOLDOWN
        self.assertIsNotNone(self.take(unit="L-sep-1")["lease"])

    def test_frozen_price_delayed_ci_merge_first_replay_and_recovery(self):
        uid = "L-fnd-1"
        lease = self.take(unit=uid, model="test-model")["lease"]
        self.assertEqual(lease["price"], 65)
        self.now += 10
        self.update(ALICE, lease["id"], "submitted")
        a, m = self.receipts(uid, lease["id"])
        self.ledger.units[uid]["level"] = "open"
        self.assertEqual(self.receipt(m)["state"], "awaiting_accepted")
        self.assertEqual(self.board()["total_points"], 0)
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(self.receipt, [a, a, m]))
        self.assertEqual(self.receipt(a | {"run_id": 900})["points"], 65)
        self.assertEqual(self.receipt(m)["state"], "settled")
        self.assertIn("settled", {r["state"] for r in results})
        self.ledger = Ledger(self.db, CATALOG, REPO)
        board = self.board()
        self.assertEqual((board["total_points"], len(board["contributions"])), (65, 1))
        self.assertEqual(board["contributions"][0]["model"], "test-model")
        self.assertNotIn("lease_id", board["contributions"][0])
        with self.assertRaises(DeskError) as closed:
            self.take(BOB, uid)
        self.assertEqual(closed.exception.details, {"withdrawn": True})

    def test_pr_without_eligible_claim_counts_but_never_scores(self):
        for i, (uid, owner, opened) in enumerate(
            [
                ("L-sep-1", BOB, START + 5),
                ("L-sep-2", ALICE, START - 12),
                ("L-deq-1", ALICE, START + WINDOW),
                ("L-sim-1", ALICE, START + 2),
            ]
        ):
            lease = self.take(ALICE, uid)["lease"]
            a, m = self.receipts(uid, lease["id"], owner, i + 1, opened=opened)
            self.receipt(a)
            self.assertEqual(self.receipt(m)["points"], 0)
        a, m = self.receipts("L-fnd-2", None, pr=20)
        self.receipt(a)
        self.receipt(m)
        board = self.board()
        self.assertEqual(board["total_points"], 0)
        self.assertEqual(
            sorted(r["reason"] for r in board["contributions"]),
            sorted(
                [
                    "unleased",
                    "not_live_at_submission",
                    "not_live_at_submission",
                    "practice",
                    "unleased",
                ]
            ),
        )

    def test_mismatched_head_base_bytes_and_stale_goal(self):
        uid = "L-fnd-1"
        lid = self.take(unit=uid)["lease"]["id"]
        a, m = self.receipts(uid, lid)
        self.assertEqual(
            self.receipt(a | {"head": "e" * 40})["state"], "awaiting_merge"
        )
        self.assertEqual(
            self.receipt(a | {"base": "d" * 40})["state"], "awaiting_merge"
        )
        self.receipt(a)
        for modified in [
            dict(actor_id=BOB["id"]),
            dict(sha256="d" * 64),
            dict(path=PREFIX + "L_sep_1.lean"),
        ]:
            with self.assertRaisesRegex(DeskError, "disagree"):
                self.receipt(m | modified)
        self.assertEqual(self.board()["contributions"], [])
        a, m = self.receipts(uid, lid, pr=4)
        self.receipt(a | {"statement_sha256": digest("True")})
        self.assertEqual(
            self.receipt(m), dict(points=0, state="settled", reason="statement_changed")
        )

    def test_reductions_quarter_price_no_repeated_bounty_and_original_stays_open(self):
        uid = "L-fnd-1"
        expected = [16, 0, 16, 16, 0]
        for i, points in enumerate(expected):
            self.now += 4000
            actor = ALICE if i < 2 else {"id": i + 50, "login": f"contributor{i}"}
            lid = self.take(actor, uid)["lease"]["id"]
            a, m = self.receipts(uid, lid, actor, i + 1, i + 1, self.now + 1)
            self.receipt(m)
            self.assertEqual(self.receipt(a)["points"], points)
        self.now += 4000
        self.assertIsNotNone(self.take(BOB, uid)["gap"])
        self.assertEqual(self.board()["total_points"], 48)

    def test_late_head_cannot_keep_expired_lease_by_opening_placeholder(self):
        uid = "L-sep-1"
        lid = self.take(unit=uid)["lease"]["id"]
        a, m = self.receipts(uid, lid)
        self.receipt(m)
        self.assertEqual(
            self.receipt(a | {"head_seen_at": START + WINDOW})["reason"],
            "not_live_at_submission",
        )
        # Same exact head, earlier verifiable event arrives last: final score is independent of callbacks.
        self.assertEqual(self.receipt(a)["points"], 15)
        self.assertEqual(self.board()["total_points"], 15)

    def test_reverse_delivery_does_not_choose_winning_reduction(self):
        uid = "L-fnd-1"
        events = []
        for i in range(4):
            actor = {"id": i + 100, "login": f"actor{i}"}
            self.now += 4000
            lid = self.take(actor, uid)["lease"]["id"]
            events.append(self.receipts(uid, lid, actor, i + 1, i + 1, self.now + 1))
        for a, m in reversed(events):
            self.receipt(a)
            self.receipt(m)
        self.assertEqual(
            [(r["pr"], r["points"]) for r in self.board()["contributions"]],
            [(4, 0), (3, 16), (2, 16), (1, 16)],
        )

    def test_preseason_and_unaccepted_results_never_become_contributions(self):
        a, m = self.receipts("L-sim-1", None, opened=START - 4000)
        self.receipt(m)
        self.assertEqual(self.receipt(a)["state"], "preseason")
        for kind in ("REJECTED", "FAULT", "success"):
            with self.assertRaises(DeskError):
                self.receipt(a | {"kind": kind})
        self.assertEqual(self.board()["contributions"], [])
        with self.assertRaisesRegex(ValueError, "another repository"):
            Ledger(self.db, CATALOG, "example/another")

    def test_previously_landed_proof_not_offered(self):
        self.ledger = Ledger(self.db, CATALOG, REPO, [PREFIX + "L_fnd_1.lean"])
        with self.assertRaises(DeskError) as closed:
            self.take(unit="L-fnd-1")
        self.assertEqual(closed.exception.status, 410)

    def test_http_login_to_leaderboard_with_replayed_signed_callbacks(self):
        from desk.server import Application

        app = Application(self.ledger, "test-client", KEY, lambda: self.now)

        def request(path, method="GET", body=None, token=None, signature=False):
            data = json.dumps(body).encode() if body is not None else b""
            route, _, query = path.partition("?")
            env = {
                "PATH_INFO": route,
                "REQUEST_METHOD": method,
                "QUERY_STRING": query,
                "CONTENT_TYPE": "application/json",
                "CONTENT_LENGTH": str(len(data)),
                "wsgi.input": io.BytesIO(data),
            }
            if token:
                env["HTTP_AUTHORIZATION"] = "Bearer " + token
            if signature:
                t = str(self.now if signature is True else self.now - 301)
                env["HTTP_X_PBQP_TIMESTAMP"] = t
                env["HTTP_X_PBQP_SIGNATURE"] = (
                    "sha256="
                    + hmac.new(KEY, t.encode() + b"." + data, sha256).hexdigest()
                )
            status = []
            out = json.loads(b"".join(app(env, lambda s, h: status.append(s))))
            return int(status[0].split()[0]), out

        with patch("desk.auth.finish", return_value=ALICE):
            code, res = request("/desk/login/finish", "POST", {"device_code": "test"})
            self.assertEqual(code, 200)
            token = res["token"]
        self.assertEqual(request("/desk/next?handle=alice")[0], 401)
        self.assertEqual(request("/desk/next?handle=bob", token=token)[0], 403)
        code, res = request("/desk/next?level=hard&program=sim", token=token)
        self.assertEqual(code, 200)
        lid = res["lease"]["id"]
        uid = res["gap"]["id"]
        self.assertEqual(
            request("/desk/lease?id=" + lid, token=token)[1]["unit_id"], uid
        )
        self.now += 15
        self.assertTrue(request("/desk/beat", "POST", {"lease": lid}, token)[1]["live"])
        self.assertFalse(
            request(
                "/desk/release", "POST", {"lease": lid, "reason": "submitted"}, token
            )[1]["live"]
        )
        a, m = self.receipts(uid, lid)
        self.assertEqual(request("/desk/receipts", "POST", a)[0], 401)
        self.assertEqual(
            request("/desk/receipts", "POST", a, signature="stale")[0], 401
        )
        for event in [m, a, a]:
            self.assertEqual(
                request("/desk/receipts", "POST", event, signature=True)[0], 200
            )
        self.assertEqual(
            request("/desk/leaderboard")[1]["contributors"],
            [
                dict(
                    actor_id=12,
                    login="alice",
                    points=res["lease"]["price"],
                    contributions=1,
                )
            ],
        )


if __name__ == "__main__":
    unittest.main()
