"""SQLite is the serialization boundary for assignment, receipt replay and awards."""

from collections import Counter
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import re
import secrets
import sqlite3
import time

from . import pending
from .lease_time import covered

WINDOW, MAX_AGE, COOLDOWN = 20 * 60, 6 * 3600, 3600
PRICES = {"warmup": 15, "solid": 45, "hard": 140, "open": 420}
REASONS = {
    "hypothesis_too_weak",
    "missing_lemma",
    "statement_seems_false",
    "does_not_elaborate",
    "out_of_time",
    "other",
    "reduced",
    "submitted",
}
PREFIX = "lean/PEqualBQP/Outside/"
# Settlement follows the current contribution projection, including after a replay.
PAID = "EXISTS (SELECT 1 FROM contributions WHERE lease_id=leases.id AND points>0)"
# A new grant is final for dispatch even if a replay later revokes the old payout.
SUPERSEDED = "EXISTS (SELECT 1 FROM leases newer WHERE newer.unit_id=leases.unit_id AND newer.rowid>leases.rowid)"
ACTIVE = f"ended IS NULL AND expires_at>? AND NOT {PAID} AND NOT {SUPERSEDED}"


class DeskError(Exception):
    def __init__(self, status, message, **details):
        super().__init__(message)
        self.status, self.details = status, details


def required(ok, message):
    if not ok:
        raise DeskError(400, message)


def digest(statement):
    return sha256(statement.encode("utf-8")).hexdigest()


SCHEMA = (
    pending.SCHEMA
    + """
CREATE TABLE IF NOT EXISTS season (
 id INTEGER PRIMARY KEY CHECK(id=1), repo TEXT NOT NULL, starts_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS leases (
 id TEXT PRIMARY KEY, unit_id TEXT NOT NULL, actor_id INTEGER NOT NULL, login TEXT NOT NULL,
 model TEXT NOT NULL, price INTEGER NOT NULL, goal TEXT NOT NULL, issued_at INTEGER NOT NULL,
 expires_at INTEGER NOT NULL, ended INTEGER, reason TEXT
);
CREATE INDEX IF NOT EXISTS lease_unit ON leases(unit_id,expires_at);
CREATE INDEX IF NOT EXISTS lease_owner ON leases(actor_id,issued_at);
CREATE TABLE IF NOT EXISTS head_witnesses (
 pr INTEGER NOT NULL, head TEXT NOT NULL, actor_id INTEGER NOT NULL, seen_at INTEGER NOT NULL,
 run_id INTEGER NOT NULL, PRIMARY KEY(pr,head,actor_id)
);
CREATE TABLE IF NOT EXISTS receipt_disputes (
 pr INTEGER NOT NULL, head TEXT NOT NULL, base TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(pr,head,base,kind,payload)
);
CREATE TABLE IF NOT EXISTS receipts (
 kind TEXT NOT NULL, pr INTEGER NOT NULL, head TEXT NOT NULL, base TEXT NOT NULL,
 path TEXT NOT NULL, unit_id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(kind,pr,head,base)
);
CREATE UNIQUE INDEX IF NOT EXISTS merged_once ON receipts(pr) WHERE kind='merged';
CREATE INDEX IF NOT EXISTS receipts_by_unit ON receipts(unit_id);
CREATE INDEX IF NOT EXISTS landed_path ON receipts(path) WHERE kind='merged';
CREATE TABLE IF NOT EXISTS contributions (
 pr INTEGER PRIMARY KEY, unit_id TEXT NOT NULL, path TEXT NOT NULL UNIQUE, actor_id INTEGER NOT NULL,
 login TEXT NOT NULL, head TEXT NOT NULL, merge_sha TEXT NOT NULL, run_id INTEGER NOT NULL,
 merged_at INTEGER NOT NULL, reduction INTEGER NOT NULL, points INTEGER NOT NULL,
 reason TEXT NOT NULL, lease_id TEXT, model TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS single_paid_claim ON contributions(lease_id) WHERE points>0;
"""
)


