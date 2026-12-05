"""SQLite is the serialization boundary for assignment, receipt replay and awards."""

from collections import Counter
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import re
import secrets
import sqlite3
import time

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


class DeskError(Exception):
    def __init__(self, status, message, **details):
        super().__init__(message)
        self.status, self.details = status, details


def required(ok, message):
    if not ok:
        raise DeskError(400, message)


def digest(statement):
    return sha256(statement.encode("utf-8")).hexdigest()


SCHEMA = """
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


class Ledger:
    def __init__(self, db, units, repo, landed=(), *, clock=time.time):
        self.db, self.repo = db, repo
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

    def lease(self, c, lid, actor, now):
        r = c.execute(
            "SELECT * FROM leases WHERE id=? AND actor_id=?", (lid, actor["id"])
        ).fetchone()
        if r is None:
            raise DeskError(404, "unknown lease")
        withdrawn = self.closed(c, r["unit_id"])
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
                "reason",
            )
        } | {
            "live": not withdrawn and r["ended"] is None and now < r["expires_at"],
            "withdrawn": withdrawn,
        }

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
        if unit is not None and unit not in self.units:
            raise DeskError(404, "unknown unit")
        held = list(
            c.execute(
                "SELECT * FROM leases WHERE actor_id=? AND ended IS NULL AND expires_at>? ORDER BY issued_at,rowid",
                (actor["id"], now),
            )
        )
        held = [r for r in held if not self.closed(c, r["unit_id"])]

        def result(lid, uid):
            return {"gap": self.units[uid], "lease": self.lease(c, lid, actor, now)}

        for r in held:
            # A normal next is safe to retry even if another grant is already held.
            if unit == r["unit_id"] or (unit is None and not another):
                return result(r["id"], r["unit_id"])
        wins = c.execute(
            "SELECT count(*) FROM contributions WHERE actor_id=? AND points>0 AND reduction=0",
            (actor["id"],),
        ).fetchone()[0]
        capacity = min(5, 2 + wins // 5)
        if len(held) >= capacity:
            raise DeskError(409, "account at lease capacity", capacity=capacity)
        waits = []
        for u in self.units.values():
            uid = u["id"]
            if (
                (unit and unit != uid)
                or (program and program != u["program"])
                or (level and level != u["level"])
                or (kind and kind != u["kind"])
            ):
                continue
            if self.closed(c, uid):
                if unit:
                    raise DeskError(410, "unit already settled", withdrawn=True)
                continue
            busy = c.execute(
                "SELECT max(expires_at) FROM leases WHERE unit_id=? AND ended IS NULL AND expires_at>?",
                (uid, now),
            ).fetchone()[0]
            cool = c.execute(
                "SELECT max(ended)+? FROM leases WHERE actor_id=? AND unit_id=? AND reason IN ('other','out_of_time')",
                (COOLDOWN, actor["id"], uid),
            ).fetchone()[0]
            # The upstream proof-of route gives another claimant a 30-minute head start.
            priority = (
                c.execute(
                    "SELECT max(issued_at)+1800 FROM leases WHERE unit_id=? AND actor_id<>?",
                    (uid, actor["id"]),
                ).fetchone()[0]
                if unit
                else None
            )
            available = max(busy or 0, cool or 0, priority or 0)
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
                    digest(u["statement"]),
                    now,
                    now + WINDOW,
                ),
            )
            return result(lid, uid)
        return {
            "gap": None,
            "lease": None,
            "retry_after_s": min(waits) if waits else None,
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
        required(
            uid in self.units and (not m[2] or self.units[uid]["reductions"]),
            "unknown unit or reduction",
        )
        return uid, bool(m[2])

    def receipt(self, c, e):
        k = e.get("kind")
        required(
            k in ("accepted", "merged") and e.get("repo") == self.repo,
            "unexpected receipt source",
        )
        for f in ("pr", "actor_id", "run_id"):
            required(type(e.get(f)) is int and 0 < e[f] < 2**63, "invalid " + f)
        for f, pat in [
            ("head", r"[a-f0-9]{40}"),
            ("base", r"[a-f0-9]{40}"),
            ("sha256", r"[a-f0-9]{64}"),
            ("login", r"[\w\[\]-]{1,100}"),
            ("path", r".{1,200}"),
        ]:
            required(
                isinstance(e.get(f), str) and re.fullmatch(pat, e[f]), "invalid " + f
            )
        uid, cut = self.parse_path(e["path"])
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
            raise DeskError(409, "conflicting receipt for the same event")
        if k == "accepted" and e["head_seen_at"] < old["head_seen_at"]:
            c.execute(
                "UPDATE receipts SET payload=? WHERE kind=? AND pr=? AND head=? AND base=?",
                (json.dumps(e), k, *key),
            )
        if len(rows) != 2:
            return {"state": "awaiting_" + ("accepted" if k == "merged" else "merge")}
        a, m = rows["accepted"], rows["merged"]
        if any(a[f] != m[f] for f in ("actor_id", "sha256", "path")):
            raise DeskError(409, "merge and kernel receipt disagree")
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
            (json.loads(a), json.loads(m))
            for a, m in c.execute(
                """
            SELECT a.payload,m.payload FROM receipts a JOIN receipts m USING(pr,head,base,path,unit_id)
            WHERE a.kind='accepted' AND m.kind='merged' AND a.unit_id=?""",
                (uid,),
            )
        ]
        c.execute("DELETE FROM contributions WHERE unit_id=?", (uid,))
        cuts, paths, paid = set(), set(), set()
        solved = False
        for a, m in sorted(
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
                seen = a["head_seen_at"]
                if not (
                    lease["issued_at"] <= m["opened_at"] <= seen < lease["expires_at"]
                    and seen <= m["merged_at"]
                ) or (lease["ended"] is not None and lease["ended"] < seen):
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
                else:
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
            if lease and reason == "leased":
                c.execute(
                    "UPDATE leases SET ended=?,reason='settled' WHERE id=? AND (ended IS NULL OR ended>?)",
                    (m["merged_at"], lease["id"], m["merged_at"]),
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
