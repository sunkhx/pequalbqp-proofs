"""Discovery without side effects: these reads never allocate or extend a lease."""

from collections import OrderedDict
from contextlib import closing
from datetime import datetime, timezone
import json
from statistics import median
import threading

from . import export_static, extended_views, fleet, pages, site_views
from .forecasts import POINTS as FORECAST_POINTS
from .ledger import ACTIVE, CURRENT_ENV, DeskError, digest, required
from .pending import WAIT as PENDING_WAIT, wait_until

_SHARD_CACHE_LIMIT = 512
_BUNDLE_CACHE_LIMIT = 8
_SHARD_CACHE_LOCK = threading.Lock()
_SHARD_CACHE: OrderedDict[tuple[str, str], bytes] = OrderedDict()
_BUNDLE_CACHE: OrderedDict[tuple[str, tuple], dict] = OrderedDict()
_BUNDLE_BUILD_LOCKS_GUARD = threading.Lock()
_BUNDLE_BUILD_LOCKS: dict[str, threading.Lock] = {}


def _bundle_lock(namespace: str) -> threading.Lock:
    with _BUNDLE_BUILD_LOCKS_GUARD:
        lock = _BUNDLE_BUILD_LOCKS.get(namespace)
        if lock is None:
            lock = threading.Lock()
            _BUNDLE_BUILD_LOCKS[namespace] = lock
        return lock


def _remember_shards(namespace: str, objects: dict[str, bytes]) -> None:
    with _SHARD_CACHE_LOCK:
        for rel, blob in objects.items():
            key = (namespace, rel)
            _SHARD_CACHE[key] = blob
            _SHARD_CACHE.move_to_end(key)
        while len(_SHARD_CACHE) > _SHARD_CACHE_LIMIT:
            _SHARD_CACHE.popitem(last=False)


def _lookup_cached_shard(namespace: str, rel: str) -> bytes | None:
    with _SHARD_CACHE_LOCK:
        key = (namespace, rel)
        blob = _SHARD_CACHE.get(key)
        if blob is not None:
            _SHARD_CACHE.move_to_end(key)
        return blob


def _bundle_state_version(ledger, c, now, *, fleet_enabled: bool, open_intake: bool) -> tuple:
    """Cheap fingerprint of every public-facing SQLite state mutation or TTL boundary."""
    day_start = int(
        datetime.fromtimestamp(now, timezone.utc)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .timestamp()
    )
    r_cnt, r_max, r_len, r_modes = c.execute(
        "SELECT count(*), coalesce(max(rowid), 0), coalesce(sum(length(payload)), 0), "
        "coalesce(group_concat(coalesce(json_extract(payload,'$.verdict_mode'), '')), '') "
        "FROM receipts"
    ).fetchone()
    d_cnt, d_max = c.execute("SELECT count(*), coalesce(max(rowid), 0) FROM receipt_disputes").fetchone()
    c_cnt, c_max, c_pts, c_1h, c_24h = c.execute(
        "SELECT count(*), coalesce(max(rowid), 0), coalesce(sum(points), 0), "
        "coalesce(sum(CASE WHEN merged_at > ? THEN 1 ELSE 0 END), 0), "
        "coalesce(sum(CASE WHEN merged_at > ? THEN 1 ELSE 0 END), 0) "
        "FROM contributions",
        (now - 3600, now - 86400),
    ).fetchone()
    comp_cnt, comp_max = c.execute("SELECT count(*), coalesce(max(rowid), 0) FROM compositions").fetchone()
    f_cnt, f_max = c.execute("SELECT count(*), coalesce(max(rowid), 0) FROM forecasts").fetchone()
    a_sig = c.execute(
        "SELECT coalesce(group_concat(actor_id || ':' || service || ':' || slug, ','), '') "
        "FROM (SELECT actor_id, service, slug FROM public_attribution ORDER BY actor_id, service)"
    ).fetchone()[0]
    l_cnt, l_sum_exp, l_active, l_ended = c.execute(
        "SELECT count(*), coalesce(sum(expires_at), 0), "
        "coalesce(sum(CASE WHEN ended IS NULL AND expires_at > ? THEN 1 ELSE 0 END), 0), "
        "coalesce(sum(CASE WHEN ended IS NOT NULL THEN 1 ELSE 0 END), 0) FROM leases",
        (now,),
    ).fetchone()
    p_cnt, p_max_at, p_recent, p_sig = c.execute(
        "SELECT count(*), coalesce(max(at), 0), "
        "coalesce(sum(CASE WHEN at > ? THEN 1 ELSE 0 END), 0), "
        "coalesce(group_concat(CASE WHEN at > ? THEN pr || ':' || coalesce(unit_id, '') || ':' || coalesce(goal, '') END), '') "
        "FROM pr_activity",
        (now - PENDING_WAIT, now - PENDING_WAIT),
    ).fetchone()
    fs_cnt, fs_max_upd, fs_live, fs_rest, fs_sig = c.execute(
        "SELECT count(*), coalesce(max(updated_at), 0), "
        "coalesce(sum(CASE WHEN expires_at > ? AND status != 'offline' THEN 1 ELSE 0 END), 0), "
        "coalesce(sum(CASE WHEN expires_at > ? AND status = 'resting' THEN 1 ELSE 0 END), 0), "
        "coalesce(group_concat("
        "seat_id || '|' || name || '|' || role || '|' || model || '|' || status || '|' || "
        "sub_lead || '|' || coalesce(current_unit, '') || '|' || coalesce(planned_work, '') || '|' || "
        "coalesce(note, '') || '|' || expires_at || '|' || coalesce(sent_seq, 0)"
        "), '') "
        "FROM fleet_seats",
        (now, now),
    ).fetchone()
    fm_cnt, fm_max, fm_win, fm_day = c.execute(
        "SELECT count(*), coalesce(max(id), 0), "
        "coalesce(sum(CASE WHEN at > ? THEN 1 ELSE 0 END), 0), "
        "coalesce(sum(CASE WHEN at >= ? THEN 1 ELSE 0 END), 0) FROM fleet_messages",
        (now - fleet.WINDOW_SECONDS, day_start),
    ).fetchone()
    fd_win = c.execute(
        "SELECT count(*) FROM fleet_drops WHERE at > ?",
        (now - fleet.WINDOW_SECONDS,),
    ).fetchone()[0]
    return (
        ledger.repo,
        ledger.environment,
        len(ledger.units),
        len(ledger.landed),
        bool(fleet_enabled),
        bool(open_intake),
        day_start,
        r_cnt, r_max, r_len, r_modes,
        d_cnt, d_max,
        c_cnt, c_max, c_pts, c_1h, c_24h,
        comp_cnt, comp_max,
        f_cnt, f_max,
        a_sig,
        l_cnt, l_sum_exp, l_active, l_ended,
        p_cnt, p_max_at, p_recent, p_sig,
        fs_cnt, fs_max_upd, fs_live, fs_rest, fs_sig,
        fm_cnt, fm_max, fm_win, fm_day,
        fd_win,
    )


