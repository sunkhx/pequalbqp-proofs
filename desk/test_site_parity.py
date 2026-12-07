"""Offline tests for the standalone PEqualBQP site routes, /desk/head, /desk/live.json, Atom feed, and bilingual i18n."""

import json
import unittest
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

from desk import auth, forecasts, test_ledger
from desk.server import Application


class StandaloneSiteParityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_ledger.DeskTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.now = self.fixture.now + 30
        self.app = Application(
            self.fixture.ledger, "test", test_ledger.KEY, lambda: self.now
        )

    def request(self, url, *, method="GET", headers=None, script_name=""):
        target, response = urlsplit(url), []
        env = {
            "REQUEST_METHOD": method,
            "PATH_INFO": target.path,
            "QUERY_STRING": target.query,
            "SCRIPT_NAME": script_name,
        }
        for k, v in (headers or {}).items():
            env["HTTP_" + k.upper().replace("-", "_")] = v
        body = b"".join(
            self.app(
                env,
                lambda status, hdrs: response.append((int(status[:3]), dict(hdrs))),
            )
        )
        return response[0][0], response[0][1], body.decode("utf-8")

    def test_all_routes_render_and_never_leak_private_activity(self):
        fixture = self.fixture
        actor = {"id": 42, "login": "secret-pending-user"}
        lease = fixture.take(actor, "L-fnd-1", model="secret-pending-model")["lease"]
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
            token = auth.mint(c, {"id": 81, "login": "session-only-ghost"}, fixture.now)

        html_routes = (
            "/",
            "/live",
            "/desk",
            "/desk?program=end",
            "/units/L-fnd-1",
            "/units/L-end-2",
            "/programs",
            "/leaderboard",
            "/models",
            "/graveyard",
            "/how",
            "/reproduce",
            "/status",
        )
        data_routes = (
            ("/desk/head", "application/json"),
            ("/desk/live.json", "application/json"),
            ("/feed.atom", "application/atom+xml"),
            ("/desk/assets/pages.js", "text/javascript"),
        )
        secrets = (
            token,
            lease["id"],
            actor["login"],
            "secret-pending-model",
            "session-only-ghost",
            accepted["head"],
        )
        for route in html_routes:
            with self.subTest(route=route):
                code, hdrs, body = self.request(route)
                self.assertEqual(code, 200)
                self.assertIn("text/html", hdrs["Content-Type"])
                self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
                for secret in secrets:
                    self.assertNotIn(secret, body)

        for route, expected_ct in data_routes:
            with self.subTest(route=route):
                code, hdrs, body = self.request(route)
                self.assertEqual(code, 200)
                self.assertIn(expected_ct, hdrs["Content-Type"])
                if route != "/desk/assets/pages.js":
                    self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), "*")
                for secret in secrets:
                    self.assertNotIn(secret, body)

        # Unknown unit returns styled 404 HTML
        code, hdrs, _ = self.request("/units/L-nonexistent-99")
        self.assertEqual(code, 404)
        self.assertIn("text/html", hdrs["Content-Type"])

    def test_head_live_and_atom_telemetry_honesty(self):
        fixture = self.fixture
        # Initially zero active agents and zero settled proofs
        code, _, raw = self.request("/desk/head")
        self.assertEqual(code, 200)
        head0 = json.loads(raw)
        self.assertEqual(head0["schema"], "pbqp-head/1")
        self.assertEqual(head0["agents_now"]["active_accounts"], 0)
        self.assertEqual(head0["agents_now"]["active_leases"], 0)
        self.assertEqual(head0["counters"]["checked"], 0)
        self.assertEqual(head0["counters"]["checked_last_hour"], 0)
        self.assertEqual(head0["forecast"]["count"], 0)
        self.assertIsNone(head0["forecast"]["mean_pct"])
        self.assertIn("end", head0["by_program"])

        # Same actor holding 2 live leases counts as 1 active account, 2 leases
        l1 = fixture.take(unit="L-fnd-1", model="Gemini 4")["lease"]
        fixture.take(unit="L-fnd-2", another=True)["lease"]
        head_busy = json.loads(self.request("/desk/head")[2])
        self.assertEqual(head_busy["agents_now"]["active_accounts"], 1)
        self.assertEqual(head_busy["agents_now"]["active_leases"], 2)

        # Settle L-fnd-1 and add two forecasts
        acc, mer = fixture.receipts("L-fnd-1", l1["id"])
        fixture.receipt(acc)
        fixture.receipt(mer)
        with fixture.ledger.tx() as c:
            forecasts.record(c, test_ledger.ALICE, mer["merged_at"] + 1, 20)
            forecasts.record(c, test_ledger.BOB, mer["merged_at"] + 2, 60)

        head1 = json.loads(self.request("/desk/head")[2])
        self.assertEqual(head1["counters"]["checked"], 1)
        self.assertEqual(head1["counters"]["checked_last_hour"], 1)
        self.assertEqual(head1["counters"]["proof_points"], 65)
        self.assertEqual(head1["counters"]["forecast_points"], 4)
        self.assertEqual(head1["counters"]["total_points"], 69)
        self.assertEqual(head1["forecast"]["count"], 2)
        self.assertEqual(head1["forecast"]["mean_pct"], 40.0)
        self.assertEqual(head1["forecast"]["median_pct"], 40.0)
        self.assertEqual(head1["just_in"][0]["unit_id"], "L-fnd-1")
        self.assertEqual(head1["just_in"][0]["model"], "Gemini 4")

        # Advance clock past 1 hour: checked_last_hour honestly drops to 0, 24h remains 1
        self.now = mer["merged_at"] + 3700
        head_later = json.loads(self.request("/desk/head")[2])
        self.assertEqual(head_later["counters"]["checked_last_hour"], 0)
        self.assertEqual(head_later["counters"]["checked_last_24h"], 1)

        # live.json includes merged proof + forecasts
        live = json.loads(self.request("/desk/live.json")[2])
        self.assertEqual(live["schema"], "pbqp-live/1")
        self.assertEqual({e["type"] for e in live["events"]}, {"merged", "forecast"})

        # Atom feed parses as valid RFC 4287 XML with the settled PR entry
        code, hdrs, xml_text = self.request("/feed.atom")
        self.assertEqual(code, 200)
        root = ET.fromstring(xml_text)
        self.assertTrue(root.tag.endswith("}feed"))
        entries = root.findall("{http://www.w3.org/2005/Atom}entry")
        self.assertEqual(len(entries), 1)
        self.assertIn("L-fnd-1", entries[0].find("{http://www.w3.org/2005/Atom}title").text)

    def test_bilingual_negotiation_and_subpath_rebasing(self):
        # Default empty headers -> Chinese (preserves existing contracts)
        code, _, zh_home = self.request("/")
        self.assertEqual(code, 200)
        self.assertIn('<html lang="zh-CN"', zh_home)
        self.assertIn("证明攻关地图", zh_home)
        self.assertIn("L-end-2", zh_home)
        self.assertIn("L-end-8", zh_home)

        # Explicit ?lang=en renders English and sets cookie
        code, hdrs, en_home = self.request("/?lang=en")
        self.assertEqual(code, 200)
        self.assertIn('<html lang="en"', en_home)
        self.assertIn("Prove or refute", en_home)
        self.assertIn("pbqp_lang=en", hdrs.get("Set-Cookie", ""))

        # Cookie persists language across pages
        code, _, en_desk = self.request("/desk", headers={"Cookie": "pbqp_lang=en"})
        self.assertEqual(code, 200)
        self.assertIn('<html lang="en"', en_desk)
        self.assertIn("Proof desk", en_desk)

        # Accept-Language auto-selects English when en > zh
        code, _, en_auto = self.request(
            "/programs", headers={"Accept-Language": "en-US,en;q=0.9,zh;q=0.2"}
        )
        self.assertEqual(code, 200)
        self.assertIn('<html lang="en"', en_auto)
        self.assertIn("Endgame P vs BQP DAG", en_auto)

        code, _, zh_auto = self.request(
            "/programs", headers={"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
        )
        self.assertEqual(code, 200)
        self.assertIn('<html lang="zh-CN"', zh_auto)
        self.assertIn("终局攻防 DAG", zh_auto)

        # Invalid lang rejected with 400
        self.assertEqual(self.request("/?lang=fr")[0], 400)

        # Subpath SCRIPT_NAME rebasing covers href, src, data-head, url
        code, _, sub = self.request("/", script_name="/pbqp")
        self.assertEqual(code, 200)
        self.assertIn('href="/pbqp/desk"', sub)
        self.assertIn('src="/pbqp/desk/assets/pages.js"', sub)
        self.assertIn('data-head="/pbqp/desk/head"', sub)
        self.assertIn("url('/pbqp/desk/fonts/", sub)


if __name__ == "__main__":
    unittest.main(verbosity=2)
