"""Trusted CRM note readback keyed by the pre-dispatch effect identity."""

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


def note_options(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    from robothor.engine.runtime.effect_dispatch import effect_run_id

    record = effects.active_effect.get()
    if record is None:
        return {}
    if (
        record["tool_name"] != "create_note"
        or record["tenant_id"] != ctx.tenant_id
        or record["run_id"] != effect_run_id(ctx)
        or record["fingerprint"] != effects.fingerprint("create_note", args)
    ):
        raise effects.EffectIdentityError(
            "Note effect identity does not match the authorized dispatch"
        )
    # Host-only opt-in: synthetic or adapter tools with this name are not verifiers.
    record["_native_readback"] = True
    return {"note_id": str(record["id"]), "effect_id": str(record["id"])}


def verify(record: dict[str, Any]) -> effects.Verification:
    # The host reserved this UUID before the create handler ran. The model
    # cannot supply it as an argument or nominate a different existing note.
    with tenant_scope(record["tenant_id"]), effects.get_connection() as conn, conn.cursor() as cur:
        # First, so no write of this attempt can start while the row is read.
        writing = effect_writes.write_open(cur, record["id"])
        # Deleted rows included: a note created and later deleted was applied.
        cur.execute(
            "SELECT title FROM crm_notes WHERE tenant_id=%s AND id=%s",
            (record["tenant_id"], str(record["id"])),
        )
        row = cur.fetchone()
    reference = "crm_notes:" + str(record["id"])
    if row is None:
        # No row and no open write: it can no longer land (robothor.db.effect_writes).
        # Only a write that recorded it is keyed and locked proves anything
        # by its absence: a cross-tenant or adapter-routed call does not.
        if writing or record.get("keyed_write") is not True:
            return effects.Verification("unknown")
        return effects.Verification("not_applied", True, reference)
    return effects.Verification(
        "applied", True, reference, {"id": str(record["id"]), "title": row[0]}
    )


def recover(context: EffectScope, effect_id: Any) -> dict[str, Any] | None:
    try:
        record = effects.read(context, effect_id)
        if not record or record["tool_name"] != "create_note":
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
        logger.warning("CRM note readback deferred", exc_info=True)
    return None


def sweep(tenant_id: str) -> None:
    with (
        tenant_scope(tenant_id),
        effects.get_connection() as conn,
        conn.cursor(cursor_factory=RealDictCursor) as cur,
    ):
        cur.execute(
            """SELECT id,principal_id FROM agent_runtime_effects WHERE tenant_id=%s
               AND tool_name='create_note' AND state='uncertain'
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
