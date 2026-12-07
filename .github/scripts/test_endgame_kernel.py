import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.getenv("PBQP_TEST_KERNEL") == "1", "set PBQP_TEST_KERNEL=1 to run Lean kernel checks")
class EndgameKernelTest(unittest.TestCase):
    def setUp(self):
        self.units = {
            u["id"]: u
            for u in json.loads((ROOT / "units/season-1.json").read_text(encoding="utf-8"))["units"]
        }

    def run_reduction(self, unit_id, filename, source):
        outside = ROOT / "lean/PEqualBQP/Outside"
        outside.mkdir(parents=True, exist_ok=True)
        target = outside / filename
        with tempfile.TemporaryDirectory() as tmp:
            stmt_file = Path(tmp) / "statement"
            stmt_file.write_text(self.units[unit_id]["statement"], encoding="utf-8")
            target.write_text(source, encoding="utf-8")
            try:
                guard = subprocess.run(
                    ["python3", "-I", str(ROOT / "tools/file-guard.py"), str(target), "PEqualBQP.Defs"],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(guard.returncode, 0, guard.stderr)
                res = subprocess.run(
                    ["node", str(ROOT / "tools/check-lean.mjs"), str(target), str(stmt_file), "reduce"],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}")
                return res.stdout
            finally:
                target.unlink(missing_ok=True)
                for subdir in ("lib/lean/PEqualBQP/Outside", "ir/PEqualBQP/Outside"):
                    for p in (ROOT / "lean/.lake/build" / subdir).glob(f"{target.stem}.*"):
                        p.unlink(missing_ok=True)

    def test_endgame_statements_accept_kernel_reductions(self):
        out1 = self.run_reduction(
            "L-end-1",
            "R_end_1_991.lean",
            "import PEqualBQP.Defs\n"
            "theorem PEqualBQP.Outside.R_end_1_991 :\n"
            "    (PEqualBQP.UniformLanguages.P ⊆ PEqualBQP.UniformLanguages.UniformNand) →\n"
            "    (PEqualBQP.UniformLanguages.UniformNand ⊆ PEqualBQP.UniformLanguages.BQP) →\n"
            "    PEqualBQP.UniformLanguages.P ⊆ PEqualBQP.UniformLanguages.BQP :=\n"
            "  fun h1 h2 => Set.Subset.trans h1 h2\n",
        )
        self.assertIn("ACCEPTED (reduce): PEqualBQP.Outside.R_end_1_991;", out1)
        self.assertIn("CHILDREN 2", out1)

        out2 = self.run_reduction(
            "L-end-2",
            "R_end_2_992.lean",
            "import PEqualBQP.Defs\n"
            "theorem PEqualBQP.Outside.R_end_2_992 :\n"
            "    (PEqualBQP.UniformLanguages.P ⊆ PEqualBQP.UniformLanguages.BQP) →\n"
            "    (PEqualBQP.UniformLanguages.BQP ⊆ PEqualBQP.UniformLanguages.P) →\n"
            "    PEqualBQP.UniformLanguages.P = PEqualBQP.UniformLanguages.BQP :=\n"
            "  fun h1 h2 => Set.Subset.antisymm h1 h2\n",
        )
        self.assertIn("ACCEPTED (reduce): PEqualBQP.Outside.R_end_2_992;", out2)
        self.assertIn("CHILDREN 2", out2)

        out3 = self.run_reduction(
            "L-end-3",
            "R_end_3_993.lean",
            "import PEqualBQP.Defs\n"
            "theorem PEqualBQP.Outside.R_end_3_993 :\n"
            "    (∃ L : PEqualBQP.UniformLanguages.DecisionLanguage,\n"
            "      L ∈ PEqualBQP.UniformLanguages.BQP ∧ L ∉ PEqualBQP.UniformLanguages.P) →\n"
            "    ((∃ L : PEqualBQP.UniformLanguages.DecisionLanguage,\n"
            "      L ∈ PEqualBQP.UniformLanguages.BQP ∧ L ∉ PEqualBQP.UniformLanguages.P) →\n"
            "      ¬ (PEqualBQP.UniformLanguages.BQP ⊆ PEqualBQP.UniformLanguages.P)) →\n"
            "    PEqualBQP.UniformLanguages.P ≠ PEqualBQP.UniformLanguages.BQP :=\n"
            "  fun h1 h2 hEq => h2 h1 (by rw [hEq])\n",
        )
        self.assertIn("ACCEPTED (reduce): PEqualBQP.Outside.R_end_3_993;", out3)
        self.assertIn("CHILDREN 2", out3)


if __name__ == "__main__":
    unittest.main()
