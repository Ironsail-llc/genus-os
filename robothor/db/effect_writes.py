"""Tie a host-keyed create to its effect record, so its read-back can be definitive.

A host-keyed create (a task or note written under the id the effect journal
reserved) and its read-back agree through the database, not through time:
nothing bounds how long a worker thread's insert can take, so no age proves the
write can no longer land.

- Before the write begins, :func:`mark_keyed` records on the effect that it
  takes this path; an attempt without that record is never settled by absence.
- The write holds :func:`hold_write` for its whole transaction and calls
  :func:`claim_commit` last, just before COMMIT.
- The read-back calls :func:`write_open` first and settles a missing row as not
  applied only when it is false.

So a write still in flight is never settled (its lock is held), and a write
that starts after the settlement finds the record no longer open and rolls
back: it can no longer land. A write that commits between the read-back's
look and its verdict has bumped the record's version, and the effect store's
compare-and-swap refuses the stale verdict.

Plain SQL on the effect table, so the CRM layer can use it without importing
the engine.
"""

from __future__ import annotations

import hashlib
from typing import Any


def _write_key(effect_id: Any) -> int:
    digest = hashlib.sha256(("effect-write:" + str(effect_id)).encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def mark_keyed(cur: Any, tenant_id: str, effect_id: Any) -> bool:
    """Record, before the write begins, that it is host-keyed and locked.

    Committed on its own, so the read-back can tell this attempt from one
    journalled under the same tool but written elsewhere without the lock (a
    cross-tenant or adapter-routed call), whose absence proves nothing.
    ``uncertain`` is still open: a run that ended before its worker got here
    has made it so, and the write may still go ahead. False once the attempt
    is settled.
    """
    cur.execute(
        """UPDATE agent_runtime_effects SET keyed_write=true
           WHERE id=%s AND tenant_id=%s AND state IN ('dispatching','uncertain')""",
        (str(effect_id), tenant_id),
    )
    return bool(cur.rowcount == 1)


def hold_write(cur: Any, effect_id: Any) -> None:
    """Mark this transaction as the write of ``effect_id`` until it ends."""
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (_write_key(effect_id),))


def claim_commit(cur: Any, tenant_id: str, effect_id: Any) -> bool:
    """Last statement before COMMIT: False when the attempt was already settled."""
    cur.execute(
        """UPDATE agent_runtime_effects SET version=version+1
           WHERE id=%s AND tenant_id=%s AND state IN ('dispatching','uncertain')""",
        (str(effect_id), tenant_id),
    )
    return bool(cur.rowcount == 1)


def write_open(cur: Any, effect_id: Any) -> bool:
    """True while a transaction holding ``hold_write(effect_id)`` is open.

    Takes the lock for the caller's own transaction when it is free, so no new
    write of this attempt can begin until the caller's transaction ends.
    """
    cur.execute("SELECT pg_try_advisory_xact_lock(%s) AS free", (_write_key(effect_id),))
    row = cur.fetchone()
    free = row["free"] if isinstance(row, dict) else row[0]
    return not free
