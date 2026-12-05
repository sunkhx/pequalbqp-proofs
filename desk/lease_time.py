"""Historical claim eligibility is a function of grants and explicit releases, never points."""


# On legacy ledgers every later grant was exclusive. Only an explicitly recorded
# overlap preserves a live incumbent; a payout replay cannot invent an overlap.
REASSIGNMENT = """newer.unit_id=leases.unit_id AND newer.rowid>leases.rowid
    AND NOT EXISTS (SELECT 1 FROM parallel_claims p
                    WHERE p.incumbent=leases.id AND p.challenger=newer.id)"""


def covered(c, lease, opened, seen):
    if not lease["issued_at"] <= opened <= seen < lease["expires_at"]:
        return False
    if lease["ended"] is not None and lease["ended"] < seen:
        return False
    # A real reassignment is irreversible even if the payout that made space
    # is later displaced. It cannot invalidate a head witnessed *before* then.
    return (
        c.execute(
            f"""SELECT 1 FROM leases JOIN leases newer ON {REASSIGNMENT}
                WHERE leases.id=? AND newer.issued_at<=? LIMIT 1""",
            (lease["id"], seen),
        ).fetchone()
        is None
    )
