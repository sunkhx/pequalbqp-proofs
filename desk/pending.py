"""Bounded scheduling holds from signed GitHub observations; never a scoring authority."""

import re

from .lease_time import covered

# Long enough for the 90-minute kernel runner plus a queue; no PR can park a
# unit forever if GitHub stops delivering close events. This is a local policy.
WAIT = 2 * 3600
SCHEMA = """
CREATE TABLE IF NOT EXISTS pr_activity (
 pr INTEGER NOT NULL, run_id INTEGER NOT NULL, kind TEXT NOT NULL, head TEXT NOT NULL,
 at INTEGER NOT NULL, unit_id TEXT, lease_id TEXT, goal TEXT,
 PRIMARY KEY(pr,run_id,kind,head)
);
CREATE INDEX IF NOT EXISTS pr_activity_unit ON pr_activity(unit_id,goal,at);
CREATE INDEX IF NOT EXISTS pr_activity_lease ON pr_activity(lease_id);
"""


def observe(c, e, at):
    """Only an authenticated, single-file, leased submission may pause dispatch."""
    p = e.get("pending")
    unit = lid = goal = None
    if e["kind"] == "seen" and isinstance(p, dict) and isinstance(p.get("path"), str):
        m = re.fullmatch(r"lean/PEqualBQP/Outside/L_([a-z0-9_]+)\.lean", p["path"])
        opened = p.get("opened_at")
        claim = p.get("lease_id")
        if m and type(opened) is int and isinstance(claim, str):
            r = c.execute(
                "SELECT * FROM leases WHERE id=? AND unit_id=? AND actor_id=?",
                (claim, "L-" + m[1].replace("_", "-"), e["actor_id"]),
            ).fetchone()
            if r and covered(c, r, opened, at):
                unit, lid, goal = r["unit_id"], r["id"], r["goal"]
    c.execute(
        """INSERT INTO pr_activity VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(pr,run_id,kind,head) DO UPDATE SET
          unit_id=excluded.unit_id,lease_id=excluded.lease_id,goal=excluded.goal
        WHERE pr_activity.at=excluded.at AND pr_activity.unit_id IS NULL AND excluded.unit_id IS NOT NULL""",
        (e["pr"], e["run_id"], e["kind"], e["head"], at, unit, lid, goal),
    )


def wait_until(c, unit, goal, now, environment):
    row = c.execute(
        """SELECT MAX(a.at) FROM pr_activity a
        WHERE a.kind='seen' AND a.unit_id=? AND a.goal=? AND a.at>?
        AND NOT EXISTS(SELECT 1 FROM lease_environments x WHERE x.lease_id=a.lease_id AND x.environment<>?)
        AND NOT EXISTS(SELECT 1 FROM receipts m WHERE m.kind='merged' AND m.pr=a.pr)
        AND NOT EXISTS(SELECT 1 FROM pr_activity later WHERE later.pr=a.pr
            AND (later.at,later.run_id,later.kind='closed') > (a.at,a.run_id,0))""",
        (unit, goal, now - WAIT, environment),
    ).fetchone()
    return row[0] + WAIT if row[0] is not None else 0
