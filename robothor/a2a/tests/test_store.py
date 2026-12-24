"""Tests for A2A PostgreSQL store and migration 202_a2a_protocol.sql."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from robothor.a2a import store
from robothor.a2a.models import Artifact, Message, MessageRole, Part, TaskState
from robothor.db.connection import current_tenant_scope

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATION_PATH = REPO_ROOT / "crm" / "migrations" / "202_a2a_protocol.sql"
MANIFEST_PATH = REPO_ROOT / "robothor" / "migrations" / "manifest.txt"


def test_migration_file_exists_has_rls_and_is_registered() -> None:
    assert MIGRATION_PATH.is_file(), "202_a2a_protocol.sql must exist"
    sql = MIGRATION_PATH.read_text()
    for table in ("a2a_tasks", "a2a_messages", "a2a_artifacts"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in sql
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in sql
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in sql
        assert f"CREATE POLICY tenant_isolation ON {table}" in sql
    assert "ON DELETE CASCADE" in sql
    assert "idempotency_key IS NOT NULL" in sql

    manifest_lines = [line.strip() for line in MANIFEST_PATH.read_text().splitlines()]
    assert "crm/202_a2a_protocol.sql" in manifest_lines


class _FakeConn:
    def __init__(self, cursor: MagicMock) -> None:
        self._cursor = cursor
        self.committed = False

    def cursor(self, **_kwargs: Any) -> MagicMock:
        return self._cursor

    def commit(self) -> None:
        self.committed = True


def _patch_connection(monkeypatch: pytest.MonkeyPatch, cursor: MagicMock) -> list[str | None]:
    seen_tenants: list[str | None] = []
    conn = _FakeConn(cursor)

    @contextmanager
    def _fake_get_connection():
        seen_tenants.append(current_tenant_scope())
        yield conn

    monkeypatch.setattr(store, "get_connection", _fake_get_connection)
    return seen_tenants


def _sample_task_row(
    task_id: str,
    *,
    state: str = "TASK_STATE_SUBMITTED",
    tenant_id: str = "tenant-a",
) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "id": task_id,
        "tenant_id": tenant_id,
        "context_id": "ctx-1",
        "correlation_id": "corr-1",
        "idempotency_key": "idem-1",
        "caller_agent_id": "agent-alpha",
        "caller_tenant_id": tenant_id,
        "callee_agent_id": "agent-beta",
        "callee_tenant_id": tenant_id,
        "callee_run_id": None,
        "direction": "local",
        "skill_id": "analyze",
        "state": state,
        "status_message": None,
        "metadata": {"custom": True},
        "created_at": now,
        "updated_at": now,
        "completed_at": None,
    }


def test_create_task_binds_tenant_scope_and_returns_created_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = str(uuid.uuid4())
    cur = MagicMock()
    cur.__enter__.return_value = cur
    # Atomic INSERT ... ON CONFLICT DO NOTHING RETURNING * returns the inserted row
    cur.fetchone.side_effect = [_sample_task_row(task_id)]
    cur.fetchall.side_effect = [
        [
            {
                "message_id": "m-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
                "reference_task_ids": [],
                "metadata": {},
            }
        ],
        [],
    ]
    seen = _patch_connection(monkeypatch, cur)

    msg = Message(message_id="m-1", role=MessageRole.ROLE_USER, parts=[Part(text="hello")])
    task, created = store.create_task(
        tenant_id="tenant-a",
        caller_agent_id="agent-alpha",
        callee_agent_id="agent-beta",
        message=msg,
        context_id="ctx-1",
        correlation_id="corr-1",
        idempotency_key="idem-1",
        skill_id="analyze",
    )

    assert created is True
    assert task.id == task_id
    assert task.status.state == TaskState.TASK_STATE_SUBMITTED
    assert len(task.history) == 1
    assert task.history[0].parts[0].text == "hello"
    assert seen == ["tenant-a"]
    insert_sql = str(cur.execute.call_args_list[0].args[0])
    assert (
        "ON CONFLICT (tenant_id, caller_tenant_id, caller_agent_id, idempotency_key)" in insert_sql
    )


def test_create_task_idempotency_key_returns_existing_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing_id = str(uuid.uuid4())
    cur = MagicMock()
    cur.__enter__.return_value = cur
    # 1) INSERT ... ON CONFLICT DO NOTHING RETURNING * -> None (conflict), 2) SELECT existing
    cur.fetchone.side_effect = [None, _sample_task_row(existing_id, state="TASK_STATE_WORKING")]
    cur.fetchall.side_effect = [[], []]
    _patch_connection(monkeypatch, cur)

    msg = Message(message_id="m-2", role=MessageRole.ROLE_USER, parts=[Part(text="retry")])
    task, created = store.create_task(
        tenant_id="tenant-a",
        caller_agent_id="agent-alpha",
        callee_agent_id="agent-beta",
        message=msg,
        idempotency_key="idem-1",
    )

    assert created is False
    assert task.id == existing_id
    assert task.status.state == TaskState.TASK_STATE_WORKING


def test_create_task_idempotency_key_rejects_mismatched_callee(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing_id = str(uuid.uuid4())
    cur = MagicMock()
    cur.__enter__.return_value = cur
    cur.fetchone.side_effect = [None, _sample_task_row(existing_id, state="TASK_STATE_WORKING")]
    _patch_connection(monkeypatch, cur)

    msg = Message(message_id="m-3", role=MessageRole.ROLE_USER, parts=[Part(text="wrong target")])
    with pytest.raises(ValueError, match="already bound to callee"):
        store.create_task(
            tenant_id="tenant-a",
            caller_agent_id="agent-alpha",
            callee_agent_id="agent-gamma",
            message=msg,
            idempotency_key="idem-1",
        )


def test_create_task_idempotency_conflict_on_different_callee_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing_id = str(uuid.uuid4())
    cur = MagicMock()
    cur.__enter__.return_value = cur
    existing_row = {
        **_sample_task_row(existing_id, state="TASK_STATE_WORKING"),
        "callee_tenant_id": "tenant-b",
        "callee_agent_id": "main",
    }
    cur.fetchone.side_effect = [None, existing_row]
    _patch_connection(monkeypatch, cur)

    msg = Message(message_id="m-4", role=MessageRole.ROLE_USER, parts=[Part(data={"k": 1})])
    with pytest.raises(ValueError, match="already bound to callee"):
        store.create_task(
            tenant_id="tenant-a",
            caller_agent_id="agent-alpha",
            caller_tenant_id="tenant-a",
            callee_agent_id="main",  # same agent name, different target tenant!
            callee_tenant_id="tenant-c",
            message=msg,
            idempotency_key="k-cross",
        )


def test_get_task_returns_none_for_invalid_uuid(monkeypatch: pytest.MonkeyPatch) -> None:
    cur = MagicMock()
    _patch_connection(monkeypatch, cur)
    assert store.get_task("not-a-uuid", tenant_id="tenant-a") is None
    cur.execute.assert_not_called()


def test_update_task_state_enforces_valid_transitions(monkeypatch: pytest.MonkeyPatch) -> None:
    task_id = str(uuid.uuid4())
    cur = MagicMock()
    cur.__enter__.return_value = cur
    # Current state is terminal COMPLETED -> cannot move back to WORKING
    cur.fetchone.return_value = _sample_task_row(task_id, state="TASK_STATE_COMPLETED")
    _patch_connection(monkeypatch, cur)

    with pytest.raises(store.InvalidStateTransitionError):
        store.update_task_state(
            task_id,
            TaskState.TASK_STATE_WORKING,
            tenant_id="tenant-a",
        )


def test_update_task_state_valid_transition_sets_completed_at_on_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = str(uuid.uuid4())
    cur = MagicMock()
    cur.__enter__.return_value = cur
    cur.fetchone.side_effect = [
        _sample_task_row(task_id, state="TASK_STATE_WORKING"),
        _sample_task_row(task_id, state="TASK_STATE_COMPLETED"),
    ]
    cur.fetchall.side_effect = [[], []]
    _patch_connection(monkeypatch, cur)

    updated = store.update_task_state(
        task_id,
        TaskState.TASK_STATE_COMPLETED,
        tenant_id="tenant-a",
        callee_run_id=str(uuid.uuid4()),
    )
    assert updated.status.state == TaskState.TASK_STATE_COMPLETED
    executed_sql = " ".join(str(call.args[0]) for call in cur.execute.call_args_list)
    assert "completed_at = NOW()" in executed_sql


def test_append_message_and_artifact_and_purge(monkeypatch: pytest.MonkeyPatch) -> None:
    task_id = str(uuid.uuid4())
    cur = MagicMock()
    cur.__enter__.return_value = cur
    cur.rowcount = 3
    seen = _patch_connection(monkeypatch, cur)

    msg = Message(message_id="m-1", role=MessageRole.ROLE_AGENT, parts=[Part(text="done")])
    out_msg = store.append_message(task_id, msg, tenant_id="tenant-a")
    assert out_msg.message_id == "m-1"

    art = Artifact(artifact_id="a-1", name="result", parts=[Part(data={"ok": True})])
    out_art = store.append_artifact(task_id, art, tenant_id="tenant-a")
    assert out_art.artifact_id == "a-1"

    purged = store.purge_expired_tasks(days=90)
    assert purged == 3
    assert seen[:2] == ["tenant-a", "tenant-a"]


def test_complete_task_atomic_single_transaction_and_stale_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = str(uuid.uuid4())
    gen_id = str(uuid.uuid4())
    cur = MagicMock()
    cur.__enter__.return_value = cur
    working_row = {**_sample_task_row(task_id, state="TASK_STATE_WORKING"), "callee_run_id": gen_id}
    completed_row = {
        **_sample_task_row(task_id, state="TASK_STATE_COMPLETED"),
        "callee_run_id": gen_id,
    }
    cur.fetchone.side_effect = [working_row, completed_row]
    cur.fetchall.side_effect = [
        [
            {
                "message_id": "m-out",
                "role": "ROLE_AGENT",
                "parts": [{"text": "finished"}],
                "reference_task_ids": [],
                "metadata": {},
            }
        ],
        [
            {
                "artifact_id": "a-out",
                "name": "agent-beta-output",
                "description": None,
                "parts": [{"text": "finished"}],
                "metadata": {},
            }
        ],
    ]
    _patch_connection(monkeypatch, cur)

    reply = Message(message_id="m-out", role=MessageRole.ROLE_AGENT, parts=[Part(text="finished")])
    artifact = Artifact(
        artifact_id="a-out", name="agent-beta-output", parts=[Part(text="finished")]
    )

    task = store.complete_task(
        task_id,
        tenant_id="tenant-a",
        expected_callee_run_id=gen_id,
        reply_message=reply,
        artifact=artifact,
    )
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    sql_joined = " ".join(str(call.args[0]) for call in cur.execute.call_args_list)
    assert "FOR UPDATE" in sql_joined
    assert "INSERT INTO a2a_messages" in sql_joined
    assert "INSERT INTO a2a_artifacts" in sql_joined
    assert "TASK_STATE_COMPLETED" in sql_joined

    # Stale callee_run_id must raise StaleTaskTurnError before any writes
    cur2 = MagicMock()
    cur2.__enter__.return_value = cur2
    cur2.fetchone.return_value = {
        **_sample_task_row(task_id, state="TASK_STATE_WORKING"),
        "callee_run_id": str(uuid.uuid4()),
    }
    _patch_connection(monkeypatch, cur2)
    with pytest.raises(store.StaleTaskTurnError):
        store.complete_task(
            task_id,
            tenant_id="tenant-a",
            expected_callee_run_id=gen_id,
            reply_message=reply,
            artifact=artifact,
        )


def test_reconcile_orphaned_tasks_returns_reconciled_row_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid = str(uuid.uuid4())
    cur = MagicMock()
    cur.__enter__.return_value = cur
    cur.fetchall.return_value = [
        {
            "id": tid,
            "context_id": "ctx-1",
            "caller_agent_id": "agent-alpha",
            "callee_agent_id": "agent-beta",
            "direction": "local",
            "correlation_id": "corr-1",
        }
    ]
    _patch_connection(monkeypatch, cur)

    rows = store.reconcile_orphaned_tasks("tenant-a")
    assert len(rows) == 1
    assert rows[0]["id"] == tid
    assert rows[0]["caller_agent_id"] == "agent-alpha"
    sql = str(cur.execute.call_args_list[0].args[0])
    assert (
        "RETURNING id, context_id, caller_agent_id, callee_agent_id, direction, correlation_id"
        in sql
    )


def test_reconcile_orphaned_tasks_excludes_outbound_in_both_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Restarting a caller engine must NEVER fail in-flight cross-tenant outbound tasks."""
    cur_no_active = MagicMock()
    cur_no_active.__enter__.return_value = cur_no_active
    cur_no_active.fetchall.return_value = []
    _patch_connection(monkeypatch, cur_no_active)

    store.reconcile_orphaned_tasks("tenant-a")
    sql_no_active = str(cur_no_active.execute.call_args_list[0].args[0])
    assert "direction <> 'outbound'" in sql_no_active

    cur_with_active = MagicMock()
    cur_with_active.__enter__.return_value = cur_with_active
    cur_with_active.fetchall.return_value = []
    _patch_connection(monkeypatch, cur_with_active)

    store.reconcile_orphaned_tasks("tenant-a", active_task_ids=(str(uuid.uuid4()),))
    sql_with_active = str(cur_with_active.execute.call_args_list[0].args[0])
    assert "direction <> 'outbound'" in sql_with_active
    assert "metadata" in sql_with_active
    assert "caller_tenant_id" in sql_with_active


