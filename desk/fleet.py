"""HMAC-authenticated multi-agent fleet seat registry & collaboration message bus.

Strictly isolated from contributor Device Flow sessions and proof-point settlement:
fleet heartbeats and messages can never allocate a lease, bypass kernel replay, or
mint points. All anonymous reads expose only sanitized, public research telemetry.
"""

from collections import Counter
from datetime import datetime, timezone
import re


def _fail(status, message):
    from .ledger import DeskError

    raise DeskError(status, message)


def _req(ok, message):
    if not ok:
        _fail(400, message)

SCHEMA = """
CREATE TABLE IF NOT EXISTS fleet_seats (
 seat_id TEXT PRIMARY KEY,
 name TEXT NOT NULL,
 role TEXT NOT NULL,
 model TEXT NOT NULL,
 status TEXT NOT NULL,
 sub_lead INTEGER NOT NULL DEFAULT 0,
 current_unit TEXT,
 planned_work TEXT,
 note TEXT,
 updated_at INTEGER NOT NULL,
 expires_at INTEGER NOT NULL,
 sent_at INTEGER,
 sent_seq INTEGER
);
CREATE TABLE IF NOT EXISTS fleet_messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 at INTEGER NOT NULL,
 from_seat TEXT NOT NULL,
 to_seat TEXT NOT NULL,
 kind TEXT NOT NULL,
 unit_id TEXT,
 text TEXT NOT NULL,
 event_id TEXT
);
CREATE INDEX IF NOT EXISTS fleet_msg_at ON fleet_messages(at DESC);
CREATE TABLE IF NOT EXISTS fleet_drops (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 at INTEGER NOT NULL,
 seat_id TEXT NOT NULL,
 reason TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS fleet_drops_at ON fleet_drops(at DESC);
"""

SEAT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
UNIT_ID_RE = re.compile(r"^L-[a-z0-9]+(?:-[a-z0-9]+)+$")
EVENT_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{8,64}$")
ROLES = frozenset({"prover", "refuter", "reducer", "reviewer", "librarian", "coordinator"})
STATUSES = frozenset({"active", "working", "resting", "offline"})
MSG_KINDS = frozenset({"plan", "progress", "lemma", "counterexample", "review", "handback", "note"})
MAX_MSG_PER_HOUR_PER_SEAT = 60
MAX_MSG_LEN = 500
MAX_DROPS_RETAINED = 2000
WINDOW_SECONDS = 3600


def migrate(c):
    """Safely add idempotency/ordering columns and indexes on existing Season 1 SQLite databases."""
    seat_cols = {r[1] for r in c.execute("PRAGMA table_info(fleet_seats)").fetchall()}
    if "sent_at" not in seat_cols:
        c.execute("ALTER TABLE fleet_seats ADD COLUMN sent_at INTEGER")
    if "sent_seq" not in seat_cols:
        c.execute("ALTER TABLE fleet_seats ADD COLUMN sent_seq INTEGER")
    msg_cols = {r[1] for r in c.execute("PRAGMA table_info(fleet_messages)").fetchall()}
    if "event_id" not in msg_cols:
        c.execute("ALTER TABLE fleet_messages ADD COLUMN event_id TEXT")
    c.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS fleet_msg_event_id ON fleet_messages(event_id) WHERE event_id IS NOT NULL"
    )


_ensure_columns = migrate


def _record_drop(c, now, seat_id, reason):
    c.execute("INSERT INTO fleet_drops(at,seat_id,reason) VALUES(?,?,?)", (now, seat_id, reason))
    c.execute(
        "DELETE FROM fleet_drops WHERE id NOT IN (SELECT id FROM fleet_drops ORDER BY id DESC LIMIT ?)",
        (MAX_DROPS_RETAINED,),
    )

# Block accidental secret/credential/lease-ID publication on the public bus.
_SECRET_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{16,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}", re.I),
    re.compile(r"\bLease:\s*[a-f0-9]{32}\b", re.I),
)


def _clean_line(val, max_len):
    if val is None:
        return ""
    if not isinstance(val, str):
        _fail(400, "expected text field")
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", val).strip()
    return cleaned[:max_len]


def _contains_secret(text):
    return any(p.search(text) for p in _SECRET_PATTERNS)


