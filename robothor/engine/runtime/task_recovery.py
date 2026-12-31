"""Trusted CRM task readback keyed by the pre-dispatch effect identity."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from psycopg2.extras import RealDictCursor

from robothor.db import effect_writes
from robothor.db.connection import tenant_scope
from robothor.engine.runtime import effects

if TYPE_CHECKING:
    from robothor.engine.runtime.effects import EffectScope
    from robothor.engine.tools.dispatch import ToolContext

logger = logging.getLogger(__name__)


def task_options(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    from robothor.engine.runtime.effect_dispatch import effect_run_id

    record = effects.active_effect.get()
    if record is None:
        return {}
    if (
        record["tool_name"] != "create_task"
        or record["tenant_id"] != ctx.tenant_id
        or record["run_id"] != effect_run_id(ctx)
        or record["fingerprint"] != effects.fingerprint("create_task", args)
    ):
        raise effects.EffectIdentityError(
            "Task effect identity does not match the authorized dispatch"
        )
    # Host-only opt-in: synthetic or adapter tools with this name are not verifiers.
    record["_native_readback"] = True
    return {"task_id": str(record["id"]), "effect_id": str(record["id"])}


def verify(record: dict[str, Any]) -> effects.Verification:
    # Either the reserved new ID or an existing ID recorded by trusted dedup code.
    lookup = (record.get("resolution") or {}).get("lookup") or {}
    identifier = str(lookup.get("task_id") or record["id"])
    with tenant_scope(record["tenant_id"]), effects.get_connection() as conn, conn.cursor() as cur:
        # First, so no write of this attempt can start while the row is read.
        writing = effect_writes.write_open(cur, record["id"])
        # Deleted rows included: a task created and later deleted was applied.
        cur.execute(
            "SELECT title,body,status,deleted_at FROM crm_tasks WHERE tenant_id=%s AND id=%s",
            (record["tenant_id"], identifier),
        )
        row = cur.fetchone()
    if row is None:
        # No row and no open write: it can no longer land (robothor.db.effect_writes).
        # A dedup receipt names a task this call did not create; leave it alone.
        # Only a write that recorded it is keyed and locked proves anything
        # by its absence: a cross-tenant or adapter-routed call does not.
        if writing or lookup or record.get("keyed_write") is not True:
            return effects.Verification("unknown")
        return effects.Verification("not_applied", True, "crm_tasks:" + identifier)
    return effects.Verification(
        "applied",
        True,
        "crm_tasks:" + identifier,
        {
            "id": identifier,
            "title": row[0],
            "body": row[1],
            "status": row[2],
            "verification": "verified",
            "verification_scope": "stored_task_snapshot",
            **({"deduplicated": True} if lookup else {}),
            **({"deleted": True} if row[3] is not None else {}),
        },
    )


def recover(context: EffectScope, effect_id: Any) -> dict[str, Any] | None:
    try:
        record = effects.read(context, effect_id)
        if not record or record["tool_name"] != "create_task":
            return None
        if record["state"] == "uncertain":
            effects.resolve(context, effect_id, verify)
            record = effects.read(context, effect_id)
        if record and record["state"] == "confirmed":
            return {
                **record["resolution"]["result"],
                "effect_id": str(effect_id),
                "recovered": True,
            }
    except Exception:
        logger.warning("CRM task readback deferred", exc_info=True)
    return None


def sweep(tenant_id: str) -> None:
    with (
        tenant_scope(tenant_id),
        effects.get_connection() as conn,
        conn.cursor(cursor_factory=RealDictCursor) as cur,
    ):
        cur.execute(
            """SELECT id,principal_id FROM agent_runtime_effects WHERE tenant_id=%s
               AND tool_name='create_task' AND state='uncertain'
               ORDER BY updated_at,id LIMIT 100""",
            (tenant_id,),
        )
        rows = cur.fetchall()
    for row in rows:
        recover(SimpleNamespace(tenant_id=tenant_id, principal_id=row["principal_id"]), row["id"])
        # Rotate unresolved readbacks so one with a write still open cannot
        # starve later records. This changes no verdict or compare-and-swap version.
        with tenant_scope(tenant_id), effects.get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE agent_runtime_effects SET updated_at=now() WHERE id=%s AND tenant_id=%s AND state='uncertain'",
                (row["id"], tenant_id),
            )
