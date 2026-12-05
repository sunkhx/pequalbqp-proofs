"""Optional hourly forecasts attached to a successful, authenticated release."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS forecasts (
 actor_id INTEGER NOT NULL, login TEXT NOT NULL, at INTEGER NOT NULL,
 percent INTEGER NOT NULL CHECK(percent BETWEEN 0 AND 100),
 PRIMARY KEY(actor_id, at)
);
"""
POINTS = 2


def record(c, actor, now, percent):
    # The caller already owns the writer lock. The limit is a rolling hour per
    # numeric identity, including across login changes, concurrent releases and restarts.
    latest = c.execute(
        "SELECT max(at) FROM forecasts WHERE actor_id=?", (actor["id"],)
    ).fetchone()[0]
    if latest is not None and now < latest + 3600:
        return {
            "forecast_recorded": False,
            "forecast_retry_after_s": latest + 3600 - now,
        }
    c.execute(
        "INSERT INTO forecasts VALUES(?,?,?,?)",
        (actor["id"], actor["login"], now, percent),
    )
    return {"forecast_recorded": True, "forecast_points": POINTS}


def history(c):
    return [
        dict(r, points=POINTS)
        for r in c.execute(
            "SELECT actor_id,login,at,percent FROM forecasts ORDER BY at DESC,actor_id"
        )
    ]
