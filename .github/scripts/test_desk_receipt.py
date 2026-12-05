"""Offline contract tests: local Git objects, loopback HTTP, and workflow trust boundaries."""
from contextlib import chdir, contextmanager, redirect_stderr, redirect_stdout
import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import threading
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("desk_receipt", HERE / "desk_receipt.py")
desk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desk)
WF = (HERE.parent / "workflows/authoritative.yml").read_text()
PROOF = "lean/PEqualBQP/Outside/R_fnd_2_1.lean"
LEASE = "a1" * 16
ENV = dict(GITHUB_RUN_ID="91", UNIT="L-fnd-2", PROOF_PATH=PROOF, PROOF_SHA256="d" * 64, STATEMENT_SHA256="e" * 64)
COMMON = dict(repo="fixture/proofs", pr=17, head="b" * 40, actor_id=42, login="proof-author", run_id=91)


def event(action="opened"):
    return dict(action=action, repository=dict(default_branch="main", full_name=COMMON["repo"]), number=17,
                sender=dict(id=93, login="maintainer"), pull_request=dict(base=dict(ref="main", sha="a" * 40),
                head=dict(sha=COMMON["head"]), user=dict(id=42, login="proof-author"), merged=action == "closed",
                merge_commit_sha="c" * 40, created_at="2026-01-01T00:00:01Z", merged_at="2026-01-02T00:00:02Z",
                updated_at="2026-01-01T00:12:30Z", body=f"unit=untrusted\r\nLease: {LEASE}\r\n$(never-run)"))


def job(name):
    return re.search(rf"^  {name}:\n(.*?)(?=^  [\w-]+:|\Z)", WF, re.M | re.S)[1]


class Receipt(unittest.TestCase):
    def test_accepted_exact_intake_and_author_not_sender(self):
        self.assertEqual(desk.receipt("accepted", event(), ENV), dict(COMMON, kind="accepted", base="a" * 40,
                         unit="L-fnd-2", path=PROOF, sha256="d" * 64, statement_sha256="e" * 64, head_seen_at=1767226350))
        with self.assertRaises(ValueError):
            desk.receipt("accepted", event(), dict(ENV, PROOF_SHA256=""))

    def test_wrong_event_is_not_signed(self):
        unmerged = event("closed")
        unmerged["pull_request"]["merged"] = False
        other = event("closed")
        other["pull_request"]["base"]["ref"] = "not-main"
        for kind, e in [("merged", event()), ("accepted", event("closed")), ("merged", unmerged), ("merged", other)]:
            with self.subTest(kind=kind, event=e), self.assertRaises(ValueError):
                desk.receipt(kind, e, ENV)

    def test_merged_observation_and_strict_lease_line(self):
        evidence = dict(path=PROOF, sha256="f" * 64, base="1" * 40)
        e = event("closed")
        with patch.object(desk, "merged_proof", return_value=evidence) as inspect:
            expected = dict(COMMON, **evidence, kind="merged", merge_sha="c" * 40, opened_at=1767225601,
                            merged_at=1767312002, lease_id=LEASE)
            self.assertEqual(desk.receipt("merged", e, ENV), expected)
            inspect.assert_called_once_with("c" * 40)
            for body in (None, "", f"> Lease: {LEASE}", f"Lease: {LEASE.upper()}", f"Lease: {LEASE} ",
                         f"Lease: {LEASE}\nLease: {LEASE}", f"Lease: {LEASE}\nLease: {'0' * 32}", f"x Lease: {LEASE}"):
                e["pull_request"]["body"] = body
                with self.subTest(body=body):
                    self.assertIsNone(desk.receipt("merged", e, ENV)["lease_id"])

    def test_merge_reads_first_parent_and_actual_regular_blob(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            def git(*args):
                return subprocess.check_output(["git", *args], text=True).strip()
            def commit(*parents):
                git("add", "-A")
                return git("commit-tree", git("write-tree"), "-m", "test", *(x for p in parents for x in ("-p", p)))
            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            first = commit()
            path = Path(PROOF)
            path.parent.mkdir(parents=True)
            path.write_bytes(b"PR head bytes")
            head = commit(first)
            landed = b"actual merge bytes \xce\xbb\r\n"
            path.write_bytes(landed)
            merge = commit(first, head)
            path.write_bytes(b"untrusted working tree")
            self.assertEqual(desk.merged_proof(merge), dict(base=first, path=PROOF, sha256=hashlib.sha256(landed).hexdigest()))
            Path("maintenance").touch()
            self.assertIsNone(desk.merged_proof(commit(first)))
            Path("maintenance").unlink()
            path.unlink()
            path.symlink_to("untrusted")
            self.assertIsNone(desk.merged_proof(commit(first)))


@contextmanager
def stub(responses):
    # Only the test replaces TLS with HTTP; no production flag permits plaintext.
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
            status = responses[len(seen) - 1]
            if status is None:  # Connection lost after the Desk received the request.
                return
            self.send_response_only(status)
            if status == 307:
                self.send_header("Location", "/must-not-follow")
            self.end_headers()
        def log_message(self, *args):
            pass
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=0.01), daemon=True)
        thread.start()
        try:
            with patch.object(desk.http.client, "HTTPSConnection", http.client.HTTPConnection), patch.object(desk.time, "sleep"):
                yield f"https://127.0.0.1:{server.server_port}/prefix/", seen
        finally:
            server.shutdown()
            thread.join()