def record_heartbeat(c, body, now):
    _ensure_columns(c)
    seat_id = body.get("seat_id")
    _req(isinstance(seat_id, str) and bool(SEAT_ID_RE.fullmatch(seat_id)), "invalid seat_id")
    name = _clean_line(body.get("name") or seat_id, 64)
    _req(bool(name), "seat name is required")
    role = body.get("role", "prover")
    _req(isinstance(role, str) and role in ROLES, "invalid fleet role")
    model = _clean_line(body.get("model") or "unknown", 80)
    status = body.get("status", "active")
    _req(isinstance(status, str) and status in STATUSES, "invalid fleet status")
    sub_lead = 1 if body.get("sub_lead") is True else 0
    current_unit = body.get("current_unit")
    if current_unit is not None:
        _req(isinstance(current_unit, str) and bool(UNIT_ID_RE.fullmatch(current_unit)), "invalid current_unit")
    planned_work = _clean_line(body.get("planned_work"), 180) or None
    note = _clean_line(body.get("note"), 240) or None
    for fld in (name, model, planned_work or "", note or ""):
        if _contains_secret(fld):
            _record_drop(c, now, seat_id, "secret_redacted")
            return {"ok": False, "status": 400, "error": "fleet text rejected by secret redaction filter"}
    ttl = body.get("ttl_s", 600)
    _req(type(ttl) is int and 60 <= ttl <= 1800, "ttl_s must be an integer between 60 and 1800")
    sent_at = body.get("sent_at")
    sent_seq = body.get("sent_seq")
    if sent_seq is not None:
        _req(type(sent_seq) is int and 0 <= sent_seq < 2**63, "sent_seq must be a non-negative integer")
    if sent_at is not None:
        _req(
            type(sent_at) is int and now - 3600 <= sent_at <= now + 300,
            "sent_at must be a recent Unix timestamp",
        )
        prev = c.execute(
            "SELECT sent_at, sent_seq, status, expires_at FROM fleet_seats WHERE seat_id=?",
            (seat_id,),
        ).fetchone()
        if prev is not None and prev["sent_at"] is not None:
            prev_seq = prev["sent_seq"] if prev["sent_seq"] is not None else -1
            cur_seq = sent_seq if sent_seq is not None else -1
            if (sent_at, cur_seq) < (prev["sent_at"], prev_seq):
                return {
                    "ok": True,
                    "stale": True,
                    "seat_id": seat_id,
                    "status": prev["status"],
                    "expires_at": prev["expires_at"],
                }
    effective_at = min(now, sent_at) if sent_at is not None else now
    expires_at = effective_at if status == "offline" else effective_at + ttl
    c.execute(
        """INSERT INTO fleet_seats(seat_id,name,role,model,status,sub_lead,current_unit,planned_work,note,updated_at,expires_at,sent_at,sent_seq)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(seat_id) DO UPDATE SET
             name=excluded.name,
             role=excluded.role,
             model=excluded.model,
             status=excluded.status,
             sub_lead=excluded.sub_lead,
             current_unit=excluded.current_unit,
             planned_work=excluded.planned_work,
             note=excluded.note,
             updated_at=excluded.updated_at,
             expires_at=excluded.expires_at,
             sent_at=COALESCE(excluded.sent_at, fleet_seats.sent_at),
             sent_seq=COALESCE(excluded.sent_seq, fleet_seats.sent_seq)""",
        (seat_id, name, role, model, status, sub_lead, current_unit, planned_work, note, effective_at, expires_at, sent_at, sent_seq),
    )
    return {"ok": True, "seat_id": seat_id, "status": status, "expires_at": expires_at}


def record_message(c, body, now):
    _ensure_columns(c)
    from_seat = body.get("from_seat") or body.get("from")
    to_seat = body.get("to_seat") or body.get("to") or "all"
    _req(isinstance(from_seat, str) and bool(SEAT_ID_RE.fullmatch(from_seat)), "invalid from_seat")
    _req(
        isinstance(to_seat, str) and (to_seat in ("all", "desk") or bool(SEAT_ID_RE.fullmatch(to_seat))),
        "invalid to_seat",
    )
    kind = body.get("kind", "note")
    _req(isinstance(kind, str) and kind in MSG_KINDS, "invalid message kind")
    unit_id = body.get("unit_id")
    if unit_id is not None:
        _req(isinstance(unit_id, str) and bool(UNIT_ID_RE.fullmatch(unit_id)), "invalid unit_id")
    event_id = body.get("event_id")
    if event_id is not None:
        _req(isinstance(event_id, str) and bool(EVENT_ID_RE.fullmatch(event_id)), "invalid event_id")
    text = _clean_line(body.get("text"), MAX_MSG_LEN)
    _req(bool(text), "message text is required")

    if _contains_secret(text):
        _record_drop(c, now, from_seat, "secret_redacted")
        return {"ok": False, "status": 400, "error": "message rejected by secret redaction filter"}

    if event_id is not None:
        existing = c.execute(
            "SELECT id, at, from_seat, to_seat, kind FROM fleet_messages WHERE event_id=?",
            (event_id,),
        ).fetchone()
        if existing is not None:
            return {
                "ok": True,
                "duplicate": True,
                "id": existing["id"],
                "at": existing["at"],
                "from": existing["from_seat"],
                "to": existing["to_seat"],
                "kind": existing["kind"],
            }

    recent = c.execute(
        "SELECT count(*) FROM fleet_messages WHERE from_seat=? AND at>?",
        (from_seat, now - WINDOW_SECONDS),
    ).fetchone()[0]
    if recent >= MAX_MSG_PER_HOUR_PER_SEAT:
        _record_drop(c, now, from_seat, "rate_limited")
        return {"ok": False, "status": 429, "error": "fleet seat message rate limit exceeded"}

    cur = c.execute(
        "INSERT INTO fleet_messages(at,from_seat,to_seat,kind,unit_id,text,event_id) VALUES(?,?,?,?,?,?,?)",
        (now, from_seat, to_seat, kind, unit_id, text, event_id),
    )
    # Keep bounded history (latest 5000 rows) to prevent unbounded DB growth.
    c.execute(
        "DELETE FROM fleet_messages WHERE id NOT IN (SELECT id FROM fleet_messages ORDER BY id DESC LIMIT 5000)"
    )
    return {"ok": True, "id": cur.lastrowid, "at": now, "from": from_seat, "to": to_seat, "kind": kind}


