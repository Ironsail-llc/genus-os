"""Read-only operator trail for governed memory writes and corrections.

Only a human owner, admin or auditor may read this route. The acting tenant
comes from the verified bridge session and is repeated in SQL, in addition to
the table's tenant RLS. Payloads are projected onto a small metadata allowlist
and redacted before they leave the appliance; claim text and procedure steps
never appear here. ``explain`` is the scoped path for a particular claim.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from psycopg2.extras import RealDictCursor

from robothor.db.connection import get_connection
from robothor.sanitize import sanitize_log
from robothor.secrets.redaction import redact, redact_personal_data
from routers._operator import require_tenant_audit_reader
from routers._params import positive_int

router = APIRouter(prefix="/api/audit", tags=["audit"])

MAX_LIMIT = 100
DEFAULT_LIMIT = 50
_ACTION = re.compile(r"[a-z][a-z0-9_]{0,63}")
_PAYLOAD_FIELDS = frozenset(
    {
        "actor_id",
        "agent_id",
        "reason",
        "procedure_name",
        "source_ref",
        "requested_authority",
        "visibility",
        "supporting_count",
        "cascade",
        "at",
        "effective_at",
        "forgotten_at",
    }
)


def _safe_text(value: Any) -> str:
    return sanitize_log(redact_personal_data(redact(str(value))))[:500]


def _safe_payload(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, Any] = {}
    for key in _PAYLOAD_FIELDS:
        item = value.get(key)
        if item is None:
            continue
        if isinstance(item, bool | int | float):
            out[key] = item
        elif isinstance(item, str):
            out[key] = _safe_text(item)
    return out


def _fetch_page(
    *,
    tenant_id: str,
    target_id: str | None,
    action: str | None,
    cursor: int | None,
    limit: int,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT id, tenant_id, target_id, replacement_id, action, payload, recorded_at "
        "FROM memory_orchestrator_audit WHERE tenant_id = %s"
    )
    params: list[Any] = [tenant_id]
    if target_id is not None:
        sql += " AND (target_id = %s OR replacement_id = %s)"
        params.extend((target_id, target_id))
    if action is not None:
        sql += " AND action = %s"
        params.append(action)
    if cursor is not None:
        sql += " AND id < %s"
        params.append(cursor)
    sql += " ORDER BY id DESC LIMIT %s"
    params.append(limit + 1)
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]


@router.get("/memory")
def list_memory_audit(
    request: Request,
    target_id: str | None = Query(None, description="Claim or procedure ID"),
    action: str | None = Query(None, description="Memory action"),
    limit: str = Query(str(DEFAULT_LIMIT)),
    cursor: str | None = Query(None, description="Last event ID of the prior page"),
) -> dict[str, Any]:
    """Newest governed-memory events for the caller's acting tenant."""
    require_tenant_audit_reader(request)
    tenant_id = str(request.state.auth.tenant_id)
    page = positive_int(limit, field="limit", maximum=MAX_LIMIT)
    after = positive_int(cursor, field="cursor") if cursor is not None else None
    if target_id is not None and (not target_id or len(target_id) > 256):
        raise HTTPException(status_code=422, detail="target_id must be 1–256 characters")
    if action is not None and not _ACTION.fullmatch(action):
        raise HTTPException(status_code=422, detail="invalid action")

    rows = _fetch_page(
        tenant_id=tenant_id,
        target_id=target_id,
        action=action,
        cursor=after,
        limit=page,
    )
    # Keep the session tenant as the final output boundary even if a storage
    # adapter is changed or accidentally returns a row outside its SQL scope.
    rows = [row for row in rows if row.get("tenant_id") == tenant_id]
    visible = rows[:page]
    events = [
        {
            "id": int(row["id"]),
            "target_id": _safe_text(row["target_id"]) if row.get("target_id") else None,
            "replacement_id": _safe_text(row["replacement_id"])
            if row.get("replacement_id")
            else None,
            "action": _safe_text(row["action"]),
            "payload": _safe_payload(row.get("payload")),
            "recorded_at": row["recorded_at"].isoformat()
            if hasattr(row["recorded_at"], "isoformat")
            else row["recorded_at"],
        }
        for row in visible
    ]
    next_cursor = str(events[-1]["id"]) if len(rows) > page and events else None
    return {"events": events, "count": len(events), "next_cursor": next_cursor}
