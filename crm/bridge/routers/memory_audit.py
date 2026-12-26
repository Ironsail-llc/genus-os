"""Read-only operator trail for governed memory writes and corrections.

Only a human owner, admin or auditor may read this route. The acting tenant
comes from the verified bridge session and is repeated in SQL, in addition to
the table's tenant RLS. Payloads are projected onto a small metadata allowlist
and redacted before they leave the appliance; claim text and procedure steps
never appear here. ``explain`` is the scoped path for a particular claim.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from psycopg2.extras import RealDictCursor

from robothor.db.connection import get_connection
from robothor.memory.rls_binding import bind_memory_evidence_tenant
from routers._operator import require_tenant_audit_reader
from routers._params import positive_int

router = APIRouter(prefix="/api/audit", tags=["audit"])

MAX_LIMIT = 100
DEFAULT_LIMIT = 50
_ACTIONS = frozenset(
    {"correct", "forget", "remember_rejected", "propose_procedure", "propose_procedure_rejected"}
)
_OPAQUE = r"(?:[0-9]{1,20}|[a-fA-F0-9]{12,64}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})"
_TARGET = re.compile(rf"(?:(?:mem|proc|fact|segment|window)[:-])?{_OPAQUE}")
_ACTOR = re.compile(rf"(?:(?:user|person|agent):)?{_OPAQUE}")
_CODES = {
    "reason": frozenset(
        {
            "fixed",
            "expired",
            "explicit_correction",
            "explicit_forget",
            "untrusted_authority_escalation",
            "untrusted_persistent_instruction",
        }
    ),
    "visibility": frozenset(
        {
            "private_person",
            "private_agent",
            "workspace",
            "organization",
            "cross_product",
        }
    ),
    "requested_authority": frozenset(
        {
            "AUTHORITATIVE_RECORD",
            "EXPLICIT_CORRECTION",
            "VERIFIED_FACT",
            "PROCEDURAL_VALIDATED",
            "ASSISTANT_INFERENCE",
            "UNTRUSTED_EXTERNAL",
        }
    ),
}


def _target(value: Any) -> str | None:
    return value if isinstance(value, str) and _TARGET.fullmatch(value) else None


def _safe_payload(value: Any) -> dict[str, Any]:
    """Validate both names and values. A reason or a procedure name can itself be a claim."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, Any] = {}
    for key, allowed in _CODES.items():
        item = value.get(key)
        if isinstance(item, str) and item in allowed:
            out[key] = item
    for key in ("actor_id", "agent_id"):
        item = value.get(key)
        if isinstance(item, str) and _ACTOR.fullmatch(item):
            out[key] = item
    if isinstance(value.get("cascade"), bool):
        out["cascade"] = value["cascade"]
    count = value.get("supporting_count")
    if type(count) is int and 0 <= count <= 2**31 - 1:
        out["supporting_count"] = count
    for key in ("at", "effective_at", "forgotten_at"):
        raw = value.get(key)
        if not isinstance(raw, str) or len(raw) > 64:
            continue
        try:
            out[key] = datetime.fromisoformat(raw).isoformat()
        except ValueError:
            continue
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
        " AND tenant_id = NULLIF(current_setting('app.tenant_id', true), '')"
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
        try:
            bind_memory_evidence_tenant(cur, tenant_id)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="tenant unavailable") from exc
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
    if target_id is not None and _target(target_id) is None:
        raise HTTPException(status_code=422, detail="invalid target_id")
    if action is not None and action not in _ACTIONS:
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
            "target_id": _target(row.get("target_id")),
            "replacement_id": _target(row.get("replacement_id")),
            "action": row["action"] if row.get("action") in _ACTIONS else "unknown",
            "payload": _safe_payload(row.get("payload")),
            "recorded_at": row["recorded_at"].isoformat()
            if hasattr(row["recorded_at"], "isoformat")
            else row["recorded_at"],
        }
        for row in visible
    ]
    next_cursor = str(events[-1]["id"]) if len(rows) > page and events else None
    return {"events": events, "count": len(events), "next_cursor": next_cursor}
