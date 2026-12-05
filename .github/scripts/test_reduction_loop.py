"""Opt-in offline integration with local Git objects, signed HTTP and the installed Lean kernel."""

from contextlib import chdir
from datetime import datetime, timezone
import hmac
import json
import os
from pathlib import Path
import shutil
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from wsgiref.simple_server import make_server

import test_proof_pr as intake
import test_desk_receipt as sender
from desk import auth, frozen
from desk.ledger import Ledger
from desk.server import Application
from tools import desk_client as client


@unittest.skipUnless(os.getenv("PBQP_TEST_REDUCTION_KERNEL"), "requires a precompiled local Lean checkout")
class KernelLoop(unittest.TestCase):
    def test_from_reduction_pr_to_composition(self):
        fixture = intake.ProofPR()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        root, work, pr = fixture.repo, fixture.work, intake.pr
        src = pr.ROOT
        # Only small project sources/outputs are copied. The existing library cache and
        # verifier stay in place. The judged tree gets its own Outside and build lock.
        for p in frozen.CONFIG + [".gitignore"]:
            (root / p).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / p, root / p)
        shutil.copytree(src / "lean/PEqualBQP/Defs", root / "lean/PEqualBQP/Defs")
        (root / pr.OUTSIDE).mkdir(parents=True, exist_ok=True)
        lake = root / "lean/.lake"
        lake.mkdir()
        (lake / "packages").symlink_to(src / "lean/.lake/packages", target_is_directory=True)
        for kind in ("lib/lean", "ir"):
            sub = Path("build") / kind / "PEqualBQP"
            shutil.copytree(src / "lean/.lake" / sub, lake / sub, ignore=shutil.ignore_patterns("Outside"))
        (root / "tools/check-lean.mjs").symlink_to(src / "tools/check-lean.mjs")
        uid = "L-loop-fixture"
        parent = dict(
            id=uid,
            kind="prove",
            program="fixture",
            level="solid",
            statement="True ∧ True",
            imports=["PEqualBQP.Defs"],
            reductions=True,
        )
        (root / "units/season-1.json").write_text(json.dumps({"units": [parent]}))
        fixture.git("add", "--all")
        fixture.git("commit", "-qm", "Frozen synthetic integration parent")
        fixture.base = fixture.git("rev-parse", "HEAD").strip()
        now = 1800000000
        key = b"local-fixture-receipt-secret-0000000"
        repo = "fixture/proofs"
        ledger = Ledger(work / "desk.sqlite", [parent], repo, clock=lambda: now - 1)
        app = Application(ledger, "fixture", key, clock=lambda: now)
        server = make_server("127.0.0.1", 0, app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/desk"
        self.enterContext(
            patch.dict(
                os.environ,
                PBQP_DESK_URL=url,
                XDG_CONFIG_HOME=str(work / "config"),
                PEQUALBQP_REPO_ROOT=str(root),
                LAKE_ARTIFACT_CACHE="false",
            )
        )
        self.enterContext(patch.object(client, "ROOT", root))
        desk = client.Desk(url)
        clock = datetime.fromtimestamp(now, timezone.utc).isoformat()

        def deliver(payload):
            data = json.dumps(payload).encode()
            sig = hmac.digest(key, str(now).encode() + b"." + data, "sha256").hex()
            req = Request(
                url + "/receipts",
                data,
                {
                    "Content-Type": "application/json",
                    "X-PBQP-Signature": "sha256=" + sig,
                    "X-PBQP-Timestamp": str(now),
                },
            )
            with urlopen(req) as response:
                return json.load(response)

        def proof(number, unit, stem, theorem):
            actor = dict(id=number, login=f"author{number}")
            with ledger.tx() as c:
                desk.save_token(auth.mint(c, actor, now))
            assignment = desk.request("next", query={"unit": unit})
            lid = assignment["lease"]["id"]
            if frozen.CHILD.fullmatch(unit):
                self.assertEqual(assignment["gap"]["kind"], "prove")
                client.main(["take", unit])
                self.assertEqual(desk.lease_id(unit), lid)
                client.validated_base_unit(unit, {uid: parent}, root, desk, revision=fixture.base)
            fixture.rel = pr.OUTSIDE / (stem + ".lean")
            data = (
                "import PEqualBQP.Defs\ntheorem PEqualBQP.Outside." + stem + " : " + theorem + "\n"
            ).encode()
            fixture.submit(data)
            run = work / str(number)
            run.mkdir()
            pr.prepare(run, fixture.base, fixture.head, api=fixture.api, root=root)
            meta = json.loads((run / "input.json").read_bytes())
            pr.judge(run, meta, root=root)
            env = dict(
                GITHUB_RUN_ID=str(number),
                PROOF_PATH=str(fixture.rel),
                PROOF_SHA256=frozen.sha(data),
                STATEMENT_SHA256=frozen.sha((run / "statement").read_bytes()),
                UNIT=unit,
                REQUIRE_REDUCTION="true",
                PROOF_ENVIRONMENT=(run / "environment").read_text(),
            )
            if (run / "reduction.json").exists():
                env["REDUCTION_JSON"] = (run / "reduction.json").read_text()
            event = dict(
                action="opened",
                repository=dict(default_branch="main", full_name=repo),
                number=number,
                pull_request=dict(
                    base=dict(ref="main", sha=fixture.base),
                    head=dict(sha=fixture.head),
                    user=actor,
                    created_at=clock,
                    updated_at=clock,
                    merged_at=clock,
                    merged=True,
                    body="Lease: " + lid,
                    merge_commit_sha=fixture.head,
                ),
            )
            with chdir(root):
                accepted = sender.desk.receipt("accepted", event, env)
                merged = sender.desk.receipt("merged", dict(event, action="closed"), env)
            fixture.git("checkout", "-q", "--detach", fixture.head)
            fixture.base = fixture.head
            self.assertEqual(deliver(merged)["state"], "awaiting_accepted")
            return deliver(accepted)

        r = proof(1, uid, "R_loop_fixture_1", "True → (1 : Nat) = 1 → True ∧ True := fun a _ => ⟨a, a⟩")
        self.assertEqual((r["points"], r["reason"]), (0, "awaiting_composition"))
        kids = desk.request("board", query={"program": "reduction"}, auth=False)["units"]
        self.assertEqual(len(kids), 2)
        for i, kid in enumerate(kids, 2):
            self.assertEqual(desk.request("compositions", auth=False), [])
            stem = kid["id"].replace("-", "_")
            self.assertEqual(proof(i, kid["id"], stem, kid["statement"] + " := by decide")["points"], 45)
        (key_id,) = desk.request("compositions", auth=False)
        plan = desk.request("compositions", query={"plan": key_id}, auth=False)
        swapped = dict(plan, inputs=[plan["inputs"][i] for i in (0, 2, 1)])
        negative = work / "negative"
        negative.mkdir()
        meta = pr.prepare_composition(negative, frozen.fingerprint(swapped), swapped, root)
        with self.assertRaises(pr.Refused):
            pr.judge(negative, meta, root)
        self.assertFalse((negative / "certificate.json").exists())
        run = work / "composition"
        run.mkdir()
        meta = pr.prepare_composition(run, key_id, plan, root)
        self.assertEqual(desk.request("leaderboard", auth=False)["compositions"], {})
        pr.judge(run, meta, root)
        cert = json.loads((run / "certificate.json").read_bytes())
        event = dict(cert, repo=repo, kind="composed", revision=fixture.base, run_id=99)
        for _ in range(2):
            self.assertEqual(deliver(event)["state"], "recorded")
        board = desk.request("leaderboard", auth=False)
        self.assertEqual(board["total_points"], 101)
        self.assertEqual([a["pr"] for a in board["compositions"][uid]["authors"]], [1, 2, 3])
        self.assertEqual(desk.request("row", query={"gap": uid}, auth=False)["status"], "landed")
        self.assertEqual(desk.request("compositions", auth=False), [])