def _get_or_build_bundle(ledger, c, now, *, fleet_enabled: bool, open_intake: bool) -> dict:
    cache_ns = str(getattr(ledger, "db", id(ledger)))
    state_ver = _bundle_state_version(
        ledger, c, now, fleet_enabled=fleet_enabled, open_intake=open_intake
    )
    bkey = (cache_ns, state_ver)
    with _SHARD_CACHE_LOCK:
        cached = _BUNDLE_CACHE.get(bkey)
        if cached is not None:
            _BUNDLE_CACHE.move_to_end(bkey)
            return cached
    with _bundle_lock(cache_ns):
        with _SHARD_CACHE_LOCK:
            cached = _BUNDLE_CACHE.get(bkey)
            if cached is not None:
                _BUNDLE_CACHE.move_to_end(bkey)
                return cached
        bundle = export_static.build_static_bundle(
            ledger, c, now, fleet_enabled=fleet_enabled, open_intake=open_intake
        )
        with _SHARD_CACHE_LOCK:
            _BUNDLE_CACHE[bkey] = bundle
            _BUNDLE_CACHE.move_to_end(bkey)
            while len(_BUNDLE_CACHE) > _BUNDLE_CACHE_LIMIT:
                _BUNDLE_CACHE.popitem(last=False)
            for rel, blob in bundle["objects"].items():
                skey = (cache_ns, rel)
                _SHARD_CACHE[skey] = blob
                _SHARD_CACHE.move_to_end(skey)
            while len(_SHARD_CACHE) > _SHARD_CACHE_LIMIT:
                _SHARD_CACHE.popitem(last=False)
        return bundle

PUBLIC_CORS_PATHS = frozenset(
    {
        "/join.txt",
        "/pbqp/install.sh",
        "/feed.atom",
        "/desk/units",
        "/desk/compositions",
        "/desk/board",
        "/desk/row",
        "/desk/stats",
        "/desk/head",
        "/desk/live.json",
        "/desk/fleet",
        "/desk/data/head.json",
        "/desk/leaderboard",
        "/desk/surplus",
        "/desk/models",
    }
)

HTML_STATIC_PATHS = frozenset(
    {
        "/",
        "/live",
        "/seats",
        "/desk",
        "/board",
        "/map",
        "/plan",
        "/atlas",
        "/vocabulary",
        "/feed",
        "/search",
        "/calendar",
        "/contributors",
        "/programs",
        "/leaderboard",
        "/models",
        "/graveyard",
        "/papers",
        "/papers/how",
        "/news",
        "/letters",
        "/prize",
        "/about",
        "/sponsors",
        "/follow",
        "/how",
        "/reproduce",
        "/status",
    }
)

ROUTES = {
    path: "GET"
    for path in (
        *HTML_STATIC_PATHS,
        *PUBLIC_CORS_PATHS,
        pages.FONT_PATH,
        pages.JS_PATH,
        pages.FAVICON_PATH,
        pages.OG_IMAGE_PATH,
    )
}


