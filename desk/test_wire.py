"""The Actions sender and Desk must agree on Git identities, clocks and wire bytes."""

from contextlib import chdir
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPConnection
import importlib.util
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.request import urlopen
from wsgiref.simple_server import make_server, WSGIRequestHandler

from desk.ledger import Ledger
from desk.server import Application

ROOT = Path(__file__).resolve().parents[1]


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


class WireTest(unittest.TestCase):
    def test_sender_to_persistent_ledger(self):
        spec = importlib.util.spec_from_file_location(
            "sender", ROOT / ".github/scripts/desk_receipt.py"
        )
        sender = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sender)
        now = int(time.time())
        stamp = datetime.fromtimestamp(now, timezone.utc).isoformat()
        units = json.loads((ROOT / "units/season-1.json").read_bytes())["units"]
        account, repo, uid = {"id": 1, "login": "fixture"}, "example/proofs", "L-deq-1"
        key = secrets.token_hex(32)
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            ledger = Ledger(
                Path(tmp) / "desk.sqlite", units, repo, clock=lambda: now - 30
            )
            with ledger.tx() as c:
                claim = ledger.next(c, account, now - 5, unit=uid)["lease"]

            def git(*args):
                return subprocess.check_output(
                    [
                        "git",
                        "-c",
                        "user.name=Fixture",
                        "-c",
                        "user.email=fixture@example.invalid",
                        *args,
                    ],
                    text=True,
                ).strip()

            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "catalog")
            base = git("rev-parse", "HEAD")
            # This test injects the successful kernel result; it tests transport, not mathematics.
            path = Path("lean/PEqualBQP/Outside/L_deq_1.lean")
            path.parent.mkdir(parents=True)
            path.write_bytes(b"-- wire fixture\n")
            git("add", str(path))
            git("commit", "-qm", "fixture proof")
            first_tree = git("rev-parse", "HEAD^{tree}")
            path.write_bytes(b"-- revised before opening the PR\n")
            git("commit", "-qam", "revise the same proof")
            head = git("rev-parse", "HEAD")
            # GitHub rebase-merge replays both trees under new commit IDs.
            first_replay = git(
                "commit-tree", first_tree, "-p", base, "-m", "replayed first"
            )
            landed = git(
                "commit-tree",
                git("rev-parse", "HEAD^{tree}"),
                "-p",
                first_replay,
                "-m",
                "replayed second",
            )
            pr = {
                "base": {"ref": "main", "sha": base},
                "head": {"sha": head},
                "user": account,
                "created_at": stamp,
                "updated_at": stamp,
                "merge_commit_sha": landed,
                "merged_at": stamp,
                "merged": True,
                "body": "Lease: " + claim["id"],
            }
            event = {
                "repository": {"full_name": repo, "default_branch": "main"},
                "number": 123,
                "pull_request": pr,
            }
            env = {
                "GITHUB_RUN_ID": "55",
                "UNIT": uid,
                "PROOF_PATH": str(path),
                "PROOF_ENVIRONMENT": ledger.environment,
                "PROOF_SHA256": sha256(path.read_bytes()).hexdigest(),
                "STATEMENT_SHA256": sha256(
                    ledger.units[uid]["statement"].encode()
                ).hexdigest(),
            }
            seen = sender.receipt(
                "seen", event | {"action": "opened"}, env | {"SEEN_OBJECTS": "true"}
            )
            accepted = sender.receipt("accepted", event | {"action": "opened"}, env)
            merged = sender.receipt(
                "merged", event | {"action": "closed"}, env | {"GITHUB_RUN_ID": "77"}
            )
            with make_server(
                "127.0.0.1",
                0,
                Application(ledger, "fixture", key.encode()),
                handler_class=Quiet,
            ) as srv:
                port = srv.server_port
                thread = threading.Thread(target=srv.serve_forever, daemon=True)
                thread.start()

                def board(endpoint="leaderboard"):
                    with urlopen(
                        f"http://127.0.0.1:{port}/desk/{endpoint}", timeout=3
                    ) as response:
                        return json.load(response)

                try:
                    # Replace TLS only on this loopback listener; production sender requires HTTPS.
                    with patch.object(
                        sender.http.client, "HTTPSConnection", HTTPConnection
                    ):
                        url = f"https://127.0.0.1:{port}/desk"
                        sender.deliver(url, key, seen)
                        self.assertEqual(
                            board("row?gap=" + uid)["status"], "pr_pending"
                        )
                        sender.deliver(url, key, merged)
                        self.assertEqual(board("row?gap=" + uid)["status"], "landed")
                        self.assertEqual(board()["contributors"], [])
                        sender.deliver(url, key, accepted)
                        sender.deliver(url, key, merged)
                        result = board()
                    self.assertEqual(result["total_points"], claim["price"])
                    (row,) = result["contributions"]
                    self.assertEqual(
                        (
                            row["base"],
                            row["proof_sha256"],
                            row["run_id"],
                            row["merge_run_id"],
                        ),
                        (base, env["PROOF_SHA256"], 55, 77),
                    )
                    self.assertNotIn(claim["id"], json.dumps(result))
                finally:
                    srv.shutdown()
                    thread.join()
