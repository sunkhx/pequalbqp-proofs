import json
import tempfile
import unittest
from pathlib import Path

from desk.ledger import Ledger
from desk.server import Application


class Discovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        units = json.loads(
            (Path(__file__).resolve().parents[1] / "units/season-1.json").read_bytes()
        )["units"]
        self.ledger = Ledger(
            Path(tmp.name) / "board.sqlite",
            units,
            "example/quantum",
            clock=lambda: 100,
            base_branch="trunk",
        )
        self.app = Application(self.ledger, "fixture", b"z" * 32, lambda: 1000)

    def get(self, url):
        results = []
        path, _, query = url.partition("?")
        data = b"".join(
            self.app(
                {"REQUEST_METHOD": "GET", "PATH_INFO": path, "QUERY_STRING": query},
                lambda status, headers: results.append((status, dict(headers))),
            )
        )
        return results[0], data

    def test_discovery_is_public_and_does_not_allocate_or_publish_claims(self):
        (status, headers), text = self.get("/join.txt")
        self.assertEqual(status, "200 OK")
        self.assertIn("text/plain", headers["Content-Type"])
        self.assertIn(b"https://github.com/example/quantum", text)
        self.assertIn(b"trunk", text)
        _, data = self.get("/desk/units?program=fnd")
        units = json.loads(data)["units"]
        expected = {u['id'] for u in self.ledger.units.values() if u['program'] == 'fnd'}
        self.assertCountEqual([u['id'] for u in units], expected)
        _, stats = self.get('/desk/stats')
        self.assertEqual(json.loads(stats)['units'], len(self.ledger.units))
        self.assertTrue(all(u["status"] == "open" for u in units))
        with self.ledger.tx() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM leases").fetchone()[0], 0)
            lease = self.ledger.next(
                c, {"id": 2, "login": "private-claimant"}, 1000, unit="L-fnd-1"
            )["lease"]
        _, data = self.get("/desk/units?unit=L-fnd-1")
        self.assertEqual(json.loads(data)["units"][0]["status"], "leased")
        self.assertNotIn(lease["id"].encode(), data)
        self.assertNotIn(b"private-claimant", data)
        self.assertEqual(self.get("/desk/units?unit=L-no-1")[0][0], "404 Not Found")
        self.assertEqual(self.get("/desk/units?unit=x&unit=y")[0][0], "400 Bad Request")

    def test_model_labels_are_explicit_and_never_seeded(self):
        _, data = self.get("/desk/models")
        self.assertEqual(json.loads(data)["models"], [])
        with self.ledger.tx() as c:
            unit = "L-fnd-1"
            actor = {"id": 3, "login": "contributor"}
            lease = self.ledger.next(c, actor, 1000, unit=unit, model="example-model")[
                "lease"
            ]
            common = dict(
                repo=self.ledger.repo,
                pr=4,
                head="a" * 40,
                base="b" * 40,
                sha256="c" * 64,
                actor_id=3,
                login="contributor",
                path="lean/PEqualBQP/Outside/L_fnd_1.lean",
            )
            goal = c.execute(
                "SELECT goal FROM leases WHERE id=?", (lease["id"],)
            ).fetchone()[0]
            self.ledger.receipt(
                c,
                dict(
                    common,
                    kind="accepted",
                    environment=self.ledger.environment,
                    unit=unit,
                    head_seen_at=1001,
                    run_id=1,
                    statement_sha256=goal,
                ),
            )
            self.ledger.receipt(
                c,
                dict(
                    common,
                    kind="merged",
                    run_id=2,
                    merge_sha="d" * 40,
                    opened_at=1001,
                    merged_at=1100,
                    lease_id=lease["id"],
                ),
            )
        _, data = self.get("/desk/models")
        report = json.loads(data)
        self.assertEqual(report["source"], "self-reported")
        self.assertEqual(
            report["models"],
            [{"label": "example-model", "points": 65, "contributions": 1}],
        )
