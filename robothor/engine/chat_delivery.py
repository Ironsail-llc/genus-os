"""Use saved action evidence when the initial chat execution is interrupted."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncio

    from robothor.auth.deps import AuthContext
    from robothor.engine.chat import ChatSession
    from robothor.engine.models import AgentRun, PlanState

import asyncio
import logging
from types import SimpleNamespace
from uuid import UUID

from psycopg2.extras import RealDictCursor

from robothor.db.connection import get_connection, tenant_scope
from robothor.engine.chat_effect_receipts import family_effect_receipts
from robothor.engine.chat_goal_receipts import family_goal_receipts
from robothor.engine.chat_receipts import family_calendar_receipts
from robothor.engine.chat_result import receipt_result_text, result_text
from robothor.engine.models import RunStatus

logger = logging.getLogger(__name__)
_INTERRUPTED = {RunStatus.FAILED, RunStatus.TIMEOUT, RunStatus.CANCELLED}


def _saved_result(
    run_id: str, auth: AuthContext, observed_run: AgentRun | None = None
) -> dict[str, Any] | None:
    with (
        tenant_scope(auth.tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=RealDictCursor) as cur,
    ):
        cur.execute("SET LOCAL statement_timeout = '750ms'")
        cur.execute(
            """SELECT id,agent_id,status,output_text,error_message FROM agent_runs
               WHERE id=%s AND tenant_id=%s AND user_id=%s""",
            (run_id, auth.tenant_id, auth.user_id),
        )
        row = cur.fetchone()
        if not row:
            return None
        # Native terminal delivery can precede its asynchronous run-row update.
        # Use the returned terminal status only for this same authenticated run;
        # action outcomes still come exclusively from durable receipt records.
        if (
            observed_run is not None
            and str(observed_run.id) == run_id
            and observed_run.status in _INTERRUPTED
            and row["status"] in {"pending", "running"}
        ):
            row = {
                **row,
                "status": observed_run.status.value,
                "output_text": observed_run.output_text,
                "error_message": observed_run.error_message,
            }
        if RunStatus(row["status"]) not in _INTERRUPTED:
            return None
        receipts = family_calendar_receipts(cur, row, auth)
        receipts += family_effect_receipts(cur, row, auth)
        receipts += family_goal_receipts(cur, row, auth)
    return {
        "text": receipt_result_text(
            SimpleNamespace(**{**row, "status": RunStatus(row["status"])}), receipts
        ),
        "audit_outcome": bool(receipts)
        and not any(
            item.get("reconciliation_pending") or item["status"] == "executing" for item in receipts
        ),
        "run_id": str(row["id"]),
        "status": row["status"],
    }


async def final_result(run: AgentRun, auth: AuthContext) -> dict[str, Any]:
    from robothor.engine.agent_mode import reply_held

    if reply_held(run):  # shadow, service caller: recorded on the run, sent to nobody
        return {"text": ""}
    fallback = result_text(run)
    if run.status not in _INTERRUPTED:
        return {"text": fallback}
    try:
        identifier = str(UUID(str(run.id)))
        async with asyncio.timeout(1):
            saved = await asyncio.to_thread(_saved_result, identifier, auth, run)
            return saved or {"text": fallback}
    except Exception as exc:
        # A failed audit read is not evidence of either success or nonapplication.
        logger.warning("Chat result audit unavailable: %s", type(exc).__name__)
        return {"text": fallback}


def _saved_request(identifier: str, auth: AuthContext) -> dict[str, Any] | None:
    with tenant_scope(auth.tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '750ms'")
        cur.execute(
            """SELECT id FROM agent_runs WHERE tenant_id=%s AND user_id=%s
               AND parent_run_id IS NULL
               AND (correlation_id=%s::uuid OR runtime_context->>'request_id'=%s)
               ORDER BY started_at DESC LIMIT 2""",
            (auth.tenant_id, auth.user_id, identifier, identifier),
        )
        rows = cur.fetchall()
    return _saved_result(str(rows[0][0]), auth) if len(rows) == 1 else None


async def _room_turn(auth: AuthContext, session_key: str) -> tuple[Any, dict[str, Any] | None]:
    """``(ChatTarget, author extras)`` when ``session_key`` is a workspace's, else
    ``(None, None)``. The author is the caller, by the name the room's turn
    lock was taken under."""
    from robothor.engine import chat_rooms
    from robothor.rooms import dal
    from robothor.rooms.keys import parse_room_key

    parsed = parse_room_key(session_key)
    if parsed is None:
        return None, None
    try:
        room = await asyncio.to_thread(dal.get_room, auth.tenant_id, parsed[1])
    except Exception as exc:  # noqa: BLE001 - attribution costs nothing to lose here
        logger.warning("Interrupted room turn not attributed: %s", type(exc).__name__)
        return None, None
    if room is None or room.session_key != session_key:
        return None, None
    target = chat_rooms.ChatTarget(session_key, room, chat_rooms._turn_client.get(room.id))
    return target, target.author(auth, chat_rooms._answering.get(room.id, ""), None)


async def deliver_interruption(
    queue: asyncio.Queue[Any],
    session: ChatSession,
    auth: AuthContext,
    session_key: str,
    message: str,
    *,
    aborted: bool = False,
    plan: PlanState | None = None,
) -> bool:
    """Recover an exception after the native runner durably recorded interruption.

    On a workspace's session the user turn keeps its author and the save is
    awaited, so the room's activity mark moves and its ``room.message`` goes
    out before the turn's lock is freed, as for a finished turn."""
    from robothor.engine.chat_history import append_turn
    from robothor.engine.chat_store import plan_request_sender, save_exchange_async, service_sender
    from robothor.engine.runtime.current import active_context

    context = active_context.get()
    if not context or (context.tenant_id, context.principal_id) != (auth.tenant_id, auth.user_id):
        return False
    try:
        async with asyncio.timeout(1):
            saved = await asyncio.to_thread(_saved_request, context.request_id, auth)
    except Exception as exc:
        logger.warning("Interrupted chat audit unavailable: %s", type(exc).__name__)
        return False
    if not saved:
        return False
    if plan is not None:
        from robothor.engine.chat_plan_claim import finish_plan

        plan.execution_run_id = saved["run_id"]
        await finish_plan(session, plan, auth.tenant_id, session_key)
    target, extras = await _room_turn(auth, session_key)
    # The display copy carries only a room author. Service metadata is storage-only.
    append_turn(
        session,
        user_message=message,
        assistant_text=saved["text"],
        user_extras=plan.request_room_author if plan is not None else extras,
    )
    saving = save_exchange_async(
        session_key,
        message,
        saved["text"],
        channel="webchat",
        model_override=session.model_override,
        tenant_id=auth.tenant_id,
        user_extras=plan_request_sender(plan) if plan is not None else service_sender(auth, extras),
    )
    if target is None:
        session.history.create_save(saving)
    else:
        from robothor.engine import chat_rooms

        await chat_rooms.saved(target, saving)
    await queue.put({"event": "done", "data": {**saved, "aborted": aborted}})
    return True


async def deliver_plan_interruption(
    queue: asyncio.Queue[Any],
    session: ChatSession,
    auth: AuthContext,
    session_key: str,
    plan: PlanState,
    error: BaseException,
) -> None:
    """Resolve interrupted approval delivery without admitting the plan again."""
    aborted = isinstance(error, asyncio.CancelledError)
    if await deliver_interruption(
        queue, session, auth, session_key, plan.original_message, aborted=aborted, plan=plan
    ):
        return
    if aborted:
        await queue.put({"event": "done", "data": {"text": "", "aborted": True}})
    else:
        logger.error(
            "Plan execution error: %s",
            error,
            exc_info=(type(error), error, error.__traceback__),
        )
        await queue.put({"event": "error", "data": {"error": str(error)}})