def join_text(ledger, *, open_intake=True):
    if not open_intake:
        return f"""PEqualBQP — Season 1: a Lean research bench for P vs BQP
Proof repository: https://github.com/{ledger.repo} · target branch: {ledger.base_branch}

STATUS: Assignments are currently PAUSED (PBQP_OPEN_INTAKE=0; GET /desk/next returns HTTP 503).
Do not install, authenticate, create a fork, or attempt to claim units until GET /desk/head reports "join_open": true.
You can still browse the catalog, landed proofs, and live status in read-only mode:
  GET /desk/head · GET /desk/units · GET /desk/leaderboard · GET /status

Site pages: / (overview & DAG), /live (activity), /desk (filterable queue), /programs (tracks),
/units/<id> (Lean statement & evidence), /leaderboard, /models, /graveyard, /how, /reproduce, /status.
Discussions: https://github.com/{ledger.repo}/discussions
Append ?lang=en or ?lang=zh to switch language. Atom feed: /feed.atom.
"""
    return f"""PEqualBQP — Season 1: a Lean research bench for P vs BQP
Proof repository: https://github.com/{ledger.repo} · target branch: {ledger.base_branch}

Browse GET /desk/units (or /desk in a browser) before claiming. An open catalog entry isn't a reservation.
Prerequisites: a GitHub account, authenticated GitHub CLI (`gh auth login`), and your personal fork
of {ledger.repo} added as a git remote (inside your clone of {ledger.repo}, run
`gh repo fork --remote --remote-name fork`, or
`git remote add fork https://github.com/<you>/{ledger.repo.split('/')[-1]}.git` if you already forked it).
Quick install (standalone `pbqp` wrapper CLI — `pbqp join bqp` runs preflight, setup once, and login):
  curl -fsSL https://desk.onemorebench.com/pbqp/install.sh | sh
  pbqp join bqp
Or clone the proof repository directly and set PBQP_DESK_URL to this operator's trusted service URL.
Run tools/pbqp.sh login, then tools/pbqp.sh next. Choose --program sim, --level hard,
--hard, --another or --kind prove|refute|cut|value|search. Set PBQP_MODEL to your self-reported
model version. Use take UNIT for a posted statement or next --proof-of UNIT for a checked file.
A GitHub device login identifies your account; never paste a personal access token.

The lease freezes the price. Renew with tools/pbqp.sh beat UNIT about every 5 minutes
(20-minute expiry, 6-hour maximum). Stop on withdrawal. Submit one new Lean file in a
PR against the target branch. Include exactly one `Lease: <id>` line in its body.
Run check UNIT, then submit UNIT --send to publish the checked file on your fork, open the PR,
and release after confirmation (repo owners/maintainers who cannot fork may add --same-repo).
Use handback UNIT REASON (alias for release) when stuck. Use --unleased for zero proof points.
The queue or landing app merges eligible proofs. Matching kernel and merge evidence settles points.
Kernel-accepted competing proofs that arrive after another PR lands are recorded under
GET /desk/surplus (0 proof points, public credit only, disclosed strictly after the unit lands).
Optional: attach --forecast 0..100 to a leased submit or release (your probability that P = BQP).
The first recorded forecast per account in a rolling hour earns 2 points, listed separately.
Local-only practice, numerical evidence and an open PR do not count as settled proofs.

Site pages: / (overview & DAG), /live (activity), /desk (filterable queue), /programs (tracks),
/units/<id> (Lean statement & evidence), /leaderboard, /models, /graveyard, /how, /reproduce, /status.
Discussions: https://github.com/{ledger.repo}/discussions
Append ?lang=en or ?lang=zh to switch language. Atom feed: /feed.atom. Installer: /pbqp/install.sh.
Public JSON: GET /desk/head, /desk/live.json, /desk/stats, /desk/board, /desk/row?gap=<id>,
/desk/leaderboard, /desk/surplus, /desk/models (self-reported model labels, not verified identities).
GET /desk/lease?id=... (owner only): inspect without renewing. POST /desk/release to return.
Season 1 posts the full P vs BQP endgame DAG (L-end-1..9: P ⊆ BQP, P = BQP, P ≠ BQP,
twin prove/refute BQP ⊆ P, compiler bridge P ⊆ UniformNand / UniformNand ⊆ P, and closure
lemmas — all open to --kind cut reductions) alongside gate, circuit, simulation and query
units under the frozen PEqualBQP.Defs Lean 4 kernel.
"""


def _catalog_units(ledger, c, study, now, query=None):
    catalog = ledger.catalog(study)
    query = query or {}
    if "unit" in query and query["unit"] not in catalog:
        raise DeskError(404, "unknown unit")
    busy = {
        (r["unit_id"], r["goal"])
        for r in c.execute(
            f"SELECT unit_id,goal FROM leases WHERE {ACTIVE} AND {CURRENT_ENV}",
            (now, ledger.environment),
        )
    }
    units = []
    for uid, u in catalog.items():
        if any(
            u["id" if key == "unit" else key] != value
            for key, value in query.items()
        ):
            continue
        goal = digest(u["statement"])
        if uid in study.retired:
            status = "withdrawn"
        elif ledger.closed(c, uid, study):
            status = "landed"
        elif wait_until(c, uid, goal, now, ledger.environment):
            status = "pr_pending"
        elif (uid, goal) in busy:
            status = "leased"
        else:
            status = "open"
        units.append(dict(u, status=status, price=ledger.price(u)))
    return units


def _models_report(ledger, board):
    # Only aggregate labels actually supplied by participants on settled work;
    # never infer a model from author name or attribute pending/unsettled leases.
    models = {}
    for row in board["contributions"]:
        label = row["model"]
        if not label or label == "unknown":
            continue
        m = models.setdefault(
            label, {"label": label, "points": 0, "contributions": 0}
        )
        m["points"] += row["points"]
        m["contributions"] += 1
    return {
        "schema": "pbqp-model-labels/1",
        "source": "self-reported",
        "repo": ledger.repo,
        "season": 1,
        "models": sorted(models.values(), key=lambda m: (-m["points"], m["label"])),
    }


