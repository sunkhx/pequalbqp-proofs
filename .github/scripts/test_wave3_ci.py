"""Unit tests for batch_judge, outside_guard, base_verify, and reemit_receipts."""

import importlib.util
from pathlib import Path
import unittest

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(f"pbqp_test_{name}", SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


batch_judge = _load("batch_judge")
outside_guard = _load("outside_guard")
base_verify = _load("base_verify")
reemit_receipts = _load("reemit_receipts")


class BatchJudgeTests(unittest.TestCase):
    def test_fifo_plan_filters_and_caps(self):
        h1, h2, b = "1" * 40, "2" * 40, "b" * 40
        prs = [
            {"number": 20, "head_sha": h1, "base_sha": b, "files": ["lean/PEqualBQP/Outside/L_sim_2.lean"]},
            {"number": 10, "head_sha": h1, "base_sha": b, "files": ["lean/PEqualBQP/Outside/L_sim_1.lean"]},
            {"number": 11, "head_sha": h2, "base_sha": b, "files": ["lean/PEqualBQP/Outside/R_end_1_1.lean"]},
            {"number": 12, "head_sha": h1, "base_sha": b, "draft": True, "files": ["lean/PEqualBQP/Outside/L_sim_3.lean"]},
            {"number": 13, "head_sha": h1, "base_sha": b, "files": ["desk/pages.py"]},
            {"number": 14, "head_sha": h1, "base_sha": b, "files": ["lean/PEqualBQP/Outside/L_sim_4.lean"]},
        ]
        plan = batch_judge.plan_batch(prs, max_batch=2, already_judged=[(11, h2)])
        self.assertEqual([x["pr"] for x in plan["selected"]], [10, 14])
        reasons = {x["pr"]: x["reason"] for x in plan["skipped"]}
        self.assertEqual(reasons[11], "ALREADY_JUDGED")
        self.assertEqual(reasons[12], "DRAFT")
        self.assertEqual(reasons[13], "NOT_SINGLE_OUTSIDE_FILE")
        self.assertEqual(reasons[20], "BATCH_FULL")

    def test_isolated_verdicts_do_not_taint_siblings(self):
        plan = {
            "selected": [
                {"pr": 1, "unit_id": "L-sim-1", "path": "lean/PEqualBQP/Outside/L_sim_1.lean", "head_sha": "1" * 40},
                {"pr": 2, "unit_id": "L-sim-2", "path": "lean/PEqualBQP/Outside/L_sim_2.lean", "head_sha": "2" * 40},
                {"pr": 3, "unit_id": "L-sim-3", "path": "lean/PEqualBQP/Outside/L_sim_3.lean", "head_sha": "3" * 40},
            ]
        }

        def fake_judge(item):
            if item["pr"] == 1:
                return {"verdict": "REJECTED", "reason": "type mismatch", "elapsed_s": 1.2}
            if item["pr"] == 2:
                raise RuntimeError("transient docker fault")
            return {"verdict": "ACCEPTED", "reason": "", "elapsed_s": 3.4}

        report = batch_judge.run_isolated_batch(plan, fake_judge)
        self.assertEqual(report["counts"], {"ACCEPTED": 1, "REJECTED": 1, "FAULT": 1})
        self.assertEqual([r["verdict"] for r in report["results"]], ["REJECTED", "FAULT", "ACCEPTED"])
        md = batch_judge.format_summary_markdown(report)
        self.assertIn("ACCEPTED", md)
        self.assertIn("#3", md)


class OutsideGuardTests(unittest.TestCase):
    def test_valid_direct_proof_passes(self):
        res = outside_guard.evaluate_pr(
            ["lean/PEqualBQP/Outside/L_sim_1.lean"],
            source_bytes=b"import PEqualBQP.Defs\ntheorem proof : True := trivial\n",
            pr_body="Lease: " + "a" * 32,
            catalog_by_id={"L-sim-1": {"id": "L-sim-1", "kind": "prove"}},
        )
        self.assertEqual(res["status"], "PASS")
        self.assertEqual(res["errors"], [])

    def test_forbids_sorry_strings_and_over_limit_reductions(self):
        res = outside_guard.evaluate_pr(
            ["lean/PEqualBQP/Outside/R_end_1_4.lean"],
            source_bytes=b'theorem bad : True := by sorry\n-- "str"\n',
            pr_body="Lease: not-hex",
            existing_files=(
                "lean/PEqualBQP/Outside/R_end_1_1.lean",
                "lean/PEqualBQP/Outside/R_end_1_2.lean",
                "lean/PEqualBQP/Outside/R_end_1_3.lean",
            ),
        )
        self.assertEqual(res["status"], "FAIL")
        joined = "\n".join(res["errors"])
        self.assertIn("limit 3", joined)
        self.assertIn("sorry", joined)
        self.assertIn("string literal", joined)
        self.assertIn("32 lowercase hex", joined)

    def test_value_surplus_detection(self):
        res = outside_guard.evaluate_pr(
            ["lean/PEqualBQP/Outside/L_deq_4.lean"],
            source_bytes=b"-- PBQP value 3\nimport PEqualBQP.Defs\ntheorem t : True := trivial\n",
            pr_body="Lease: " + "b" * 32,
            catalog_by_id={"L-deq-4": {"id": "L-deq-4", "kind": "value"}},
            landed_values={"L-deq-4": 2},
        )
        self.assertEqual(res["status"], "WARN")
        self.assertTrue(res["info"].get("value_surplus"))
        self.assertTrue(any("value_surplus" in w for w in res["warnings"]))

    def test_non_proof_pr_skipped(self):
        res = outside_guard.evaluate_pr(["desk/public.py", "desk/pages.py"])
        self.assertEqual(res["status"], "SKIP_NON_PROOF")


class BaseVerifyAndReemitTests(unittest.TestCase):
    def test_verify_base_and_roster(self):
        info = base_verify.verify_base(ROOT)
        self.assertEqual(info["schema"], "pbqp-base/1")
        self.assertEqual(len(info["environment_sha256"]), 64)
        self.assertGreaterEqual(info["defs_count"], 4)
        with self.assertRaises(RuntimeError):
            base_verify.verify_base(ROOT, expected_env="0" * 64)

        rows = reemit_receipts.scan_landed_files(ROOT)
        self.assertGreaterEqual(len(rows), 3)
        parsed = reemit_receipts.validate_roster_jsonl(reemit_receipts.format_jsonl(rows))
        self.assertEqual(len(parsed), len(rows))


if __name__ == "__main__":
    unittest.main()
