"""Offline unit and workflow-security tests for land_proof.py and land-proof.yml."""

import base64
import hashlib
import importlib.util
import os
import re
from unittest.mock import patch
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ROOT / ".github" / "scripts" / "land_proof.py"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "land-proof.yml"

_spec = importlib.util.spec_from_file_location("land_proof", SCRIPT_PATH)
land_proof = importlib.util.module_from_spec(_spec)
sys.modules["land_proof"] = land_proof
_spec.loader.exec_module(land_proof)

REPO = "xi-zhao/pequalbqp-proofs"
BASE = "b" * 40
HEAD = "a" * 40
PROOF = "lean/PEqualBQP/Outside/L_fnd_2.lean"


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.default_branch = "main"
        self.tip = BASE
        self.open_prs = [{"number": 7}]
        self.pr = {
            "number": 7,
            "state": "open",
            "draft": False,
            "changed_files": 1,
            "mergeable": True,
            "mergeable_state": "clean",
            "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}},
            "head": {"sha": HEAD},
        }
        self.raw = b'proof fixture\n'
        self.blob_sha = 'd' * 40
        self.files = [{"filename": PROOF, "status": "added", "sha": self.blob_sha}]
        self.statuses = [
            {
                "context": land_proof.CONTEXT,
                "state": "success",
                "description": "ACCEPTED · Lean kernel and source manifest verified",
                "creator": {"login": "github-actions[bot]"},
                "target_url": f"https://github.com/{REPO}/actions/runs/555",
            }
        ]
        self.run = {
            "id": 555,
            "pull_requests": [],
            "path": land_proof.WORKFLOW_PATH,
            "event": "pull_request_target",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
        }
        self.jobs = [
            {"name": "desk-observation", "status": "completed", "conclusion": "success"},
            {"name": "pending", "status": "completed", "conclusion": "success"},
            {"name": "judge", "status": "completed", "conclusion": "success"},
            {"name": "desk-accepted", "status": "completed", "conclusion": "success"},
            {"name": "report", "status": "completed", "conclusion": "success"},
        ]
        self.compare = {"status": "ahead", "files": self.files.copy()}
        self.protection = {
            "required_status_checks": {"strict": True, "contexts": [land_proof.CONTEXT]},
            "enforce_admins": {"enabled": True},
        }
        self.merge_response = {"merged": True, "sha": "c" * 40}
        self.merge_error = None
        self.sign()

    def sign(self, *, number=7, path=PROOF, base=BASE, head=HEAD, digest=None):
        digest = digest or hashlib.sha256(self.raw).hexdigest()
        run_id, attempt = self.run["id"], self.run["run_attempt"]
        ticket = f"{REPO.lower()}\n{number}\n{base}\n{head}\n{path}\n{digest}\n{run_id}\n{attempt}"
        self.bind = hashlib.sha256(ticket.encode()).hexdigest()[:32]
        self.statuses[0].update(description=f"ACCEPTED · pr=#{number} · a={attempt} · bind={self.bind}",
                                target_url=f"https://github.com/{REPO}/actions/runs/{run_id}/attempts/{attempt}")
        self.jobs[-1]["steps"] = [dict(name=f"Proof ticket {self.bind}",
                                       status="completed", conclusion="success")]

    def __call__(self, path, *, method="GET", body=None, paginate=False, items_key=None):
        self.calls.append((method, path, body))
        root = f"repos/{REPO}"
        if path == root:
            return {"default_branch": self.default_branch}
        if path == f"{root}/git/ref/heads/main":
            return {"object": {"sha": self.tip}}
        if path.startswith(f"{root}/pulls?"):
            return list(self.open_prs)
        if re.fullmatch(root + r"/pulls/\d+", path):
            return dict(self.pr, number=int(path.split("/")[-1]))
        if re.fullmatch(root + r"/pulls/\d+/files\?per_page=100", path):
            return list(self.files)
        if path == f"{root}/commits/{HEAD}/statuses?per_page=100":
            return list(self.statuses)
        run_root = f"{root}/actions/runs/{self.run['id']}"
        if path == f"{root}/git/blobs/{self.blob_sha}":
            return dict(sha=self.blob_sha, size=len(self.raw), encoding="base64", content=base64.b64encode(self.raw).decode())
        if path in (run_root, f"{run_root}/attempts/{self.run['run_attempt']}"):
            return dict(self.run)
        if path in (f"{run_root}/jobs?per_page=100", f"{run_root}/attempts/{self.run['run_attempt']}/jobs?per_page=100"):
            return list(self.jobs)
        if path == f"{root}/compare/{BASE}...{HEAD}":
            return dict(self.compare)
        if path == f"{root}/branches/main/protection":
            return dict(self.protection)
        if path == f"{root}/pulls/7/merge" and method == "PUT":
            if self.merge_error is not None:
                raise self.merge_error
            return dict(self.merge_response)
        if path == f"{root}/actions/runs/555/rerun" and method == "POST":
            return {}
        raise AssertionError(f"unexpected API call: {method} {path}")


