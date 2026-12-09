"""The same anonymous HTTP reads must work for empty, settled and private activity."""

import unittest
from urllib.parse import urlsplit
from unittest.mock import patch
import sqlite3

from desk import auth, forecasts, test_ledger
from desk.server import Application


class PublicPages(unittest.TestCase):
    def setUp(self):
        self.fixture = test_ledger.DeskTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app = Application(
            self.fixture.ledger, "test", test_ledger.KEY, lambda: self.fixture.now + 30
        )

    def request(self, url, method="GET"):
        target, response = urlsplit(url), []
        body = self.app(
            {
                "REQUEST_METHOD": method,
                "PATH_INFO": target.path,
                "QUERY_STRING": target.query,
            },
            lambda status, headers: response.append((int(status[:3]), dict(headers))),
        )
        return *response[0], b"".join(body).decode()

    def test_private_activity_cannot_create_a_card_or_change_a_lease(self):
        fixture = self.fixture
        actor = {"id": 42, "login": "unpublished-account"}
        lease = fixture.take(actor, "L-fnd-1", model="private-model")["lease"]
        accepted, _ = fixture.receipts("L-fnd-1", lease["id"], actor)
        fixture.receipt(accepted)
        fixture.receipt(
            dict(
                accepted,
                kind="seen",
                seen_at=fixture.now + 10,
                pending={
                    "path": accepted["path"],
                    "opened_at": fixture.now + 3,
                    "lease_id": lease["id"],
                },
            )
        )
        with fixture.ledger.tx() as c:
            token = auth.mint(c, {"id": 81, "login": "session-only-user"}, fixture.now)
        for route in (
            "/live",
            "/live?refresh=60",
            "/leaderboard",
            "/models",
            "/desk/leaderboard",
            "/desk/models",
        ):
            with self.subTest(route=route):
                code, headers, body = self.request(route)
                self.assertEqual(code, 200)
                self.assertIn(
                    "application/json" if route.startswith("/desk") else "text/html",
                    headers["Content-Type"],
                )
                for private in (
                    token,
                    lease["id"],
                    actor["login"],
                    "private-model",
                    "session-only-user",
                    accepted["head"],
                ):
                    self.assertNotIn(private, body)
        self.assertIn("等待审查", self.request("/live")[2])
        self.assertNotIn('http-equiv="refresh"', self.request("/live")[2])
        self.assertIn('http-equiv="refresh"', self.request("/live?refresh=60")[2])
        self.assertEqual(
            self.request("/agents/unpublished-account"),
            self.request("/agents/no-such-user"),
        )
        self.assertEqual(self.request("/agents/session-only-user")[0], 404)
        self.assertEqual(self.request("/live?refresh=5")[0], 400)
        self.assertEqual(self.request("/live", "POST")[0], 405)
        with fixture.ledger.tx() as c:
            self.assertEqual(
                c.execute("SELECT count(*),min(expires_at) FROM leases").fetchone()[:],
                (1, lease["expires_at"]),
            )
        with (
            patch.object(
                fixture.ledger,
                "connect",
                side_effect=sqlite3.OperationalError("unavailable"),
            ),
            self.assertLogs(level="ERROR"),
        ):
            code, _, body = self.request("/live")
        self.assertEqual(code, 503)
        self.assertNotIn("尚无", body)

    def test_settled_and_forecast_only_accounts_and_retraction(self):
        fixture = self.fixture
        lease = fixture.take(unit="L-fnd-1", model="declared-model")["lease"]
        accepted, merged = fixture.receipts("L-fnd-1", lease["id"])
        fixture.receipt(accepted)
        fixture.receipt(merged)
        unleased = fixture.receipts("L-fnd-2", None, test_ledger.BOB, pr=2)
        for receipt in unleased:
            fixture.receipt(receipt)
        with fixture.ledger.tx() as c:
            forecasts.record(
                c, dict(test_ledger.ALICE, login="renamed"), merged["merged_at"] + 1, 0
            )
            forecasts.record(
                c, {"id": 21, "login": "forecast-only"}, merged["merged_at"] + 2, 100
            )
        profile = self.request("/agents/ReNamed")[2]
        for value in (
            "0%",
            "PR #1",
            "declared-model",
            "L_fnd_1.lean",
            "/actions/runs/101",
            ">67<",
            ">65<",
            ">2<",
        ):
            self.assertIn(value, profile)
        self.assertNotIn("PR #2", profile)
        self.assertEqual(self.request("/agents/alice")[0], 404)
        self.assertIn("100%", self.request("/agents/forecast-only")[2])
        self.assertIn("PR #2", self.request("/agents/bob")[2])
        board = self.request("/leaderboard")[2]
        for handle in ("renamed", "bob", "forecast-only"):
            self.assertIn(f'href="/agents/{handle}"', board)
        model = self.request("/models")[2]
        self.assertIn("declared-model", model)
        self.assertIn(">65<", model)
        self.assertNotIn(">67<", model)
        self.assertIn("PR #1", self.request("/live")[2])
        fixture.receipt(dict(accepted, sha256="0" * 64))
        self.assertNotIn("PR #1", self.request("/live")[2])
        self.assertNotIn("declared-model", self.request("/models")[2])

    def test_complete_tied_rankings_and_handle_collisions(self):
        with self.fixture.ledger.tx() as c:
            for i in range(35):
                forecasts.record(
                    c,
                    {"id": i + 1, "login": "same" if i < 2 else f"account-{i}"},
                    self.fixture.now,
                    i,
                )
        board = self.request("/leaderboard")[2]
        self.assertIn('href="/agents/account-34"', board)
        self.assertIn('href="/agents/same?id=2"', board)
        self.assertEqual(self.request("/agents/same")[0], 404)
        for i in (1, 2):
            code, _, profile = self.request(f"/agents/same?id={i}")
            self.assertEqual(code, 200)
            self.assertIn(f">{i - 1}%<", profile)
        self.assertEqual(self.request("/agents/same?id=3")[0], 404)

    def test_social_open_graph_metadata_and_card_png(self):
        code, _, html = self.request("/")
        self.assertEqual(code, 200)
        for snippet in (
            'property="og:type" content="website"',
            'property="og:title"',
            'property="og:description"',
            'property="og:image" content="https://desk.onemorebench.com/desk/og-card.png"',
            'property="og:image:width" content="1200"',
            'property="og:image:height" content="630"',
            'name="twitter:card" content="summary_large_image"',
            'name="twitter:image" content="https://desk.onemorebench.com/desk/og-card.png"',
        ):
            self.assertIn(snippet, html)
        response = []
        raw = b"".join(
            self.app(
                {"REQUEST_METHOD": "GET", "PATH_INFO": "/desk/og-card.png", "QUERY_STRING": ""},
                lambda status, headers: response.append((int(status[:3]), dict(headers))),
            )
        )
        status, headers = response[0]
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(raw), 10_000)
