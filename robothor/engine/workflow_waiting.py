"""The events a paused workflow keeps, in the database, until it is resumed.

A workflow's backlog is a Redis stream with a limit, sized for the events of
minutes. A pause can last for days, so what arrives during one is kept here, a
row per event and without a limit. ``robothor.engine.workflow_backlog`` writes
the rows and, once the workflow is resumed, moves them to the backlog oldest
first.

Synchronous: call through ``asyncio.to_thread``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class Waiting:
    """One event: the backlog entry it becomes, and when it arrived (epoch seconds).

    ``source`` names it once and for all: the stream and the entry it was read as.
    """

    workflow_id: str
    source: str
    fields: dict[str, str]
    at: float
    id: int = 0


def keep(tenant_id: str, event: Waiting) -> None:
    """Keep the event. One kept already, read off its stream again, stays as it is."""
    from robothor.db.connection import get_connection, tenant_scope

    # The fields as ASCII JSON in a TEXT column: a payload may hold a NUL, which
    # neither JSONB nor TEXT takes as it is.
    fields = json.dumps(event.fields)
    with tenant_scope(tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO workflow_waiting_events "
            "(tenant_id, workflow_id, source, fields, arrived_at) "
            "VALUES (%s, %s, %s, %s, to_timestamp(%s)) "
            "ON CONFLICT (tenant_id, workflow_id, source) DO NOTHING",
            (tenant_id, event.workflow_id, event.source, fields, event.at),
        )


def oldest(tenant_id: str, workflow_id: str, limit: int) -> list[Waiting]:
    """The workflow's first ``limit`` events, in the order they arrived."""
    from robothor.db.connection import get_connection, tenant_scope

    with tenant_scope(tenant_id), get_connection(read_only=True) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT id, source, fields, EXTRACT(EPOCH FROM arrived_at)::float8 "
            "FROM workflow_waiting_events WHERE tenant_id = %s AND workflow_id = %s "
            "ORDER BY id LIMIT %s",
            (tenant_id, workflow_id, limit),
        )
        rows = cur.fetchall()
    return [Waiting(workflow_id, r[1], json.loads(r[2]), r[3], id=r[0]) for r in rows]


def remove(tenant_id: str, ids: list[int]) -> None:
    from robothor.db.connection import get_connection, tenant_scope

    with tenant_scope(tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM workflow_waiting_events WHERE tenant_id = %s AND id = ANY(%s)",
            (tenant_id, ids),
        )


def counts(tenant_id: str) -> dict[str, tuple[int, float]]:
    """Workflow id -> how many events are kept for it, and when the oldest arrived."""
    from robothor.db.connection import get_connection, tenant_scope

    with tenant_scope(tenant_id), get_connection(read_only=True) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT workflow_id, COUNT(*), EXTRACT(EPOCH FROM MIN(arrived_at))::float8 "
            "FROM workflow_waiting_events WHERE tenant_id = %s GROUP BY workflow_id",
            (tenant_id,),
        )
        return {r[0]: (int(r[1]), r[2]) for r in cur.fetchall()}