class LandProofTests(unittest.TestCase):
    def test_select_and_apply_valid_merge(self):
        gh = FakeGitHub()
        plan = land_proof.select_action(gh, REPO, desk_enabled=True)
        self.assertEqual(
            plan,
            {
                "action": "merge",
                "pr": 7,
                "head": HEAD,
                "base": BASE,
                "run_id": 555,
                "path": PROOF,
                "attempt": 1, "bind": gh.bind,
            },
        )
        # select must stay strictly read-only.
        self.assertTrue(all(method == "GET" for method, _, _ in gh.calls))

        gh.calls.clear()
        result = land_proof.apply_action(gh, REPO, plan)
        self.assertTrue(result["applied"])
        self.assertEqual(result["merge_sha"], "c" * 40)
        self.assertEqual(
            gh.calls[-1],
            ("PUT", f"repos/{REPO}/pulls/7/merge", {"sha": HEAD, "merge_method": "merge"}),
        )

    def test_select_supports_reduction_files(self):
        gh = FakeGitHub()
        red = "lean/PEqualBQP/Outside/R_end_1_1.lean"
        gh.files[0]["filename"] = red
        gh.sign(path=red)
        plan = land_proof.select_action(gh, REPO, desk_enabled=True)
        self.assertEqual(plan["action"], "merge")
        self.assertEqual(plan["path"], red)

    def test_select_accepts_unstable_when_required_kernel_passed(self):
        # First-time external fork PRs trigger non-required `pull_request` workflows as
        # `action_required`, which yields `mergeable=True, mergeable_state="unstable"` even
        # when the required Lean kernel ticket passed and branch protection allows merge.
        gh = FakeGitHub()
        gh.pr["mergeable"] = True
        gh.pr["mergeable_state"] = "unstable"
        plan = land_proof.select_action(gh, REPO, desk_enabled=True)
        self.assertEqual(plan["action"], "merge")
        self.assertEqual(plan["pr"], 7)

        # Unmergeable or blocked/dirty/unknown PRs must still be rejected.
        for bad in (
            {"mergeable": False, "mergeable_state": "unstable"},
            {"mergeable": False, "mergeable_state": "dirty"},
            {"mergeable": True, "mergeable_state": "blocked"},
            {"mergeable": None, "mergeable_state": "unknown"},
        ):
            gh_bad = FakeGitHub()
            gh_bad.pr.update(bad)
            self.assertEqual(land_proof.select_action(gh_bad, REPO, desk_enabled=True), {"action": "none"})

    def test_select_requires_desk_accepted_when_desk_enabled(self):
        gh = FakeGitHub()
        gh.jobs = [j for j in gh.jobs if j["name"] != "desk-accepted"]
        self.assertEqual(land_proof.select_action(gh, REPO, desk_enabled=True), {"action": "none"})
        self.assertEqual(land_proof.select_action(gh, REPO, desk_enabled=False)["action"], "merge")

    def test_select_rejects_untrusted_or_stale_candidates(self):
        cases = [
            lambda g: g.pr.update(draft=True),
            lambda g: g.pr.update(changed_files=2),
            lambda g: g.pr.update(mergeable_state="behind"),
            lambda g: setattr(g, "tip", "f" * 40),
            lambda g: setattr(g, "files", [{"filename": PROOF, "status": "modified"}]),
            lambda g: setattr(g, "files", [{"filename": "tools/pbqp.sh", "status": "added"}]),
            lambda g: g.statuses[0].update(creator={"login": "outsider"}),
            lambda g: g.statuses[0].update(target_url="https://evil.example/actions/runs/555"),
            lambda g: g.run.update(path=".github/workflows/other.yml"),
            lambda g: g.run.update(event="push"),
            lambda g: g.run.update(status="in_progress"),
            lambda g: g.compare.update(status="diverged"),
            lambda g: g.compare.update(files=[{"filename": "README.md", "status": "added"}]),
        ]
        for mutate in cases:
            gh = FakeGitHub()
            mutate(gh)
            self.assertEqual(land_proof.select_action(gh, REPO, desk_enabled=True), {"action": "none"})

    def test_shared_head_is_bound_to_one_pr_even_with_empty_run_pr_list(self):
        gh = FakeGitHub()
        gh.open_prs = [{"number": 11}, {"number": 10}]
        gh.sign(number=10)
        self.assertEqual(land_proof.select_action(gh, REPO, desk_enabled=True)["pr"], 10)
        self.assertEqual(land_proof.select_action(gh, REPO, target_pr=11, desk_enabled=True), {"action": "none"})

    def test_unbound_or_mismatched_ticket_is_rejected(self):
        mutations = [
            lambda g: g.statuses[0].update(description="ACCEPTED"),
            lambda g: g.statuses[0].update(creator={"login": "other-bot"}),
            lambda g: g.statuses[0].update(target_url=f"https://github.com/{REPO}/actions/runs/555"),
            lambda g: g.run.update(run_attempt=2),
            lambda g: g.sign(base="5" * 40),
            lambda g: g.sign(path=PROOF.replace("2", "3")),
            lambda g: g.sign(digest="3" * 64),
            lambda g: g.jobs[-1].update(steps=[]),
            lambda g: g.jobs[-1]["steps"][0].update(conclusion="skipped"),
            lambda g: setattr(g, "raw", b"x" * (512 * 1024 + 1)),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                gh = FakeGitHub()
                plan = land_proof.select_action(gh, REPO, desk_enabled=True)
                mutate(gh)
                self.assertEqual(land_proof.select_action(gh, REPO, desk_enabled=True), {"action": "none"})
                self.assertFalse(land_proof.apply_action(gh, REPO, plan)["applied"])
                self.assertFalse(any(m == "PUT" for m, _, _ in gh.calls))

    def test_apply_rejects_a_new_valid_attempt_after_selection(self):
        gh = FakeGitHub()
        plan = land_proof.select_action(gh, REPO, desk_enabled=True)
        gh.run.update(run_attempt=2)
        gh.sign()
        self.assertFalse(land_proof.apply_action(gh, REPO, plan)["applied"])

    def test_scored_mode_requires_a_desk_before_api_access(self):
        with patch.dict(os.environ, dict(GITHUB_REPOSITORY=REPO, REQUIRE_DESK="true", PBQP_DESK_URL=" "), clear=True):
            for cmd in ("select", "apply"):
                with self.assertRaisesRegex(ValueError, "PBQP_DESK_URL"):
                    land_proof.main([cmd])

    def test_select_ignores_rejected_proof(self):
        gh = FakeGitHub()
        gh.statuses[0].update(state="failure", description="REJECTED · kernel verdict failed")
        gh.run.update(conclusion="failure")
        self.assertEqual(land_proof.select_action(gh, REPO, desk_enabled=True), {"action": "none"})

    def test_select_and_apply_fault_retry_bounded(self):
        gh = FakeGitHub()
        gh.statuses[0].update(state="error", description="FAULT · verification did not finish")
        gh.run.update(conclusion="failure", run_attempt=2)
        plan = land_proof.select_action(gh, REPO, desk_enabled=True)
        self.assertEqual(plan["action"], "retry")
        self.assertEqual(plan["attempt"], 2)

        gh.calls.clear()
        res = land_proof.apply_action(gh, REPO, plan)
        self.assertTrue(res["applied"])
        self.assertEqual(gh.calls[-1], ("POST", f"repos/{REPO}/actions/runs/555/rerun", {}))

        # Attempt 3 reaches MAX_FAULT_ATTEMPTS and must not be retried automatically.
        gh.run.update(run_attempt=3)
        self.assertEqual(land_proof.select_action(gh, REPO, desk_enabled=True), {"action": "none"})

    def test_apply_requires_strict_admin_enforced_protection(self):
        plan = {"action": "merge", "pr": 7, "head": HEAD, "base": BASE, "run_id": 555, "path": PROOF}
        plan.update(attempt=1, bind=FakeGitHub().bind)
        for mutate in [
            lambda g: g.protection["required_status_checks"].update(checks=[dict(context=land_proof.CONTEXT, app_id=12)]),
            lambda g: g.protection["required_status_checks"].update(strict=False),
            lambda g: g.protection["required_status_checks"].update(contexts=["other"]),
            lambda g: g.protection["enforce_admins"].update(enabled=False),
        ]:
            gh = FakeGitHub()
            mutate(gh)
            with self.assertRaisesRegex(ValueError, "strict"):
                land_proof.apply_action(gh, REPO, plan)
            self.assertFalse(any(m == "PUT" for m, _, _ in gh.calls))

    def test_apply_handles_races_without_crashing(self):
        plan = {"action": "merge", "pr": 7, "head": HEAD, "base": BASE, "run_id": 555, "path": PROOF}

        plan.update(attempt=1, bind=FakeGitHub().bind)
        gh = FakeGitHub()
        gh.tip = "e" * 40
        self.assertEqual(land_proof.apply_action(gh, REPO, plan)["reason"], "base_moved")

        gh = FakeGitHub()
        gh.pr["draft"] = True
        self.assertEqual(land_proof.apply_action(gh, REPO, plan)["reason"], "pr_changed")

        gh = FakeGitHub()
        gh.merge_error = land_proof.GitHubAPIError(409, f"repos/{REPO}/pulls/7/merge")
        res = land_proof.apply_action(gh, REPO, plan)
        self.assertFalse(res["applied"])
        self.assertEqual(res["reason"], "merge_conflict_http_409")

    def test_github_output_serialization(self):
        plan = {"action": "merge", "pr": 7, "head": HEAD, "base": BASE, "run_id": 555, "path": PROOF}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            land_proof._write_github_output(out, plan)
            lines = dict(line.split("=", 1) for line in out.read_text(encoding="ascii").splitlines())
            self.assertEqual(lines["action"], "merge")
            self.assertEqual(lines["pr"], "7")
            self.assertEqual(lines["path"], PROOF)
            self.assertEqual(lines["attempt"], "")

    def test_validate_plan_rejects_bad_inputs(self):
        base_plan = {"action": "merge", "pr": 7, "head": HEAD, "base": BASE, "run_id": 555, "path": PROOF}
        for override in [
            {"action": "push"},
            {"pr": 0},
            {"pr": True},
            {"head": "not-a-sha"},
            {"path": "lean/PEqualBQP/Defs.lean"},
            {"path": "lean/PEqualBQP/Outside/R_fnd_1_0.lean"},
            {"action": "retry", "attempt": 3},
        ]:
            bad = dict(base_plan, **override)
            with self.assertRaises(ValueError):
                land_proof.validate_plan(bad)

    def test_main_apply_accepts_64bit_github_run_id(self):
        big_run = 47774912502
        gh = FakeGitHub()
        gh.run["id"] = big_run
        gh.sign()
        env = {
            "GITHUB_REPOSITORY": REPO,
            "GH_TOKEN": "ghs_abcdefghijklmnopqrstuvwxyz0123456789",
            "PLAN_ACTION": "merge",
            "PLAN_PR": "7",
            "PLAN_HEAD": HEAD,
            "PLAN_BASE": BASE,
            "PLAN_RUN_ID": str(big_run),
            "PLAN_ATTEMPT": "1", "PLAN_BIND": gh.bind,
            "PLAN_PATH": PROOF,
        }
        orig_make_client = land_proof.make_client
        orig_env = dict(land_proof.os.environ)
        try:
            land_proof.make_client = lambda _token: gh
            land_proof.os.environ.update(env)
            self.assertEqual(land_proof.main(["apply"]), 0)
        finally:
            land_proof.make_client = orig_make_client
            land_proof.os.environ.clear()
            land_proof.os.environ.update(orig_env)
        self.assertEqual(
            gh.calls[-1],
            ("PUT", f"repos/{REPO}/pulls/7/merge", {"sha": HEAD, "merge_method": "merge"}),
        )
        with self.assertRaisesRegex(ValueError, "run_id"):
            land_proof._parse_optional_uint("1" * 20, max_digits=19, label="run_id")

    def test_workflow_security_invariants(self):
        wf = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn("permissions: {}", wf)
        self.assertIn("environment: land-by-push", wf)
        self.assertIn("group: land-proof", wf)
        self.assertIn("cancel-in-progress: false", wf)
        self.assertNotIn("actions/checkout", wf)
        self.assertNotIn("github.event.pull_request.body", wf)
        self.assertIn("vars.PBQP_AUTO_LAND == 'true'", wf)
        self.assertIn("::add-mask::", wf)
        self.assertIn("unset LAND_APP_ID LAND_APP_KEY", wf)
        self.assertIn("--revoke", wf)
        # Ensure `plan` job never touches App secrets.
        plan_section, apply_section = wf.split("\n  apply:\n", 1)
        self.assertNotIn("LAND_APP_ID", plan_section)
        self.assertNotIn("LAND_APP_KEY", plan_section)
        self.assertIn("secrets.LAND_APP_ID", apply_section)
        self.assertIn("secrets.LAND_APP_KEY", apply_section)
        # Never paste untrusted inputs into shell strings.
        self.assertNotIn('run: |\n          echo "${{ inputs', wf)
        self.assertTrue(json.dumps({"ok": True}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
