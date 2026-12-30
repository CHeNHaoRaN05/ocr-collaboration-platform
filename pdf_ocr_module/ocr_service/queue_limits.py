"""Optional host admission rules. This worker never imports the host package."""
from collections import Counter

from sqlalchemy import JSON, Integer, column, inspect, or_, select, table, update

from .db import Job, now

_policy = table("limit_policy", column("id", Integer), column("policy", JSON))
_files = table("team_files", column("file_id"), column("team_id"))


def claim_window(session, max_attempts):
    """Serialize slot assignment with policy changes, other workers and enqueue.

    Count only live leases. Cancellation, completion and retry release capacity
    in their own job transaction, so there is no second counter to compensate.
    """
    schema = inspect(session.connection())
    if not schema.has_table(_policy.name):
        return now(), None  # Standalone OCR installation.

    where = _policy.c.id == 1
    if session.get_bind().dialect.name == "sqlite":
        session.execute(update(_policy).where(where).values(id=1))
    policy = session.scalars(select(_policy.c.policy).where(where).with_for_update()).one()
    # Current read, including renewals that were in flight when we arrived.
    running = session.execute(select(Job.owner_id, Job.file_id, Job.lease_until)
                              .where(Job.status == "running").with_for_update()).all()
    stamp = now()
    live = [row for row in running if row.lease_until and row.lease_until > stamp]
    owners = Counter(row.owner_id for row in live)
    full = [uid for uid, n in owners.items() if n >= policy["user_running"]]
    blocked = []
    if full:
        blocked.append(Job.owner_id.in_(full))

    if live and schema.has_table(_files.name):
        active_files = [row.file_id for row in live]
        teams = Counter(session.scalars(select(_files.c.team_id)
                        .where(_files.c.file_id.in_(active_files)).with_for_update()))
        overrides = policy["teams"]
        full_teams = [tid for tid, n in teams.items()
                      if n >= overrides.get(tid, {}).get("running", policy["team_running"])]
        if full_teams:
            blocked.append(Job.file_id.in_(select(_files.c.file_id)
                           .where(_files.c.team_id.in_(full_teams))))
    # Expired jobs that exhausted their attempts only need settlement, no slot.
    allowed = or_(Job.attempts >= max_attempts, ~or_(*blocked)) if blocked else None
    return stamp, allowed
