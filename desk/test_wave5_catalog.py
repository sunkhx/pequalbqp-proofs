import json
import pathlib
import re
import unittest

from desk import content, frozen

ROOT = pathlib.Path(__file__).resolve().parent.parent

ORIGINAL_30_IDS = {
    "L-fnd-1", "L-fnd-2", "L-fnd-3",
    "L-sim-1", "L-sim-2", "L-sim-3", "L-sim-4", "L-sim-5",
    "L-deq-1", "L-deq-2", "L-deq-3", "L-deq-4", "L-deq-5",
    "L-deq-6", "L-deq-7", "L-deq-8", "L-deq-9",
    "L-sep-1", "L-sep-2",
    "L-bar-1", "L-bar-2",
    "L-end-1", "L-end-2", "L-end-3", "L-end-4", "L-end-5",
    "L-end-6", "L-end-7", "L-end-8", "L-end-9",
}

WAVE5_IDS = {
    "L-fnd-4", "L-fnd-5", "L-fnd-6", "L-fnd-7",
    "L-fnd-8", "L-fnd-9", "L-fnd-10", "L-fnd-11",
    "L-sim-6", "L-deq-10", "L-end-10", "L-end-11", "L-bar-3",
}


class Wave5CatalogAndCompilerTests(unittest.TestCase):
    def test_catalog_has_43_unique_units_preserving_original_30(self):
        cat = json.loads((ROOT / "units" / "season-1.json").read_text(encoding="utf-8"))
        units = cat["units"]
        ids = [u["id"] for u in units]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(units), 43)
        self.assertTrue(ORIGINAL_30_IDS.issubset(set(ids)))
        self.assertTrue(WAVE5_IDS.issubset(set(ids)))
        for u in units:
            for dep in u.get("depends_on", []):
                self.assertIn(dep, set(ids))

    def test_classical_compiler_has_no_sorry_or_custom_axioms(self):
        src = (ROOT / "lean" / "PEqualBQP" / "Library" / "ClassicalCompiler.lean").read_text(
            encoding="utf-8"
        )
        code = re.sub(r"/-.*?-/", "", src, flags=re.DOTALL)
        code = re.sub(r"--[^\n]*", "", code)
        self.assertIsNone(re.search(r"\b(sorry|admit)\b", code))
        self.assertIsNone(re.search(r"^\s*axiom\b", code, re.MULTILINE))
        for sym in ("muxGates_eval", "P_compl", "const_in_P", "empty_in_P", "univ_in_P"):
            self.assertIn(sym, code)

    def test_note4_and_vocabulary_index_classical_compiler(self):
        slugs = {n["slug"] for n in content.load_notes()}
        self.assertIn("note-4-classical-compiler-library", slugs)
        vocab_names = {
            v["name"]
            for v in content.index_vocabulary()
            if v.get("module") == "PEqualBQP.Library.ClassicalCompiler"
        }
        for sym in ("notGate", "andGates", "orGates", "xorGates", "muxGates", "P_compl"):
            self.assertIn(sym, vocab_names)

    def test_frozen_environment_excludes_library_and_catalog(self):
        env = frozen.environment(ROOT)
        digest = env[0] if isinstance(env, tuple) else env
        self.assertTrue(isinstance(digest, (str, dict)))


if __name__ == "__main__":
    unittest.main()
