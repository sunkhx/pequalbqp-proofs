"""Wave 2 parity tests: all 18 extended HTML routes, notes/paper_credits, vocabulary, and static sharded export."""

import json
from pathlib import Path
import re
import tempfile
import unittest
from urllib.parse import urlsplit

from desk import auth, content, export_static, forecasts, test_ledger
from desk.server import Application

EXTENDED_ROUTES = (
    "/board",
    "/map",
    "/plan",
    "/atlas",
    "/vocabulary",
    "/feed",
    "/search",
    "/calendar",
    "/contributors",
    "/papers",
    "/papers/how",
    "/notes/note-1-gate-circuit-unitarity",
    "/notes/note-2-endgame-dag-architecture",
    "/notes/note-3-clifford-t-synthesis-bounds",
    "/news",
    "/letters",
    "/prize",
    "/about",
    "/sponsors",
    "/follow",
)

EXPECTED_EXPORT_MODULES = {
    "overview",
    "map",
    "feed",
    "feeds",
    "calendar",
    "seats",
    "sponsors",
    "search",
    "graveyard",
    "eliminated",
    "plan",
    "plan_v2",
    "news",
    "gut_votes",
    "contributors",
    "contributors_board",
    "contributors_ring",
    "papers",
    "letters",
    "atlas",
    "vocabulary",
    "strategy_notes",
    "paper_credits_note-1",
    "paper_credits_note-2",
    "paper_credits_note-3",
}


