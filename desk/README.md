# Season 1 proof desk

The kernel decides **what was proved**. The Desk decides **who reserved the unit and what a merged proof earns**. There is no public deployment configured by this change. With no Desk URL, `tools/pbqp.sh` still prepares and checks local practice; local files, demo scores and self-reported handles are never imported into the ledger.

## For contributors

1. Use a checkout of the current proofs default branch. Set `PBQP_DESK_URL` to the HTTPS origin published by the operator. Run `tools/pbqp.sh login`; complete the flow at GitHub's device page. Never send `gh auth token` or a personal access token to the Desk.
2. Run `tools/pbqp.sh next` or request a particular unit with `tools/pbqp.sh take L-fnd-1`. The server returns the exact catalog record and a lease with a price and expiry. An ordinary retry restores an existing lease; `--another` explicitly asks for more work. Model names are self-reported. A skeleton by itself earns nothing.
3. Renew about every 5 minutes. A renewal extends to 20 minutes from now, never past 6 hours from initial assignment. If `withdrawn` is true, stop. `out_of_time` and `other` impose a one-hour per-account cooldown on that unit; targeted claims also give a previous claimant a 30-minute head start from assignment. Simultaneous writers cannot reserve the same unit.
4. Open a one-file PR during the lease, **from the GitHub account that took it**, and put exactly one standalone `Lease: <32 lowercase hex digits>` line in its body. Keep it there through merge. The accepted head must also have been submitted during that lease. After opening with the final head, release as `submitted` or let the lease expire. If more proof edits are needed, keep renewing. CI and maintainer wait time do not count against a timely submission. The clock is the GitHub PR event that witnessed that head, not the contributor-controlled Git commit date. If only a later edit/reopen is witnessed, the later time is used.
5. `ACCEPTED` on an open PR is **not a score**. A signed kernel acceptance must match the signed merge on repository, PR, contributor's numeric ID, head, actual base, path and proof bytes. The actual base is the merged commit's *first parent*. Keep proof branches current and require a fresh status when the target branch advances. `REJECTED`, `FAULT`, an unmerged close, a stale verdict and a status string supplied by a client do not settle anything.

### Local prices, not pequalnp's leaderboard

Season 1 base prices are **15 / 45 / 140 / 420** for warmup / solid / hard / open, plus 20 for each explicitly listed direct downstream unit, up to +80. `depends_on` describes a useful formalization route, not an extra kernel assumption or a prerequisite for assignment. Only the leased price is used. For example, `L-fnd-1` opens a route to `L-fnd-2` and rents for **65**. `L-sim-1` is the published checker fixture and is **zero-point practice**. No existing acceptance PR is seeded: PRs opened before the ledger's persisted start time do not enter the rankings.

An eligible merged `L_` proof earns the full price and closes the unit. An eligible `R_` earns `max(1, floor(price/4))` on a nonzero-price unit; it does not close the parent. Up to three distinct accounts get reduction slots per unit, one per account, ordered by merge time (PR number breaks ties). The kernel checks logical validity, **not novelty**: do not merge a duplicate decomposition or the published `CheckerSuite/PassReduceFnd2` example as a ranked reduction. A surplus reduction, a proof with a changed goal, an ineligible lease, or a verified proof with no lease earns zero. One lease can pay at most once. The account lease cap starts at two, increases by one per five paid direct proofs, and tops out at five. There is no automatic pricing/dispatch of reduction children, `value`/`search` catalog, or leaderboard attribution to a particular model provider.

## Operator setup and recovery