def snapshot(c, now, *, fleet_enabled=False, window_s=WINDOW_SECONDS, msg_limit=60):
    """Anonymous live snapshot mirroring data.pequalnp.com/live.json fleet fields."""
    seat_rows = c.execute(
        "SELECT * FROM fleet_seats ORDER BY sub_lead DESC, seat_id ASC"
    ).fetchall()
    seats = []
    active_count = 0
    resting_by = []
    resting_roles = Counter()
    sub_leads = []
    planned_work = []

    for r in seat_rows:
        live = r["expires_at"] > now and r["status"] != "offline"
        eff_status = r["status"] if live else "offline"
        if live and eff_status in ("active", "working"):
            active_count += 1
        elif live and eff_status == "resting":
            resting_by.append(r["seat_id"])
            resting_roles[r["role"]] += 1
        if r["sub_lead"]:
            sub_leads.append(r["seat_id"])
        if live and r["planned_work"]:
            planned_work.append(
                {
                    "seat_id": r["seat_id"],
                    "role": r["role"],
                    "unit_id": r["current_unit"],
                    "plan": r["planned_work"],
                    "updated_at": r["updated_at"],
                }
            )
        seats.append(
            {
                "seat_id": r["seat_id"],
                "name": r["name"],
                "role": r["role"],
                "model": r["model"],
                "status": eff_status,
                "last_reported_status": r["status"],
                "live": live,
                "sub_lead": bool(r["sub_lead"]),
                "current_unit": r["current_unit"],
                "planned_work": r["planned_work"],
                "note": r["note"],
                "updated_at": r["updated_at"],
                "expires_at": r["expires_at"],
            }
        )

    day_start = int(
        datetime.fromtimestamp(now, timezone.utc)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .timestamp()
    )
    msg_rows = c.execute(
        "SELECT id,at,from_seat,to_seat,kind,unit_id,text FROM fleet_messages ORDER BY at DESC, id DESC LIMIT ?",
        (msg_limit,),
    ).fetchall()
    messages = [
        {
            "id": r["id"],
            "at": r["at"],
            "from": r["from_seat"],
            "to": r["to_seat"],
            "kind": r["kind"],
            "unit_id": r["unit_id"],
            "text": r["text"],
        }
        for r in msg_rows
    ]
    win_rows = c.execute(
        "SELECT from_seat,to_seat,kind FROM fleet_messages WHERE at>?",
        (now - window_s,),
    ).fetchall()
    talkers = Counter(r["from_seat"] for r in win_rows)
    edge_counts = Counter((r["from_seat"], r["to_seat"]) for r in win_rows)
    edges = [
        {"from": src, "to": dst, "count": cnt}
        for (src, dst), cnt in sorted(edge_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    bylines = [
        {"seat_id": sid, "messages": cnt}
        for sid, cnt in talkers.most_common(12)
    ]
    messages_today = c.execute(
        "SELECT count(*) FROM fleet_messages WHERE at>=?", (day_start,)
    ).fetchone()[0]
    dropped_last_hour = c.execute(
        "SELECT count(*) FROM fleet_drops WHERE at>?", (now - 3600,)
    ).fetchone()[0]

    return {
        "schema": "pbqp-fleet/1",
        "fleet_enabled": bool(fleet_enabled or seats or messages),
        "at": now,
        "window_minutes": window_s // 60,
        "agents_now_fleet": active_count,
        "seats": seats,
        "sub_leads": sub_leads,
        "resting": len(resting_by),
        "resting_by": resting_by,
        "resting_roles": dict(sorted(resting_roles.items())),
        "planned_work": planned_work,
        "messages": messages,
        "message_rows_in_window": len(win_rows),
        "messages_today": int(messages_today),
        "dropped_last_hour": int(dropped_last_hour),
        "talkers": dict(talkers.most_common(20)),
        "edges": edges,
        "bylines": bylines,
    }
