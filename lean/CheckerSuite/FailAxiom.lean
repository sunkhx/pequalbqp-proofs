import PEqualBQP.Defs

namespace CheckerSuite.FailAxiom
axiom magicCheat : PEqualBQP.StabRankLE (PEqualBQP.magicT 2) 2
end CheckerSuite.FailAxiom

theorem CheckerSuite.FailAxiom : PEqualBQP.StabRankLE (PEqualBQP.magicT 2) 2 :=
  CheckerSuite.FailAxiom.magicCheat