class Delivery(unittest.TestCase):
    def test_retry_and_verify_signature_over_each_exact_post(self):
        payload = desk.receipt("accepted", event(), ENV)
        key = "stub-only-secret"
        logs = io.StringIO()
        with stub([None, 503, 202]) as (url, seen), redirect_stdout(logs), redirect_stderr(logs), \
                patch.object(desk.time, "time", side_effect=[1000, 1001, 1003]):
            desk.deliver(url, key, payload)
        self.assertEqual(len(seen), 3)
        for (path, headers, body), t in zip(seen, ["1000", "1001", "1003"]):
            self.assertEqual((path, headers["Content-Type"], json.loads(body)), ("/prefix/desk/receipts", "application/json", payload))
            self.assertEqual(body, seen[0][2])
            signature = hmac.new(key.encode(), t.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
            self.assertEqual((headers["X-PBQP-Timestamp"], headers["X-PBQP-Signature"]), (t, "sha256=" + signature))
            self.assertNotIn(signature, logs.getvalue())
            self.assertNotIn(key.encode(), body)
        self.assertNotIn(key, logs.getvalue())

    def test_no_redirect_no_silent_failure(self):
        for statuses in ([307], [401], [429, 429, 429]):
            with self.subTest(statuses=statuses), stub(statuses) as (url, seen), self.assertRaisesRegex(RuntimeError, str(statuses[-1])):
                desk.deliver(url, "stub", {})
            self.assertEqual(len(seen), len(statuses))

    def test_disabled_and_invalid_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            desk.main()  # No URL: doesn't even need the key, args, event file, or network.
        for url, key in [("http://127.0.0.1", "stub"), ("https://desk.invalid", ""), ("https://me@desk.invalid", "stub")]:
            with self.subTest(url=url), patch.object(desk.http.client, "HTTPSConnection") as transport, self.assertRaises(ValueError):
                desk.deliver(url, key, {})
            transport.assert_not_called()


class Workflow(unittest.TestCase):
    def test_gates_secret_scope_and_baseline(self):
        self.assertIn("github.event.action != 'closed'", job("pending"))
        self.assertIn("base.ref == github.event.repository.default_branch", job("pending"))
        self.assertIn("needs: pending", job("judge"))
        self.assertIn("needs.pending.result == 'success'", job("report"))
        self.assertIn("needs: [judge, report]", job("desk-accepted"))
        for dep in ("judge", "report"):
            for check in ("result == 'success'", "outputs.accepted == 'true'"):
                self.assertIn(f"needs.{dep}.{check}", job("desk-accepted"))
        self.assertIn("github.event.action == 'closed' && github.event.pull_request.merged", job("desk-merged"))
        self.assertIn("base.ref == github.event.repository.default_branch", job("desk-merged"))
        self.assertIn('git show "$GITHUB_WORKFLOW_SHA:.github/scripts/desk_receipt.py"', job("desk-merged"))
        self.assertNotIn("actions/checkout", job("desk-merged"))
        self.assertEqual(re.findall(r"^\s*ref: (.+)$", WF, re.M), ["${{ github.event.pull_request.base.sha }}"] * 2)
        self.assertEqual(WF.count("secrets.PBQP_DESK_RECEIPT_KEY"), 2)
        for name in ("desk-accepted", "desk-merged"):
            self.assertIn("vars.PBQP_DESK_URL != ''", job(name))
            signing = job(name).split("- name: Deliver ")[1]
            self.assertIn("${{ secrets.PBQP_DESK_RECEIPT_KEY }}", signing)
            self.assertNotIn("GITHUB_OUTPUT", signing)
        self.assertNotIn("github.event.pull_request.body", WF)

    def test_prepare_exports_intake_bytes_not_logs_only_when_enabled(self):
        prepare = job("judge").split("id: prepare\n")[1].split("      - name:")[0]
        script = textwrap.dedent(prepare.split("run: |\n")[1])
        intake = '''python3() { cp "$RUNNER_TEMP/input.json" "$RUNNER_TEMP/statement" "$RUNNER_TEMP/intake/";
                              printf 'unit=forged\\nsha256=forged\\n'; }\n'''
        statement = "∀ x, x = x\r\n-- no trailing newline".encode()
        for enabled in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "statement").write_bytes(statement)
                meta = dict(unit=ENV["UNIT"], path=PROOF, sha256=ENV["PROOF_SHA256"])
                (root / "input.json").write_text(json.dumps(meta))
                output = root / "outputs"
                env = dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT=str(output), DESK_ENABLED=str(enabled).lower())
                subprocess.run(["bash", "-e", "-c", intake + script], env=env, check=True, capture_output=True)
                actual = dict(line.split("=", 1) for line in output.read_text().splitlines())
                expected = dict(code="0")
                if enabled:
                    expected.update(meta, statement_sha256=hashlib.sha256(statement).hexdigest())
                self.assertEqual(actual, expected)

    def test_run_real_report_step_stale_or_failed_post_is_not_acceptance(self):
        script = textwrap.dedent(job("report").split("run: |\n")[1])
        gh = 'gh() { if [[ $2 == */pulls/* ]]; then printf "%s" "$LIVE"; else return "$POST_EXIT"; fi; }\n'
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "outputs"
            for head, base, post, result in [("h", "b", 0, True), ("old", "b", 0, False), ("h", "old", 0, False), ("h", "b", 1, False)]:
                live = dict(head=dict(sha=head), base=dict(sha=base, ref="main"), state="open")
                output.write_text("")
                env = dict(os.environ, LIVE=json.dumps(live), PR="17", TARGET="main", HEAD="h", BASE="b", RESULT="success",
                           ACCEPTED="true", REJECTED="false", POST_EXIT=str(post), GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=os.devnull)
                subprocess.run(["bash", "-e", "-c", gh + script], env=env, check=False)
                self.assertEqual(output.read_text(), "accepted=true\n" if result else "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
