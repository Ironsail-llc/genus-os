"""Synchronous PostgreSQL ledger CRUD for A2A v1.0 tasks, messages, and artifacts.

Every function opens its connection inside ``tenant_scope(tenant_id)`` so
PostgreSQL RLS policies enforce tenant isolation alongside explicit
``tenant_id`` WHERE predicates. Async callers MUST invoke these helpers through
``asyncio.to_thread(...)``.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import psycopg2.extras

from robothor.a2a.models import (
    TERMINAL_STATES,
    VALID_TRANSITIONS,
    Artifact,
    Message,
    MessageRole,
    Part,
    Task,
    TaskState,
    TaskStatus,
)
from robothor.constants import DEFAULT_TENANT
from robothor.db.connection import get_connection, tenant_scope

if TYPE_CHECKING:
    from collections.abc import Collection

_MAX_LIMIT = 200


class InvalidStateTransitionError(ValueError):
    """Raised when an A2A task state transition violates ``VALID_TRANSITIONS``."""


class StaleTaskTurnError(RuntimeError):
    """Raised when a conditional task update sees a newer turn or changed state."""


def _is_valid_uuid(value: str | None) -> bool:
    if not value:
        return False
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _deserialize_parts(raw_parts: Any) -> list[Part]:
    if isinstance(raw_parts, str):
        raw_parts = json.loads(raw_parts)
    if not isinstance(raw_parts, list):
        return []
    return [Part.model_validate(item) for item in raw_parts]


def _serialize_parts(parts: list[Part]) -> str:
    return json.dumps([p.model_dump(by_alias=True, exclude_none=True, mode="json") for p in parts])


def _row_to_message(row: dict[str, Any], *, task_id: str, context_id: str) -> Message:
    meta = row.get("metadata")
    if isinstance(meta, str):
        meta = json.loads(meta)
    return Message(
        message_id=str(row["message_id"]),
        role=MessageRole(row["role"]),
        parts=_deserialize_parts(row.get("parts")),
        context_id=context_id,
        task_id=task_id,
        reference_task_ids=list(row.get("reference_task_ids") or []),
        metadata=meta if isinstance(meta, dict) and meta else None,
    )


def _row_to_artifact(row: dict[str, Any]) -> Artifact:
    meta = row.get("metadata")
    if isinstance(meta, str):
        meta = json.loads(meta)
    return Artifact(
        artifact_id=str(row["artifact_id"]),
        name=row.get("name"),
        description=row.get("description"),
        parts=_deserialize_parts(row.get("parts")),
        metadata=meta if isinstance(meta, dict) and meta else None,
    )


def _hydrate_task(cur: Any, row: dict[str, Any]) -> Task:
    task_id = str(row["id"])
    context_id = str(row["context_id"])

    cur.execute(
        """SELECT message_id, role, parts, reference_task_ids, metadata, created_at
             FROM a2a_messages
            WHERE task_id = %s
            ORDER BY created_at ASC, id ASC""",
        (task_id,),
    )
    history = [
        _row_to_message(dict(r), task_id=task_id, context_id=context_id) for r in cur.fetchall()
    ]

    cur.execute(
        """SELECT artifact_id, name, description, parts, metadata, created_at
             FROM a2a_artifacts
            WHERE task_id = %s
            ORDER BY created_at ASC, id ASC""",
        (task_id,),
    )
    artifacts = [_row_to_artifact(dict(r)) for r in cur.fetchall()]

    raw_meta = row.get("metadata")
    if isinstance(raw_meta, str):
        raw_meta = json.loads(raw_meta)
    meta: dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    routing_meta = {
        "tenantId": row.get("tenant_id"),
        "callerAgentId": row.get("caller_agent_id"),
        "callerTenantId": row.get("caller_tenant_id"),
        "calleeAgentId": row.get("callee_agent_id"),
        "calleeTenantId": row.get("callee_tenant_id"),
        "calleeRunId": str(row["callee_run_id"]) if row.get("callee_run_id") else None,
        "crmTaskId": str(row["crm_task_id"]) if row.get("crm_task_id") else None,
        "correlationId": row.get("correlation_id"),
        "idempotencyKey": row.get("idempotency_key"),
        "direction": row.get("direction"),
        "skillId": row.get("skill_id"),
    }
    meta.update({key: val for key, val in routing_meta.items() if val is not None})

    status_msg_text = row.get("status_message")
    status_msg = (
        Message(
            role=MessageRole.ROLE_AGENT,
            parts=[Part(text=str(status_msg_text))],
            context_id=context_id,
            task_id=task_id,
        )
        if status_msg_text
        else None
    )
    timestamp = row.get("updated_at") or row.get("created_at") or datetime.now(UTC)
    return Task(
        id=task_id,
        context_id=context_id,
        status=TaskStatus(
            state=TaskState(row["state"]),
            message=status_msg,
            timestamp=timestamp,
        ),
        artifacts=artifacts,
        history=history,
        metadata=meta or None,
    )


def create_task(
    *,
    tenant_id: str = DEFAULT_TENANT,
    caller_agent_id: str,
    callee_agent_id: str,
    message: Message,
    context_id: str | None = None,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
    caller_tenant_id: str | None = None,
    callee_tenant_id: str | None = None,
    direction: str = "local",
    skill_id: str | None = None,
    crm_task_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> tuple[Task, bool]:
    """Create a new A2A task + initial message, or return existing on idempotency match.

    Idempotency is scoped to ``(tenant_id, caller_tenant_id, caller_agent_id,
    idempotency_key)`` so two distinct callers cannot collide on a shared key.
    Returns ``(task, created)``.
    """
    resolved_context = context_id or message.context_id or str(uuid.uuid4())
    resolved_caller_tenant = caller_tenant_id or tenant_id
    resolved_callee_tenant = callee_tenant_id or tenant_id
    resolved_crm_task_id = crm_task_id if _is_valid_uuid(crm_task_id) else None

    with (
        tenant_scope(tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        cur.execute(
            """INSERT INTO a2a_tasks (
                   tenant_id, context_id, correlation_id, idempotency_key,
                   caller_agent_id, caller_tenant_id, callee_agent_id, callee_tenant_id,
                   crm_task_id, direction, skill_id, state, metadata
               )
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
               ON CONFLICT (tenant_id, caller_tenant_id, caller_agent_id, idempotency_key)
               WHERE idempotency_key IS NOT NULL
               DO NOTHING
               RETURNING *""",
            (
                tenant_id,
                resolved_context,
                correlation_id,
                idempotency_key,
                caller_agent_id,
                resolved_caller_tenant,
                callee_agent_id,
                resolved_callee_tenant,
                resolved_crm_task_id,
                direction,
                skill_id,
                TaskState.TASK_STATE_SUBMITTED.value,
                json.dumps(metadata or {}),
            ),
        )
        inserted_row = cur.fetchone()
        if inserted_row is None:
            cur.execute(
                """SELECT * FROM a2a_tasks
                    WHERE tenant_id = %s
                      AND caller_tenant_id = %s
                      AND caller_agent_id = %s
                      AND idempotency_key = %s
                    LIMIT 1""",
                (tenant_id, resolved_caller_tenant, caller_agent_id, idempotency_key),
            )
            existing = cur.fetchone()
            if existing is None:
                raise RuntimeError(f"Idempotency conflict lookup missed key {idempotency_key!r}")
            existing_dict = dict(existing)
            if (
                existing_dict.get("callee_agent_id") != callee_agent_id
                or existing_dict.get("callee_tenant_id") != resolved_callee_tenant
            ):
                raise ValueError(
                    f"Idempotency key {idempotency_key!r} is already bound to callee "
                    f"{existing_dict.get('callee_tenant_id')!r}:{existing_dict.get('callee_agent_id')!r}, "
                    f"not {resolved_callee_tenant!r}:{callee_agent_id!r}"
                )
            return _hydrate_task(cur, existing_dict), False

        task_row = dict(inserted_row)
        task_id = str(task_row["id"])

        cur.execute(
            """INSERT INTO a2a_messages (
                   tenant_id, task_id, message_id, role, parts, reference_task_ids, metadata
               )
               VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s::jsonb)""",
            (
                tenant_id,
                task_id,
                message.message_id,
                message.role.value,
                _serialize_parts(message.parts),
                list(message.reference_task_ids),
                json.dumps(message.metadata or {}),
            ),
        )
        task = _hydrate_task(cur, task_row)
        conn.commit()
        return task, True


def get_task(task_id: str, *, tenant_id: str = DEFAULT_TENANT) -> Task | None:
    """Fetch a single A2A task hydrated with messages and artifacts."""
    if not _is_valid_uuid(task_id):
        return None
    with (
        tenant_scope(tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        cur.execute(
            "SELECT * FROM a2a_tasks WHERE id = %s AND tenant_id = %s",
            (task_id, tenant_id),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return _hydrate_task(cur, dict(row))


def list_tasks(
    *,
    tenant_id: str = DEFAULT_TENANT,
    agent_id: str | None = None,
    state: str | None = None,
    context_id: str | None = None,
    correlation_id: str | None = None,
    direction: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Task]:
    """List tenant-scoped A2A tasks matching optional filters (newest first)."""
    clauses: list[str] = ["tenant_id = %s"]
    params: list[Any] = [tenant_id]
    if agent_id:
        clauses.append("(caller_agent_id = %s OR callee_agent_id = %s)")
        params.extend([agent_id, agent_id])
    if state:
        clauses.append("state = %s")
        params.append(state)
    if context_id:
        clauses.append("context_id = %s")
        params.append(context_id)
    if correlation_id:
        clauses.append("correlation_id = %s")
        params.append(correlation_id)
    if direction:
        clauses.append("direction = %s")
        params.append(direction)

    safe_limit = max(1, min(int(limit), _MAX_LIMIT))
    safe_offset = max(0, int(offset))
    sql = (
        f"SELECT * FROM a2a_tasks WHERE {' AND '.join(clauses)} "  # noqa: S608
        "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s"
    )
    params.extend([safe_limit, safe_offset])

    with (
        tenant_scope(tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        cur.execute(sql, tuple(params))
        rows = [dict(r) for r in cur.fetchall()]
        return [_hydrate_task(cur, row) for row in rows]


def update_task_state(
    task_id: str,
    new_state: TaskState,
    *,
    tenant_id: str = DEFAULT_TENANT,
    status_message: str | None = None,
    callee_run_id: str | None = None,
    expected_state: TaskState | None = None,
    expected_callee_run_id: str | None = None,
    metadata_patch: dict[str, Any] | None = None,
) -> Task:
    """Transition an A2A task to *new_state*, enforcing ``VALID_TRANSITIONS``.

    When *expected_state* or *expected_callee_run_id* is given, the row locked
    under ``FOR UPDATE`` must still match both or :class:`StaleTaskTurnError` is
    raised — preventing an earlier turn's exit from overwriting a newer turn.
    """
    if not _is_valid_uuid(task_id):
        raise KeyError(f"Unknown A2A task: {task_id}")
    with (
        tenant_scope(tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        cur.execute(
            "SELECT * FROM a2a_tasks WHERE id = %s AND tenant_id = %s FOR UPDATE",
            (task_id, tenant_id),
        )
        row = cur.fetchone()
        if row is None:
            raise KeyError(f"Unknown A2A task: {task_id}")

        current_state = TaskState(row["state"])
        if expected_state is not None and current_state != expected_state:
            raise StaleTaskTurnError(
                f"A2A task {task_id} state is {current_state}, expected {expected_state}"
            )
        current_run_id = str(row["callee_run_id"]) if row.get("callee_run_id") else None
        if expected_callee_run_id is not None and current_run_id != expected_callee_run_id:
            raise StaleTaskTurnError(
                f"A2A task {task_id} callee_run_id changed ({current_run_id} != {expected_callee_run_id})"
            )

        if new_state not in VALID_TRANSITIONS[current_state]:
            raise InvalidStateTransitionError(
                f"Cannot transition A2A task {task_id} from {current_state} to {new_state}"
            )

        sets = ["state = %s", "updated_at = NOW()"]
        params: list[Any] = [new_state.value]
        if new_state in TERMINAL_STATES:
            sets.append("completed_at = NOW()")
        if status_message is not None:
            sets.append("status_message = %s")
            params.append(status_message)
        if callee_run_id is not None and _is_valid_uuid(callee_run_id):
            sets.append("callee_run_id = %s")
            params.append(callee_run_id)
        if metadata_patch:
            sets.append("metadata = metadata || %s::jsonb")
            params.append(json.dumps(metadata_patch))

        params.extend([task_id, tenant_id])
        cur.execute(
            f"UPDATE a2a_tasks SET {', '.join(sets)} "  # noqa: S608
            "WHERE id = %s AND tenant_id = %s RETURNING *",
            tuple(params),
        )
        updated_row = dict(cur.fetchone())
        task = _hydrate_task(cur, updated_row)
        conn.commit()
        return task


def append_message(
    task_id: str,
    message: Message,
    *,
    tenant_id: str = DEFAULT_TENANT,
) -> Message:
    """Append a message turn to an existing A2A task."""
    with (
        tenant_scope(tenant_id),
        get_connection() as conn,
        conn.cursor() as cur,
    ):
        cur.execute(
            """INSERT INTO a2a_messages (
                   tenant_id, task_id, message_id, role, parts, reference_task_ids, metadata
               )
               VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s::jsonb)""",
            (
                tenant_id,
                task_id,
                message.message_id,
                message.role.value,
                _serialize_parts(message.parts),
                list(message.reference_task_ids),
                json.dumps(message.metadata or {}),
            ),
        )
        cur.execute(
            "UPDATE a2a_tasks SET updated_at = NOW() WHERE id = %s AND tenant_id = %s",
            (task_id, tenant_id),
        )
        conn.commit()
        return message.model_copy(update={"task_id": task_id})


def append_artifact(
    task_id: str,
    artifact: Artifact,
    *,
    tenant_id: str = DEFAULT_TENANT,
) -> Artifact:
    """Persist an output artifact on an existing A2A task."""
    with (
        tenant_scope(tenant_id),
        get_connection() as conn,
        conn.cursor() as cur,
    ):
        cur.execute(
            """INSERT INTO a2a_artifacts (
                   tenant_id, task_id, artifact_id, name, description,
                   parts, append, last_chunk, metadata
               )
               VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb)""",
            (
                tenant_id,
                task_id,
                artifact.artifact_id,
                artifact.name,
                artifact.description,
                _serialize_parts(artifact.parts),
                False,
                True,
                json.dumps(artifact.metadata or {}),
            ),
        )
        cur.execute(
            "UPDATE a2a_tasks SET updated_at = NOW() WHERE id = %s AND tenant_id = %s",
            (task_id, tenant_id),
        )
        conn.commit()
        return artifact


def complete_task(
    task_id: str,
    *,
    tenant_id: str = DEFAULT_TENANT,
    expected_callee_run_id: str,
    reply_message: Message,
    artifact: Artifact,
    callee_run_id: str | None = None,
) -> Task:
    """Atomically append final message + artifact and mark task ``TASK_STATE_COMPLETED``.

    Runs inside a single PostgreSQL transaction so a write failure during message
    or artifact insertion rolls back cleanly and never leaves the task in
    ``TASK_STATE_COMPLETED`` without its output.
    """
    if not _is_valid_uuid(task_id):
        raise KeyError(f"Unknown A2A task: {task_id}")
    with (
        tenant_scope(tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        cur.execute(
            "SELECT * FROM a2a_tasks WHERE id = %s AND tenant_id = %s FOR UPDATE",
            (task_id, tenant_id),
        )
        row = cur.fetchone()
        if row is None:
            raise KeyError(f"Unknown A2A task: {task_id}")

        current_state = TaskState(row["state"])
        if current_state != TaskState.TASK_STATE_WORKING:
            raise StaleTaskTurnError(
                f"A2A task {task_id} state is {current_state}, expected TASK_STATE_WORKING"
            )
        current_run_id = str(row["callee_run_id"]) if row.get("callee_run_id") else None
        if current_run_id != expected_callee_run_id:
            raise StaleTaskTurnError(
                f"A2A task {task_id} callee_run_id changed ({current_run_id} != {expected_callee_run_id})"
            )

        cur.execute(
            """INSERT INTO a2a_messages (
                   tenant_id, task_id, message_id, role, parts, reference_task_ids, metadata
               )
               VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s::jsonb)""",
            (
                tenant_id,
                task_id,
                reply_message.message_id,
                reply_message.role.value,
                _serialize_parts(reply_message.parts),
                list(reply_message.reference_task_ids),
                json.dumps(reply_message.metadata or {}),
            ),
        )
        cur.execute(
            """INSERT INTO a2a_artifacts (
                   tenant_id, task_id, artifact_id, name, description,
                   parts, append, last_chunk, metadata
               )
               VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb)""",
            (
                tenant_id,
                task_id,
                artifact.artifact_id,
                artifact.name,
                artifact.description,
                _serialize_parts(artifact.parts),
                False,
                True,
                json.dumps(artifact.metadata or {}),
            ),
        )
        final_run_id = (
            callee_run_id
            if callee_run_id is not None and _is_valid_uuid(callee_run_id)
            else expected_callee_run_id
        )
        cur.execute(
            """UPDATE a2a_tasks
                  SET state = 'TASK_STATE_COMPLETED',
                      callee_run_id = %s,
                      completed_at = NOW(),
                      updated_at = NOW()
                WHERE id = %s AND tenant_id = %s
                RETURNING *""",
            (final_run_id, task_id, tenant_id),
        )
        updated_row = dict(cur.fetchone())
        task = _hydrate_task(cur, updated_row)
        conn.commit()
        return task


def reconcile_orphaned_tasks(
    tenant_id: str = DEFAULT_TENANT,
    *,
    active_task_ids: Collection[str] = (),
    reason: str = "engine restarted while task was in progress",
) -> list[dict[str, Any]]:
    """Mark any ``SUBMITTED`` or ``WORKING`` tasks not in *active_task_ids* as ``FAILED``.

    Returns metadata dicts for each reconciled task so callers can emit
    ``a2a:task.updated`` wake hooks and audit rows.
    """
    active = [str(tid) for tid in active_task_ids if _is_valid_uuid(tid)]
    with (
        tenant_scope(tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        if active:
            cur.execute(
                """UPDATE a2a_tasks
                      SET state = 'TASK_STATE_FAILED',
                          status_message = %s,
                          completed_at = NOW(),
                          updated_at = NOW()
                    WHERE tenant_id = %s
                      AND direction <> 'outbound'
                      AND state IN ('TASK_STATE_SUBMITTED', 'TASK_STATE_WORKING')
                      AND id::text != ALL(%s)
                RETURNING id, context_id, caller_agent_id, callee_agent_id, direction, correlation_id,
                          caller_tenant_id, tenant_id, metadata""",
                (reason, tenant_id, active),
            )
        else:
            cur.execute(
                """UPDATE a2a_tasks
                      SET state = 'TASK_STATE_FAILED',
                          status_message = %s,
                          completed_at = NOW(),
                          updated_at = NOW()
                    WHERE tenant_id = %s
                      AND direction <> 'outbound'
                      AND state IN ('TASK_STATE_SUBMITTED', 'TASK_STATE_WORKING')
                RETURNING id, context_id, caller_agent_id, callee_agent_id, direction, correlation_id,
                          caller_tenant_id, tenant_id, metadata""",
                (reason, tenant_id),
            )
        rows: list[dict[str, Any]] = []
        for r in cur.fetchall():
            raw_meta = r.get("metadata")
            if isinstance(raw_meta, str):
                raw_meta = json.loads(raw_meta)
            rows.append(
                {
                    "id": str(r["id"]),
                    "context_id": str(r["context_id"]),
                    "caller_agent_id": str(r.get("caller_agent_id") or ""),
                    "caller_tenant_id": r.get("caller_tenant_id"),
                    "callee_agent_id": str(r.get("callee_agent_id") or ""),
                    "tenant_id": str(r.get("tenant_id") or tenant_id),
                    "direction": str(r.get("direction") or "local"),
                    "correlation_id": r.get("correlation_id"),
                    "metadata": dict(raw_meta) if isinstance(raw_meta, dict) else {},
                }
            )
        conn.commit()
        return rows


def reset_outbound_for_retry(
    task_id: str,
    *,
    tenant_id: str = DEFAULT_TENANT,
) -> Task:
    """Reset a FAILED or REJECTED local outbound proxy task to SUBMITTED for an idempotent retry.

    Preserves the original ``idempotency_key`` so the remote callee cell's unique
    index deduplicates cleanly if the prior attempt actually reached the callee
    before a transport drop. Never allowed on non-outbound or COMPLETED/CANCELED rows.
    """
    if not _is_valid_uuid(task_id):
        raise KeyError(f"Unknown A2A task: {task_id}")
    with (
        tenant_scope(tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        cur.execute(
            "SELECT * FROM a2a_tasks WHERE id = %s AND tenant_id = %s FOR UPDATE",
            (task_id, tenant_id),
        )
        row = cur.fetchone()
        if row is None:
            raise KeyError(f"Unknown A2A task: {task_id}")
        current_state = TaskState(row["state"])
        if row.get("direction") != "outbound" or current_state not in {
            TaskState.TASK_STATE_FAILED,
            TaskState.TASK_STATE_REJECTED,
        }:
            raise InvalidStateTransitionError(
                f"Cannot reset A2A task {task_id} (direction={row.get('direction')}, "
                f"state={current_state}) for retry"
            )
        cur.execute(
            """UPDATE a2a_tasks
                  SET state = %s,
                      status_message = NULL,
                      completed_at = NULL,
                      updated_at = NOW()
                WHERE id = %s AND tenant_id = %s
            RETURNING *""",
            (TaskState.TASK_STATE_SUBMITTED.value, task_id, tenant_id),
        )
        updated_row = dict(cur.fetchone())
        task = _hydrate_task(cur, updated_row)
        conn.commit()
        return task


def purge_expired_tasks(days: int = 90) -> int:
    """Delete terminal A2A tasks older than *days* (cascades messages & artifacts)."""
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """DELETE FROM a2a_tasks
                WHERE state IN (
                    'TASK_STATE_COMPLETED',
                    'TASK_STATE_FAILED',
                    'TASK_STATE_CANCELED',
                    'TASK_STATE_REJECTED'
                )
                  AND completed_at IS NOT NULL
                  AND completed_at < NOW() - make_interval(days => %s)""",
            (int(days),),
        )
        deleted = int(cur.rowcount or 0)
        conn.commit()
        return deleted