def test_reset_outbound_for_retry_resets_failed_and_rejects_completed_or_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid = str(uuid.uuid4())
    cur = MagicMock()
    cur.__enter__.return_value = cur
    failed_outbound = {
        **_sample_task_row(tid, state="TASK_STATE_FAILED"),
        "direction": "outbound",
    }
    reset_outbound = {
        **_sample_task_row(tid, state="TASK_STATE_SUBMITTED"),
        "direction": "outbound",
    }
    cur.fetchone.side_effect = [failed_outbound, reset_outbound]
    cur.fetchall.side_effect = [[], []]
    _patch_connection(monkeypatch, cur)

    task = store.reset_outbound_for_retry(tid, tenant_id="tenant-a")
    assert task.status.state == TaskState.TASK_STATE_SUBMITTED

    # Must refuse resetting a COMPLETED outbound task
    cur_done = MagicMock()
    cur_done.__enter__.return_value = cur_done
    cur_done.fetchone.return_value = {
        **_sample_task_row(tid, state="TASK_STATE_COMPLETED"),
        "direction": "outbound",
    }
    _patch_connection(monkeypatch, cur_done)
    with pytest.raises(store.InvalidStateTransitionError):
        store.reset_outbound_for_retry(tid, tenant_id="tenant-a")

    # Must refuse resetting a local FAILED task
    cur_local = MagicMock()
    cur_local.__enter__.return_value = cur_local
    cur_local.fetchone.return_value = {
        **_sample_task_row(tid, state="TASK_STATE_FAILED"),
        "direction": "local",
    }
    _patch_connection(monkeypatch, cur_local)
    with pytest.raises(store.InvalidStateTransitionError):
        store.reset_outbound_for_retry(tid, tenant_id="tenant-a")
