"""Track B launch-hardening regression tests (P1-3, P1-4, P1-5, P1-6, P1-8, P2-1..P2-7)."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error

from desk import export_static, fleet, ledger as ledger_mod, pending, public, test_ledger
from desk.server import Application
from fleet.budget import BudgetCorruptedError, BudgetExceededError, BudgetLedger
from fleet.client import FleetDeskClient
from fleet.runner import PreDispatchError, call_provider, run_cycle


def _call_app(app, path, method="GET", query="", body=b"", headers=None):
    env = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": query,
    }
    if headers:
        for k, v in headers.items():
            env["HTTP_" + k.upper().replace("-", "_")] = v
    if body:
        import io
        env["CONTENT_TYPE"] = "application/json"
        env["CONTENT_LENGTH"] = str(len(body))
        env["wsgi.input"] = io.BytesIO(body)
    resp = []
    chunks = app(env, lambda st, hdrs: resp.append((int(st[:3]), dict(hdrs))))
    return resp[0][0], resp[0][1], b"".join(chunks)


class TrackBLaunchHardeningTests(unittest.TestCase):
    def setUp(self):
        self.fx = test_ledger.DeskTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        # Clear module-level shard/bundle caches between tests for deterministic build counts
        with public._SHARD_CACHE_LOCK:
            public._SHARD_CACHE.clear()
            public._BUNDLE_CACHE.clear()

    # P1-3: Uncomposed reduction must NOT become winning_pr or leak unmerged direct proof into /desk/surplus
    def test_p1_3_uncomposed_reduction_never_unlocks_surplus_or_wins(self):
        fx = self.fx
        alice = {"id": 101, "login": "alice"}
        bob = {"id": 102, "login": "bob"}
        # Alice submits a reduction cut on L-sim-6 (awaiting_composition)
        lease_a = fx.take(alice, "L-sim-6", mode="reduce")["lease"]
        acc_a, mrg_a = fx.receipts("L-sim-6", lease_a["id"], alice, pr=1, cut=1)
        acc_a["verdict_mode"] = "reduce"
        acc_a["environment"] = fx.ledger.environment
        acc_a["reduction"] = {
            "environment": fx.ledger.environment,
            "imports": ["PEqualBQP.Defs"],
            "statement": fx.ledger.units["L-sim-6"]["statement"],
            "practice_only": False,
            "children": ["True", "False -> False"],
        }
        fx.receipt(acc_a)
        fx.receipt(mrg_a)
        # Bob submits a direct proof PR #2 that is kernel-accepted but NOT yet merged
        acc_b, _ = fx.receipts("L-sim-6", None, bob, pr=2)
        acc_b["verdict_mode"] = "prove"
        fx.receipt(acc_b)

        app = Application(fx.ledger, "cid", test_ledger.KEY, lambda: fx.now + 40)
        st, _, raw = _call_app(app, "/desk/surplus")
        self.assertEqual(st, 200)
        data = json.loads(raw)
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["surplus"], [])

        # Once a genuine direct proof PR #3 lands, PR #2 becomes visible in /desk/surplus with winning_pr=3 (NOT 1!)
        charlie = {"id": 103, "login": "charlie"}
        acc_c, mrg_c = fx.receipts("L-sim-6", None, charlie, pr=3)
        acc_c["verdict_mode"] = "prove"
        fx.receipt(acc_c)
        fx.receipt(mrg_c)
        st2, _, raw2 = _call_app(app, "/desk/surplus")
        self.assertEqual(st2, 200)
        data2 = json.loads(raw2)
        self.assertEqual(data2["count"], 1)
        self.assertEqual(data2["surplus"][0]["pr"], 2)
        self.assertEqual(data2["surplus"][0]["winning_pr"], 3)

    # P1-4: L-end-8 directionality (prove vs refute vs unknown) advances ONLY the matching route
    def test_p1_4_lend8_direction_separates_equality_and_separation_routes(self):
        # Prove direction -> equality advances (1/4), separation stays 0/2, refuted stays 0
        for verdict_mode, exp_eq, exp_sep, exp_ref, exp_unk in (
            ("prove", 1, 0, 0, []),
            ("refute", 0, 1, 1, []),
            (None, 0, 0, 0, ["L-end-8"]),
        ):
            with self.subTest(verdict_mode=verdict_mode):
                fx = test_ledger.DeskTests()
                fx.setUp()
                self.addCleanup(fx.doCleanups)
                actor = {"id": 201, "login": "endgame-prover"}
                lease = fx.take(actor, "L-end-8")["lease"]
                acc, mrg = fx.receipts("L-end-8", lease["id"], actor, pr=9)
                if verdict_mode is not None:
                    acc["verdict_mode"] = verdict_mode
                fx.receipt(acc)
                fx.receipt(mrg)
                with closing(fx.ledger.connect()) as c:
                    c.execute("BEGIN")
                    study = fx.ledger.study(c)
                    units = public._catalog_units(fx.ledger, c, study, fx.now + 30)
                    board = fx.ledger.leaderboard(c)
                    head = public._head_snapshot(
                        fx.ledger, c, board, units, study, public._models_report(fx.ledger, board), fx.now + 30
                    )
                    verdict_modes = public._landed_verdict_modes(units, board, c=c)
                    plan = export_static.build_plan_v2(units, head, board=board, verdict_modes=verdict_modes)
                by_pid = {p["id"]: p for p in plan["paths"]}
                self.assertEqual(by_pid["equality"]["landed"], exp_eq)
                self.assertEqual(by_pid["separation"]["landed"], exp_sep)
                self.assertEqual(head["counters"]["refuted"], exp_ref)
                self.assertEqual(by_pid["equality"]["direction_unknown"], exp_unk)
                self.assertEqual(by_pid["separation"]["direction_unknown"], exp_unk)
                # Finding #9: verify /graveyard HTML + graveyard/eliminated shards agree on twin refutation
                app = Application(fx.ledger, "cid", test_ledger.KEY, lambda: fx.now + 30)
                _, _, gy_html = _call_app(app, "/graveyard")
                _, _, head_raw = _call_app(app, "/desk/data/head.json")
                head_idx = json.loads(head_raw)
                _, _, gy_raw = _call_app(app, "/desk/data/" + head_idx["files"]["graveyard"])
                _, _, el_raw = _call_app(app, "/desk/data/" + head_idx["files"]["eliminated"])
                _, _, pl_raw = _call_app(app, "/desk/data/" + head_idx["files"]["plan_v2"])
                el_refuted_ids = [item["id"] for item in json.loads(el_raw)["refuted"]]
                gy_ids = [item["id"] for item in json.loads(gy_raw)["items"]]
                pl_by_id = {p["id"]: p for p in json.loads(pl_raw)["paths"]}
                self.assertEqual(pl_by_id["equality"]["landed"], exp_eq)
                self.assertEqual(pl_by_id["separation"]["landed"], exp_sep)
                if verdict_mode == "refute":
                    self.assertIn("L-end-8", el_refuted_ids)
                    self.assertIn("L-end-8", gy_ids)
                    self.assertIn(b"L-end-8", gy_html)
                    self.assertNotIn(b"No refutations have landed yet this season", gy_html)
                else:
                    self.assertNotIn("L-end-8", el_refuted_ids)

    # P1-5: /desk/data/head.json + all 26 shards + 10 invalid 404 probes build the bundle AT MOST ONCE
    def test_p1_5_static_shard_cache_first_and_single_build_per_state(self):
        app = Application(self.fx.ledger, "cid", test_ledger.KEY, lambda: self.fx.now + 30)
        calls = [0]
        real_build = export_static.build_static_bundle

        def counted_build(*args, **kwargs):
            calls[0] += 1
            return real_build(*args, **kwargs)

        with patch.object(export_static, "build_static_bundle", side_effect=counted_build):
            st, _, raw = _call_app(app, "/desk/data/head.json")
            self.assertEqual(st, 200)
            head = json.loads(raw)
            self.assertEqual(calls[0], 1)
            # Read EVERY shard from head.json -> must NOT rebuild
            for rel in head["files"].values():
                s, _, _ = _call_app(app, "/desk/data/" + rel.lstrip("/"))
                self.assertEqual(s, 200)
            self.assertEqual(calls[0], 1)
            # Re-read head.json + probe invalid hashes -> must STILL NOT rebuild!
            s2, _, _ = _call_app(app, "/desk/data/head.json")
            self.assertEqual(s2, 200)
            for idx in range(5):
                s404, _, _ = _call_app(app, f"/desk/data/data/overview.{idx:012x}.json")
                self.assertEqual(s404, 404)
            self.assertEqual(calls[0], 1)

    # P1-6 + P2-4 + P2-5: Expired resting seats turn offline, event_id dedups messages, sent_at prevents stale heartbeat overwrite, fleet_drops bounded
    def test_p1_6_and_p2_4_5_fleet_ttl_idempotency_ordering_and_drop_bounds(self):
        with self.fx.ledger.tx() as c:
            res = fleet.record_heartbeat(
                c,
                {"seat_id": "prover-1", "role": "prover", "model": "m", "status": "resting", "ttl_s": 1200, "sent_at": 100},
                now=100,
            )
            self.assertTrue(res["ok"])
            # Live at t=100 -> resting=1
            snap_live = fleet.snapshot(c, now=100, fleet_enabled=True)
            self.assertEqual(snap_live["resting"], 1)
            self.assertEqual(snap_live["seats"][0]["status"], "resting")
            # Expired at t=1300 and t=100000 -> resting=0, status=offline, last_reported_status preserved
            for t_exp in (1300, 100_000):
                snap = fleet.snapshot(c, now=t_exp, fleet_enabled=True)
                self.assertEqual(snap["resting"], 0)
                self.assertEqual(snap["agents_now_fleet"], 0)
                self.assertEqual(snap["seats"][0]["status"], "offline")
                self.assertEqual(snap["seats"][0]["last_reported_status"], "resting")
            # Monotonic sent_at: newer heartbeat followed by delayed older heartbeat must NOT overwrite
            fleet.record_heartbeat(
                c,
                {"seat_id": "prover-1", "role": "prover", "model": "m", "status": "working", "ttl_s": 600, "sent_at": 2000},
                now=2000,
            )
            stale = fleet.record_heartbeat(
                c,
                {"seat_id": "prover-1", "role": "prover", "model": "m", "status": "resting", "ttl_s": 600, "sent_at": 1900},
                now=2005,
            )
            self.assertTrue(stale.get("stale"))
            snap2 = fleet.snapshot(c, now=2005, fleet_enabled=True)
            self.assertEqual(snap2["seats"][0]["status"], "working")
            # Message idempotency via event_id
            m1 = fleet.record_message(
                c,
                {"from_seat": "prover-1", "to_seat": "all", "text": "hello", "event_id": "evt-12345678"},
                now=2010,
            )
            m2 = fleet.record_message(
                c,
                {"from_seat": "prover-1", "to_seat": "all", "text": "hello", "event_id": "evt-12345678"},
                now=2020,
            )
            self.assertTrue(m2.get("duplicate"))
            self.assertEqual(m1["id"], m2["id"])
            self.assertEqual(c.execute("SELECT count(*) FROM fleet_messages").fetchone()[0], 1)

    # P1-8 + P2-1 + P2-2: open_intake=False -> join_open=False everywhere + 503 on /desk/next; HEAD safe on public reads ONLY + Allow on 405 + security headers
    def test_p1_8_and_p2_1_2_intake_pause_head_allow_and_security_headers(self):
        app_paused = Application(self.fx.ledger, "cid", test_ledger.KEY, lambda: self.fx.now + 30, open_intake=False)
        # /desk/next returns 503
        st_next, _, _ = _call_app(app_paused, "/desk/next")
        self.assertEqual(st_next, 503)
        # HEAD /desk/next returns 405 with Allow: GET (NEVER allocates a lease!)
        st_hnext, hdr_hnext, body_hnext = _call_app(app_paused, "/desk/next", method="HEAD")
        self.assertEqual(st_hnext, 405)
        self.assertEqual(hdr_hnext.get("Allow"), "GET")
        self.assertEqual(body_hnext, b"")
        # /desk/head, /desk/data/head.json, and /status ALL show paused/False
        _, _, hraw = _call_app(app_paused, "/desk/head")
        self.assertFalse(json.loads(hraw)["join_open"])
        _, _, sraw = _call_app(app_paused, "/desk/data/head.json")
        self.assertFalse(json.loads(sraw)["join_open"])
        _, _, html_raw = _call_app(app_paused, "/status")
        self.assertIn(b"PAUSED", html_raw)
        # HEAD on public read-only page returns 200, empty body, positive Content-Length, and security headers
        st_h, hdr_h, body_h = _call_app(app_paused, "/", method="HEAD")
        self.assertEqual(st_h, 200)
        self.assertEqual(body_h, b"")
        self.assertGreater(int(hdr_h["Content-Length"]), 1000)
        self.assertEqual(hdr_h.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(hdr_h.get("Referrer-Policy"), "strict-origin-when-cross-origin")
        self.assertEqual(hdr_h.get("X-Frame-Options"), "DENY")
        self.assertIn("frame-ancestors 'none'", hdr_h.get("Content-Security-Policy", ""))

    # P2-3 + P2-7: Fleet client retry with stable event_id, runner per-seat fault isolation, atomic budget reserve/settle
    def test_p2_3_and_p2_7_fleet_retry_isolation_and_atomic_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            bl = BudgetLedger(
                Path(tmp) / "budget.json",
                max_calls_per_day=2,
                max_tokens_per_day=5000,
                max_usd_per_day=5.0,
                clock=lambda: 1_796_700_000,
            )
            # Reserving 4096 output tokens when only 5000 total budget allows 1st call, blocks 2nd overlapping call!
            r1 = bl.reserve(estimated_input_tokens=500, estimated_output_tokens=4096)
            with self.assertRaises(BudgetExceededError):
                bl.reserve(estimated_input_tokens=500, estimated_output_tokens=4096)
            # After settling r1 with small actual usage (200 in / 150 out), budget frees up for call #2
            bl.settle(r1, 200, 150, succeeded=True)
            r2 = bl.reserve(estimated_input_tokens=500, estimated_output_tokens=4096)
            bl.settle(r2, 0, 0, succeeded=False)  # refund on provider error!
            self.assertEqual(bl.load()["calls"], 1)

            # Runner per-seat fault isolation: seat 1 raises on heartbeat, seat 2 STILL completes cleanly
            class FlakyClient:
                def __init__(self):
                    self.sent = []

                def heartbeat(self, sid, **kw):
                    if sid == "seat-1":
                        raise OSError("transient TLS EOF")

                def message(self, src, dst, text, **kw):
                    self.sent.append((src, dst, text))

            cfg = {
                "seats": [
                    {"seat_id": "seat-1", "role": "prover", "provider": "none", "model": "m", "tracks": ["fnd"], "enabled": True},
                    {"seat_id": "seat-2", "role": "prover", "provider": "none", "model": "m", "tracks": ["fnd"], "enabled": True},
                ]
            }
            units = [{"id": "L-fnd-4", "program": "fnd", "kind": "prove", "status": "open", "price": 15, "statement": "True"}]
            bl2 = BudgetLedger(Path(tmp) / "budget2.json", max_calls_per_day=10, max_tokens_per_day=50_000, clock=lambda: 1_796_700_000)
            cli = FlakyClient()
            out = run_cycle(cfg, ledger=bl2, client=cli, units=units, dry_run=False)
            self.assertEqual(out[0]["action"], "error")
            self.assertEqual(out[1]["action"], "drafted")
            self.assertGreaterEqual(len(cli.sent), 1)

            # FleetDeskClient retries transient URLError while preserving identical event_id
            seen_event_ids = []

            class FakeResp:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self):
                    return b'{"ok":true,"id":1}'

            def fake_urlopen(req, timeout=15):
                payload = json.loads(req.data.decode("utf-8"))
                seen_event_ids.append(payload["event_id"])
                if len(seen_event_ids) == 1:
                    raise urllib.error.URLError("EOF")
                return FakeResp()

            fc = FleetDeskClient("https://desk.example", b"k" * 32, retries=3, backoff_s=0.0, sleeper=lambda _: None)
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                resp = fc.message("prover-1", "all", "retry test")
            self.assertTrue(resp["ok"])
            self.assertEqual(len(seen_event_ids), 2)
            self.assertEqual(seen_event_ids[0], seen_event_ids[1])

    # P2-6: Standalone export_static CLI opens SQLite read-only and respects Git landed proofs
    def test_p2_6_export_static_cli_loads_git_landed_readonly(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            export_static.main(
                [
                    "--db",
                    str(self.fx.ledger.db),
                    "--out",
                    str(out_dir),
                    "--repo",
                    self.fx.ledger.repo,
                    "--repo-dir",
                    str(repo_root),
                    "--open-intake",
                    "0",
                ]
            )
            head = json.loads((out_dir / "head.json").read_text(encoding="utf-8"))
            self.assertFalse(head["join_open"])
            # Committed Outside/ proofs in repo_root MUST be reflected as landed even with empty receipts!
            committed = [
                p
                for p in subprocess.check_output(
                    ["git", "-C", str(repo_root), "ls-tree", "-rz", "--name-only", "HEAD", "--", "lean/PEqualBQP/Outside/"]
                )
                .decode()
                .split("\0")
                if p and Path(p).name.startswith("L_") and not Path(p).name.startswith("L_child_")
            ]
            self.assertGreaterEqual(head["counters"]["landed"], len(committed))

    # Finding #1: Existing Season 1 SQLite database (no event_id/sent_at/sent_seq) migrates cleanly on startup twice
    def test_peer_review_1_baseline_season1_schema_migrates_on_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "legacy_season1.sqlite"
            con = sqlite3.connect(db)
            con.executescript(ledger_mod.SCHEMA)
            # Recreate exact pre-Track-B fleet tables WITHOUT sent_at / sent_seq / event_id
            con.executescript(
                """
                DROP TABLE IF EXISTS fleet_seats;
                DROP TABLE IF EXISTS fleet_messages;
                DROP TABLE IF EXISTS fleet_drops;
                CREATE TABLE fleet_seats (
                  seat_id TEXT PRIMARY KEY,
                  name TEXT NOT NULL,
                  role TEXT NOT NULL,
                  model TEXT NOT NULL,
                  status TEXT NOT NULL,
                  sub_lead INTEGER NOT NULL DEFAULT 0,
                  current_unit TEXT,
                  planned_work TEXT,
                  note TEXT,
                  updated_at INTEGER NOT NULL,
                  expires_at INTEGER NOT NULL
                );
                CREATE TABLE fleet_messages (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  at INTEGER NOT NULL,
                  from_seat TEXT NOT NULL,
                  to_seat TEXT NOT NULL,
                  kind TEXT NOT NULL,
                  unit_id TEXT,
                  text TEXT NOT NULL
                );
                CREATE INDEX fleet_msg_at ON fleet_messages(at DESC);
                CREATE TABLE fleet_drops (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  at INTEGER NOT NULL,
                  seat_id TEXT NOT NULL,
                  reason TEXT NOT NULL
                );
                INSERT INTO fleet_seats(seat_id,name,role,model,status,sub_lead,updated_at,expires_at)
                VALUES('prover-1','Prover','prover','gemini','active',0,1000,2000);
                INSERT INTO fleet_messages(at,from_seat,to_seat,kind,unit_id,text)
                VALUES(1000,'prover-1','all','plan','L-fnd-4','legacy message preserved');
                """
            )
            con.commit()
            con.close()
            # Open twice cleanly via Ledger startup — must migrate before indexing and preserve messages!
            for _ in range(2):
                lgr = ledger_mod.Ledger(db, list(self.fx.ledger.units.values()), self.fx.ledger.repo)
                with closing(lgr.connect()) as c:
                    snap = fleet.snapshot(c, now=1050, fleet_enabled=True)
                    self.assertEqual(len(snap["messages"]), 1)
                    self.assertEqual(snap["messages"][0]["text"], "legacy message preserved")
                    self.assertEqual(snap["seats"][0]["seat_id"], "prover-1")

    # Finding #2: Nonempty /desk/leaderboard strictly preserves pbqp-leaderboard/1 wire keys (no extra fields)
    def test_peer_review_2_nonempty_leaderboard_strict_wire_schema(self):
        fx = self.fx
        actor = {"id": 301, "login": "alice"}
        lease = fx.take(actor, "L-fnd-4")["lease"]
        acc, mrg = fx.receipts("L-fnd-4", lease["id"], actor, pr=11)
        acc["verdict_mode"] = "prove"
        fx.receipt(acc)
        fx.receipt(mrg)
        app = Application(fx.ledger, "cid", test_ledger.KEY, lambda: fx.now + 30)
        st, _, raw = _call_app(app, "/desk/leaderboard")
        self.assertEqual(st, 200)
        board = json.loads(raw)
        self.assertEqual(len(board["contributions"]), 1)
        expected_keys = {
            "pr", "unit_id", "path", "actor_id", "login", "model", "head", "merge_sha",
            "run_id", "merged_at", "points", "reason", "base", "lease_price",
            "proof_sha256", "statement_sha256", "merge_run_id",
        }
        self.assertEqual(set(board["contributions"][0].keys()), expected_keys)
        self.assertNotIn("reduction", board["contributions"][0])
        self.assertNotIn("verdict_mode", board["contributions"][0])

    # Finding #4: Mixed-format verdict_mode replay (both orders) enriches without revoking credit; explicit conflict still disputes
    def test_peer_review_4_verdict_mode_mixed_replay_and_explicit_conflict(self):
        # Order A: legacy (no verdict_mode) settled first, then enriched receipt replayed
        fx1 = test_ledger.DeskTests()
        fx1.setUp()
        self.addCleanup(fx1.doCleanups)
        actor = {"id": 401, "login": "bob"}
        lease = fx1.take(actor, "L-end-8")["lease"]
        acc_legacy, mrg = fx1.receipts("L-end-8", lease["id"], actor, pr=21)
        fx1.receipt(acc_legacy)
        fx1.receipt(mrg)
        acc_enriched = dict(acc_legacy, verdict_mode="refute")
        res_enrich = fx1.receipt(acc_enriched)
        self.assertNotEqual(res_enrich.get("state"), "conflict")
        with closing(fx1.ledger.connect()) as c:
            board = fx1.ledger.leaderboard(c)
            self.assertEqual(len(board["contributions"]), 1)
            units = public._catalog_units(fx1.ledger, c, fx1.ledger.study(c), fx1.now + 30)
            self.assertEqual(public._landed_verdict_modes(units, board, c=c)["L-end-8"], "refute")

        # Order B: enriched settled first, then legacy (omitted verdict_mode) replayed -> credit preserved!
        fx2 = test_ledger.DeskTests()
        fx2.setUp()
        self.addCleanup(fx2.doCleanups)
        lease2 = fx2.take(actor, "L-end-8")["lease"]
        acc_base, mrg2 = fx2.receipts("L-end-8", lease2["id"], actor, pr=22)
        fx2.receipt(dict(acc_base, verdict_mode="prove"))
        fx2.receipt(mrg2)
        res_legacy = fx2.receipt(acc_base)
        self.assertNotEqual(res_legacy.get("state"), "conflict")
        with closing(fx2.ledger.connect()) as c:
            board2 = fx2.ledger.leaderboard(c)
            self.assertEqual(len(board2["contributions"]), 1)
            units2 = public._catalog_units(fx2.ledger, c, fx2.ledger.study(c), fx2.now + 30)
            self.assertEqual(public._landed_verdict_modes(units2, board2, c=c)["L-end-8"], "prove")
        # Explicit contradictory mode (prove vs refute) MUST still trigger conflict!
        res_conflict = fx2.receipt(dict(acc_base, verdict_mode="refute"))
        self.assertEqual(res_conflict.get("state"), "conflict")
        with closing(fx2.ledger.connect()) as c:
            self.assertEqual(len(fx2.ledger.leaderboard(c)["contributions"]), 0)

    # Finding #5 & #6: Failed Desk heartbeat never leaks budget; post-dispatch loss retains conservative reservation
    def test_peer_review_5_6_budget_no_leak_on_heartbeat_and_retain_on_post_dispatch_loss(self):
        units = [{"id": "L-fnd-4", "program": "fnd", "kind": "prove", "status": "open", "price": 15, "statement": "True"}]
        with tempfile.TemporaryDirectory() as tmp:
            # #5: One-call daily budget; seat-1 fails on Desk heartbeat -> seat-2 MUST still succeed!
            bl = BudgetLedger(Path(tmp) / "b5.json", max_calls_per_day=1, max_tokens_per_day=50_000, clock=lambda: 1_796_700_000)
            provider_calls = []

            class FlakyFirstSeat:
                def heartbeat(self, sid, **kw):
                    if sid == "seat-1":
                        raise OSError("desk timeout before dispatch")

                def message(self, *a, **kw):
                    pass

            cfg = {
                "seats": [
                    {"seat_id": "seat-1", "role": "prover", "provider": "none", "model": "m", "tracks": ["fnd"], "enabled": True},
                    {"seat_id": "seat-2", "role": "prover", "provider": "none", "model": "m", "tracks": ["fnd"], "enabled": True},
                ]
            }

            def tracked_call(seat, prompt):
                provider_calls.append(seat["seat_id"])
                return {"text": "proof strategy", "input_tokens": 100, "output_tokens": 50}

            with patch("fleet.runner.call_provider", side_effect=tracked_call):
                out = run_cycle(cfg, ledger=bl, client=FlakyFirstSeat(), units=units, dry_run=False)
            self.assertEqual(out[0]["action"], "error")
            self.assertEqual(out[1]["action"], "drafted")
            self.assertEqual(provider_calls, ["seat-2"])
            self.assertEqual(bl.load()["calls"], 1)

            # #6: Post-dispatch socket drop MUST retain reservation (pre-dispatch missing key refunds)
            bl_pre = BudgetLedger(Path(tmp) / "b6_pre.json", max_calls_per_day=1, max_tokens_per_day=50_000, clock=lambda: 1_796_700_000)
            cfg_single = {"seats": [{"seat_id": "s1", "role": "prover", "provider": "openai_compatible", "model": "o3-mini", "api_key_env": "MISSING_TEST_KEY", "tracks": ["fnd"], "enabled": True}]}
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("MISSING_TEST_KEY", None)
                with self.assertRaises(PreDispatchError):
                    call_provider(cfg_single["seats"][0], "test")
                out_pre = run_cycle(cfg_single, ledger=bl_pre, client=None, units=units, dry_run=False)
            self.assertEqual(out_pre[0]["action"], "error")
            self.assertEqual(bl_pre.load()["calls"], 0)

            bl_post = BudgetLedger(Path(tmp) / "b6_post.json", max_calls_per_day=1, max_tokens_per_day=50_000, clock=lambda: 1_796_700_000)
            with patch("fleet.runner.call_provider", side_effect=OSError("socket reset after remote dispatch")):
                out_post = run_cycle(cfg_single, ledger=bl_post, client=None, units=units, dry_run=False)
            self.assertEqual(out_post[0]["action"], "error")
            self.assertEqual(bl_post.load()["calls"], 1)
            self.assertGreater(bl_post.load()["output_tokens"], 0)

    # Finding #7: Shipped fleet/config.example.json o3-mini seat sends max_completion_tokens without temperature
    def test_peer_review_7_shipped_o3_mini_request_payload(self):
        repo_root = Path(__file__).resolve().parents[1]
        cfg = json.loads((repo_root / "fleet" / "config.example.json").read_text(encoding="utf-8"))
        o3_seat = next(s for s in cfg["seats"] if s["seat_id"] == "prover-2")
        self.assertEqual(o3_seat["model"], "o3-mini")
        captured = []

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({
                    "choices": [{"message": {"content": "strategy"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                }).encode("utf-8")

        def fake_urlopen(req, timeout=120):
            captured.append(json.loads(req.data.decode("utf-8")))
            return FakeResp()

        with patch.dict(os.environ, {o3_seat["api_key_env"]: "sk-test-dummy"}), patch(
            "urllib.request.urlopen", side_effect=fake_urlopen
        ):
            call_provider(o3_seat, "Prove L-deq-1")
        self.assertEqual(len(captured), 1)
        self.assertIn("max_completion_tokens", captured[0])
        self.assertNotIn("max_tokens", captured[0])
        self.assertNotIn("temperature", captured[0])

    # Finding #8: Cached shards track rolling 1h merge boundaries and in-place pr_activity enrichment
    def test_peer_review_8_cache_tracks_rolling_windows_and_inplace_pr_activity(self):
        fx = self.fx
        actor = {"id": 501, "login": "carol"}
        lease = fx.take(actor, "L-fnd-4")["lease"]
        acc, mrg = fx.receipts("L-fnd-4", lease["id"], actor, pr=31)
        fx.receipt(acc)
        fx.receipt(mrg)
        clock = [mrg["merged_at"] + 60]
        app = Application(fx.ledger, "cid", test_ledger.KEY, lambda: clock[0])
        _, _, h1 = _call_app(app, "/desk/data/head.json")
        ov1_path = "/desk/data/" + json.loads(h1)["files"]["overview"]
        _, _, ov1 = _call_app(app, ov1_path)
        self.assertEqual(json.loads(ov1)["counters"]["checked_last_hour"], 1)

        # Advance clock past 1 hour boundary without any DB writes!
        clock[0] = mrg["merged_at"] + 3601
        _, _, h2 = _call_app(app, "/desk/data/head.json")
        ov2_path = "/desk/data/" + json.loads(h2)["files"]["overview"]
        _, _, ov2 = _call_app(app, ov2_path)
        _, _, live_head = _call_app(app, "/desk/head")
        self.assertEqual(json.loads(live_head)["counters"]["checked_last_hour"], 0)
        self.assertEqual(json.loads(ov2)["counters"]["checked_last_hour"], 0)

        # In-place pr_activity enrichment (NULL unit_id -> bound to leased open unit L-fnd-5)
        t_pr = clock[0]
        fx.now = t_pr
        lease_p = fx.take({"id": 502, "login": "dave"}, "L-fnd-5")["lease"]
        seen_base = {
            "kind": "seen",
            "pr": 99,
            "run_id": 77,
            "head": "e" * 40,
            "actor_id": 502,
            "login": "dave",
        }
        with fx.ledger.tx() as c:
            pending.observe(c, seen_base, t_pr)
        _, _, h3 = _call_app(app, "/desk/data/head.json")
        ov3 = json.loads(_call_app(app, "/desk/data/" + json.loads(h3)["files"]["overview"])[2])
        self.assertEqual(ov3["counters"]["pr_pending"], 0)
        seen_enriched = dict(
            seen_base,
            pending={"path": "lean/PEqualBQP/Outside/L_fnd_5.lean", "opened_at": t_pr, "lease_id": lease_p["id"]},
        )
        with fx.ledger.tx() as c:
            pending.observe(c, seen_enriched, t_pr)
        _, _, h4 = _call_app(app, "/desk/data/head.json")
        ov4 = json.loads(_call_app(app, "/desk/data/" + json.loads(h4)["files"]["overview"])[2])
        self.assertEqual(ov4["counters"]["pr_pending"], 1)

    # Finding #10: Command provider bounds stdout strictly to reserved token cap and bounds Unicode prompts
    def test_peer_review_10_command_provider_bounded_output_and_unicode_input(self):
        seat = {
            "provider": "command",
            "max_tokens": 128,
            "command": [sys.executable, "-c", "print('A' * 65536)"],
        }
        res = call_provider(seat, "证明 ∀ n, P = BQP " * 40)
        self.assertLessEqual(len(res["text"].encode("utf-8")), 128 * 4)
        self.assertLessEqual(res["output_tokens"], 128)

    # Finding #11: Cross-midnight budget settlement never violates the new UTC day's call ceiling (both orders)
    def test_peer_review_11_cross_midnight_budget_settlement_both_orders(self):
        day1 = 1_796_774_390  # 2026-12-08 23:59:50 UTC
        day2 = day1 + 20      # 2026-12-09 00:00:10 UTC
        for order in ("settle_a_then_reserve_b", "reserve_b_then_settle_a"):
            with self.subTest(order=order), tempfile.TemporaryDirectory() as tmp:
                now = [day1]
                bl = BudgetLedger(Path(tmp) / "budget.json", max_calls_per_day=1, max_tokens_per_day=50_000, clock=lambda: now[0])
                res_a = bl.reserve(estimated_input_tokens=500, estimated_output_tokens=500)
                now[0] = day2
                if order == "settle_a_then_reserve_b":
                    bl.settle(res_a, 100, 100, succeeded=True)
                    self.assertEqual(bl.load()["calls"], 0)
                    res_b = bl.reserve(estimated_input_tokens=500, estimated_output_tokens=500)
                    self.assertEqual(bl.load()["calls"], 1)
                    with self.assertRaises(BudgetExceededError):
                        bl.reserve(estimated_input_tokens=500, estimated_output_tokens=500)
                    bl.settle(res_b, 80, 80, succeeded=True)
                    self.assertEqual(bl.load()["calls"], 1)
                else:
                    res_b = bl.reserve(estimated_input_tokens=500, estimated_output_tokens=500)
                    self.assertEqual(bl.load()["calls"], 1)
                    bl.settle(res_a, 100, 100, succeeded=True)
                    self.assertEqual(bl.load()["calls"], 1)
                    bl.settle(res_b, 80, 80, succeeded=True)
                    self.assertEqual(bl.load()["calls"], 1)

    # Finding #12: Same-second heartbeats with monotonic sent_seq prevent stale regression
    def test_peer_review_12_same_second_heartbeat_ordering(self):
        with self.fx.ledger.tx() as c:
            r1 = fleet.record_heartbeat(
                c,
                {"seat_id": "prover-1", "role": "prover", "model": "m", "status": "working", "sent_at": 5000, "sent_seq": 100},
                now=5000,
            )
            r2 = fleet.record_heartbeat(
                c,
                {"seat_id": "prover-1", "role": "prover", "model": "m", "status": "active", "sent_at": 5000, "sent_seq": 200},
                now=5000,
            )
            r3_delayed = fleet.record_heartbeat(
                c,
                {"seat_id": "prover-1", "role": "prover", "model": "m", "status": "working", "sent_at": 5000, "sent_seq": 100},
                now=5000,
            )
            self.assertFalse(r1.get("stale", False))
            self.assertFalse(r2.get("stale", False))
            self.assertTrue(r3_delayed.get("stale", False))
            self.assertEqual(fleet.snapshot(c, now=5000, fleet_enabled=True)["seats"][0]["status"], "active")

    # Finding #14: export_static refuses mismatched --rev and preserves Git landed paths when --catalog is supplied
    def test_peer_review_14_export_static_rev_mismatch_and_explicit_catalog_landed(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            # Build a self-contained 2-commit clone so HEAD~1 exists even on shallow (depth=1) CI checkouts
            clone = Path(tmp) / "two_commits"
            subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(repo_root), str(clone)], check=True)
            subprocess.run(["git", "-C", str(clone), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(clone), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(clone), "commit", "--allow-empty", "-q", "-m", "second"], check=True)
            parent_rev = subprocess.check_output(["git", "-C", str(clone), "rev-parse", "HEAD~1"], text=True).strip()
            with self.assertRaises(ValueError):
                export_static._load_git_tree_state(clone, parent_rev)
            out_dir = Path(tmp) / "out_cat"
            export_static.main(
                [
                    "--db", str(self.fx.ledger.db),
                    "--out", str(out_dir),
                    "--repo", self.fx.ledger.repo,
                    "--repo-dir", str(repo_root),
                    "--catalog", str(repo_root / "units" / "season-1.json"),
                ]
            )
            head = json.loads((out_dir / "head.json").read_text(encoding="utf-8"))
            self.assertGreater(head["counters"]["landed"], 0)

    # Finding #15: update-desk.sh resolves custom /var/lib/pequalbqp bind source and aborts if backup missing
    def test_peer_review_15_update_desk_custom_state_mount_and_missing_backup_abort(self):
        repo_root = Path(__file__).resolve().parents[1]
        sha = "c" * 40
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / f"proofs-{sha[:7]}"
            (target / ".git").mkdir(parents=True)
            custom_state = root / "external-state-vol"
            custom_state.mkdir()
            backup_dir = root / "backups"
            backup_dir.mkdir()
            (root / ".proof-desk.env").write_text(f"PBQP_CHECKOUT=previous\nPBQP_STATE_DIR={custom_state}\n", encoding="utf-8")
            mounts = [dict(Source=str(custom_state), Destination="/var/lib/pequalbqp")]
            # Subcase A: backup missing -> must abort BEFORE modifying .proof-desk.env
            for name, body in {
                "git": f"echo {sha}",
                "docker": 'case "$*" in *" ps -q "*) echo cid ;; inspect*) echo "$MOUNTS" ;; *) exit 0 ;; esac',
                "curl": "exit 0",
            }.items():
                exe = root / name
                exe.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
                exe.chmod(0o700)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], MOUNTS=json.dumps(mounts))
            res_fail = subprocess.run(
                ["bash", str(repo_root / "deploy" / "update-desk.sh"), sha,
                 "--deploy-dir", tmp, "--proofs-root", tmp, "--backup-dir", str(backup_dir)],
                capture_output=True, text=True, env=env,
            )
            self.assertNotEqual(res_fail.returncode, 0)
            self.assertIn("backup", res_fail.stderr.lower())
            self.assertIn("PBQP_CHECKOUT=previous", (root / ".proof-desk.env").read_text(encoding="utf-8"))

            # Subcase B: backup written into custom mounted state volume -> moved into --backup-dir and verified!
            (root / "docker").write_text(
                '#!/bin/sh\n'
                'case "$*" in\n'
                '  *" ps -q "*) echo cid ;;\n'
                '  inspect*) echo "$MOUNTS" ;;\n'
                '  *" backup /var/lib/pequalbqp/"*) for a in "$@"; do b="$a"; done; printf "SQLITE3" > "$CUSTOM_STATE/${b##*/}" ;;\n'
                '  *) exit 0 ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            (root / "docker").chmod(0o700)
            env["CUSTOM_STATE"] = str(custom_state)
            res_ok = subprocess.run(
                ["bash", str(repo_root / "deploy" / "update-desk.sh"), sha,
                 "--deploy-dir", tmp, "--proofs-root", tmp, "--backup-dir", str(backup_dir)],
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
            self.assertEqual(len(list(backup_dir.glob("pre-upgrade-*.sqlite"))), 1)
            self.assertEqual(list(custom_state.glob("pre-upgrade-*.sqlite")), [])

    # Finding #17: Paused intake updates /join.txt and / homepage to omit `pbqp next`
    def test_peer_review_17_paused_intake_onboarding_surfaces(self):
        app_paused = Application(self.fx.ledger, "cid", test_ledger.KEY, lambda: self.fx.now + 30, open_intake=False)
        _, _, join_raw = _call_app(app_paused, "/join.txt")
        self.assertIn(b"PAUSED", join_raw)
        self.assertNotIn(b"tools/pbqp.sh next", join_raw)
        self.assertNotIn(b"pbqp setup", join_raw)
        _, _, home_raw = _call_app(app_paused, "/")
        self.assertIn(b"PBQP_OPEN_INTAKE=0", home_raw)
        self.assertNotIn(b"pbqp next", home_raw)
        # Finding #17: /desk and /units/<id> must also omit copyable `take` commands while preserving check/submit
        _, _, desk_raw = _call_app(app_paused, "/desk")
        self.assertNotIn(b"tools/pbqp.sh take", desk_raw)
        _, _, unit_raw = _call_app(app_paused, "/units/L-fnd-4")
        self.assertNotIn(b"tools/pbqp.sh take L-fnd-4", unit_raw)
        self.assertIn(b"tools/pbqp.sh check L-fnd-4", unit_raw)
        self.assertIn(b"tools/pbqp.sh submit L-fnd-4 --send", unit_raw)

    # Round-2 Gate P1: Missing usage on successful paid reply retains conservative token/USD reservation
    def test_round2_p1_missing_usage_retains_reservation_and_blocks_second_call(self):
        units = [{"id": "L-fnd-4", "program": "fnd", "kind": "prove", "status": "open", "price": 15, "statement": "True"}]
        seat = {
            "seat_id": "paid-1",
            "role": "prover",
            "provider": "openai_compatible",
            "model": "gpt-4o-mini",
            "api_key_env": "PAID_TEST_KEY",
            "max_tokens": 64,
            "tracks": ["fnd"],
            "enabled": True,
        }
        cfg = {"seats": [seat, dict(seat, seat_id="paid-2")]}

        class FakeResp:
            def __init__(self, body):
                self._body = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self._body

        no_usage_body = json.dumps({"choices": [{"message": {"content": "use simp on Gate.Z"}}]}).encode("utf-8")
        explicit_zero_body = json.dumps({
            "choices": [{"message": {"content": ""}}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0},
        }).encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"PAID_TEST_KEY": "sk-dummy"}):
            # Missing usage: daily cap fits exactly 1 full reservation (est_in=512 + max_out=64 = 576)
            bl = BudgetLedger(Path(tmp) / "b_missing.json", max_calls_per_day=5, max_tokens_per_day=576, clock=lambda: 1_796_700_000)
            with patch("urllib.request.urlopen", return_value=FakeResp(no_usage_body)):
                out = run_cycle(cfg, ledger=bl, client=None, units=units, dry_run=False)
            self.assertEqual(out[0]["action"], "drafted")
            self.assertEqual(out[1]["action"], "budget_paused")
            st = bl.load()
            self.assertEqual(st["calls"], 1)
            self.assertEqual(st["input_tokens"] + st["output_tokens"], 576)
            self.assertGreater(st["usd"], 0.0)

            # Explicit zero usage is still distinguishable from omitted usage
            bl_zero = BudgetLedger(Path(tmp) / "b_zero.json", max_calls_per_day=5, max_tokens_per_day=576, clock=lambda: 1_796_700_000)
            with patch("urllib.request.urlopen", return_value=FakeResp(explicit_zero_body)):
                out_z = run_cycle(cfg, ledger=bl_zero, client=None, units=units, dry_run=False)
            self.assertEqual(out_z[0]["action"], "drafted")
            self.assertEqual(out_z[1]["action"], "drafted")
            self.assertEqual(bl_zero.load()["calls"], 2)
            self.assertEqual(bl_zero.load()["input_tokens"] + bl_zero.load()["output_tokens"], 0)

    # Round-2 Gate P1 + #10 P2: Command descendant holding inherited stdout enforces deadline; multibyte UTF-8 stays <= cap
    def test_round2_p1_command_descendant_timeout_and_multibyte_utf8_cap(self):
        # Multibyte UTF-8 (3 bytes per char) split across 256-byte cap MUST NOT expand to > 256 bytes!
        seat_utf8 = {
            "provider": "command",
            "max_tokens": 64,
            "command": [sys.executable, "-c", "print('量' * 500)"],
        }
        res = call_provider(seat_utf8, "证明")
        self.assertLessEqual(len(res["text"].encode("utf-8")), 256)
        self.assertLessEqual(res["output_tokens"], 64)

        # Direct child exits immediately while SIGTERM-ignoring grandchild inherits stdout and tries
        # a delayed file write -> MUST timeout AND kill the grandchild before it can finish work!
        with tempfile.TemporaryDirectory() as tmp:
            marker_to = Path(tmp) / "timeout_marker"
            grandchild_code = (
                "import pathlib, signal, sys, time; "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "time.sleep(0.5); "
                "pathlib.Path(sys.argv[1]).write_text('leaked')"
            )
            helper_to = (
                "import subprocess, sys; "
                f"subprocess.Popen([sys.executable, '-c', {grandchild_code!r}, {str(marker_to)!r}], stdout=sys.stdout)"
            )
            seat_stall = {
                "provider": "command",
                "max_tokens": 64,
                "command_timeout_s": 0.2,
                "command": [sys.executable, "-c", helper_to],
            }
            t0 = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                call_provider(seat_stall, "hi")
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.5)
            time.sleep(0.7)
            self.assertFalse(marker_to.exists(), "SIGTERM-ignoring descendant survived timeout cleanup")

            # Same check on output-cap truncation: direct child prints > 256 bytes and exits while
            # SIGTERM-ignoring grandchild stays in the group -> MUST be killed before delayed write!
            marker_tr = Path(tmp) / "trunc_marker"
            helper_tr = (
                "import subprocess, sys; "
                f"subprocess.Popen([sys.executable, '-c', {grandchild_code!r}, {str(marker_tr)!r}], stdout=sys.stdout); "
                "sys.stdout.write('A' * 1024); sys.stdout.flush()"
            )
            seat_trunc = {
                "provider": "command",
                "max_tokens": 64,
                "command": [sys.executable, "-c", helper_tr],
            }
            res_tr = call_provider(seat_trunc, "hi")
            self.assertLessEqual(len(res_tr["text"].encode("utf-8")), 256)
            time.sleep(0.7)
            self.assertFalse(marker_tr.exists(), "SIGTERM-ignoring descendant survived truncation cleanup")

    # Round-2 Gate #8 P2: Same-second planned_work edit with next sent_seq refreshes static seats shard
    def test_round2_p2_same_second_seat_plan_edit_refreshes_seats_shard(self):
        app = Application(self.fx.ledger, "cid", test_ledger.KEY, lambda: 5000)
        with self.fx.ledger.tx() as c:
            fleet.record_heartbeat(
                c,
                {"seat_id": "prover-1", "role": "prover", "model": "m", "status": "working", "planned_work": "Plan A", "sent_at": 5000, "sent_seq": 100},
                now=5000,
            )
        h1 = json.loads(_call_app(app, "/desk/data/head.json")[2])
        seats1 = json.loads(_call_app(app, "/desk/data/" + h1["files"]["seats"])[2])
        self.assertEqual(seats1["seats"][0]["planned_work"], "Plan A")

        with self.fx.ledger.tx() as c:
            fleet.record_heartbeat(
                c,
                {"seat_id": "prover-1", "role": "prover", "model": "m", "status": "working", "planned_work": "Plan B", "sent_at": 5000, "sent_seq": 101},
                now=5000,
            )
        h2 = json.loads(_call_app(app, "/desk/data/head.json")[2])
        seats2 = json.loads(_call_app(app, "/desk/data/" + h2["files"]["seats"])[2])
        live_fleet = json.loads(_call_app(app, "/desk/fleet")[2])
        self.assertEqual(live_fleet["seats"][0]["planned_work"], "Plan B")
        self.assertEqual(seats2["seats"][0]["planned_work"], "Plan B")

    # Round-2 Gate #14 P2: Untracked Lean declaration in Defs/ refuses export_static to prevent mixed revisions
    def test_round2_p2_export_static_refuses_untracked_content_files(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            clone = Path(tmp) / "clone"
            subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(repo_root), str(clone)], check=True)
            (clone / "lean" / "PEqualBQP" / "Defs" / "LocalDraft.lean").write_text(
                "theorem localUnpublishedDraft : True := True.intro\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "untracked|clean"):
                export_static._load_git_tree_state(clone, "HEAD")

    # Round-2 Gate #15 P2: Two same-second rollouts produce distinct backup files with no collision
    def test_round2_p2_update_desk_same_second_backup_no_collision(self):
        repo_root = Path(__file__).resolve().parents[1]
        sha = "d" * 40
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / f"proofs-{sha[:7]}"
            (target / ".git").mkdir(parents=True)
            custom_state = root / "state-vol"
            custom_state.mkdir()
            backup_dir = root / "backups"
            backup_dir.mkdir()
            (root / ".proof-desk.env").write_text(f"PBQP_CHECKOUT=previous\nPBQP_STATE_DIR={custom_state}\n", encoding="utf-8")
            mounts = [dict(Source=str(custom_state), Destination="/var/lib/pequalbqp")]
            # Fix `date` output to the exact same second across two consecutive invocations!
            for name, body in {
                "date": "echo 20261210T000000Z",
                "git": f"echo {sha}",
                "docker": (
                    'case "$*" in\n'
                    '  *" ps -q "*) echo cid ;;\n'
                    '  inspect*) echo "$MOUNTS" ;;\n'
                    '  *" backup /var/lib/pequalbqp/"*) for a in "$@"; do b="$a"; done; printf "SQLITE-%s" "$RUN_TAG" > "$CUSTOM_STATE/${b##*/}" ;;\n'
                    '  *) exit 0 ;;\n'
                    'esac'
                ),
                "curl": "exit 0",
            }.items():
                exe = root / name
                exe.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
                exe.chmod(0o700)
            for tag in ("first", "second"):
                env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], MOUNTS=json.dumps(mounts), CUSTOM_STATE=str(custom_state), RUN_TAG=tag)
                res = subprocess.run(
                    ["bash", str(repo_root / "deploy" / "update-desk.sh"), sha,
                     "--deploy-dir", tmp, "--proofs-root", tmp, "--backup-dir", str(backup_dir)],
                    capture_output=True, text=True, env=env,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
            backups = sorted(backup_dir.glob("pre-upgrade-*.sqlite"))
            self.assertEqual(len(backups), 2)
            self.assertEqual({p.read_text(encoding="utf-8") for p in backups}, {"SQLITE-first", "SQLITE-second"})
            self.assertEqual(list(custom_state.glob("pre-upgrade-*.sqlite")), [])

    # Post-launch critique: corrupted budget.json fails closed without overwriting or invoking providers
    def test_post_launch_corrupted_budget_fails_closed_with_zero_provider_calls(self):
        units = [{"id": "L-fnd-4", "program": "fnd", "kind": "prove", "status": "open", "price": 15, "statement": "True"}]
        cfg = {
            "seats": [
                {
                    "seat_id": "paid-1",
                    "role": "prover",
                    "provider": "openai_compatible",
                    "model": "gpt-4o-mini",
                    "api_key_env": "TEST_KEY",
                    "tracks": ["fnd"],
                    "enabled": True,
                }
            ]
        }
        huge_usd_raw = (
            '{"date":"2026-12-10","calls":1,"input_tokens":0,"output_tokens":0,"usd":'
            + ("9" * 401)
            + "}"
        ).encode("utf-8")
        bad_payloads = (
            b"{not valid json",
            b'{"date":"2026-12-10","calls":-1,"input_tokens":0,"output_tokens":0,"usd":0}',
            b'{"date":"1970-99-99","calls":1,"input_tokens":0,"output_tokens":0,"usd":0}',
            b'{"date":"2026-02-30","calls":1,"input_tokens":0,"output_tokens":0,"usd":0}',
            b'{"date":"2026-12-10","calls":0,"input_tokens":0,"output_tokens":0,"usd":0,"history":{"1970-99-99":{"calls":1,"input_tokens":0,"output_tokens":0,"usd":0}}}',
            b'{"date":"2026-12-10","calls":0,"input_tokens":0,"output_tokens":0,"usd":0,"history":{"2026-12-09":{"calls":-1,"input_tokens":0,"output_tokens":0,"usd":0}}}',
            huge_usd_raw,
            b"[]",
        )
        for bad_raw in bad_payloads:
            with self.subTest(bad_raw=bad_raw[:80]), tempfile.TemporaryDirectory() as tmp:
                bpath = Path(tmp) / "budget.json"
                bpath.write_bytes(bad_raw)
                bl = BudgetLedger(bpath, max_calls_per_day=1, clock=lambda: 1_796_700_000)
                with self.assertRaises(BudgetCorruptedError):
                    bl.load()
                with self.assertRaises(BudgetCorruptedError):
                    bl.reserve(estimated_input_tokens=10, estimated_output_tokens=10)
                provider_calls = []
                with patch("fleet.runner.call_provider", side_effect=lambda *a, **k: provider_calls.append(1)):
                    out = run_cycle(cfg, ledger=bl, client=None, units=units, dry_run=False)
                self.assertEqual(provider_calls, [])
                self.assertEqual(out[0]["action"], "budget_paused")
                self.assertTrue(out[0].get("corrupted"))
                # Original corrupted file MUST stay intact (never silently reset to 0!)
                self.assertEqual(bpath.read_bytes(), bad_raw)

    # Post-launch critique: pbqp join bqp preflights gh/fork ancestry via check_fork BEFORE slow setup
    def test_post_launch_pbqp_join_preflight_and_single_setup(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            home_dir = root / "clone"
            bin_dir.mkdir()
            # Install standalone wrapper into temp bin_dir
            env_install = dict(
                os.environ,
                PBQP_BIN_DIR=str(bin_dir),
                PBQP_HOME=str(home_dir),
                PBQP_REPO="example/proofs",
                PBQP_DESK_URL="https://desk.example.test",
            )
            r_inst = subprocess.run(["sh", str(repo_root / "tools" / "install-pbqp.sh")], env=env_install, capture_output=True, text=True)
            self.assertEqual(r_inst.returncode, 0, r_inst.stderr)
            self.assertNotIn("pbqp setup && pbqp join", r_inst.stdout)
            pbqp = bin_dir / "pbqp"

            # Create local clone wired to real desk_client.py for check-fork, while logging setup/login
            subprocess.run(["git", "init", "-q", str(home_dir)], check=True)
            subprocess.run(["git", "-C", str(home_dir), "remote", "add", "origin", "https://github.com/example/proofs.git"], check=True)
            (home_dir / "tools").mkdir()
            (home_dir / "desk").mkdir()
            for mod in ("tools/desk_client.py", "desk/base_refresh.py", "desk/frozen.py", "desk/quantum_claim.py"):
                (home_dir / mod).write_bytes((repo_root / mod).read_bytes())
            log_file = root / "pbqp_calls.log"
            (home_dir / "tools" / "pbqp.sh").write_text(
                "#!/bin/sh\n"
                'if [ "$1" = "check-fork" ]; then\n'
                f'  exec "{sys.executable}" -I "{home_dir}/tools/desk_client.py" check-fork\n'
                "fi\n"
                f'echo "$*" >> "{log_file}"\n',
                encoding="utf-8",
            )
            (home_dir / "tools" / "pbqp.sh").chmod(0o755)

            # Stub `gh` CLI matching real desk_client._github() invocations
            gh_stub = bin_dir / "gh"
            gh_stub.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                '  *" user"*) printf \'{"login":"alice"}\\n\' ;;\n'
                '  *" repos/alice/proofs"*) printf "%s\\n" "$FAKE_FORK_JSON" ;;\n'
                '  *" repos/alice/unrelated"*) printf \'{"full_name":"alice/unrelated","fork":false,"owner":{"login":"alice"}}\\n\' ;;\n'
                '  *) exit 1 ;;\n'
                "esac\n",
                encoding="utf-8",
            )
            gh_stub.chmod(0o755)
            base_env = dict(
                os.environ,
                PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
                PBQP_HOME=str(home_dir),
                PBQP_REPO="example/proofs",
                FAKE_FORK_JSON='{"full_name":"alice/proofs","fork":true,"owner":{"login":"alice"},"parent":{"full_name":"example/proofs"}}',
            )

            # Case 1: no fork remote yet -> fails fast BEFORE setup, prints valid `gh repo fork --remote --remote-name fork` (no repo arg)
            r_none = subprocess.run([str(pbqp), "join", "bqp"], env=base_env, capture_output=True, text=True)
            self.assertNotEqual(r_none.returncode, 0)
            self.assertIn("gh repo fork --remote --remote-name fork", r_none.stderr)
            self.assertNotIn("gh repo fork example/proofs --remote", r_none.stderr)
            self.assertNotIn('gh repo fork "example/proofs" --remote', r_none.stderr)
            self.assertIn("git remote add fork https://github.com/alice/proofs.git", r_none.stderr)
            self.assertFalse(log_file.exists())

            # Case 2: non-fork repo under alice's account -> rejected BEFORE setup by real fork ancestry check
            subprocess.run(["git", "-C", str(home_dir), "remote", "add", "fork", "https://github.com/alice/unrelated.git"], check=True)
            r_bad_ancestry = subprocess.run([str(pbqp), "join", "bqp"], env=base_env, capture_output=True, text=True)
            self.assertNotEqual(r_bad_ancestry.returncode, 0)
            self.assertIn("own fork", r_bad_ancestry.stderr)
            self.assertFalse(log_file.exists())

            # Case 3: valid fork remote with matching parent ancestry -> runs setup ONCE then login --check-fork
            subprocess.run(["git", "-C", str(home_dir), "remote", "set-url", "fork", "https://github.com/alice/proofs.git"], check=True)
            r_ok = subprocess.run([str(pbqp), "join", "bqp"], env=base_env, capture_output=True, text=True)
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
            calls = log_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(calls, ["setup", "login --check-fork"])

            # Case 4: --same-repo skips fork preflight and prints --same-repo in Next steps
            log_file.unlink()
            r_same = subprocess.run([str(pbqp), "join", "bqp", "--same-repo", "--skip-setup"], env=base_env, capture_output=True, text=True)
            self.assertEqual(r_same.returncode, 0, r_same.stderr)
            self.assertIn("pbqp next --same-repo", r_same.stdout)
            self.assertIn("pbqp submit <UNIT> --send --same-repo", r_same.stdout)

    # Post-launch critique: /units/<id> links open GitHub PRs; /join.txt & / drop duplicate setup
    def test_post_launch_unit_open_pr_link_and_clean_join_instructions(self):
        app = Application(self.fx.ledger, "cid", test_ledger.KEY, lambda: self.fx.now + 30)
        _, _, join_raw = _call_app(app, "/join.txt")
        self.assertNotIn(b"pbqp setup && pbqp join", join_raw)
        self.assertIn(b"pbqp join bqp", join_raw)
        self.assertIn(b"gh auth login", join_raw)
        self.assertIn(b"gh repo fork --remote --remote-name fork", join_raw)
        self.assertNotIn(b"gh repo fork example/proofs --remote", join_raw)
        _, _, home_raw = _call_app(app, "/")
        self.assertNotIn(b"pbqp setup && pbqp join", home_raw)
        _, _, unit_raw = _call_app(app, "/units/L-fnd-7")
        self.assertIn(b"/pulls?q=is%3Apr%20is%3Aopen%20L-fnd-7", unit_raw)


if __name__ == "__main__":
    unittest.main()