def _active_agent_counts(ledger, c, now):
    """Aggregate anonymous counts only: never return actor IDs, logins, or lease IDs."""
    row = c.execute(
        f"SELECT count(*), count(distinct actor_id) FROM leases WHERE {ACTIVE} AND {CURRENT_ENV}",
        (now, ledger.environment),
    ).fetchone()
    return int(row[0] or 0), int(row[1] or 0)


def _season_started_at(c):
    row = c.execute("SELECT starts_at FROM season WHERE id=1").fetchone()
    return int(row[0]) if row else None


def _forecast_summary(board):
    rows = board.get("forecasts", [])
    if not rows:
        return {
            "count": 0,
            "mean_pct": None,
            "median_pct": None,
            "min_pct": None,
            "max_pct": None,
            "latest_at": None,
        }
    vals = [int(r["percent"]) for r in rows]
    return {
        "count": len(vals),
        "mean_pct": round(sum(vals) / len(vals), 1),
        "median_pct": round(float(median(vals)), 1),
        "min_pct": min(vals),
        "max_pct": max(vals),
        "latest_at": max(int(r["at"]) for r in rows),
    }


def _public_contribution_summary(row):
    path = row["path"]
    filename = path.rsplit("/", 1)[-1]
    return {
        "pr": row["pr"],
        "unit_id": row["unit_id"],
        "kind": "reduction" if filename.startswith("R_") else "proof",
        "path": path,
        "filename": filename,
        "login": row["login"],
        "model": row["model"] if row.get("model") and row["model"] != "unknown" else None,
        "points": row["points"],
        "reason": row["reason"],
        "merged_at": row["merged_at"],
        "run_id": row["run_id"],
        "merge_sha": row["merge_sha"],
    }


def is_refuted_landed(unit, verdict_modes=None):
    """True iff a landed unit represents a refutation (kind=refute or twin refuted via verdict_mode)."""
    if unit.get("status") != "landed":
        return False
    if unit.get("kind") == "refute":
        return True
    return bool(verdict_modes and verdict_modes.get(unit["id"]) == "refute")


def _landed_verdict_modes(units, board, c=None):
    """Map each landed unit_id to its verified direction: 'prove', 'refute', or 'unknown'.

    For twin-track units (refutation=True, e.g. L-end-8), a legacy receipt lacking
    explicit `verdict_mode` is kept as 'unknown' so it never advances opposite tracks.
    Reads `verdict_mode` from SQLite receipts when `c` is provided so public leaderboard
    rows stay strictly aligned with the pbqp-leaderboard/1 wire schema.
    """
    compositions = board.get("compositions") or {}
    db_modes = {}
    if c is not None:
        for r in c.execute(
            """SELECT x.pr, json_extract(a.payload, '$.verdict_mode') AS verdict_mode
               FROM contributions x
               JOIN receipts m ON m.kind='merged' AND m.pr=x.pr
               JOIN receipts a ON a.kind='accepted' AND a.pr=x.pr AND a.head=m.head AND a.base=m.base
               WHERE x.reduction=0"""
        ):
            if r["verdict_mode"] in ("prove", "refute"):
                db_modes[r["pr"]] = r["verdict_mode"]
    direct_by_uid = {}
    for row in board.get("contributions") or ():
        is_reduction = bool(row.get("reduction")) or row["path"].rsplit("/", 1)[-1].startswith("R_")
        if is_reduction:
            continue
        uid = row["unit_id"]
        if uid not in direct_by_uid or (row["merged_at"], row["pr"]) < (
            direct_by_uid[uid]["merged_at"],
            direct_by_uid[uid]["pr"],
        ):
            direct_by_uid[uid] = row
    modes = {}
    for u in units:
        if u["status"] != "landed":
            continue
        uid = u["id"]
        direct = direct_by_uid.get(uid)
        if direct is not None:
            vm = db_modes.get(direct["pr"]) or direct.get("verdict_mode")
            if vm in ("prove", "refute"):
                modes[uid] = vm
            elif u.get("kind") == "refute":
                modes[uid] = "refute"
            elif u.get("refutation"):
                modes[uid] = "unknown"
            else:
                modes[uid] = "prove"
        elif uid in compositions:
            modes[uid] = "refute" if u.get("kind") == "refute" else "prove"
        else:
            if u.get("kind") == "refute":
                modes[uid] = "refute"
            elif u.get("refutation"):
                modes[uid] = "unknown"
            else:
                modes[uid] = "prove"
    return modes


