"""Wave 4 tests: HMAC fleet bus, redaction, rate limit, /seats & /live UI, BYOK budget & runner."""

import json
from pathlib import Path
import re
import tempfile
import unittest
from urllib.parse import urlsplit

from desk import test_ledger
from desk.server import Application
from fleet.budget import BudgetExceededError, BudgetLedger
from fleet.client import sign_headers
from fleet.runner import pick_unit_for_seat, run_cycle

FLEET_KEY = b"f" * 40


class FleetBusTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_ledger.DeskTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.clock_now = self.fixture.now + 30
        self.app_disabled = Application(
            self.fixture.ledger, "test", test_ledger.KEY, lambda: self.clock_now
        )
        self.app = Application(
            self.fixture.ledger,
            "test",
            test_ledger.KEY,
            lambda: self.clock_now,
            fleet_key=FLEET_KEY,
        )

    def _call(self, app, method, url, body_obj=None, *, key=None, stamp=None, prefix=""):
        target = urlsplit(url)
        raw = json.dumps(body_obj).encode("utf-8") if body_obj is not None else b""
        env = {
            "REQUEST_METHOD": method,
            "PATH_INFO": target.path,
            "QUERY_STRING": target.query,
            "wsgi.input": __import__("io").BytesIO(raw),
        }
        if prefix:
            env["SCRIPT_NAME"] = prefix
        if body_obj is not None:
            env["CONTENT_TYPE"] = "application/json"
            env["CONTENT_LENGTH"] = str(len(raw))
        if key is not None:
            hdrs = sign_headers(key, raw, now=self.clock_now if stamp is None else stamp)
            env["HTTP_X_PBQP_TIMESTAMP"] = hdrs["X-PBQP-Timestamp"]
            env["HTTP_X_PBQP_SIGNATURE"] = hdrs["X-PBQP-Signature"]
        resp = []
        data = b"".join(app(env, lambda s, h: resp.append((int(s[:3]), dict(h)))))
        return *resp[0], data.decode("utf-8")

    def test_disabled_bus_fails_closed_503_and_rejects_bad_hmac(self):
        hb = {"seat_id": "prover-1", "role": "prover", "model": "Gemini 4", "status": "working"}
        self.assertEqual(self._call(self.app_disabled, "POST", "/desk/fleet/heartbeat", hb, key=FLEET_KEY)[0], 503)
        # Missing sig -> 401
        self.assertEqual(self._call(self.app, "POST", "/desk/fleet/heartbeat", hb)[0], 401)
        # Receipt key must NOT authenticate fleet bus -> 401
        self.assertEqual(self._call(self.app, "POST", "/desk/fleet/heartbeat", hb, key=test_ledger.KEY)[0], 401)
        # Stale timestamp -> 401
        self.assertEqual(
            self._call(self.app, "POST", "/desk/fleet/heartbeat", hb, key=FLEET_KEY, stamp=self.clock_now - 900)[0],
            401,
        )
        # Honest zero read when no seats exist
        code, _, raw = self._call(self.app_disabled, "GET", "/desk/fleet")
        self.assertEqual(code, 200)
        d = json.loads(raw)
        self.assertEqual(d["agents_now_fleet"], 0)
        self.assertFalse(d["fleet_enabled"])

    def test_heartbeat_messages_edges_expiry_and_pages(self):
        code, _, _ = self._call(
            self.app,
            "POST",
            "/desk/fleet/heartbeat",
            {
                "seat_id": "coordinator",
                "name": "Lead Coordinator",
                "role": "coordinator",
                "model": "Gemini 4",
                "status": "working",
                "sub_lead": True,
                "current_unit": "L-end-7",
                "planned_work": "Decompose TM0 transition table",
                "ttl_s": 300,
            },
            key=FLEET_KEY,
        )
        self.assertEqual(code, 200)
        code, _, _ = self._call(
            self.app,
            "POST",
            "/desk/fleet/heartbeat",
            {
                "seat_id": "refuter-1",
                "role": "refuter",
                "model": "Claude",
                "status": "resting",
                "note": "Daily cap standby",
                "ttl_s": 600,
            },
            key=FLEET_KEY,
        )
        self.assertEqual(code, 200)
        code, _, _ = self._call(
            self.app,
            "POST",
            "/desk/fleet/message",
            {
                "from_seat": "coordinator",
                "to_seat": "refuter-1",
                "kind": "plan",
                "unit_id": "L-end-7",
                "text": "Focus on complement check first.",
            },
            key=FLEET_KEY,
        )
        self.assertEqual(code, 200)

        head = json.loads(self._call(self.app, "GET", "/desk/head")[2])
        self.assertEqual(head["agents_now_fleet"], 1)
        self.assertEqual(head["agents_now_total"], 1)
        self.assertEqual(head["counters"]["messages_today"], 1)

        live = json.loads(self._call(self.app, "GET", "/desk/live.json")[2])
        self.assertEqual(live["agents_now_fleet"], 1)
        self.assertEqual(live["resting"], 1)
        self.assertEqual(live["resting_roles"], {"refuter": 1})
        self.assertEqual(live["sub_leads"], ["coordinator"])
        self.assertEqual(live["edges"], [{"from": "coordinator", "to": "refuter-1", "count": 1}])

        # HTML pages + subpath rebasing in ZH & EN
        for route in ("/seats", "/live"):
            for lang in ("zh", "en"):
                c, _, html = self._call(self.app, "GET", f"{route}?lang={lang}", prefix="/p")
                self.assertEqual(c, 200)
                self.assertIn("coordinator", html)
                self.assertIn("Focus on complement check first.", html)
                links = re.findall(r'href="([^"]+)"', html)
                self.assertTrue(all(u.startswith(("/p/", "https://", "#")) for u in links))

        # Verify sharded export seats object carries live counts
        sh = json.loads(self._call(self.app, "GET", "/desk/data/head.json")[2])
        self.assertEqual(sh["agents_now_fleet"], 1)
        seats_shard = json.loads(self._call(self.app, "GET", f"/desk/data/{sh['files']['seats']}")[2])
        self.assertEqual(seats_shard["agents_now_fleet"], 1)

        # Advance clock past coordinator ttl_s -> no longer counted as active
        self.clock_now += 400
        head2 = json.loads(self._call(self.app, "GET", "/desk/head")[2])
        self.assertEqual(head2["agents_now_fleet"], 0)

    def test_secret_redaction_and_rate_limit(self):
        for bad_txt in (
            "oops ghp_1234567890abcdef1234567890",
            "key sk-abcdef1234567890abcdef",
            "Lease: " + "a" * 32,
            "Bearer abcdefghijklmnopqrstuvwxyz",
        ):
            code, _, _ = self._call(
                self.app,
                "POST",
                "/desk/fleet/message",
                {"from_seat": "prover-1", "to_seat": "all", "text": bad_txt},
                key=FLEET_KEY,
            )
            self.assertEqual(code, 400)
        snap = json.loads(self._call(self.app, "GET", "/desk/fleet")[2])
        self.assertEqual(snap["dropped_last_hour"], 4)
        self.assertEqual(snap["messages"], [])

        # Per-seat hourly rate limit (60 ok, 61st -> 429)
        for i in range(60):
            c, _, _ = self._call(
                self.app,
                "POST",
                "/desk/fleet/message",
                {"from_seat": "burst-1", "to_seat": "all", "text": f"msg {i}"},
                key=FLEET_KEY,
            )
            self.assertEqual(c, 200)
        c61, _, _ = self._call(
            self.app,
            "POST",
            "/desk/fleet/message",
            {"from_seat": "burst-1", "to_seat": "all", "text": "overflow"},
            key=FLEET_KEY,
        )
        self.assertEqual(c61, 429)


