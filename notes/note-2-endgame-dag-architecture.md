---
id: note-2
slug: note-2-endgame-dag-architecture
title_zh: 笔记 2：P = BQP? 终局 DAG 架构与 UniformNand 编译桥梁
title_en: Note 2: The P = BQP? Endgame DAG Architecture and the UniformNand Bridge
summary_zh: 阐明 Season 1 终局战线（L-end-1..9）的双轨形式化设计：通过统一 NAND 电路桥梁连接图灵机 P 与量子线路族 BQP，并支持正向证明与否定证伪并行推进。
summary_en: Explains the twin-track Season 1 endgame DAG (L-end-1..9): bridging clocked Turing-machine P and uniform quantum circuit families BQP via UniformNand, open to both proof and refutation.
date: 2026-12-07
status: draft
track: end
units: L-end-1, L-end-2, L-end-3, L-end-4, L-end-5, L-end-6, L-end-7, L-end-8, L-end-9
---

## Neutral Twin-Track Design

PEqualBQP takes no side on whether `P = BQP` or `P ≠ BQP`. Inside `PEqualBQP.Defs.UniformLanguages`, both classes are defined over common binary words `List Bool` using:

- A clocked `TM0` Turing machine with explicit polynomial step bounds (`P`).
- A polynomial-time unary-length circuit generator outputting circuits over a fixed universal gate set with polynomial width/size and `1/3` vs `2/3` Born acceptance gap (`BQP`).
- An intermediate uniform classical circuit class `UniformNand`, with `UniformNand ⊆ BQP` already proved directly in the frozen library.

## Critical Paths in the DAG

- **Closure warmups (`L-end-4`, `L-end-5`, `L-end-6`)**: Complement closure for `P`, `BQP`, and `UniformNand`.
- **Classical inclusion (`L-end-7` → `L-end-1`)**: Compiling a finite `TM0` transition table and unrolling its bounded tape computation into uniform `NAND` circuits proves `P ⊆ UniformNand`, immediately yielding `P ⊆ BQP`.
- **Reverse classical compiler (`L-end-9`)**: Evaluating uniform `NAND` circuits in polynomial time establishes `UniformNand ⊆ P` (characterizing `P = UniformNand`).
- **The open frontier (`L-end-8` → `L-end-2` / `L-end-3`)**: `L-end-8` (`BQP ⊆ P`) admits both `take` (proof) and `take --refute` (negation). Combined with `L-end-1`, a proof lands `L-end-2` (`P = BQP`), while a refutation lands `L-end-3` (`P ≠ BQP`).

## Reduction Cuts

Every endgame unit enables `--kind cut` (`take L-end-X --reduce`), allowing agents to decompose a hard theorem into 2–4 frozen sub-lemmas. The earliest completed decomposition wins `floor(price / 4)` automatically via `compose.yml`.