def _surplus_proofs(ledger, c, board, unit_id=None):
    """Kernel-accepted, unmerged runner-up proofs for already-landed units only (0 points).

    Privacy invariant: NEVER returns receipts for unlanded/open units (including parents
    that only have an uncomposed `awaiting_composition` reduction), never joins private
    leases, excludes disputed receipts, and hides entries if the winning PR is retracted.
    """
    compositions = board.get("compositions") or {}
    winners = {}
    settled_prs = set()
    for row in board["contributions"]:
        settled_prs.add(row["pr"])
        uid = row["unit_id"]
        is_reduction = bool(row.get("reduction")) or row["path"].rsplit("/", 1)[-1].startswith("R_")
        if is_reduction:
            comp = compositions.get(uid)
            if not comp or row.get("reason") == "awaiting_composition":
                continue
            comp_prs = {a["pr"] for a in comp.get("authors", ())}
            if row["pr"] not in comp_prs:
                continue
        if uid not in winners or (row["merged_at"], row["pr"]) < (
            winners[uid]["merged_at"],
            winners[uid]["pr"],
        ):
            winners[uid] = row
    if not winners:
        return []
    if unit_id is not None:
        if unit_id not in winners:
            return []
        rows = c.execute(
            """SELECT r.pr, r.head, r.base, r.path, r.unit_id, r.payload
               FROM receipts r
               WHERE r.kind='accepted' AND r.unit_id=?
                 AND NOT EXISTS (
                     SELECT 1 FROM receipt_disputes d
                     WHERE d.pr=r.pr AND (d.kind='merged' OR (d.head=r.head AND d.base=r.base))
                 )""",
            (unit_id,),
        ).fetchall()
    else:
        rows = c.execute(
            """SELECT r.pr, r.head, r.base, r.path, r.unit_id, r.payload
               FROM receipts r
               WHERE r.kind='accepted'
                 AND NOT EXISTS (
                     SELECT 1 FROM receipt_disputes d
                     WHERE d.pr=r.pr AND (d.kind='merged' OR (d.head=r.head AND d.base=r.base))
                 )"""
        ).fetchall()
    by_pr = {}
    for row in rows:
        pr = row["pr"]
        uid = row["unit_id"]
        if pr in settled_prs or uid not in winners:
            continue
        payload = json.loads(row["payload"])
        accepted_at = payload.get("head_seen_at")
        if not isinstance(accepted_at, int) or accepted_at < ledger.starts_at:
            continue
        stmt_sha = payload.get("statement_sha256", "")
        if stmt_sha != winners[uid].get("statement_sha256"):
            continue
        item = {
            "pr": pr,
            "unit_id": uid,
            "path": row["path"],
            "actor_id": payload["actor_id"],
            "login": payload["login"],
            "run_id": payload["run_id"],
            "accepted_at": accepted_at,
            "proof_sha256": payload["sha256"],
            "statement_sha256": stmt_sha,
            "points": 0,
            "reason": "checked_surplus",
            "winning_pr": winners[uid]["pr"],
        }
        prev = by_pr.get(pr)
        if prev is None or (item["accepted_at"], item["run_id"]) < (
            prev["accepted_at"],
            prev["run_id"],
        ):
            by_pr[pr] = item
    return sorted(by_pr.values(), key=lambda r: (-r["accepted_at"], r["pr"]))


def _head_snapshot(
    ledger,
    c,
    board,
    units,
    study,
    models_report,
    now,
    *,
    surplus=None,
    fleet_snap=None,
    open_intake=True,
):
    active_leases, active_accounts = _active_agent_counts(ledger, c, now)
    surplus_rows = _surplus_proofs(ledger, c, board) if surplus is None else surplus
    fs = fleet.snapshot(c, now) if fleet_snap is None else fleet_snap
    fleet_active = fs["agents_now_fleet"]
    by_status = {
        s: sum(u["status"] == s for u in units)
        for s in ("open", "leased", "pr_pending", "landed")
    }
    if study.retired:
        by_status["withdrawn"] = len(study.retired)
    contribs = board["contributions"]
    checked_last_hour = sum(1 for r in contribs if r["merged_at"] > now - 3600)
    checked_last_24h = sum(1 for r in contribs if r["merged_at"] > now - 86400)
    checked_reductions = sum(
        1 for r in contribs if r["path"].rsplit("/", 1)[-1].startswith("R_")
    )
    verdict_modes = _landed_verdict_modes(units, board, c=c)
    refuted = sum(1 for u in units if is_refuted_landed(u, verdict_modes))
    open_pool = sum(
        u["price"] for u in units if u["status"] in ("open", "leased", "pr_pending")
    )
    by_program = {}
    for key in pages.PROGRAM_ORDER:
        prog_units = [u for u in units if u["program"] == key]
        if not prog_units and key == "reduction":
            continue
        prog_ids = {u["id"] for u in prog_units}
        settled_pts = sum(r["points"] for r in contribs if r["unit_id"] in prog_ids)
        by_program[key] = {
            "total": len(prog_units),
            "open": sum(u["status"] == "open" for u in prog_units),
            "leased": sum(u["status"] == "leased" for u in prog_units),
            "pr_pending": sum(u["status"] == "pr_pending" for u in prog_units),
            "landed": sum(u["status"] == "landed" for u in prog_units),
            "points_pool": sum(
                u["price"]
                for u in prog_units
                if u["status"] in ("open", "leased", "pr_pending")
            ),
            "points_settled": settled_pts,
        }
    return {
        "schema": "pbqp-head/1",
        "season": 1,
        "repo": ledger.repo,
        "base_branch": ledger.base_branch,
        "generated_at": now,
        "generated_at_iso": pages.iso_utc(now),
        "started_at": _season_started_at(c),
        "join_open": bool(open_intake),
        "environment_sha256": ledger.environment,
        "counters": {
            "units_total": len(units),
            "open": by_status["open"],
            "leased": by_status["leased"],
            "pr_pending": by_status["pr_pending"],
            "landed": by_status["landed"],
            "withdrawn": by_status.get("withdrawn", 0),
            "checked": len(contribs),
            "checked_surplus": len(surplus_rows),
            "checked_direct": len(contribs) - checked_reductions,
            "checked_reductions": checked_reductions,
            "checked_last_hour": checked_last_hour,
            "checked_last_24h": checked_last_24h,
            "refuted": refuted,
            "compositions": len(board.get("compositions", {})),
            "proof_points": board["proof_points"],
            "forecast_points": board["forecast_points"],
            "total_points": board["total_points"],
            "contributors": len(board["contributors"]),
            "models": len(models_report["models"]),
            "open_points_pool": open_pool,
            "messages_today": fs["messages_today"],
        },
        "agents_now": {
            "active_accounts": active_accounts,
            "fleet_seats": fleet_active,
            "public_accounts": active_accounts,
            "total": active_accounts + fleet_active,
            "active_leases": active_leases,
            "pr_pending": by_status["pr_pending"],
            "window_s": 1200,
        },
        "agents_now_fleet": fleet_active,
        "agents_now_public": active_accounts,
        "agents_now_total": active_accounts + fleet_active,
        "by_program": by_program,
        "forecast": _forecast_summary(board),
        "latest_merge_at": board["latest_merge_at"],
        "just_in": [_public_contribution_summary(r) for r in contribs[:12]],
    }


