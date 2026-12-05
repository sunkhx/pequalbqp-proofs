# Contributing a proof

One pull request proves one posted unit. The rules below are checked by a program. A pull request
that breaks one of them is refused, and the reason is the only reply.

The workflow and checker rules are adapted from
[open-goat/pequalnp-proofs](https://github.com/open-goat/pequalnp-proofs) (Apache 2.0).

## The pull request

1. It adds exactly one file and changes nothing else. No edits, no deletions, no renames, no
   second file.
2. The file is the one named for your unit: `lean/PEqualBQP/Outside/L_<unit>.lean` (or
   `R_<unit>_<n>.lean` for a reduction, `n` from 1 to 999), with lower case letters, digits and
   underscores only.
3. It is a plain text file in UTF-8, at most 512 KiB. Not a link, not executable.
4. The base branch supplies the exact statement and allowed imports from `units/season-1.json`. A merged `L_` file closes the unit. A merged `R_` file occupies only its numbered reduction slot. Refutations use the `L_` path when the catalog offers a negated twin. The checker determines which posted statement the file proves.

## The file

1. Imports come at the top, one per line, in the plain form `import Some.Module`, with nothing
   else among them.
2. It may import only `Mathlib`, modules of `Mathlib`, `QuantumInfo` (from pinned Physlib), and
   the project modules listed for the unit (`PEqualBQP.Defs`).
3. After the import lines, the word `import` may not appear anywhere in the file, comments
   included.
4. It declares one theorem, named after the module. For `lean/PEqualBQP/Outside/L_sim_1.lean`
   that is `PEqualBQP.Outside.L_sim_1`.
5. The theorem proves exactly the posted statement. A stronger, weaker or reworded statement is
   refused.
6. No `sorry`. No axioms beyond `propext`, `Classical.choice`, `Quot.sound`. No `native_decide`.
7. Helper lemmas and helper definitions go inside one namespace block named after the module:
   `namespace PEqualBQP.Outside.L_sim_1` ... `end PEqualBQP.Outside.L_sim_1`. Outside that block
   stand only the imports, `open` lines, the four limit options (`maxRecDepth`, `maxHeartbeats`,
   `synthInstance.maxSize`, `synthInstance.maxHeartbeats`), comments and the one theorem, written
   with its full name and last in the file.

## The plain-file rules (`tools/file-guard.py`)

1. Nothing that runs code while the file compiles: no `initialize`, no `#eval` or any other `#`
   command, no `macro`, `syntax`, `notation` or `elab`, no `attribute` command, no `native_decide`.
2. No double quotes anywhere: no string literals.
3. Options only as `set_option <name> <number> in` directly above a declaration, for the four
   limit options. The only attributes are `@[simp]` and `@[local simp]`.

## Local verification

    tools/pbqp.sh setup
    tools/pbqp.sh take L-sim-1
    # edit lean/PEqualBQP/Outside/L_sim_1.lean
    tools/pbqp.sh check L-sim-1

## Take a scored unit

For ranked work, set `PBQP_DESK_URL` to the operator's published HTTPS desk **before** taking a unit. Run `tools/pbqp.sh login`, then `tools/pbqp.sh next`. `take`/`next` without a desk URL are local practice; the generated file is not a reservation. Renew with `tools/pbqp.sh beat <unit>` about every five minutes. A lease carries a frozen price and can last at most six hours. Do not proceed on a withdrawn unit.

Put the lease line printed by the client in the PR body (`Lease: <id>`) and open the PR while the lease is live. Keep that line when editing the PR. You may release it as `submitted` after opening; time spent in CI or waiting for a maintainer does not cancel eligibility. Only the signed-in GitHub account that took the lease can earn its price. A merged, verified proof without an eligible lease is recorded for zero points. See [desk rules, public leaderboard and setup](desk/README.md).

## Submit a proof

Start a branch from the current upstream default branch. For a ranked submission keep the branch linear: add the single proof file and only edit that file in later commits. `take UNIT --reduce` chooses an unused numbered path and remembers it for `check UNIT --reduce`. After the check, commit the exact checked bytes and push the branch to your own fork. `tools/pbqp.sh submit UNIT` preflights without opening a PR; add `--open` to submit to the repository and branch on your assignment. It does not commit, push or merge. Alternatively create the PR manually with its exact `Lease:` line. In the unranked example below, replace `OWNER` with the upstream account or organization.

```sh
git add lean/PEqualBQP/Outside/L_sim_1.lean
git commit -m 'Prove L-sim-1'
git push -u origin HEAD
# For ranked units, use the exact title and Lease: line printed by tools/pbqp.sh.
# L-sim-1 is the unranked, public checker example.
gh pr create --repo OWNER/pequalbqp-proofs --title 'Practice: L-sim-1' --body 'Unranked practice.'
```

Look for the commit status `PEqualBQP / Lean kernel` on your PR. Its Details link opens the run log. `ACCEPTED` records the kernel verdict and source hashes. `REJECTED` identifies a file rule or a proof that failed checking. `FAULT` records infrastructure failures and can be rerun from Actions. Updating the PR head starts a fresh check. If the base has moved, update the branch to get a fresh verdict. A successful reduction includes its child statements in the log.

## Maintainer setup

Install `.github/workflows/authoritative.yml` on the default branch and enable GitHub Actions. Require the **commit status** `PEqualBQP / Lean kernel` and up-to-date branches for merging proof PRs. Use a separately reviewed maintenance path for catalog and checker changes. The workflow reads the single proof blob using the base and head SHAs, then runs Lean on an ephemeral Linux runner. Only the status jobs have write permission, limited to commit statuses. Merging is a separate maintainer action.
