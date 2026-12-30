"""Repair missing vectors for current shared Knowledge articles."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from psycopg2.extras import RealDictCursor

from robothor.db.connection import get_connection, tenant_scope
from robothor.engine import services
from robothor.knowledge import team
from robothor.knowledge.team import _embed_text, _embedding_literal

if TYPE_CHECKING:
    import uuid

logger = logging.getLogger(__name__)
_BATCH_SIZE = 2
_after: dict[str, uuid.UUID] = {}


def _pending(tenant_id: str) -> list[dict[str, Any]]:
    """Take a bounded snapshot without retaining a connection during embedding."""
    after = _after.get(tenant_id)
    rows: list[dict[str, Any]] = []
    with tenant_scope(tenant_id), get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        ranges = (
            (("", None),)
            if after is None
            else (("AND k.id > %s", after), ("AND k.id <= %s", after))
        )
        for condition, bound in ranges:
            params = (
                (tenant_id, bound, _BATCH_SIZE) if bound is not None else (tenant_id, _BATCH_SIZE)
            )
            cur.execute(
                "SELECT k.id, k.version, k.title, k.body FROM team_knowledge_items k "
                "JOIN crm_tenants t ON t.id = k.tenant_id AND t.active "
                "WHERE k.tenant_id = %s AND NOT k.removed AND NOT k.staff_only "
                "AND k.embedding IS NULL " + condition + " ORDER BY k.id LIMIT %s",
                params,
            )
            rows.extend(dict(row) for row in cur.fetchall())
            if rows:
                break
        if rows:
            _after[tenant_id] = rows[-1]["id"]
    return rows


def _save(tenant_id: str, row: dict[str, Any], literal: str) -> bool:
    with tenant_scope(tenant_id), get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE team_knowledge_items k SET embedding = %s::vector "
            "WHERE k.tenant_id = %s AND k.id = %s AND k.version = %s "
            "AND k.title = %s AND k.body = %s AND NOT k.removed AND NOT k.staff_only "
            "AND k.embedding IS NULL "
            "AND EXISTS (SELECT 1 FROM crm_tenants t WHERE t.id = k.tenant_id AND t.active)",
            (literal, tenant_id, row["id"], row["version"], row["title"], row["body"]),
        )
        return bool(cur.rowcount == 1)


async def repair_missing_team_vectors(tenant_id: str) -> int:
    """Return the number of repaired articles in one bounded pass."""
    if services.get_service("team_knowledge_v1") is not team.team_knowledge:
        return 0
    try:
        pending = await asyncio.to_thread(_pending, tenant_id)
    except Exception as exc:  # noqa: BLE001 -- maintenance retries on its next turn
        logger.warning("Knowledge vector scan failed (%s)", type(exc).__name__)
        return 0
    repaired = 0
    for row in pending:
        try:
            vector = await asyncio.to_thread(_embed_text, f"{row['title']}\n\n{row['body']}")
            literal = _embedding_literal(vector)
            if literal is None:
                continue
            if await asyncio.to_thread(_save, tenant_id, row, literal):
                repaired += 1
        except Exception as exc:  # noqa: BLE001 -- other rows still get a chance
            logger.warning("Knowledge vector repair failed (%s)", type(exc).__name__)
    return repaired
