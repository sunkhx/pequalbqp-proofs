import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from desk.ledger import Ledger
from desk.proof_queue import CONTEXT, WORKFLOW, cycle
from desk.test_ledger import ALICE, CATALOG, REPO, START


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.c = Ledger(
            Path(tmp.name) / "test.sqlite", CATALOG, REPO, clock=lambda: START
        ).connect()
        self.addCleanup(self.c.close)
        self.pr = dict(
            number=1,
            state="open",
            draft=False,
            changed_files=1,
            mergeable_state="clean",
            base=dict(ref="main", sha="b" * 40, repo=dict(full_name=REPO)),
            head=dict(sha="a" * 40),
            user=ALICE,
            created_at=datetime.fromtimestamp(START, timezone.utc).isoformat(),
        )
        self.path = "lean/PEqualBQP/Outside/L_fnd_1.lean"
        self.root = f"repos/{REPO}"
        self.status = dict(
            context=CONTEXT,
            state="success",
            creator=dict(login="github-actions[bot]"),
            target_url=f"https://github.com/{REPO}/actions/runs/123",
        )
        self.protection = dict(
            enforce_admins={"enabled": True},
            required_status_checks=dict(strict=True, contexts=[CONTEXT]),
        )
        self.run = dict(
            path=WORKFLOW,
            event="pull_request_target",
            run_attempt=1,
            status="completed",
            conclusion="failure",
        )
        self.calls = []

    def gh(self, endpoint, **options):
        self.calls.append((endpoint, options))
        if options.get("method"):
            return {"merged": True}
        path = endpoint.removeprefix(self.root)
        if path.startswith("/pulls?"):
            return [dict(number=1)]
        if path.startswith("/commits/"):
            return [self.status]
        return {
            "": {"default_branch": "main"},
            "/pulls/1": self.pr,
            "/branches/main/protection": self.protection,
            "/git/ref/heads/main": dict(object=dict(sha="b" * 40)),
            "/actions/runs/123": self.run,
            "/pulls/1/files": [dict(filename=self.path, status="added")],
        }[path]

    def test_only_matching_signed_run_and_strict_base_unlock_a_merge(self):
        self.assertIsNone(cycle(self.c, self.gh, True)["action"])
        receipt = dict(path=self.path, actor_id=ALICE["id"], run_id=100)
        self.c.execute(
            "INSERT INTO receipts VALUES(?,?,?,?,?,?,?)",
            (
                "accepted",
                1,
                "a" * 40,
                "b" * 40,
                self.path,
                "L-fnd-1",
                json.dumps(receipt),
            ),
        )
        self.assertIsNone(cycle(self.c, self.gh, True)["action"])
        self.c.execute(
            "INSERT INTO acceptance_runs VALUES(?,?,?,?)", (1, "a" * 40, "b" * 40, 123)
        )
        self.assertEqual(cycle(self.c, self.gh, False)["action"], "merge")
        self.protection["required_status_checks"]["strict"] = False
        with self.assertRaisesRegex(ValueError, "up-to-date"):
            cycle(self.c, self.gh, True)
        self.assertFalse(any(opts.get("method") for _, opts in self.calls))
        self.protection["required_status_checks"]["strict"] = True
        self.assertEqual(cycle(self.c, self.gh, True)["action"], "merge")
        self.assertEqual(
            self.calls[-1],
            (
                self.root + "/pulls/1/merge",
                dict(method="PUT", body={"sha": "a" * 40, "merge_method": "merge"}),
            ),
        )
        self.c.execute(
            "INSERT INTO receipt_disputes VALUES(?,?,?,?,?)",
            (1, "a" * 40, "b" * 40, "accepted", "{}"),
        )
        self.assertIsNone(cycle(self.c, self.gh, True)["action"])

    def test_fault_is_retried_only_for_a_witnessed_run_of_the_proof_workflow(self):
        self.status.update(state="error", description="FAULT · infrastructure")
        self.assertIsNone(cycle(self.c, self.gh, True)["action"])
        self.c.execute(
            "INSERT INTO pr_activity VALUES(?,?,?,?,?,?,?,?)",
            (1, 123, "seen", "a" * 40, START, None, None, None),
        )
        self.assertEqual(cycle(self.c, self.gh, False)["action"], "retry")
        for field, value in [
            ("run_attempt", 3),
            ("path", "other.yml"),
            ("event", "push"),
        ]:
            old = self.run[field]
            self.run[field] = value
            self.assertIsNone(cycle(self.c, self.gh, True)["action"])
            self.run[field] = old
        self.assertFalse(any(opts.get("method") for _, opts in self.calls))
        self.assertEqual(cycle(self.c, self.gh, True)["action"], "retry")
        self.status.update(state="failure", description="REJECTED")
        self.assertIsNone(cycle(self.c, self.gh, True)["action"])