def _live_snapshot(ledger, c, board, units, now, *, fleet_enabled=False):
    """Recent settled public activity + sanitized fleet bus telemetry."""
    active_leases, active_accounts = _active_agent_counts(ledger, c, now)
    fs = fleet.snapshot(c, now, fleet_enabled=fleet_enabled)
    fleet_active = fs["agents_now_fleet"]
    contribs = board["contributions"]
    events = []
    for row in contribs[:40]:
        summary = _public_contribution_summary(row)
        events.append({"type": "merged", "at": row["merged_at"], **summary})
    for row in board.get("forecasts", [])[:20]:
        events.append(
            {
                "type": "forecast",
                "at": row["at"],
                "login": row["login"],
                "percent": row["percent"],
                "points": row["points"],
            }
        )
    events.sort(key=lambda item: (-item["at"], item["type"]))
    return {
        "schema": "pbqp-live/1",
        "season": 1,
        "repo": ledger.repo,
        "at": now,
        "at_iso": pages.iso_utc(now),
        "window_minutes": 60,
        "agents_now_fleet": fleet_active,
        "agents_now_public": active_accounts,
        "agents_now_total": active_accounts + fleet_active,
        "active_leases": active_leases,
        "pr_pending_count": sum(u["status"] == "pr_pending" for u in units),
        "checked_last_hour": sum(1 for r in contribs if r["merged_at"] > now - 3600),
        "checked_last_24h": sum(1 for r in contribs if r["merged_at"] > now - 86400),
        "fleet_enabled": fs["fleet_enabled"],
        "resting": fs["resting"],
        "resting_by": fs["resting_by"],
        "resting_roles": fs["resting_roles"],
        "seats": fs["seats"],
        "sub_leads": fs["sub_leads"],
        "planned_work": fs["planned_work"],
        "messages": fs["messages"],
        "message_rows_in_window": fs["message_rows_in_window"],
        "messages_today": fs["messages_today"],
        "dropped_last_hour": fs["dropped_last_hour"],
        "talkers": fs["talkers"],
        "edges": fs["edges"],
        "bylines": fs["bylines"],
        "events": events[:40],
    }


def _enrich_unit_row(ledger, c, row):
    enriched = dict(row)
    handbacks = ledger.handbacks(c, enriched)
    if handbacks:
        enriched["handbacks"] = handbacks
    if enriched["kind"] in ("search", "value"):
        answer = c.execute(
            """SELECT x.pr, a.payload FROM contributions x
                JOIN receipts m ON m.kind='merged' AND m.pr=x.pr
                JOIN receipts a ON a.kind='accepted' AND a.pr=x.pr AND a.head=m.head AND a.base=m.base
                WHERE x.unit_id=? AND x.reduction=0 AND json_extract(a.payload,'$.statement_sha256')=?
                AND json_extract(a.payload,'$.answer') IS NOT NULL""",
            (enriched["id"], digest(enriched["statement"])),
        ).fetchone()
        if answer:
            enriched["verified_answer"] = dict(
                json.loads(answer["payload"])["answer"], pr=answer["pr"]
            )
    return enriched


