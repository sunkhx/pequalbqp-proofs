"""Wave 1 parity tests: /pbqp/install.sh, checked_surplus (0-pt runner-up), handbacks view, and --same-repo submit."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from desk import forecasts, test_ledger
from desk.server import Application

ROOT = Path(__file__).resolve().parents[1]


class Wave1DeskTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_ledger.DeskTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app = Application(
            self.fixture.ledger, "test", test_ledger.KEY, lambda: self.fixture.now + 30
        )

    def request(self, url, method="GET", headers_in=None):
        target, response = urlsplit(url), []
        env = {
            "REQUEST_METHOD": method,
            "PATH_INFO": target.path,
            "QUERY_STRING": target.query,
        }
        if headers_in:
            env.update(headers_in)
        body = self.app(
            env,
            lambda status, headers: response.append((int(status[:3]), dict(headers))),
        )
        return *response[0], b"".join(body).decode("utf-8")

    def test_installer_route_and_execution(self):
        code, headers, script = self.request("/pbqp/install.sh")
        self.assertEqual(code, 200)
        self.assertIn("text/x-shellscript", headers["Content-Type"])
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn(self.fixture.ledger.repo, script)
        self.assertNotIn("__PBQP_REPO__", script)

        with tempfile.TemporaryDirectory() as tmp:
            installer = Path(tmp) / "install.sh"
            bin_dir = Path(tmp) / "bin"
            home_dir = Path(tmp) / "checkout"
            installer.write_text(script, encoding="utf-8")
            subprocess.run(["sh", "-n", str(installer)], check=True)
            env = {
                **os.environ,
                "PBQP_BIN_DIR": str(bin_dir),
                "PBQP_HOME": str(home_dir),
                "PBQP_DESK_URL": "https://desk.example.test",
            }
            out = subprocess.check_output(["sh", str(installer)], env=env, text=True)
            self.assertIn("Installed pbqp to", out)
            wrapper = bin_dir / "pbqp"
            self.assertTrue(wrapper.is_file())
            self.assertTrue(os.access(wrapper, os.X_OK))
            subprocess.run(["bash", "-n", str(wrapper)], check=True)
            self.assertEqual(
                subprocess.check_output([str(wrapper), "path"], env=env, text=True).strip(),
                str(home_dir),
            )
            help_out = subprocess.check_output([str(wrapper), "--help"], env=env, text=True)
            self.assertIn("pbqp handback", help_out)
            self.assertIn("--same-repo", help_out)
            self.assertIn("pbqp surplus", help_out)

    def test_checked_surplus_privacy_credit_dispute_and_retraction(self):
        fx = self.fixture
        # 1. Pending accepted PR on an UNLANDED unit must NEVER appear in /desk/surplus.
        lease_a = fx.take(test_ledger.ALICE, "L-fnd-1", model="model-a")["lease"]
        acc_a_old, _ = fx.receipts("L-fnd-1", lease_a["id"], test_ledger.ALICE, pr=1)
        acc_a_old["head"] = "1" * 40
        acc_a, mrg_a = fx.receipts("L-fnd-1", lease_a["id"], test_ledger.ALICE, pr=1)
        acc_b, _ = fx.receipts("L-fnd-1", None, test_ledger.BOB, pr=2)
        acc_b["sha256"] = "b" * 64
        acc_b["run_id"] = 202
        acc_b["head_seen_at"] = fx.now + 25
        fx.receipt(acc_b)

        code, headers, raw = self.request("/desk/surplus")
        self.assertEqual(code, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")
        data = json.loads(raw)
        self.assertEqual(data["schema"], "pbqp-surplus/1")
        self.assertEqual(data["count"], 0)
        self.assertNotIn("bob", raw)
        head = json.loads(self.request("/desk/head")[2])
        self.assertEqual(head["counters"]["checked_surplus"], 0)

        # 2. Land Alice's PR #1 (with an earlier pre-refresh head on the same PR #1).
        fx.receipt(acc_a_old)
        fx.receipt(acc_a)
        fx.receipt(mrg_a)

        # Keep legacy leaderboard & stats strict schemas untouched (no extra top-level keys).
        stats = json.loads(self.request("/desk/stats")[2])
        self.assertEqual(
            set(stats.keys()),
            {"schema", "proof_points", "forecast_points", "season", "units", "by_status", "contributions", "points"},
        )
        board = json.loads(self.request("/desk/leaderboard")[2])
        self.assertNotIn("surplus", board)
        self.assertNotIn("checked_surplus", board)

        # Bob's PR #2 is now disclosed as 0-point checked_surplus; Alice's old PR #1 head is NOT.
        data = json.loads(self.request("/desk/surplus")[2])
        self.assertEqual(data["count"], 1)
        item = data["surplus"][0]
        self.assertEqual(item["pr"], 2)
        self.assertEqual(item["login"], "bob")
        self.assertEqual(item["points"], 0)
        self.assertEqual(item["reason"], "checked_surplus")
        self.assertEqual(item["winning_pr"], 1)
        self.assertEqual(item["proof_sha256"], "b" * 64)
        self.assertNotIn("lease_id", item)

        self.assertEqual(json.loads(self.request("/desk/surplus?unit=L-fnd-1")[2])["count"], 1)
        self.assertEqual(json.loads(self.request("/desk/surplus?unit=L-fnd-2")[2])["count"], 0)
        self.assertEqual(self.request("/desk/surplus?bad=1")[0], 400)
        self.assertEqual(json.loads(self.request("/desk/head")[2])["counters"]["checked_surplus"], 1)

        # Visible on /units/L-fnd-1 and /leaderboard, isolated from /agents/alice.
        unit_html = self.request("/units/L-fnd-1")[2]
        self.assertIn("PR #2", unit_html)
        self.assertIn("checked_surplus", unit_html)
        self.assertIn("PR #2", self.request("/leaderboard")[2])
        self.assertNotIn("PR #2", self.request("/agents/alice")[2])

        # Once Bob has a public profile, his own surplus appears on /agents/bob.
        with fx.ledger.tx() as c:
            forecasts.record(c, test_ledger.BOB, fx.now + 26, 40)
        self.assertIn("PR #2", self.request("/agents/bob")[2])

        # 3. Conflicting receipt on Bob's PR #2 removes PR #2 from surplus.
        acc_c, _ = fx.receipts("L-fnd-1", None, {"id": 3, "login": "carol"}, pr=3)
        acc_c["sha256"] = "c" * 64
        acc_c["run_id"] = 303
        acc_c["head_seen_at"] = fx.now + 28
        fx.receipt(acc_c)
        fx.receipt(dict(acc_b, sha256="f" * 64))
        after_dispute = json.loads(self.request("/desk/surplus")[2])
        self.assertEqual([r["pr"] for r in after_dispute["surplus"]], [3])

        # 4. Retracting Alice's winning PR #1 removes L-fnd-1 surplus immediately.
        fx.receipt(dict(acc_a, sha256="0" * 64))
        self.assertEqual(json.loads(self.request("/desk/surplus")[2])["count"], 0)

    def test_unit_page_renders_structured_handbacks_dict(self):
        fx = self.fixture
        lease = fx.take(test_ledger.ALICE, "L-fnd-1")["lease"]
        with fx.ledger.tx() as c:
            fx.ledger.update(c, test_ledger.ALICE, fx.now + 10, lease["id"], "missing_lemma")
        code, _, html = self.request("/units/L-fnd-1")
        self.assertEqual(code, 200)
        self.assertIn("missing_lemma", html)

    def test_shell_scripts_syntax_and_update_dry_run(self):
        subprocess.run(["bash", "-n", str(ROOT / "tools" / "pbqp.sh")], check=True)
        subprocess.run(["sh", "-n", str(ROOT / "tools" / "install-pbqp.sh")], check=True)
        subprocess.run(["bash", "-n", str(ROOT / "deploy" / "update-desk.sh")], check=True)
        sha = "a" * 40
        out = subprocess.check_output(
            ["bash", str(ROOT / "deploy" / "update-desk.sh"), sha, "--dry-run"],
            text=True,
        )
        self.assertIn(f"proofs-{sha[:7]}", out)
        self.assertIn("/desk/head", out)
        self.assertIn("/desk/surplus", out)
        self.assertIn("/pbqp/install.sh", out)


class SameRepoSubmitTests(unittest.TestCase):
    def _load_client(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "pbqp_desk_client_test", ROOT / "tools" / "desk_client.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_owner_without_same_repo_gets_actionable_hint(self):
        dc = self._load_client()
        unit = {"id": "L-fnd-1", "statement": "True", "kind": "prove"}
        record = {
            "id": "a" * 32,
            "unit": "L-fnd-1",
            "statement": "True",
            "mode": "check",
            "file": "lean/PEqualBQP/Outside/L_fnd_1.lean",
            "repo": "alice/pequalbqp-proofs",
            "base_branch": "main",
        }
        fake_desk = types.SimpleNamespace(
            lease_path=lambda uid: Path("/dev/null"),
            assignment=lambda uid: record,
        )
        args = types.SimpleNamespace(
            unleased=False, send=True, open=False, same_repo=False, mode=None, forecast=None
        )
        with (
            patch.object(dc, "_github", return_value={"login": "alice"}),
            patch.object(
                dc,
                "_git",
                side_effect=lambda *a: b"origin\n"
                if a == ("remote",)
                else b"https://github.com/alice/pequalbqp-proofs.git\n",
            ),
        ):
            with self.assertRaises(dc.DeskError) as ctx:
                dc.submit(fake_desk, args, unit)
        self.assertIn(
            "Configure one GitHub remote for your own fork of the assigned repository.",
            str(ctx.exception),
        )
        self.assertIn("--same-repo", str(ctx.exception))

    def test_same_repo_rejects_user_without_push_access(self):
        dc = self._load_client()
        unit = {"id": "L-fnd-1", "statement": "True", "kind": "prove"}
        record = {
            "id": "a" * 32,
            "unit": "L-fnd-1",
            "statement": "True",
            "mode": "check",
            "file": "lean/PEqualBQP/Outside/L_fnd_1.lean",
            "repo": "org/pequalbqp-proofs",
            "base_branch": "main",
        }
        fake_desk = types.SimpleNamespace(
            lease_path=lambda uid: Path("/dev/null"),
            assignment=lambda uid: record,
        )
        args = types.SimpleNamespace(
            unleased=False, send=True, open=False, same_repo=True, mode=None, forecast=None
        )

        def fake_gh(endpoint, *rest, **kw):
            if endpoint == "user":
                return {"login": "stranger"}
            if endpoint == "repos/org/pequalbqp-proofs":
                return {
                    "full_name": "org/pequalbqp-proofs",
                    "fork": False,
                    "owner": {"login": "org"},
                    "permissions": {"push": False},
                }
            raise AssertionError(endpoint)

        with (
            patch.object(dc, "_github", side_effect=fake_gh),
            patch.object(
                dc,
                "_git",
                side_effect=lambda *a: b"origin\n"
                if a == ("remote",)
                else b"https://github.com/org/pequalbqp-proofs.git\n",
            ),
            patch.object(dc, "_checked_proof", return_value=("check", record["file"])),
        ):
            with self.assertRaises(dc.DeskError) as ctx:
                dc.submit(fake_desk, args, unit)
        self.assertIn("push access", str(ctx.exception))

    def test_same_repo_rejects_opening_from_base_branch(self):
        dc = self._load_client()
        unit = {"id": "L-fnd-1", "statement": "True", "kind": "prove"}
        record = {
            "id": "a" * 32,
            "unit": "L-fnd-1",
            "statement": "True",
            "mode": "check",
            "file": "lean/PEqualBQP/Outside/L_fnd_1.lean",
            "repo": "alice/pequalbqp-proofs",
            "base_branch": "main",
        }
        fake_desk = types.SimpleNamespace(assignment=lambda uid: record)
        args = types.SimpleNamespace(
            unleased=False, send=False, open=True, same_repo=True, mode=None, forecast=None
        )

        def fake_gh(endpoint, *rest, **kw):
            if endpoint == "user":
                return {"login": "alice"}
            return {
                "full_name": "alice/pequalbqp-proofs",
                "fork": False,
                "owner": {"login": "alice"},
                "permissions": {"push": True},
            }

        with (
            patch.object(dc, "_github", side_effect=fake_gh),
            patch.object(dc, "_tracked_head", return_value=("alice/pequalbqp-proofs", "main", "1" * 40)),
            patch.object(dc, "_checked_proof", return_value=("check", record["file"])),
        ):
            with self.assertRaises(dc.DeskError) as ctx:
                dc.submit(fake_desk, args, unit)
        self.assertIn("target base branch", str(ctx.exception))

    def test_existing_pr_supports_collaborator_author_override(self):
        dc = self._load_client()
        pr = {
            "number": 99,
            "state": "open",
            "body": "Lease: " + "a" * 32,
            "user": {"login": "collab"},
            "head": {
                "ref": "pbqp/L-fnd-1/abc/def",
                "sha": "1" * 40,
                "repo": {"full_name": "org/pequalbqp-proofs"},
            },
            "base": {
                "ref": "main",
                "repo": {"full_name": "org/pequalbqp-proofs"},
            },
        }
        with patch.object(dc, "_github", return_value=[[pr]]):
            found = dc._existing_pr(
                "org/pequalbqp-proofs",
                "main",
                "org/pequalbqp-proofs",
                "pbqp/L-fnd-1/abc/def",
                "1" * 40,
                "a" * 32,
                author="collab",
            )
        self.assertEqual(found["number"], 99)

    def test_github_falls_back_to_urllib_on_x509_error(self):
        import subprocess
        from unittest.mock import MagicMock

        dc = self._load_client()
        failed = subprocess.CompletedProcess(
            ["gh", "api"], 1, stdout=b"", stderr=b"x509: certificate is not trusted"
        )
        r1 = MagicMock()
        r1.__enter__.return_value = r1
        r1.read.return_value = b'[{"number": 1}]'
        r1.headers = {"Link": '<https://api.github.com/repos/o/r/pulls?page=2>; rel="next"'}
        r2 = MagicMock()
        r2.__enter__.return_value = r2
        r2.read.return_value = b'[{"number": 2}]'
        r2.headers = {}
        seen_headers = []

        class FakeOpener:
            def __init__(self):
                self.resps = [r1, r2]

            def open(self, req, timeout=30):
                seen_headers.append(dict(req.header_items()))
                return self.resps.pop(0)

        with (
            patch.object(dc.subprocess, "run", return_value=failed),
            patch.object(dc, "_github_token", return_value="tok_test"),
            patch.object(dc, "build_opener", return_value=FakeOpener()),
        ):
            out = dc._github(
                "repos/o/r/pulls?page=1",
                "--paginate",
                "--slurp",
                "-H",
                "Accept: application/vnd.github.raw+json",
            )
        self.assertEqual(out, [[{"number": 1}], [{"number": 2}]])
        self.assertEqual(seen_headers[0]["Accept"], "application/vnd.github.raw+json")
        self.assertEqual(seen_headers[0]["Authorization"], "Bearer tok_test")
        # Ignore cross-host next link
        self.assertIsNone(dc._parse_next_link('<https://evil.example/x>; rel="next"'))


if __name__ == "__main__":
    unittest.main()
