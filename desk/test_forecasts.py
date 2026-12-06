import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from desk import auth
from desk.ledger import Ledger
from desk.server import Application
from desk.test_ledger import ALICE, BOB, CATALOG, KEY, REPO, START


class ForecastTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger = Ledger(
            Path(tmp.name) / "desk.sqlite", CATALOG, REPO, clock=lambda: START
        )
        self.now = START
        self.app = Application(self.ledger, "test", KEY, lambda: self.now)
        with self.ledger.tx() as c:
            self.token = auth.mint(c, ALICE, START)
            self.foreign = auth.mint(c, BOB, START)

    def take(self, uid):
        with self.ledger.tx() as c:
            return self.ledger.next(c, ALICE, self.now, unit=uid, another=True)[
                "lease"
            ]["id"]

    def call(self, path, body=None, token=None):
        encoded = json.dumps(body).encode()
        env = dict(
            PATH_INFO="/desk/" + path,
            REQUEST_METHOD="POST" if body is not None else "GET",
            CONTENT_TYPE="application/json",
            CONTENT_LENGTH=str(len(encoded)),
            HTTP_AUTHORIZATION="Bearer " + (token or self.token),
        )
        env["wsgi.input"] = io.BytesIO(encoded)
        status = []
        result = json.loads(
            b"".join(self.app(env, lambda s, h: status.append(int(s[:3]))))
        )
        return status[0], result

    def test_invalid_or_foreign_forecasts_cannot_release_or_score(self):
        lid = self.take("L-fnd-1")
        for value in [True, "10", -1, 101, None]:
            self.assertEqual(
                self.call("release", dict(lease=lid, reason="other", forecast=value))[
                    0
                ],
                400,
            )
        self.assertEqual(
            self.call(
                "release", dict(lease=lid, reason="other", forecast=10), self.foreign
            )[0],
            404,
        )
        self.assertEqual(self.call("beat", dict(lease=lid, forecast=50))[0], 400)
        self.assertEqual(self.call("leaderboard")[1]["total_points"], 0)
        self.assertTrue(self.call("beat", dict(lease=lid))[1]["live"])

    def test_concurrent_returns_one_hour_and_no_proof_credit(self):
        bids = [
            dict(lease=self.take(uid), reason="submitted", forecast=p)
            for uid, p in [("L-fnd-1", 0), ("L-fnd-2", 100)]
        ]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda b: self.call("release", b), bids))
        self.assertEqual([s for s, _ in results], [200, 200])
        self.assertEqual(sum(r["forecast_recorded"] for _, r in results), 1)
        self.assertEqual(self.call("release", bids[0])[0], 410)
        self.now += 3599
        _, result = self.call(
            "release", dict(lease=self.take("L-sim-1"), reason="submitted", forecast=50)
        )
        self.assertEqual(result["forecast_retry_after_s"], 1)
        self.now += 1
        self.assertTrue(
            self.call(
                "release",
                dict(lease=self.take("L-sim-1"), reason="submitted", forecast=50),
            )[1]["forecast_recorded"]
        )
        board = self.call("leaderboard")[1]
        self.assertEqual(
            (board["total_points"], board["forecast_points"], board["proof_points"]),
            (4, 4, 0),
        )
        self.assertEqual(board["contributions"], [])
        self.assertIsNone(board["latest_merge_at"])
        self.assertEqual(board["contributors"][0]["contributions"], 0)
        self.assertNotIn(bids[0]["lease"], json.dumps(board))
        self.assertEqual(self.call("stats")[1]["points"], 4)
        self.assertEqual(self.call("models")[1]["models"], [])
