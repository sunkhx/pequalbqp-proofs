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
        with patch.object(desk, 'verify_intake', return_value=None):
            self.assertEqual(desk.receipt("accepted", event(), ENV), dict(COMMON, kind="accepted", base="a" * 40,
                             unit="L-fnd-2", path=PROOF, sha256="d" * 64, statement_sha256="e" * 64, head_seen_at=1767226350))
        with self.assertRaises(ValueError):
            desk.receipt("accepted", event(), dict(ENV, PROOF_SHA256=""))

    def test_seen_uses_the_immutable_event_on_delayed_delivery(self):
        for action, timestamp in [('opened', 1767225601), ('synchronize', 1767226350)]:
            self.assertEqual(desk.receipt('seen', event(action), ENV), dict(COMMON, kind='seen', seen_at=timestamp,
                             submission=dict(base='a'*40, lease_id=LEASE, opened_at=1767225601)))
        for action in ('edited', 'reopened', 'ready_for_review', 'closed'):
            with self.subTest(action=action), self.assertRaises(ValueError):
                desk.receipt('seen', event(action), ENV)

    def test_only_unmerged_close_releases_early(self):
        e = event('closed')
        with self.assertRaises(ValueError):
            desk.receipt('closed', e, ENV)
        e['pull_request'].update(merged=False, closed_at='2026-01-02T00:00:02Z')
        self.assertEqual(desk.receipt('closed', e, ENV), dict(COMMON, kind='closed', closed_at=1767312002))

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
            inspect.assert_called_once_with("c" * 40, COMMON['head'])
            for body in (None, "", f"> Lease: {LEASE}", f"Lease: {LEASE.upper()}", f"Lease: {LEASE} ",
                         f"Lease: {LEASE}\nLease: {LEASE}", f"Lease: {LEASE}\nLease: {'0' * 32}", f"x Lease: {LEASE}"):
                e["pull_request"]["body"] = body
                with self.subTest(body=body):
                    self.assertIsNone(desk.receipt("merged", e, ENV)["lease_id"])


