"""The events a paused workflow keeps, in the database, until it is resumed.

A workflow's backlog is a Redis stream with a limit, sized for the events of
minutes. A pause can last for days, so what arrives during one is kept here, a
row per event and without a limit. ``robothor.engine.workflow_backlog`` writes
the rows and, once the workflow is resumed, moves them to the backlog oldest
first.

Synchronous: call through ``asyncio.to_thread``.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator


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


@contextlib.contextmanager
def _cursor(tenant_id: str, *, read_only: bool = False) -> Iterator[Any]:
    """A cursor that sees the rows of ``tenant_id``: the engine's own tenant."""
    from robothor.db.connection import get_connection, tenant_scope

    with (
        tenant_scope(tenant_id),
        get_connection(read_only=read_only) as conn,
        conn.cursor() as cur,
    ):
        yield cur


def keep(tenant_id: str, events: list[Waiting]) -> None:
    """Keep the events, in their order. One kept already, read off its stream again,
    stays as it is."""
    # The fields as ASCII JSON in a TEXT column: a payload may hold a NUL, which
    # neither JSONB nor TEXT takes as it is.
    rows = [(tenant_id, e.workflow_id, e.source, json.dumps(e.fields), e.at) for e in events]
    with _cursor(tenant_id) as cur:
        cur.executemany(
            "INSERT INTO workflow_waiting_events "
            "(tenant_id, workflow_id, source, fields, arrived_at) "
            "VALUES (%s, %s, %s, %s, to_timestamp(%s)) "
            "ON CONFLICT (tenant_id, workflow_id, source) DO NOTHING",
            rows,
        )


def oldest(tenant_id: str, workflow_id: str, limit: int) -> list[Waiting]:
    """The workflow's first ``limit`` events, in the order they arrived."""
    with _cursor(tenant_id, read_only=True) as cur:
        cur.execute(
            "SELECT id, source, fields, EXTRACT(EPOCH FROM arrived_at)::float8 "
            "FROM workflow_waiting_events WHERE tenant_id = %s AND workflow_id = %s "
            "ORDER BY id LIMIT %s",
            (tenant_id, workflow_id, limit),
        )
        rows = cur.fetchall()
    return [Waiting(workflow_id, r[1], json.loads(r[2]), r[3], id=r[0]) for r in rows]


def remove(tenant_id: str, ids: list[int]) -> None:
    with _cursor(tenant_id) as cur:
        cur.execute(
            "DELETE FROM workflow_waiting_events WHERE tenant_id = %s AND id = ANY(%s)",
            (tenant_id, ids),
        )


def counts(tenant_id: str) -> dict[str, tuple[int, float]]:
    """Workflow id -> how many events are kept for it, and when the oldest arrived."""
    with _cursor(tenant_id, read_only=True) as cur:
        cur.execute(
            "SELECT workflow_id, COUNT(*), EXTRACT(EPOCH FROM MIN(arrived_at))::float8 "
            "FROM workflow_waiting_events WHERE tenant_id = %s GROUP BY workflow_id",
            (tenant_id,),
        )
        return {r[0]: (int(r[1]), r[2]) for r in cur.fetchall()}
