"""Waiting is a bounded scheduling hint from GitHub, not a lease and not a score."""

import json
from pathlib import Path
import tempfile
import unittest

from desk.ledger import Ledger
from desk.pending import WAIT
from desk.public import public_read


class WaitingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        units = json.loads(
            (Path(__file__).resolve().parents[1] / "units/season-1.json").read_bytes()
        )["units"]
        self.ledger = Ledger(
            Path(tmp.name) / "db.sqlite", units, "example/proofs", clock=lambda: 100
        )
        self.t = 10000
        self.unit = "L-sep-1"
        self.actor = {"id": 3, "login": "worker"}
        with self.ledger.tx() as c:
            lease = self.ledger.next(c, self.actor, self.t, unit=self.unit)["lease"]
            self.ledger.update(c, self.actor, self.t + 20, lease["id"], "submitted")
        self.seen = dict(
            kind="seen",
            pr=12,
            run_id=71,
            repo="example/proofs",
            actor_id=3,
            login="worker",
            head="a" * 40,
            seen_at=self.t + 10,
            pending=dict(
                path="lean/PEqualBQP/Outside/L_sep_1.lean",
                lease_id=lease["id"],
                opened_at=self.t + 1,
            ),
        )

    def put(self, event):
        with self.ledger.tx() as c:
            return self.ledger.receipt(c, event)

    def row(self, at):
        return public_read(self.ledger, "/desk/row", {"gap": self.unit}, at)["status"]

    def test_waiting_is_bounded_and_submit_does_not_prove_anything(self):
        self.assertEqual(
            self.row(self.t + 22), "open"
        )  # A self-reported release is not a PR.
        self.put(self.seen)
        self.assertEqual(self.row(self.t + 1802), "pr_pending")
        with self.ledger.tx() as c:
            self.assertIsNone(
                self.ledger.next(
                    c, {"id": 4, "login": "other"}, self.t + 1802, unit=self.unit
                )["gap"]
            )
            self.assertIsNotNone(
                self.ledger.next(c, self.actor, self.t + 22, unit="L-sep-2")["gap"]
            )
        stats = public_read(self.ledger, "/desk/stats", {}, self.t + 1802)
        self.assertEqual(stats["by_status"]["pr_pending"], 1)
        self.assertEqual(stats["points"], 0)
        self.assertEqual(self.row(self.t + 10 + WAIT), "open")

    def test_unleased_late_or_unrelated_pr_cannot_hold_unit(self):
        for i, extra in enumerate(
            [
                {"actor_id": 4},
                {"seen_at": self.t + 30},
                {
                    "pending": self.seen["pending"]
                    | {"path": "lean/PEqualBQP/Outside/R_sep_1_1.lean"}
                },
                {
                    "pending": self.seen["pending"]
                    | {"path": "lean/PEqualBQP/Outside/L_sep_2.lean"}
                },
            ]
        ):
            self.put(self.seen | extra | {"pr": 20 + i, "run_id": 100 + i})
        self.assertEqual(self.row(self.t + 40), "open")

    def test_older_observation_cannot_park_closed_or_replaced_head(self):
        self.put(self.seen)
        self.assertEqual(self.row(self.t + 22), "pr_pending")
        newer = {k: v for k, v in self.seen.items() if k != "pending"} | {
            "head": "b" * 40,
            "run_id": 72,
            "seen_at": self.t + 11,
        }
        self.put(newer)
        self.put(self.seen)
        self.assertEqual(self.row(self.t + 22), "open")
        closed = {k: v for k, v in newer.items() if k != "seen_at"} | {
            "kind": "closed",
            "closed_at": self.t + 12,
            "run_id": 73,
        }
        self.put(closed)
        self.put(self.seen | {"head": "c" * 40, "run_id": 72, "seen_at": self.t + 11})
        self.assertEqual(self.row(self.t + 22), "open")