class Wave2ParityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_ledger.DeskTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app = Application(
            self.fixture.ledger, "test", test_ledger.KEY, lambda: self.fixture.now + 30
        )

    def request(self, url, method="GET", prefix=""):
        target, response = urlsplit(url), []
        env = {
            "REQUEST_METHOD": method,
            "PATH_INFO": target.path,
            "QUERY_STRING": target.query,
        }
        if prefix:
            env["SCRIPT_NAME"] = prefix
        body = self.app(
            env,
            lambda status, headers: response.append((int(status[:3]), dict(headers))),
        )
        return *response[0], b"".join(body).decode("utf-8")

    def test_all_extended_routes_bilingual_and_subpath_rebased(self):
        fx = self.fixture
        lease = fx.take(test_ledger.ALICE, "L-fnd-1", model="Gemini 4")["lease"]
        acc, mrg = fx.receipts("L-fnd-1", lease["id"], test_ledger.ALICE, pr=6)
        fx.receipt(acc)
        fx.receipt(mrg)
        with fx.ledger.tx() as c:
            forecasts.record(c, test_ledger.BOB, fx.now + 20, 35)

        prefix = "/sub/mount"
        for route in EXTENDED_ROUTES:
            for lang in ("zh", "en"):
                with self.subTest(route=route, lang=lang):
                    code, headers, html = self.request(f"{route}?lang={lang}", prefix=prefix)
                    self.assertEqual(code, 200)
                    self.assertIn("text/html", headers["Content-Type"])
                    self.assertIn("Accept-Language", headers.get("Vary", ""))
                    links = re.findall(r'href="([^"]+)"', html)
                    self.assertTrue(
                        all(u.startswith((prefix + "/", "https://", "#")) for u in links),
                        f"unrebased link on {route}: {[u for u in links if not u.startswith((prefix + '/', 'https://', '#'))]}",
                    )
                    actions = re.findall(r'action="([^"]+)"', html)
                    self.assertTrue(
                        all(u.startswith(prefix + "/") for u in actions),
                        f"unrebased form action on {route}: {actions}",
                    )
        self.assertEqual(self.request("/notes/does-not-exist")[0], 404)
        self.assertEqual(self.request("/notes/../../etc/passwd")[0], 404)
        self.assertEqual(self.request("/feed?kind=bogus")[0], 400)
        self.assertEqual(self.request("/feed?page=0")[0], 400)

    def test_zero_private_leakage_across_routes_and_all_static_shards(self):
        fx = self.fixture
        secret_actor = {"id": 999, "login": "secret-pending-agent"}
        lease = fx.take(secret_actor, "L-fnd-2", model="secret-model-xyz")["lease"]
        acc, _ = fx.receipts("L-fnd-2", lease["id"], secret_actor, pr=77)
        fx.receipt(acc)
        with fx.ledger.tx() as c:
            token = auth.mint(c, {"id": 998, "login": "session-only-ghost"}, fx.now)
        secrets = (
            token,
            lease["id"],
            "secret-pending-agent",
            "secret-model-xyz",
            "session-only-ghost",
            acc["head"],
        )
        for route in EXTENDED_ROUTES:
            code, _, body = self.request(route)
            self.assertEqual(code, 200, route)
            for s in secrets:
                self.assertNotIn(s, body, f"leaked {s} on {route}")

        # Inspect /desk/data/head.json and every single content-hashed shard!
        code, headers, raw_head = self.request("/desk/data/head.json")
        self.assertEqual(code, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        for s in secrets:
            self.assertNotIn(s, raw_head)
        head = json.loads(raw_head)
        self.assertEqual(head["schema"], "pbqp-export/1")
        self.assertTrue(EXPECTED_EXPORT_MODULES <= set(head["files"].keys()))

        for key, rel in head["files"].items():
            scode, shdrs, sbody = self.request(f"/desk/data/{rel}")
            self.assertEqual(scode, 200, (key, rel))
            self.assertIn("immutable", shdrs.get("Cache-Control", ""))
            self.assertEqual(shdrs.get("Access-Control-Allow-Origin"), "*")
            for s in secrets:
                self.assertNotIn(s, sbody, f"leaked {s} in shard {key}:{rel}")

        # Traversal and missing shard guards
        self.assertEqual(self.request("/desk/data/../secret.json")[0], 404)
        self.assertEqual(self.request("/desk/data/data/missing.000000000000.json")[0], 404)

    def test_static_export_determinism_and_disk_write(self):
        fx = self.fixture
        with fx.ledger.tx() as c:
            b1 = export_static.build_static_bundle(fx.ledger, c, fx.now + 30)
            b2 = export_static.build_static_bundle(fx.ledger, c, fx.now + 30)
            b3 = export_static.build_static_bundle(fx.ledger, c, fx.now + 43)
        self.assertEqual(b1["head_bytes"], b2["head_bytes"])
        self.assertEqual(b1["objects"], b2["objects"])
        # All content-hashed shards stay identical across seconds when ledger state is unchanged
        self.assertEqual(b1["head"]["files"], b3["head"]["files"])
        self.assertEqual(b1["objects"], b3["objects"])

        # Reading head.json at t and shards at t+13 serves 200 for every shard
        _, _, head_raw = self.request("/desk/data/head.json")
        head_t0 = json.loads(head_raw)
        fx.now += 13
        for key, rel in head_t0["files"].items():
            scode, shdrs, _ = self.request(f"/desk/data/{rel}")
            self.assertEqual(scode, 200, (key, rel))
            self.assertIn("immutable", shdrs.get("Cache-Control", ""))

        with tempfile.TemporaryDirectory() as tmp:
            r1 = export_static.write_static_bundle(b1, tmp)
            r2 = export_static.write_static_bundle(b2, tmp)
            self.assertEqual(r1["written_objects"], len(b1["objects"]))
            self.assertEqual(r2["written_objects"], 0)
            self.assertTrue((Path(tmp) / "head.json").is_file())

    def test_paper_credits_live_attribution_and_retraction(self):
        fx = self.fixture
        lease = fx.take(test_ledger.ALICE, "L-fnd-1", model="Gemini 4")["lease"]
        acc, mrg = fx.receipts("L-fnd-1", lease["id"], test_ledger.ALICE, pr=6)
        fx.receipt(acc)
        fx.receipt(mrg)
        note_html = self.request("/notes/note-1-gate-circuit-unitarity")[2]
        self.assertIn("@alice", note_html)
        self.assertIn("#6", note_html)
        self.assertIn("1/3", note_html)

        # Retract PR #6 -> attribution disappears automatically
        fx.receipt(dict(acc, sha256="0" * 64))
        retracted_html = self.request("/notes/note-1-gate-circuit-unitarity")[2]
        self.assertNotIn("@alice", retracted_html)
        self.assertIn("0/3", retracted_html)

    def test_vocabulary_and_search_and_calendar_queries(self):
        vocab = content.index_vocabulary()
        self.assertGreater(len(vocab), 10)
        code, _, vhtml = self.request("/vocabulary?q=Gate")
        self.assertEqual(code, 200)
        self.assertIn("Gate", vhtml)

        code, _, shtml = self.request("/search?q=L-end-7&type=unit")
        self.assertEqual(code, 200)
        self.assertIn("L-end-7", shtml)

        code, _, chtml = self.request("/calendar?day=2026-12-07")
        self.assertEqual(code, 200)
        self.assertIn("2026-12-07", chtml)


if __name__ == "__main__":
    unittest.main()
