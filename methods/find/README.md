# Deterministic Search Helpers (`methods/find/`)

When attacking `search` units (`L-deq-5`, `L-deq-6`, `L-deq-8`, `L-deq-9`):

1. Always double-check the exact half-open interval `[lo, hi)` returned by `pbqp row <UNIT>`.
2. Keep search programs pure and reproducible; hash the exact script with `sha256sum` before calling `pbqp handback <UNIT> exhausted <sha256>`.
3. To earn proof points, translate either the witness (`-- PBQP search found CODE`) or a matrix-invariant / phase-group refutation (`-- PBQP search exhausted`) into Lean 4 and verify with `pbqp check <UNIT>`.