class Ledger:
    def __init__(
        self, db, units, repo, landed=(), *, clock=time.time, base_branch="main"
    ):
        self.db, self.repo, self.base_branch = db, repo, base_branch
        self.units = {u["id"]: u for u in units}
        if len(self.units) != len(units) or not units:
            raise ValueError("a nonempty catalog with unique units is required")
        self.downstream = Counter(d for u in units for d in u.get("depends_on", []))
        if set(self.downstream) - self.units.keys():
            raise ValueError("unrecognized catalog dependency")
        for u in units:
            if (
                not re.fullmatch(r"L-[a-z0-9]+(?:-[a-z0-9]+)+", u["id"])
                or u["level"] not in PRICES
            ):
                raise ValueError("invalid unit or level")
        self.landed = set(landed)
        with closing(self.connect()) as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            c.execute(
                "INSERT OR IGNORE INTO season VALUES (1,?,?)", (repo, int(clock()))
            )
            bound_repo, self.starts_at = c.execute(
                "SELECT repo,starts_at FROM season WHERE id=1"
            ).fetchone()
            if bound_repo != repo:
                raise ValueError("ledger is already bound to another repository")
            if c.execute(
                "SELECT 1 FROM leases WHERE reason='settled' LIMIT 1"
            ).fetchone():
                raise ValueError(
                    "legacy settled lease may hide a user release; preserve the database "
                    "and reconcile it offline; do not reset it"
                )

    def connect(self):
        c = sqlite3.connect(self.db, isolation_level=None, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    @contextmanager
    def tx(self):
        with closing(self.connect()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            yield c

    def price(self, u):
        if u.get("practice_only"):
            return 0
        return PRICES[u["level"]] + min(80, self.downstream[u["id"]] * 20)

    def closed(self, c, unit):
        path = PREFIX + unit.replace("-", "_") + ".lean"
        # A landed filename is no longer available even if the other receipt is delayed.
        return (
            path in self.landed
            or c.execute(
                "SELECT 1 FROM receipts WHERE path=? AND kind='merged'", (path,)
            ).fetchone()
            is not None
        )

    def withdrawn(self, c, lease):
        unit = self.units.get(lease["unit_id"])
        return (
            unit is None
            or digest(unit["statement"]) != lease["goal"]
            or self.closed(c, unit["id"])
        )

    def lease(self, c, lid, actor, now):
        r = c.execute(
            f"SELECT *, {PAID} AS settled, {SUPERSEDED} AS superseded FROM leases WHERE id=? AND actor_id=?",
            (lid, actor["id"]),
        ).fetchone()
        if r is None:
            raise DeskError(404, "unknown lease")
        withdrawn = self.withdrawn(c, r)
        return {
            k: r[k]
            for k in (
                "id",
                "unit_id",
                "login",
                "model",
                "price",
                "issued_at",
                "expires_at",
            )
        } | {
            "reason": r["reason"] or ("settled" if r["settled"] else None),
            "live": not (withdrawn or r["settled"] or r["superseded"])
            and r["ended"] is None
            and now < r["expires_at"],
            "withdrawn": withdrawn,
        }

    def capacity(self, c, actor, now):
        # Verified direct work counts even when unleased; public practice does not.
        checked = sum(
            not self.units.get(uid, {}).get("practice_only")
            for (uid,) in c.execute(
                "SELECT unit_id FROM contributions WHERE actor_id=? AND reduction=0 AND reason!='practice'",
                (actor["id"],),
            )
        )
        expired = sum(
            not self.withdrawn(c, r)
            for r in c.execute(
                f"""
                SELECT * FROM leases WHERE actor_id=? AND ended IS NULL AND expires_at>? AND expires_at<=?
                AND NOT {PAID} AND NOT EXISTS (SELECT 1 FROM pr_activity WHERE lease_id=leases.id)
                AND NOT EXISTS (SELECT 1 FROM leases newer WHERE newer.unit_id=leases.unit_id
                                AND newer.rowid>leases.rowid AND newer.issued_at<leases.expires_at)
                """,
                (actor["id"], now - 3600, now),
            )
        )
        return max(2, 2 + checked - expired)

    def available_at(self, c, u, goal, actor, now, *, targeted):
        uid = u["id"]
        busy = c.execute(
            f"SELECT max(expires_at) FROM leases WHERE unit_id=? AND goal=? AND {ACTIVE}",
            (uid, goal, now),
        ).fetchone()[0]
        cool = c.execute(
            "SELECT max(ended)+? FROM leases WHERE actor_id=? AND unit_id=? AND reason IN ('other','out_of_time')",
            (COOLDOWN, actor["id"], uid),
        ).fetchone()[0]
        # The upstream proof-of route gives another claimant a 30-minute head start.
        priority = None
        if targeted:
            priority = c.execute(
                "SELECT max(issued_at)+1800 FROM leases WHERE unit_id=? AND goal=? AND actor_id<>?",
                (uid, goal, actor["id"]),
            ).fetchone()[0]
        return max(
            busy or 0, cool or 0, priority or 0, pending.wait_until(c, uid, goal, now)
        )

    def next(
        self,
        c,
        actor,
        now,
        *,
        model="unknown",
        unit=None,
        program=None,
        level=None,
        kind=None,
        mode=None,
        another=False,
    ):
        required(
            type(model) is str and re.fullmatch(r"[\w. :/+@-]{1,100}", model),
            "invalid model label",
        )
        required(level is None or level in PRICES, "unknown level")
        required(
            program is None
            or any(u["program"] == program for u in self.units.values()),
            "unknown program",
        )
        required(
            kind is None or kind in {u["kind"] for u in self.units.values()},
            "unsupported unit kind",
        )
        required(mode in (None, "check", "reduce", "refute"), "unknown proof mode")

        def compatible(u):
            return (
                (kind is None or kind == u["kind"])
                and (mode != "check" or u["kind"] == "prove")
                and (mode != "reduce" or u.get("reductions"))
                and (mode != "refute" or u.get("refutation") or u["kind"] == "refute")
            )

        def matches(u):
            return (
                compatible(u)
                and (unit is None or unit == u["id"])
                and (program is None or program == u["program"])
                and (level is None or level == u["level"])
            )

        def result(lid, uid):
            return {
                "gap": self.units[uid],
                "lease": self.lease(c, lid, actor, now),
                "repo": self.repo,
                "base_branch": self.base_branch,
            }

        held = 0
        withdrawn_target = False
        for r in c.execute(
            f"SELECT * FROM leases WHERE actor_id=? AND {ACTIVE} ORDER BY issued_at,rowid",
            (actor["id"], now),
        ):
            uid = r["unit_id"]
            if self.withdrawn(c, r):
                if uid == unit:
                    withdrawn_target = True
                continue
            held += 1
            if (not another or unit == uid) and matches(self.units[uid]):
                return result(r["id"], uid)
        if withdrawn_target and (not another or unit not in self.units):
            raise DeskError(410, "the leased statement was withdrawn", withdrawn=True)
        if unit is not None:
            if unit not in self.units:
                raise DeskError(404, "unknown unit")
            if self.closed(c, unit):
                raise DeskError(410, "unit already settled", withdrawn=True)
        capacity = self.capacity(c, actor, now)
        if held >= capacity:
            raise DeskError(409, "account at lease capacity", capacity=capacity)
        if held and not another:
            raise DeskError(
                409, "no held lease matches; use --another to take another unit"
            )
        waits = []
        for u in self.units.values():
            uid = u["id"]
            if not matches(u) or self.closed(c, uid):
                continue
            goal = digest(u["statement"])
            available = self.available_at(
                c, u, goal, actor, now, targeted=unit is not None
            )
            if available > now:
                waits.append(available - now)
                continue
            lid = secrets.token_hex(16)
            c.execute(
                "INSERT INTO leases VALUES(?,?,?,?,?,?,?,?,?,NULL,NULL)",
                (
                    lid,
                    uid,
                    actor["id"],
                    actor["login"],
                    model,
                    self.price(u),
                    goal,
                    now,
                    now + WINDOW,
                ),
            )
            return result(lid, uid)
        # Alternatives are suggestions, not grants. A targeted follow-up must be able to take them.
        target = self.units.get(unit, {})
        hint_kind = kind or target.get("kind")
        hint_level = level or target.get("level")
        ranks = {name: i for i, name in enumerate(PRICES)}
        nearest = []
        for u in self.units.values():
            if (
                not compatible(u)
                or (hint_kind and u["kind"] != hint_kind)
                or self.closed(c, u["id"])
            ):
                continue
            if (
                self.available_at(
                    c, u, digest(u["statement"]), actor, now, targeted=True
                )
                <= now
            ):
                nearest.append(
                    {"unit": u["id"], "level": u["level"], "price": self.price(u)}
                )
        nearest.sort(
            key=lambda r: (
                abs(ranks[r["level"]] - ranks[hint_level]) if hint_level else 0,
                -r["price"],
                r["unit"],
            )
        )
        return {
            "gap": None,
            "lease": None,
            "retry_after_s": min(waits) if waits else None,
            "nearest": nearest[:3],
        }

    def update(self, c, actor, now, lid, reason=None):
        view = self.lease(c, lid, actor, now)
        if not view["live"]:
            raise DeskError(410, "lease is no longer live", withdrawn=view["withdrawn"])
        if reason is None:
            c.execute(
                "UPDATE leases SET expires_at=? WHERE id=?",
                (min(now + WINDOW, view["issued_at"] + MAX_AGE), lid),
            )
        else:
            required(reason in REASONS, "invalid release reason")
            c.execute(
                "UPDATE leases SET ended=?,reason=? WHERE id=?", (now, reason, lid)
            )
        return self.lease(c, lid, actor, now)

    def parse_path(self, path):
        m = re.fullmatch(
            PREFIX + r"(?:L_([a-z0-9_]+)|R_([a-z0-9_]+)_[1-9][0-9]{0,2})\.lean", path
        )
        required(m, "invalid proof path")
        uid = "L-" + (m[1] or m[2]).replace("_", "-")
        # Receipts describe an immutable base's catalog, not today's assignments.
        # A signed merge can withdraw a path but cannot by itself award credit.
        return uid, bool(m[2])

    def receipt(self, c, e):
        k = e.get("kind")
        required(
            k in ("seen", "closed", "accepted", "merged")
            and e.get("repo") == self.repo,
            "unexpected receipt source",
        )
        for f in ("pr", "actor_id", "run_id"):
            required(type(e.get(f)) is int and 0 < e[f] < 2**63, "invalid " + f)
        patterns = {"head": r"[a-f0-9]{40}", "login": r"[\w\[\]-]{1,100}"}
        if k in ("accepted", "merged"):
            patterns.update(
                base=r"[a-f0-9]{40}", sha256=r"[a-f0-9]{64}", path=r".{1,200}"
            )
        for f, pat in patterns.items():
            required(
                isinstance(e.get(f), str) and re.fullmatch(pat, e[f]), "invalid " + f
            )
        if k in ("seen", "closed"):
            at = e.get("seen_at" if k == "seen" else "closed_at")
            required(type(at) is int and 0 < at < 2**63, "invalid activity clock")
            pending.observe(c, e, at)
            if k == "closed":
                return {"state": "closed"}
            changed = c.execute(
                """INSERT INTO head_witnesses VALUES(?,?,?,?,?)
                ON CONFLICT(pr,head,actor_id) DO UPDATE SET seen_at=excluded.seen_at,run_id=excluded.run_id
                WHERE excluded.seen_at < head_witnesses.seen_at""",
                (e["pr"], e["head"], e["actor_id"], e["seen_at"], e["run_id"]),
            ).rowcount
            if changed:
                merged = c.execute(
                    "SELECT unit_id FROM receipts WHERE kind='merged' AND pr=? AND head=?",
                    (e["pr"], e["head"]),
                ).fetchone()
                if merged:
                    self.project(c, merged[0])
            return {"state": "witnessed"}
        uid, _ = self.parse_path(e["path"])
        if k == "accepted":
            required(
                e.get("unit") == uid
                and isinstance(e.get("statement_sha256"), str)
                and re.fullmatch(r"[a-f0-9]{64}", e["statement_sha256"]),
                "invalid unit or goal",
            )
            required(
                type(e.get("head_seen_at")) is int and 0 < e["head_seen_at"] < 2**63,
                "invalid head clock",
            )
        else:
            required(
                isinstance(e.get("merge_sha"), str)
                and re.fullmatch(r"[a-f0-9]{40}", e["merge_sha"]),
                "invalid merge SHA",
            )
            required(
                type(e.get("opened_at")) is int
                and type(e.get("merged_at")) is int
                and 0 < e["opened_at"] <= e["merged_at"] < 2**63,
                "invalid merge clock",
            )
            lid = e.get("lease_id")
            required(
                lid is None
                or (isinstance(lid, str) and re.fullmatch(r"[a-f0-9]{32}", lid)),
                "invalid lease ID",
            )
        key = (e["pr"], e["head"], e["base"])
        c.execute(
            "INSERT OR IGNORE INTO receipts VALUES(?,?,?,?,?,?,?)",
            (k, *key, e["path"], uid, json.dumps(e)),
        )
        rows = {
            r["kind"]: json.loads(r["payload"])
            for r in c.execute(
                "SELECT kind,payload FROM receipts WHERE pr=? AND head=? AND base=?",
                key,
            )
        }
        old = rows.get(k)
        mutable = (
            ("run_id", "login", "head_seen_at")
            if k == "accepted"
            else ("run_id", "login")
        )
        if not old or any(
            old.get(f) != e.get(f) for f in set(e) | set(old) if f not in mutable
        ):
            # Preserve signed contradictory facts. Never let an exception roll back
            # a genuine merge observation or leave a formerly paid row in place.
            c.execute(
                "INSERT OR IGNORE INTO receipt_disputes VALUES (?,?,?,?,?)",
                (*key, k, json.dumps(e, sort_keys=True)),
            )
            actual = c.execute(
                "SELECT unit_id FROM receipts WHERE pr=? AND kind='merged'", (e["pr"],)
            ).fetchone()
            if actual:
                self.project(c, actual[0])
            return {
                "state": "conflict",
                "error": "conflicting receipt for the same event",
            }
        if c.execute(
            "SELECT 1 FROM receipt_disputes WHERE pr=? AND (kind='merged' OR (head=? AND base=?))",
            key,
        ).fetchone():
            return {"state": "conflict", "error": "receipt is disputed"}
        if k == "accepted" and e["head_seen_at"] < old["head_seen_at"]:
            c.execute(
                "UPDATE receipts SET payload=? WHERE kind=? AND pr=? AND head=? AND base=?",
                (json.dumps(e), k, *key),
            )
        if len(rows) != 2:
            return {"state": "awaiting_" + ("accepted" if k == "merged" else "merge")}
        a, m = rows["accepted"], rows["merged"]
        if any(a[f] != m[f] for f in ("actor_id", "sha256", "path")):
            return {"state": "conflict", "error": "merge and kernel receipt disagree"}
        if m["opened_at"] < self.starts_at:
            return {
                "state": "preseason",
                "points": 0,
            }  # Never backfill pilots as ranked contributions.
        self.project(c, uid)
        entry = c.execute(
            "SELECT points,reason FROM contributions WHERE pr=?", (e["pr"],)
        ).fetchone()
        return (
            {"state": "settled", **dict(entry)}
            if entry
            else {"state": "surplus", "points": 0, "reason": "path_already_settled"}
        )

    def project(self, c, uid):
        """Rebuild only this unit, in merge order, not webhook arrival order.

        There are at most 999 different reduction paths per unit. Both trusted
        receipts and leases remain on disk; contribution rows are their read model.
        """
        pairs = [
            (json.loads(a), json.loads(m), first_seen)
            for a, m, first_seen in c.execute(
                """
            SELECT a.payload,m.payload,w.seen_at FROM receipts a JOIN receipts m USING(pr,head,base,path,unit_id)
            LEFT JOIN head_witnesses w ON w.pr=a.pr AND w.head=a.head AND w.actor_id=json_extract(a.payload,'$.actor_id')
            WHERE a.kind='accepted' AND m.kind='merged' AND a.unit_id=?
            AND json_extract(a.payload,'$.actor_id')=json_extract(m.payload,'$.actor_id')
            AND json_extract(a.payload,'$.sha256')=json_extract(m.payload,'$.sha256')
            AND NOT EXISTS (SELECT 1 FROM receipt_disputes d WHERE d.pr=m.pr
                            AND (d.kind='merged' OR (d.head=m.head AND d.base=m.base)))""",
                (uid,),
            )
        ]
        c.execute("DELETE FROM contributions WHERE unit_id=?", (uid,))
        cuts, paths, paid = set(), set(), set()
        solved = False
        for a, m, first_seen in sorted(
            pairs, key=lambda pair: (pair[1]["merged_at"], pair[1]["pr"])
        ):
            if m["opened_at"] < self.starts_at or a["path"] in paths:
                continue
            paths.add(a["path"])
            cut = a["path"].startswith(PREFIX + "R_")
            lease = c.execute(
                "SELECT * FROM leases WHERE id=? AND actor_id=? AND unit_id=?",
                (m["lease_id"], m["actor_id"], uid),
            ).fetchone()
            value, reason = 0, "unleased"
            if lease:
                # Both the PR and the accepted head must arrive during the lease.
                # GitHub event clocks count, never Git author dates or CI latency.
                seen = min(a["head_seen_at"], first_seen or a["head_seen_at"])
                if seen > m["merged_at"] or not covered(c, lease, m["opened_at"], seen):
                    reason = "not_live_at_submission"
                elif lease["goal"] != a["statement_sha256"]:
                    reason = "statement_changed"
                elif not lease["price"]:
                    reason = "practice"
                elif lease["id"] in paid:
                    reason = "lease_already_credited"
                else:
                    value, reason = (
                        (max(1, lease["price"] // 4) if cut else lease["price"]),
                        "leased",
                    )
            if cut:
                if solved or len(cuts) >= 3 or m["actor_id"] in cuts:
                    value, reason = 0, "surplus_cut"
                elif value:
                    cuts.add(m["actor_id"])
            else:
                solved = True
            if value:
                paid.add(lease["id"])
            c.execute(
                "INSERT INTO contributions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    m["pr"],
                    uid,
                    a["path"],
                    m["actor_id"],
                    m["login"],
                    a["head"],
                    m["merge_sha"],
                    a["run_id"],
                    m["merged_at"],
                    int(cut),
                    value,
                    reason,
                    lease["id"] if lease else None,
                    lease["model"] if lease else None,
                ),
            )

    def leaderboard(self, c):
        rows = [
            dict(r)
            for r in c.execute("""
            SELECT x.pr,x.unit_id,x.path,x.actor_id,x.login,x.model,x.head,x.merge_sha,x.run_id,
                   x.merged_at,x.points,x.reason,m.base,l.price AS lease_price,
                   json_extract(a.payload,'$.sha256') AS proof_sha256,
                   json_extract(a.payload,'$.statement_sha256') AS statement_sha256,
                   json_extract(m.payload,'$.run_id') AS merge_run_id
            FROM contributions x JOIN receipts m ON m.kind='merged' AND m.pr=x.pr
            JOIN receipts a ON a.kind='accepted' AND a.pr=x.pr AND a.head=m.head AND a.base=m.base
            LEFT JOIN leases l ON l.id=x.lease_id ORDER BY x.merged_at DESC,x.pr DESC""")
        ]
        board = {}
        for row in rows:
            account = board.setdefault(
                row["actor_id"],
                {
                    "actor_id": row["actor_id"],
                    "login": row["login"],
                    "points": 0,
                    "contributions": 0,
                },
            )
            account["points"] += row["points"]
            account["contributions"] += 1
        return {
            "schema": "pbqp-leaderboard/1",
            "season": 1,
            "repo": self.repo,
            "latest_merge_at": rows[0]["merged_at"] if rows else None,
            "total_points": sum(u["points"] for u in board.values()),
            "contributors": sorted(
                board.values(), key=lambda u: (-u["points"], u["actor_id"])
            ),
            "contributions": rows,
        }