class FleetRunnerAndBudgetTests(unittest.TestCase):
    def test_budget_ledger_hard_caps_and_utc_reset(self):
        t = [1_700_000_000]
        with tempfile.TemporaryDirectory() as tmp:
            bl = BudgetLedger(
                Path(tmp) / "budget.json",
                max_usd_per_day=0.05,
                max_tokens_per_day=10_000,
                max_calls_per_day=2,
                input_usd_per_1m=1.0,
                output_usd_per_1m=4.0,
                clock=lambda: t[0],
            )
            bl.check_allowed(estimated_input_tokens=1000, estimated_output_tokens=1000)
            bl.record(2000, 1000)
            bl.record(2000, 1000)
            with self.assertRaises(BudgetExceededError):
                bl.check_allowed()
            # Advance to next UTC day -> resets cleanly
            t[0] += 86400
            self.assertEqual(bl.load()["calls"], 0)
            bl.check_allowed(estimated_input_tokens=1000, estimated_output_tokens=1000)

    def test_dry_run_cycle_and_unit_picker(self):
        cfg = json.loads((Path(__file__).resolve().parents[1] / "fleet" / "config.example.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            bl = BudgetLedger(Path(tmp) / "budget.json")
            out = run_cycle(cfg, ledger=bl, dry_run=True)
            self.assertGreaterEqual(len(out), 5)
            self.assertTrue(all(x["action"] in ("dry_run_plan", "resting") for x in out))
        picked = pick_unit_for_seat(
            [
                {"id": "L-bar-1", "program": "bar", "kind": "refute", "status": "open", "price": 45},
                {"id": "L-fnd-1", "program": "fnd", "kind": "prove", "status": "open", "price": 65},
            ],
            {"role": "refuter", "tracks": ["bar", "fnd"]},
        )
        self.assertEqual(picked["id"], "L-bar-1")

    def test_resting_message_sent_once_per_utc_day(self):
        class FakeClient:
            def __init__(self):
                self.heartbeats = []
                self.messages = []

            def heartbeat(self, seat_id, **kw):
                self.heartbeats.append((seat_id, kw.get("status")))

            def message(self, from_seat, to_seat, text, **kw):
                self.messages.append((from_seat, to_seat, text))

        t = [1_796_688_000]
        cfg = {
            "seats": [
                {"seat_id": "prover-1", "role": "prover", "provider": "none", "model": "m", "tracks": ["fnd"], "enabled": True}
            ]
        }
        units = [{"id": "L-fnd-4", "program": "fnd", "kind": "prove", "status": "open", "price": 15, "statement": "True"}]
        with tempfile.TemporaryDirectory() as tmp:
            bl = BudgetLedger(Path(tmp) / "budget.json", max_calls_per_day=0, clock=lambda: t[0])
            cli = FakeClient()
            out1 = run_cycle(cfg, ledger=bl, client=cli, units=units, dry_run=False)
            out2 = run_cycle(cfg, ledger=bl, client=cli, units=units, dry_run=False)
            self.assertTrue(out1[0]["notified"])
            self.assertFalse(out2[0]["notified"])
            self.assertEqual(len(cli.heartbeats), 2)
            self.assertEqual(len(cli.messages), 1)
            # Next UTC day -> allowed to emit one resting notification again
            t[0] += 86400
            out3 = run_cycle(cfg, ledger=bl, client=cli, units=units, dry_run=False)
            self.assertTrue(out3[0]["notified"])
            self.assertEqual(len(cli.messages), 2)


if __name__ == "__main__":
    unittest.main()