class GitEvidence(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'commit.gpgsign', 'false')
        self.path = Path(PROOF)
        self.path.parent.mkdir(parents=True)
        self.base = self.commit('base')
        self.path.write_bytes(b'draft')
        self.first = self.commit('draft', self.base)
        self.path.write_bytes(b'polished draft')
        self.middle = self.commit('polish', self.first)
        self.final = b'final proof \xce\xbb\r\n'
        self.path.write_bytes(self.final)
        self.head = self.commit('final', self.middle)
        self.digest = hashlib.sha256(self.final).hexdigest()

    def git(self, *args):
        return subprocess.check_output(['git', *args], text=True).strip()

    def commit(self, message, *parents, copy=None):
        self.git('add', '-A')
        tree = self.git('rev-parse', copy + '^{tree}') if copy else self.git('write-tree')
        return self.git('commit-tree', tree, '-m', message, *(arg for p in parents for arg in ('-p', p)))

    def test_verified_answer_header_must_come_from_the_immutable_head(self):
        data = b'-- PBQP found 2\r\n-- fixture\r\n'
        self.path.write_bytes(data)
        head = self.commit('typed claim', self.base)
        self.path.write_bytes(b'-- PBQP found 3\n')
        opened = event()
        opened['pull_request']['head']['sha'] = head
        opened['pull_request']['base']['sha'] = self.base
        answer = dict(claim='found 2', goal_sha256='9' * 64)
        env = dict(ENV, ANSWER_JSON=json.dumps(answer), PROOF_SHA256=hashlib.sha256(data).hexdigest())
        self.assertEqual(desk.receipt('accepted', opened, env)['answer'], answer)
        with self.assertRaisesRegex(ValueError, 'header'):
            desk.receipt('accepted', opened, dict(env, ANSWER_JSON=json.dumps(dict(answer, claim='found 3'))))

    def test_rebase_squash_merge_receipts_bind_the_same_original_range(self):
        opened = event()
        pr = opened['pull_request']
        pr['base']['sha'], pr['head']['sha'] = self.base, self.head
        accepted = desk.receipt('accepted', opened, dict(ENV, PROOF_SHA256=self.digest))
        rewritten = self.base
        for original in (self.first, self.middle, self.head):
            rewritten = self.commit('GitHub rebase', rewritten, copy=original)
        self.assertNotEqual(rewritten, self.head)
        squash = self.commit('squash', self.base)
        merge = self.commit('merge', self.base, self.head)
        self.path.write_bytes(b'never read the worktree')
        for landed in (rewritten, squash, merge, self.head):
            with self.subTest(landed=landed):
                closed = dict(opened, action='closed', pull_request=dict(pr, merged=True, merge_commit_sha=landed,
                                                                         base=dict(ref='main', sha=landed)))
                receipt = desk.receipt('merged', closed, ENV)
                for key in ('head', 'base', 'path', 'sha256', 'actor_id'):
                    self.assertEqual(receipt[key], accepted[key])
                self.assertEqual(receipt['merge_sha'], landed)

    def test_workflow_fetches_full_rebase_range_and_only_shallow_maintenance(self):
        sender_path = Path('.github/scripts/desk_receipt.py')
        sender_path.parent.mkdir(parents=True)
        sender_path.write_bytes((HERE / 'desk_receipt.py').read_bytes())
        workflow_sha = self.commit('trusted sender', self.base)
        maintenance = self.commit('maintenance', self.base)
        rebased = self.base
        for original in (self.first, self.middle, self.head):
            rebased = self.commit('rewritten', rebased, copy=original)
        for name, sha in [('workflow', workflow_sha), ('head', self.head), ('landed', rebased), ('other', maintenance)]:
            self.git('update-ref', 'refs/heads/' + name, sha)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.git('clone', '--quiet', '--bare', '.', str(root / 'fixture.git'))
            fetch_job = job('desk-merged').split('run: |\n', 1)[1].split('      - name:', 1)[0]
            for index, (tip, count) in enumerate([(rebased, '3'), (maintenance, '')]):
                runner = root / str(index)
                runner.mkdir()
                env = dict(os.environ, GITHUB_SERVER_URL=root.as_uri(), GITHUB_REPOSITORY='fixture',
                           RUNNER_TEMP=str(runner), GITHUB_WORKFLOW_SHA=workflow_sha,
                           HEAD=self.head, MERGE_SHA=tip, PR_COMMITS=count)
                subprocess.run(['bash', '-e', '-c', textwrap.dedent(fetch_job)], check=True, cwd=runner,
                               env=env, capture_output=True)
                with chdir(runner):
                    self.assertFalse(Path(PROOF).exists())
                    self.assertEqual(Path('desk_receipt.py').read_bytes(), (HERE / 'desk_receipt.py').read_bytes())
                    result = desk.merged_proof(tip, self.head)
                    if tip == rebased:
                        self.assertEqual(result, dict(base=self.base, path=PROOF, sha256=self.digest))
                    else:
                        self.assertIsNone(result)
                        self.assertNotEqual(subprocess.run(['git', 'cat-file', '-e', self.head], capture_output=True).returncode, 0)

    def test_same_final_blob_is_insufficient_evidence(self):
        first = self.commit('rewritten', self.base, copy=self.first)
        other_base = self.commit('different base identity', copy=self.base)
        Path('maintenance').touch()
        extra = self.commit('unrelated file during rebase', first, copy=None)
        cases = [self.commit('skipped middle', first, copy=self.head),
                 self.commit('concealed change', extra, copy=self.head),
                 self.commit('wrong merge parent', self.base, self.middle, copy=self.head),
                 self.commit('octopus', self.base, self.head, self.middle, copy=self.head),
                 self.commit('extra final path', self.base)]
        for parents in [(other_base,), (other_base, self.head)]:
            landed = self.commit('different actual base', *parents, copy=self.head)
            self.assertEqual(desk.merged_proof(landed, self.head)['base'], other_base)
        for parents in [(self.base,), (self.base, self.head), (self.middle,)]:
            landed = self.commit('edited final proof', *parents, copy=self.first)
            self.assertEqual(desk.merged_proof(landed, self.head),
                             dict(base=self.base, path=PROOF, sha256=hashlib.sha256(b'draft').hexdigest()))
        for landed in cases:
            with self.subTest(landed=landed):
                self.assertIsNone(desk.merged_proof(landed, self.head))

    def test_pending_requires_lease_and_immutable_single_regular_direct_addition(self):
        e = event('synchronize')
        pr = e['pull_request']
        pr['base']['sha'] = self.base
        direct = self.path.with_name('L_fnd_2.lean')
        self.path.rename(direct)
        direct_head = self.commit('direct', self.base)
        direct.write_bytes(b'untrusted local change')
        pr['head']['sha'] = direct_head
        env = dict(ENV, SEEN_OBJECTS='true')
        self.assertEqual(desk.receipt('seen', e, env)['pending'],
                         dict(path=str(direct), lease_id=LEASE, opened_at=1767225601))
        self.assertNotIn('pending', desk.receipt('seen', e, ENV))
        for body in [None, f'Lease: {LEASE}\nLease: {LEASE}', f'> Lease: {LEASE}']:
            pr['body'] = body
            self.assertNotIn('pending', desk.receipt('seen', e, env))
        pr['body'] = 'Lease: ' + LEASE
        Path('maintenance').touch()
        extra = self.commit('maintenance', self.base)
        Path('maintenance').unlink()
        direct.chmod(0o755)
        executable = self.commit('executable', self.base)
        direct.unlink()
        direct.symlink_to('target')
        symlink = self.commit('link', self.base)
        for head in (self.head, extra, executable, symlink):
            pr['head']['sha'] = head
            self.assertNotIn('pending', desk.receipt('seen', e, env))

    def test_unsupported_intake_is_blocked_before_signing(self):
        proof = dict(path=PROOF, sha256=self.digest)
        for base, head, meta in [(self.first, self.head, proof), (self.base, self.head, dict(proof, path=PROOF + 'x')),
                                 (self.base, self.head, dict(proof, sha256='0' * 64))]:
            with self.subTest(meta=meta, base=base), self.assertRaises(ValueError):
                desk.verify_intake(base, head, meta)
        Path('maintenance').touch()
        extra = self.commit('intermediate unrelated edit', self.first)
        unsupported = [self.commit('restore original tree', extra, copy=self.head),
                       self.commit('empty edit', self.head), self.commit('nonlinear', self.first, self.middle)]
        Path('maintenance').unlink()
        self.path.chmod(0o755)
        unsupported.append(self.commit('executable', self.base))
        self.path.unlink()
        self.path.symlink_to('untrusted')
        unsupported.append(self.commit('symlink', self.base))
        self.path.unlink()
        self.path.write_bytes(b'x' * (512 * 1024 + 1))
        unsupported.append(self.commit('oversize', self.base))
        for head in unsupported:
            with self.subTest(head=head), self.assertRaises(ValueError):
                desk.verify_intake(self.base, head, proof)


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
            status, data = status if isinstance(status, tuple) else (status, b'')
            self.send_response_only(status)
            if status == 307:
                self.send_header("Location", "/must-not-follow")
            self.end_headers()
            self.wfile.write(data)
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
        payload = desk.receipt('seen', event(), ENV)
        key = "stub-only-secret"
        logs = io.StringIO()
        with stub([None, 503, (200, b'{"state":"witnessed"}')]) as (url, seen), redirect_stdout(logs), redirect_stderr(logs), \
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

    def test_normalize_root_and_replay_acceptance_after_lost_ack(self):
        payload = dict(COMMON, kind='accepted')
        for suffix in ('', 'desk', 'desk/'):
            with self.subTest(suffix=suffix), stub([None, (200, b'{"state":"awaiting_merge"}')]) as (url, posts):
                desk.deliver(url + suffix, 'stub', payload)
                self.assertEqual([post[0] for post in posts], ['/prefix/desk/receipts'] * 2)
                self.assertEqual(posts[0][2], posts[1][2])
        for reply in [202, 204, (200, b''), (200, b'{"state":"conflict"}'), (200, b'{"state":"witnessed"}')]:
            with self.subTest(reply=reply), stub([reply]) as (url, _), self.assertRaises(RuntimeError):
                desk.deliver(url, 'stub', payload)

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
        self.assertIn('needs: [pending, judge, desk-accepted]', job('report'))
        self.assertIn('DELIVERY: ${{ needs.desk-accepted.result }}', job('report'))
        self.assertNotIn('GITHUB_OUTPUT', job('report'))
        self.assertIn('needs: judge', job('desk-accepted'))
        self.assertIn("needs.judge.result == 'success' && needs.judge.outputs.accepted == 'true'", job('desk-accepted'))
        self.assertNotIn('needs:', job('desk-observation'))
        self.assertIn("github.event.action == 'closed' && !github.event.pull_request.merged", job('desk-observation'))
        self.assertIn("github.event.action == 'closed' && github.event.pull_request.merged", job("desk-merged"))
        self.assertIn("base.ref == github.event.repository.default_branch", job("desk-merged"))
        self.assertIn('git show "$GITHUB_WORKFLOW_SHA:.github/scripts/desk_receipt.py"', job("desk-merged"))
        self.assertNotIn("actions/checkout", job("desk-merged"))
        self.assertEqual(re.findall(r"^\s*ref: (.+)$", WF, re.M), ["${{ github.event.pull_request.base.sha }}"] * 3)
        self.assertEqual(WF.count("secrets.PBQP_DESK_RECEIPT_KEY"), 3)
        for name in ('desk-observation', 'desk-accepted', 'desk-merged'):
            self.assertIn("vars.PBQP_DESK_URL != ''", job(name))
            signing = job(name).split("- name: Deliver ")[1]
            self.assertIn("${{ secrets.PBQP_DESK_RECEIPT_KEY }}", signing)
            self.assertNotIn("GITHUB_OUTPUT", signing)
            self.assertNotIn('GH_TOKEN', signing)
            self.assertNotIn('actions/checkout', signing)
        self.assertNotIn('${{ github.event.pull_request.body', WF)
        self.assertNotIn('concurrency:', WF.split('jobs:')[0])
        self.assertEqual(WF.count('cancel-in-progress:'), 1)
        self.assertIn('group: proof-judge-${{ github.event.pull_request.number }}-${{ github.event.pull_request.base.sha }}-${{ github.event.pull_request.head.sha }}', job('judge'))

    def test_prepare_exports_intake_bytes_with_or_without_desk(self):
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
                expected = dict(meta, code="0", statement_sha256=hashlib.sha256(statement).hexdigest())
                self.assertEqual(actual, expected)

    def test_run_pending_and_report_after_new_head_base_or_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('pending', 'report'):
                for head, base, state in [('newer', 'b', 'open'), ('h', 'newer', 'open'), ('h', 'b', 'closed')]:
                    live = dict(head=dict(sha=head), base=dict(sha=base, ref='main'), state=state)
                    result, posts = self.status_step(name, tmp, live)
                    self.assertEqual((result, posts), (0, ''))

    def status_step(self, name, tmp, live, **overrides):
        script = textwrap.dedent(job(name).split('run: |\n')[1])
        gh = '''gh() { if [[ $2 == */pulls/* ]]; then printf '%s' "$LIVE"; else
                       printf '%s\\n' "$@" >> "$POSTS"; return "$POST_EXIT"; fi; }\n'''
        posts = Path(tmp) / 'posts'
        posts.write_text('')
        env = dict(os.environ, PR='17', TARGET='main', HEAD='h', BASE='b', RESULT='success', ACCEPTED='true',
                   REJECTED='false', DESK_ENABLED='true', DELIVERY='success', POST_EXIT='0', POSTS=str(posts),
                   PROOF_PATH=PROOF, PROOF_SHA256=ENV['PROOF_SHA256'], GITHUB_REPOSITORY='Example/Proofs',
                   GITHUB_SERVER_URL='https://github.com', GITHUB_RUN_ID='541', GITHUB_RUN_ATTEMPT='2',
                   GITHUB_OUTPUT=os.devnull, GITHUB_STEP_SUMMARY=os.devnull, LIVE=json.dumps(live))
        run = subprocess.run(['bash', '-e', '-c', gh + script], env=env | overrides, capture_output=True)
        return run.returncode, posts.read_text()

    def test_report_requires_durable_acceptance_and_is_replayable(self):
        live = dict(head=dict(sha='h'), base=dict(sha='b', ref='main'), state='open')
        with tempfile.TemporaryDirectory() as tmp:
            for delivery in ('failure', 'skipped', 'cancelled', ''):
                code, posts = self.status_step('report', tmp, live, DELIVERY=delivery)
                self.assertNotEqual(code, 0)
                self.assertIn('state=error\n', posts)
            for enabled, delivery in [('false', 'skipped'), ('true', 'success')]:
                code, posts = self.status_step('report', tmp, live, DESK_ENABLED=enabled, DELIVERY=delivery)
                self.assertEqual(code, 0)
                self.assertIn('state=success\n', posts)
                ticket = '\n'.join(('example/proofs', '17', 'b', 'h', PROOF, ENV['PROOF_SHA256'], '541', '2'))
                bind = hashlib.sha256(ticket.encode()).hexdigest()[:32]
                self.assertIn(f'description=ACCEPTED · pr=#17 · a=2 · bind={bind}\n', posts)
                self.assertIn('target_url=https://github.com/Example/Proofs/actions/runs/541/attempts/2\n', posts)
            # Post or summary can fail after acceptance has already been committed by the Desk.
            self.assertNotEqual(self.status_step('report', tmp, live, POST_EXIT='1')[0], 0)
            code, posts = self.status_step('report', tmp, live, GITHUB_STEP_SUMMARY=tmp)
            self.assertNotEqual(code, 0)
            self.assertIn('state=success\n', posts)


if __name__ == "__main__":
    unittest.main(verbosity=2)