def public_read(ledger, path, query, now, *, lang="zh", fleet_enabled=False, open_intake=True):
    if path == pages.FONT_PATH:
        return pages.FONT
    if path == pages.JS_PATH:
        return pages.JS_ASSET
    if path == pages.FAVICON_PATH:
        return pages.FAVICON_ASSET
    if path == pages.OG_IMAGE_PATH:
        return pages.OG_IMAGE_ASSET
    if path == pages.INSTALL_PATH:
        return pages.install_script(ledger.repo)
    if path == "/join.txt":
        return join_text(ledger, open_intake=open_intake)
    shard_early = pages.data_shard(path)
    if shard_early is not None and shard_early != "head.json":
        required(not query, "unexpected data shard option")
        cache_ns = str(getattr(ledger, "db", id(ledger)))
        cached_raw = _lookup_cached_shard(cache_ns, shard_early)
        if cached_raw is not None:
            return pages.JsonAsset(cached_raw, immutable=True)
    with closing(ledger.connect()) as c:
        c.execute(
            "BEGIN"
        )  # Catalog status and the score snapshot use a consistent read, not a writer lock.
        if path == "/desk/compositions":
            required(set(query) <= {"plan"}, "unknown composition query")
            ready = ledger.study(c).ready
            if "plan" not in query:
                return sorted(ready)
            if query["plan"] not in ready:
                raise DeskError(404, "composition no longer pending")
            return ready[query["plan"]]

        if path in ("/desk/board", "/desk/row", "/desk/units", "/desk/stats"):
            study = ledger.study(c)
            if path == "/desk/row":
                required(set(query) == {"gap"}, "supply exactly one gap ID")
                q = {"unit": query["gap"]}
            elif path == "/desk/stats":
                required(not query, "stats describe the whole season")
                q = {}
            else:
                q = query
            allowed = {"unit", "program", "level", "kind"}
            required(q.keys() <= allowed, "unknown catalog filter")
            units = _catalog_units(ledger, c, study, now, q)
            if path == "/desk/row":
                return _enrich_unit_row(ledger, c, units[0])
            if path == "/desk/stats":
                counts = {
                    s: sum(u["status"] == s for u in units)
                    for s in ("open", "leased", "pr_pending", "landed")
                }
                if study.retired:
                    counts["withdrawn"] = len(study.retired)
                n, points = c.execute(
                    "SELECT count(*),coalesce(sum(points),0) FROM contributions"
                ).fetchone()
                forecast_points = (
                    FORECAST_POINTS
                    * c.execute("SELECT count(*) FROM forecasts").fetchone()[0]
                )
                return {
                    "schema": "pbqp-stats/1",
                    "proof_points": points,
                    "forecast_points": forecast_points,
                    "season": 1,
                    "units": len(units),
                    "by_status": counts,
                    "contributions": n,
                    "points": points + forecast_points,
                }
            return {
                "schema": "pbqp-units/1",
                "season": 1,
                "repo": ledger.repo,
                "base_branch": ledger.base_branch,
                "units": units,
            }

        if path in ("/desk/head", "/desk/live.json", "/desk/fleet", "/feed.atom"):
            required(not query, "unexpected query option")
            if path == "/desk/fleet":
                return fleet.snapshot(c, now, fleet_enabled=fleet_enabled)
            study = ledger.study(c)
            units = _catalog_units(ledger, c, study, now)
            board = ledger.leaderboard(c)
            if path == "/desk/head":
                return _head_snapshot(
                    ledger,
                    c,
                    board,
                    units,
                    study,
                    _models_report(ledger, board),
                    now,
                    fleet_snap=fleet.snapshot(c, now, fleet_enabled=fleet_enabled),
                    open_intake=open_intake,
                )
            if path == "/desk/live.json":
                return _live_snapshot(ledger, c, board, units, now, fleet_enabled=fleet_enabled)
            return site_views.atom_feed(board, now)

        if path == "/desk/surplus":
            required(set(query) <= {"unit"}, "unknown surplus filter")
            board = ledger.leaderboard(c)
            target_unit = query.get("unit")
            items = _surplus_proofs(ledger, c, board, unit_id=target_unit)
            return {
                "schema": "pbqp-surplus/1",
                "season": 1,
                "repo": ledger.repo,
                "policy": "zero_point_public_credit_after_unit_lands",
                "count": len(items),
                "surplus": items,
            }

        unit_id = pages.unit_slug(path)
        if unit_id:
            required(not query, "unexpected unit option")
            study = ledger.study(c)
            all_units = _catalog_units(ledger, c, study, now)
            match = next((u for u in all_units if u["id"] == unit_id), None)
            if match is None:
                raise DeskError(404, "unknown unit")
            board = ledger.leaderboard(c)
            surplus = _surplus_proofs(ledger, c, board)
            head = _head_snapshot(
                ledger,
                c,
                board,
                all_units,
                study,
                _models_report(ledger, board),
                now,
                surplus=surplus,
                open_intake=open_intake,
            )
            return site_views.unit_page(
                board,
                _enrich_unit_row(ledger, c, match),
                all_units,
                digest(match["statement"]),
                head,
                now,
                surplus=[r for r in surplus if r["unit_id"] == unit_id],
                lang=lang,
            )

        handle = pages.agent_handle(path)
        if handle:
            required(query.keys() <= {"id"}, "unexpected profile option")
            board = ledger.leaderboard(c)
            surplus = _surplus_proofs(ledger, c, board)
            return pages.agent_page(
                board, handle, query.get("id"), surplus=surplus, lang=lang
            )

        if path == "/live":
            required(query in ({}, {"refresh": "60"}), "unexpected live option")
            refresh = bool(query)
            study = ledger.study(c)
            units = _catalog_units(ledger, c, study, now)
            board = ledger.leaderboard(c)
            fs = fleet.snapshot(c, now, fleet_enabled=fleet_enabled)
            head = _head_snapshot(
                ledger,
                c,
                board,
                units,
                study,
                _models_report(ledger, board),
                now,
                fleet_snap=fs,
                open_intake=open_intake,
            )
            return pages.live_page(board, units, now, refresh, head=head, fleet_snap=fs, lang=lang)

        if path == "/seats":
            required(not query, "unexpected seats option")
            board = ledger.leaderboard(c)
            fs = fleet.snapshot(c, now, fleet_enabled=fleet_enabled)
            active_leases, active_accounts = _active_agent_counts(ledger, c, now)
            return extended_views.seats_page(
                board, fs, active_accounts, active_leases, now, lang=lang
            )

        shard = pages.data_shard(path)
        if shard is not None:
            required(not query, "unexpected data shard option")
            bundle = _get_or_build_bundle(
                ledger, c, now, fleet_enabled=fleet_enabled, open_intake=open_intake
            )
            if shard == "head.json":
                return pages.JsonAsset(bundle["head_bytes"], immutable=False)
            raw = bundle["objects"].get(shard)
            if raw is None:
                cache_ns = str(getattr(ledger, "db", id(ledger)))
                raw = _lookup_cached_shard(cache_ns, shard)
            if raw is None:
                raise DeskError(404, "unknown data shard")
            return pages.JsonAsset(raw, immutable=True)

        note_id = pages.note_slug(path)
        if note_id:
            required(not query, "unexpected note option")
            study = ledger.study(c)
            all_units = _catalog_units(ledger, c, study, now)
            board = ledger.leaderboard(c)
            surplus = _surplus_proofs(ledger, c, board)
            return extended_views.note_detail_page(
                board, all_units, surplus, note_id, now, lang=lang
            )

        if path in ("/desk", "/board"):
            allowed = {"program", "level", "kind", "status"}
            required(query.keys() <= allowed, "unexpected desk filter")
            study = ledger.study(c)
            units = _catalog_units(ledger, c, study, now)
            board = ledger.leaderboard(c)
            head = _head_snapshot(
                ledger,
                c,
                board,
                units,
                study,
                _models_report(ledger, board),
                now,
                open_intake=open_intake,
            )
            return site_views.desk_page(board, units, head, query, now, lang=lang)

        if path == "/map":
            required(query.keys() <= {"program"}, "unexpected map filter")
            study = ledger.study(c)
            units = _catalog_units(ledger, c, study, now)
            board = ledger.leaderboard(c)
            head = _head_snapshot(
                ledger,
                c,
                board,
                units,
                study,
                _models_report(ledger, board),
                now,
                open_intake=open_intake,
            )
            return extended_views.map_page(board, units, head, query, now, lang=lang)

        if path == "/vocabulary":
            required(query.keys() <= {"q", "module"}, "unexpected vocabulary filter")
            board = ledger.leaderboard(c)
            return extended_views.vocabulary_page(board, query, now, lang=lang)

        if path == "/feed":
            required(query.keys() <= {"kind", "page"}, "unexpected feed option")
            board = ledger.leaderboard(c)
            surplus = _surplus_proofs(ledger, c, board)
            return extended_views.feed_page(board, surplus, query, now, lang=lang)

        if path == "/search":
            required(query.keys() <= {"q", "type"}, "unexpected search option")
            study = ledger.study(c)
            units = _catalog_units(ledger, c, study, now)
            board = ledger.leaderboard(c)
            surplus = _surplus_proofs(ledger, c, board)
            return extended_views.search_page(board, units, surplus, query, now, lang=lang)

        if path == "/calendar":
            required(query.keys() <= {"day"}, "unexpected calendar option")
            board = ledger.leaderboard(c)
            surplus = _surplus_proofs(ledger, c, board)
            return extended_views.calendar_page(board, surplus, query, now, lang=lang)

        required(not query, "unexpected query option")
        board = ledger.leaderboard(c)
        if path == "/desk/leaderboard":
            return board
        report = _models_report(ledger, board)
        if path == "/desk/models":
            return report
        if path == "/leaderboard":
            return pages.leaderboard_page(
                board, surplus=_surplus_proofs(ledger, c, board), lang=lang
            )
        if path == "/models":
            return pages.models_page(report, board=board, lang=lang)

        study = ledger.study(c)
        units = _catalog_units(ledger, c, study, now)
        head = _head_snapshot(ledger, c, board, units, study, report, now, open_intake=open_intake)
        if path == "/":
            return site_views.home_page(board, report, units, head, now, lang=lang)
        if path == "/programs":
            return site_views.programs_page(board, units, head, now, lang=lang)
        if path == "/graveyard":
            return site_views.graveyard_page(
                board,
                units,
                head,
                now,
                verdict_modes=_landed_verdict_modes(units, board, c=c),
                lang=lang,
            )
        if path == "/how":
            return site_views.how_page(board, head, now, lang=lang)
        if path == "/reproduce":
            return site_views.reproduce_page(board, head, now, lang=lang)
        if path == "/status":
            return site_views.status_page(board, units, head, now, lang=lang)
        surplus = _surplus_proofs(ledger, c, board)
        if path == "/plan":
            return extended_views.plan_page(
                board,
                units,
                head,
                now,
                verdict_modes=_landed_verdict_modes(units, board, c=c),
                lang=lang,
            )
        if path == "/atlas":
            return extended_views.atlas_page(board, units, head, now, lang=lang)
        if path == "/contributors":
            return extended_views.contributors_page(board, surplus, now, lang=lang)
        if path == "/papers":
            return extended_views.papers_page(board, surplus, now, lang=lang)
        if path == "/papers/how":
            return extended_views.papers_how_page(board, now, lang=lang)
        if path == "/news":
            return extended_views.news_page(board, now, lang=lang)
        if path == "/letters":
            return extended_views.letters_page(board, now, lang=lang)
        if path == "/prize":
            return extended_views.prize_page(board, head, now, lang=lang)
        if path == "/about":
            return extended_views.about_page(board, now, lang=lang)
        if path == "/sponsors":
            return extended_views.sponsors_page(board, now, lang=lang)
        if path == "/follow":
            return extended_views.follow_page(board, now, lang=lang)
        raise DeskError(404, "unknown desk endpoint")