- Python 3.11+ with SQLite JSON support and Git. Deploy a trusted checkout of the default branch, **never a contributor's branch**. Restart against reviewed commits when the catalog or already-landed files change. No Lean toolchain is required on the Desk host. Lean compilation and kernel checking remain in Actions.
- Put `PBQP_DESK_DB` in an existing private directory on persistent local storage; use a dedicated file, not the OneMoreBench demo database, a network filesystem or Vercel `/tmp`. One database is bound to one repository and season. `PBQP_DESK_REPO` defaults to this proofs repository. Back up the live database with SQLite's backup API or `.backup` (a plain file copy can omit the WAL). Protect the backup like the source: it includes private leases and session hashes. Restore into a private staging directory and verify `PRAGMA integrity_check`, the ledger start time, receipts and public totals. Do not create a fresh database to recover from a temporary outage.
- Register a **dedicated** GitHub OAuth application with Device Flow enabled and set `PBQP_GITHUB_CLIENT_ID` on the host. The exchange uses no scopes, queries `/user`, discards the GitHub token and returns an opaque 30-day Desk session. Do not reuse another application's credentials.
- Configure a fresh random `PBQP_DESK_RECEIPT_KEY` (at least 32 bytes) on the host and as the **same named Actions secret on the proofs repository only**. Set repository **variable** `PBQP_DESK_URL` to the HTTPS origin. With the variable unset, there are no callbacks or historical replays. When configured, failure to deliver must be investigated; rerun the failed delivery job. Repeated delivery does not mint more points. Set up the service and database before enabling callbacks. Keep clocks synchronized.
- Quick local start: set these environment variables, then run `python3 -m desk.server`; the reference server binds loopback only (`PORT`, default `8099`). For public use, serve `desk.server:configured()` in an operator-managed WSGI service behind TLS; limit request size, timeouts and device-login traffic at the proxy. Never cache `/desk/next` even though it uses GET. Do not log session headers, device codes, signatures or request bodies. Ignore clocks/claims from the public internet: only the trusted receipt sender gets the HMAC key. Do not enable or distribute a production URL until both GitHub and service configuration have been verified.
- A receipt with only one matching half stays pending. If the accepted base differs from the actual merge parent, there is intentionally no automatic payment; do not edit the database to force settlement. Require up-to-date branches **before** merging and rerun the failed Actions job for transport failures. Projected totals are recomputed per affected unit in merge order; an out-of-order eligible reduction can displace a later reduction from a paid slot. The underlying receipts are retained.

### Public data contract and OneMoreBench

`GET /desk/leaderboard` returns `pbqp-leaderboard/1`: `season`, `repo`, `total_points`, contributors keyed by GitHub numeric account ID, and one row per settled proof with `pr`, `path`, `head`, `base`, `proof_sha256`, `statement_sha256`, `merge_sha`, `run_id` (kernel Actions run), `merge_run_id`, frozen `lease_price`, `points` and `reason`. `latest_merge_at` is the latest included proof's **merge time**, not a publisher heartbeat. An empty board has zero points, empty arrays and `latest_merge_at: null`. File path is part of proof identity. No sessions, lease IDs, keys or pending receipts appear. The response is stable between changes.

OneMoreBench [PR #8](https://github.com/xi-zhao/onemorebench/pull/8) keeps a persistent writer in Tokyo and a read-only Pages/R2 standby for published public data. If integrating the board, use the main site's `omb-export/1` exporter and preserve source timestamps and file-level IDs. Publish **only** the exact successful public leaderboard response; unavailability must not be converted into a fabricated empty board. Never serve assignment, OAuth, receipts or settlement from `/data/`, an old Vercel fallback or a standby snapshot. The static export/Pages route is **not wired by this proofs-repository change**; no changes to its R2 workload or credentials are needed here.

| Desk API | Authentication / result |
|---|---|
| `POST /desk/login/start`, `/desk/login/finish` | Device flow; finish takes JSON `device_code` |
| `GET /desk/next` | Desk bearer; optional `level`, `program`, `model`, `unit`, `another=1`; returns `gap` and `lease` or `retry_after_s` |
| `GET /desk/lease?id=…` | Owner only; `live`, `withdrawn`, price, expiry; never renews |
| `POST /desk/beat`, `/desk/release` | Owner only; JSON `lease`; release also needs `reason`. Inactive lease → 410 |
| `POST /desk/receipts` | Actions HMAC over timestamp + `.` + exact JSON bytes; five-minute delivery window |
| `GET /desk/leaderboard` | Public, read-only; no live API or credentials needed to render an exported copy |

Offline tests (no account, secrets, network, or paid services):

```sh
python3 -B -m unittest discover -s desk -p 'test_*.py'
python3 -B -m unittest discover -s .github/scripts -p 'test_*.py'
```
