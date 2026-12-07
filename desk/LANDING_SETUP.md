# Automated Proof Landing Setup (`land-proof.yml`)

`PEqualBQP` separates **kernel verification** from **landing onto `main`**, following the
split-privilege architecture of `open-goat/pequalnp-proofs`:

- [`.github/workflows/authoritative.yml`](../.github/workflows/authoritative.yml) stays strictly read-only (`contents: read` during judging) and never holds merge/push credentials.
- [`.github/workflows/land-proof.yml`](../.github/workflows/land-proof.yml) runs as an independent serial queue (`concurrency: land-proof`) on `main` only:
  1. **`plan` job** (read-only `GITHUB_TOKEN`, no secrets): inspects open single-file proof PRs in creation order (`lean/PEqualBQP/Outside/{L_*,R_*}.lean`), verifies the latest `PEqualBQP / Lean kernel` commit status from `github-actions[bot]`, confirms the backing `authoritative.yml` (`pull_request_target`) run and its `judge` + `report` (+ `desk-accepted` when `PBQP_DESK_URL` is set) jobs succeeded, or selects a witnessed `FAULT` failure with `run_attempt < 3` for retry.
  2. **`apply` job** (`environment: land-by-push`, `main` branch only): fetches only `land-app-token.mjs` and `land_proof.py` via blobless git plumbing (zero `Outside/` files written to disk), mints a single-repo short-lived GitHub App installation token scoped strictly to the single action (`merge` or `retry`), masks it, unsets `LAND_APP_ID` / `LAND_APP_KEY`, re-checks strict branch protection and PR state, applies the merge commit (`merge_method: merge`, exact head SHA) or `rerun-failed-jobs`, and immediately revokes the installation token via `DELETE /installation/token` on exit.

Because merges are executed as the dedicated Landing GitHub App (not the built-in `GITHUB_TOKEN`),
GitHub fires the normal `pull_request_target` `closed` event, triggering `desk-merged` and settling
proof points under the dual-receipt (`accepted` + `merged`) rule.

## 1. Create the dedicated Landing GitHub App

Open **GitHub → Settings → Developer settings → GitHub Apps → New GitHub App**:

- **Name**: e.g. `pequalbqp-lander` (must be globally unique on GitHub)
- **Homepage URL**: `https://desk.onemorebench.com`
- **Webhook**: **uncheck Active** (not needed)
- **Repository permissions** (leave every other permission at *No access*):
  - **Contents**: `Read and write` (`contents: write` — also reused by Phase 2 `land-by-push`)
  - **Pull requests**: `Read and write` (`pull_requests: write`)
  - **Actions**: `Read and write` (`actions: write` — minted only for `FAULT` retries)
  - **Commit statuses**: `Read-only` (`statuses: read`)
  - **Administration**: `Read-only` (`administration: read` — verifies strict branch protection fail-closed)
  - *(Metadata is automatically granted `Read-only` by GitHub.)*
- **Where can this GitHub App be installed?**: **Only on this account**

After creating the App:

1. Note its numeric **App ID**.
2. Click **Generate a private key** and download the `.pem` file.
3. Click **Install App** and install it on **Only select repositories → `xi-zhao/pequalbqp-proofs`**.

## 2. Configure repository secrets and variables

The `land-by-push` environment must be restricted to the **`main` branch only** (custom deployment
branch policy). Add the two App secrets to that environment:

```sh
gh secret set LAND_APP_ID  --env land-by-push --repo xi-zhao/pequalbqp-proofs
gh secret set LAND_APP_KEY --env land-by-push --repo xi-zhao/pequalbqp-proofs < path/to/private-key.pem
```

Verify repository variables:

```sh
gh variable set PBQP_PR_COMMENTS --body true --repo xi-zhao/pequalbqp-proofs
gh variable set PBQP_AUTO_LAND   --body true --repo xi-zhao/pequalbqp-proofs
```

To test safely before enabling `PBQP_AUTO_LAND`, run a read-only dry run:

```sh
gh workflow run land-proof.yml --repo xi-zhao/pequalbqp-proofs -f dry_run=true
```

To pause automated landing immediately without deleting secrets:

```sh
gh variable set PBQP_AUTO_LAND --body false --repo xi-zhao/pequalbqp-proofs
```

## 3. Alternative: host-side SQLite-verified queue (`systemd`)

If you also want direct cross-checking against the Desk host's local SQLite `receipts` and
`receipt_disputes` tables, ready-to-use templates are included under [`deploy/`](../deploy/):

- [`deploy/pbqp-proof-queue.service`](../deploy/pbqp-proof-queue.service)
- [`deploy/pbqp-proof-queue.timer`](../deploy/pbqp-proof-queue.timer)

Run only **one** active lander (`PBQP_AUTO_LAND=true` OR the host timer) to avoid duplicate API
attempts.

## 4. Phase 2 roadmap (high-concurrency scaling)

Once concurrent PR arrival makes per-PR merge + strict `base` refresh a bottleneck, the exact same
`land-by-push` environment and `land-app-token.mjs` (`LAND_TOKEN_SCOPE=push`, `contents: write`
only) power:

1. **`.github/workflows/land-by-push.yml` + `.github/scripts/land-by-push.mjs`**: bare-repo git
   plumbing (`--filter=tree:0`) batching accepted single-file PR heads into a single `chain` or
   `octopus` merge push (preserving GitHub merged state and dual-receipt settlement).
2. **`.github/workflows/batch-judge.yml`**: restore the prepared Lean/Mathlib base once per runner
   to check 1–25 queued proof PRs in one job.
