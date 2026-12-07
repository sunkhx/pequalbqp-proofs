import json
import tempfile
import unittest
from pathlib import Path

from desk import frozen
from desk.ledger import Ledger
from desk.public import join_text


ROOT = Path(__file__).resolve().parents[1]


class EndgameUnitsTest(unittest.TestCase):
    def setUp(self):
        self.units = json.loads((ROOT / "units/season-1.json").read_text(encoding="utf-8"))["units"]
        self.by_id = {u["id"]: u for u in self.units}

    def test_endgame_units_present_and_reducible(self):
        expected = {
            "L-end-1": ("hard", "PEqualBQP.UniformLanguages.P ⊆ PEqualBQP.UniformLanguages.BQP"),
            "L-end-2": ("open", "PEqualBQP.UniformLanguages.P = PEqualBQP.UniformLanguages.BQP"),
            "L-end-3": ("open", "PEqualBQP.UniformLanguages.P ≠ PEqualBQP.UniformLanguages.BQP"),
            "L-end-4": ("solid", "∀ L : PEqualBQP.UniformLanguages.DecisionLanguage, L ∈ PEqualBQP.UniformLanguages.P → Lᶜ ∈ PEqualBQP.UniformLanguages.P"),
            "L-end-5": ("solid", "∀ L : PEqualBQP.UniformLanguages.DecisionLanguage, L ∈ PEqualBQP.UniformLanguages.BQP → Lᶜ ∈ PEqualBQP.UniformLanguages.BQP"),
            "L-end-6": ("solid", "∀ L : PEqualBQP.UniformLanguages.DecisionLanguage, L ∈ PEqualBQP.UniformLanguages.UniformNand → Lᶜ ∈ PEqualBQP.UniformLanguages.UniformNand"),
            "L-end-7": ("hard", "PEqualBQP.UniformLanguages.P ⊆ PEqualBQP.UniformLanguages.UniformNand"),
            "L-end-8": ("open", "PEqualBQP.UniformLanguages.BQP ⊆ PEqualBQP.UniformLanguages.P"),
            "L-end-9": ("hard", "PEqualBQP.UniformLanguages.UniformNand ⊆ PEqualBQP.UniformLanguages.P"),
        }
        for uid, (level, stmt) in expected.items():
            self.assertIn(uid, self.by_id)
            u = self.by_id[uid]
            self.assertEqual(u["program"], "end")
            self.assertEqual(u["level"], level)
            self.assertEqual(u["kind"], "prove")
            self.assertTrue(u["reductions"])
            self.assertEqual(u["imports"], ["PEqualBQP.Defs"])
            self.assertEqual(u["statement"], stmt)
        self.assertTrue(self.by_id["L-end-8"].get("refutation"))

    def test_environment_covers_uniform_languages_def(self):
        self.assertTrue((ROOT / "lean/PEqualBQP/Defs/UniformLanguages.lean").is_file())
        env1 = frozen.environment(ROOT)
        self.assertRegex(env1, r"^[0-9a-f]{64}$")

    def test_ledger_pricing_claim_and_join_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "desk", self.units, "test/proofs", clock=lambda: 100)
            self.assertEqual(ledger.price(self.by_id["L-end-1"]), 160)
            self.assertEqual(ledger.price(self.by_id["L-end-2"]), 420)
            self.assertEqual(ledger.price(self.by_id["L-end-3"]), 420)
            self.assertEqual(ledger.price(self.by_id["L-end-7"]), 160)
            self.assertEqual(ledger.price(self.by_id["L-end-8"]), 460)
            self.assertEqual(ledger.price(self.by_id["L-end-9"]), 140)

            with ledger.tx() as c:
                resp = ledger.next(c, {"id": 1, "login": "alice"}, 100, level="open", kind="cut")
            lease = resp["lease"]
            self.assertIn(lease["unit_id"], {"L-end-2", "L-end-3", "L-end-8"})
            self.assertTrue(lease["live"])
            self.assertIn(lease["price"], {420, 460})

            with ledger.tx() as c:
                ref = ledger.next(c, {"id": 2, "login": "bob"}, 100, level="open", mode="refute")
            self.assertEqual(ref["lease"]["unit_id"], "L-end-8")

            join = join_text(ledger)
            self.assertIn("L-end-1..9", join)
            self.assertIn("BQP ⊆ P", join)


if __name__ == "__main__":
    unittest.main()
