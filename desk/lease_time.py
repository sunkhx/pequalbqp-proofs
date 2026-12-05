"""Historical claim eligibility is a function of grants and explicit releases, never points."""


def covered(c, lease, opened, seen):
    if not lease["issued_at"] <= opened <= seen < lease["expires_at"]:
        return False
    if lease["ended"] is not None and lease["ended"] < seen:
        return False
    # A real reassignment is irreversible even if the payout that made space
    # is later displaced. It cannot invalidate a head witnessed *before* then.
    return (
        c.execute(
            """SELECT 1 FROM leases WHERE unit_id=? AND issued_at<=?
        AND rowid>(SELECT rowid FROM leases WHERE id=?) LIMIT 1""",
            (lease["unit_id"], seen, lease["id"]),
        ).fetchone()
        is None
    )
