"""Regression tests for Phase 1 runtime correctness and security invariants."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from robothor.a2a import store
from robothor.a2a.dispatcher import (
    MAX_A2A_HOPS,
    A2ADispatcher,
    A2AHopLimitError,
    A2ALoopDetectedError,
)
from robothor.a2a.models import (
    Artifact,
    Message,
    MessageRole,
    Part,
    Task,
    TaskState,
    TaskStatus,
)
from robothor.engine import dedup
from robothor.engine.config import EngineConfig
from robothor.engine.models import A2AConfig, AgentConfig, AgentRun, RunStatus, TriggerType
from robothor.engine.run_identity import confined_to_own_tenant
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers import a2a as a2a_handlers

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATION_PATH = REPO_ROOT / "crm" / "migrations" / "202_a2a_protocol.sql"


class _VersionedMemoryStore:
    """In-memory store faithfully enforcing callee_run_id + state conditional updates."""

    def __init__(self) -> None:
        self.tasks: dict[str, Task] = {}
        self.run_ids: dict[str, str | None] = {}
        self.by_idem: dict[tuple[str, str, str, str], str] = {}
        self.crm_links: dict[str, str | None] = {}

    def create_task(
        self,
        *,
        tenant_id: str,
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
        ct = caller_tenant_id or tenant_id
        if idempotency_key and (tenant_id, ct, caller_agent_id, idempotency_key) in self.by_idem:
            return self.tasks[
                self.by_idem[(tenant_id, ct, caller_agent_id, idempotency_key)]
            ], False
        tid = str(uuid.uuid4())
        cid = context_id or str(uuid.uuid4())
        meta = dict(metadata or {})
        meta.update(
            {
                "tenantId": tenant_id,
                "callerAgentId": caller_agent_id,
                "callerTenantId": ct,
                "calleeAgentId": callee_agent_id,
                "calleeTenantId": callee_tenant_id or tenant_id,
                "correlationId": correlation_id,
                "direction": direction,
                "skillId": skill_id,
            }
        )
        if crm_task_id:
            meta["crmTaskId"] = crm_task_id
        msg_copy = message.model_copy(update={"task_id": tid, "context_id": cid})
        task = Task(
            id=tid,
            context_id=cid,
            status=TaskStatus(state=TaskState.TASK_STATE_SUBMITTED, timestamp=datetime.now(UTC)),
            artifacts=[],
            history=[msg_copy],
            metadata=meta,
        )
        self.tasks[tid] = task
        self.run_ids[tid] = None
        self.crm_links[tid] = crm_task_id
        if idempotency_key:
            self.by_idem[(tenant_id, ct, caller_agent_id, idempotency_key)] = tid
        return task.model_copy(deep=True), True

    def get_task(self, task_id: str, *, tenant_id: str = "default") -> Task | None:
        task = self.tasks.get(task_id)
        if task is None or (task.metadata or {}).get("tenantId") != tenant_id:
            return None
        return task.model_copy(deep=True)

    def update_task_state(
        self,
        task_id: str,
        new_state: TaskState,
        *,
        tenant_id: str = "default",
        status_message: str | None = None,
        callee_run_id: str | None = None,
        expected_state: TaskState | None = None,
        expected_callee_run_id: str | None = None,
        metadata_patch: dict[str, Any] | None = None,
    ) -> Task:
        from robothor.a2a.models import VALID_TRANSITIONS

        task = self.tasks[task_id]
        if expected_state is not None and task.status.state != expected_state:
            raise store.StaleTaskTurnError("state changed concurrently")
        if (
            expected_callee_run_id is not None
            and self.run_ids.get(task_id) != expected_callee_run_id
        ):
            raise store.StaleTaskTurnError("callee_run_id changed concurrently")
        if new_state not in VALID_TRANSITIONS[task.status.state]:
            raise store.InvalidStateTransitionError(
                f"invalid transition {task.status.state} -> {new_state}"
            )
        meta = dict(task.metadata or {})
        if callee_run_id is not None:
            self.run_ids[task_id] = callee_run_id
            meta["calleeRunId"] = callee_run_id
        if metadata_patch:
            meta.update(metadata_patch)
        msg = (
            Message(role=MessageRole.ROLE_AGENT, parts=[Part(text=status_message)])
            if status_message
            else task.status.message
        )
        updated = task.model_copy(
            update={
                "status": TaskStatus(state=new_state, message=msg, timestamp=datetime.now(UTC)),
                "metadata": meta,
            }
        )
        self.tasks[task_id] = updated
        return updated.model_copy(deep=True)

    def append_message(
        self, task_id: str, message: Message, *, tenant_id: str = "default"
    ) -> Message:
        task = self.tasks[task_id]
        msg_copy = message.model_copy(update={"task_id": task_id, "context_id": task.context_id})
        task.history.append(msg_copy)
        return msg_copy

    def append_artifact(
        self, task_id: str, artifact: Artifact, *, tenant_id: str = "default"
    ) -> Artifact:
        self.tasks[task_id].artifacts.append(artifact)
        return artifact

    def reconcile_orphaned_tasks(
        self,
        tenant_id: str = "default",
        *,
        active_task_ids: tuple[str, ...] = (),
        reason: str = "engine restarted while task was in progress",
    ) -> list[dict[str, Any]]:
        reconciled: list[dict[str, Any]] = []
        for tid, task in list(self.tasks.items()):
            meta = task.metadata or {}
            if meta.get("tenantId") != tenant_id:
                continue
            if tid in active_task_ids:
                continue
            if task.status.state in (TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING):
                self.update_task_state(
                    tid, TaskState.TASK_STATE_FAILED, tenant_id=tenant_id, status_message=reason
                )
                reconciled.append(
                    {
                        "id": tid,
                        "context_id": task.context_id,
                        "caller_agent_id": meta.get("callerAgentId", ""),
                        "callee_agent_id": meta.get("calleeAgentId", ""),
                        "direction": meta.get("direction", "local"),
                        "correlation_id": meta.get("correlationId"),
                    }
                )
        return reconciled

    def complete_task(
        self,
        task_id: str,
        *,
        tenant_id: str = "default",
        expected_callee_run_id: str,
        reply_message: Message,
        artifact: Artifact,
        callee_run_id: str | None = None,
    ) -> Task:
        self.update_task_state(
            task_id,
            TaskState.TASK_STATE_COMPLETED,
            tenant_id=tenant_id,
            expected_state=TaskState.TASK_STATE_WORKING,
            expected_callee_run_id=expected_callee_run_id,
            callee_run_id=callee_run_id,
        )
        self.append_message(task_id, reply_message, tenant_id=tenant_id)
        self.append_artifact(task_id, artifact, tenant_id=tenant_id)
        task = self.get_task(task_id, tenant_id=tenant_id)
        assert task is not None
        return task


@pytest.fixture
def vstore(monkeypatch: pytest.MonkeyPatch) -> _VersionedMemoryStore:
    dedup.clear()
    s = _VersionedMemoryStore()
    monkeypatch.setattr(store, "create_task", s.create_task)
    monkeypatch.setattr(store, "get_task", s.get_task)
    monkeypatch.setattr(store, "update_task_state", s.update_task_state)
    monkeypatch.setattr(store, "append_message", s.append_message)
    monkeypatch.setattr(store, "append_artifact", s.append_artifact)
    monkeypatch.setattr(store, "complete_task", s.complete_task)
    monkeypatch.setattr(store, "reconcile_orphaned_tasks", s.reconcile_orphaned_tasks)
    monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
    monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)
    yield s
    dedup.clear()


def _exposed(agent_id: str) -> AgentConfig:
    return AgentConfig(id=agent_id, name=agent_id, a2a=A2AConfig(exposed=True))


def test_migration_scopes_idempotency_index_to_caller_and_adds_crm_task_id() -> None:
    sql = MIGRATION_PATH.read_text()
    assert "(tenant_id, caller_tenant_id, caller_agent_id, idempotency_key)" in sql
    assert "crm_task_id" in sql
    assert "role_permissions" in sql
    for tool_name in ("a2a_delegate", "a2a_reply", "a2a_task_status"):
        assert tool_name in sql


def test_a2a_write_and_task_tools_are_opt_in() -> None:
    from robothor.engine.tools.constants import A2A_OPT_IN_TOOLS, OPT_IN_TOOLS

    assert {"a2a_delegate", "a2a_reply", "a2a_task_status"} == A2A_OPT_IN_TOOLS
    assert A2A_OPT_IN_TOOLS <= OPT_IN_TOOLS
    assert "a2a_discover" not in OPT_IN_TOOLS


def test_confined_to_own_tenant_blocks_a2a_event_runs() -> None:
    run = AgentRun(
        agent_id="main",
        tenant_id="tenant-a",
        trigger_type=TriggerType.EVENT,
        trigger_detail="a2a:11111111-1111-4111-8111-111111111111",
    )
    assert confined_to_own_tenant(run) is True


@pytest.mark.asyncio
async def test_attach_tenant_access_confines_a2a_run_even_on_hub_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robothor.engine.run_identity import attach_tenant_access

    # Even if tenant + manifest both grant child-tenant access on a hub tenant,
    # an A2A-triggered EVENT run must remain confined strictly to its own tenant.
    monkeypatch.setattr(
        "robothor.engine.permissions.resolve_accessible_tenants",
        lambda *_a, **_kw: ("tenant-hub", "tenant-child-1", "tenant-child-2"),
    )
    run = AgentRun(
        agent_id="main",
        tenant_id="tenant-hub",
        trigger_type=TriggerType.EVENT,
        trigger_detail="a2a:11111111-1111-4111-8111-111111111111",
    )
    await attach_tenant_access(run, "tenant-hub", identity=None)
    assert run.accessible_tenant_ids == ("tenant-hub",)


@pytest.mark.asyncio
async def test_callee_run_confines_tenant_and_clears_user_id(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: _exposed(aid),
    )
    seen_kwargs: dict[str, Any] = {}

    async def _capture_execute(agent_id: str, message: str, **kwargs: Any) -> AgentRun:
        seen_kwargs.update(kwargs)
        return AgentRun(
            id=str(uuid.uuid4()), agent_id=agent_id, status=RunStatus.COMPLETED, output_text="ok"
        )

    runner = MagicMock()
    runner.execute = _capture_execute
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path), runner
    )

    await disp.send_message(
        target_agent_id="main",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="check")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=5,
    )
    assert seen_kwargs["accessible_tenant_ids"] == ("tenant-a",)
    assert seen_kwargs["user_id"] is None


@pytest.mark.asyncio
async def test_early_completion_race_turn1_cannot_overwrite_turn2(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: _exposed(aid),
    )

    turn1_asked = asyncio.Event()
    turn2_started = asyncio.Event()
    release_turn1 = asyncio.Event()
    release_turn2 = asyncio.Event()
    turn_counter = {"n": 0}
    disp_ref: dict[str, A2ADispatcher] = {}

    async def _racy_execute(agent_id: str, message: str, **kwargs: Any) -> AgentRun:
        turn_counter["n"] += 1
        my_turn = turn_counter["n"]
        task_id = kwargs["trigger_detail"].split("a2a:", 1)[1]
        if my_turn == 1:
            await disp_ref["d"].reply_task(
                task_id,
                Message(role=MessageRole.ROLE_AGENT, parts=[Part(text="Need input")]),
                caller_agent_id=agent_id,
                tenant_id="tenant-a",
                requested_state=TaskState.TASK_STATE_INPUT_REQUIRED,
            )
            turn1_asked.set()
            # Turn 1 lingers AFTER turn 2 has already started!
            await release_turn1.wait()
            return AgentRun(
                id=str(uuid.uuid4()),
                agent_id=agent_id,
                status=RunStatus.COMPLETED,
                output_text="STALE TURN 1 OUTPUT",
            )
        turn2_started.set()
        await release_turn2.wait()
        return AgentRun(
            id=str(uuid.uuid4()),
            agent_id=agent_id,
            status=RunStatus.COMPLETED,
            output_text="FRESH TURN 2 OUTPUT",
        )

    runner = MagicMock()
    runner.execute = _racy_execute
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path),
        runner,
        dedup_retry_delays=(0.01, 0.01, 0.01),
    )
    disp_ref["d"] = disp

    task = await disp.send_message(
        target_agent_id="agent-beta",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="start")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=0,
    )
    await asyncio.wait_for(turn1_asked.wait(), timeout=2.0)

    # Caller replies while turn 1 is still winding down!
    # Wait briefly for dedup release if turn 1 holds lock, or allow turn 1 to release lock on INPUT_REQUIRED
    reply_task_coro = asyncio.create_task(
        disp.reply_task(
            task.id,
            Message(role=MessageRole.ROLE_USER, parts=[Part(text="answer")]),
            caller_agent_id="agent-alpha",
            tenant_id="tenant-a",
            wait_seconds=5,
        )
    )
    await asyncio.wait_for(turn2_started.wait(), timeout=2.0)

    # Now let turn 1 exit BEFORE turn 2 finishes!
    release_turn1.set()
    await asyncio.sleep(0.05)

    # Task MUST STILL BE WORKING (turn 2 owns it!) and must NOT have stale turn 1 artifact
    mid = await disp.get_task(task.id, tenant_id="tenant-a")
    assert mid is not None
    assert mid.status.state == TaskState.TASK_STATE_WORKING
    assert not any("STALE TURN 1" in (p.text or "") for a in mid.artifacts for p in a.parts)

    # Now finish turn 2
    release_turn2.set()
    final = await asyncio.wait_for(reply_task_coro, timeout=2.0)
    assert final.status.state == TaskState.TASK_STATE_COMPLETED
    assert any("FRESH TURN 2 OUTPUT" in (p.text or "") for a in final.artifacts for p in a.parts)
    assert not any("STALE TURN 1" in (p.text or "") for a in final.artifacts for p in a.parts)


@pytest.mark.asyncio
async def test_reply_and_cancel_reject_unrelated_third_party_agent(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: _exposed(aid),
    )
    gate = asyncio.Event()

    async def _slow(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        await gate.wait()
        return AgentRun(
            id=str(uuid.uuid4()), agent_id=agent_id, status=RunStatus.COMPLETED, output_text="done"
        )

    runner = MagicMock()
    runner.execute = _slow
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path), runner
    )

    task = await disp.send_message(
        target_agent_id="agent-beta",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="work")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=0,
    )

    with pytest.raises(PermissionError):
        await disp.get_task(
            task.id,
            caller_agent_id="agent-intruder",
            tenant_id="tenant-a",
        )

    with pytest.raises(PermissionError):
        await disp.reply_task(
            task.id,
            Message(role=MessageRole.ROLE_USER, parts=[Part(text="hijack")]),
            caller_agent_id="agent-intruder",
            tenant_id="tenant-a",
        )

    with pytest.raises(PermissionError):
        await disp.cancel_task(
            task.id,
            caller_agent_id="agent-intruder",
            tenant_id="tenant-a",
        )

    # Clean up via legitimate caller and confirm _waiters is cleaned up on terminal state
    canceled = await disp.cancel_task(task.id, caller_agent_id="agent-alpha", tenant_id="tenant-a")
    assert canceled.status.state == TaskState.TASK_STATE_CANCELED
    assert task.id not in disp._waiters


@pytest.mark.asyncio
async def test_busy_agent_dedup_fails_cleanly_with_retryable_flag(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: _exposed(aid),
    )
    assert await dedup.try_acquire("agent-beta") is True

    runner = MagicMock()
    runner.execute = AsyncMock()
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path),
        runner,
        dedup_retry_delays=(0.01, 0.01),
    )

    task = await disp.send_message(
        target_agent_id="agent-beta",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="work")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=5,
    )
    assert task.status.state == TaskState.TASK_STATE_FAILED
    assert (task.metadata or {}).get("retryable") is True
    runner.execute.assert_not_awaited()
    await dedup.release("agent-beta")


@pytest.mark.asyncio
async def test_reconcile_orphaned_tasks_marks_stuck_tasks_failed_and_emits_events(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    published: list[tuple[str, str, dict[str, Any]]] = []
    audited: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "robothor.events.bus.publish",
        lambda stream, event_type, payload, **_kw: (
            published.append((stream, event_type, payload)) or "1-0"
        ),
    )
    monkeypatch.setattr("robothor.audit.logger.log_event", lambda **kw: audited.append(kw))

    task, _ = vstore.create_task(
        tenant_id="tenant-a",
        caller_agent_id="agent-alpha",
        callee_agent_id="agent-beta",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="interrupted")]),
        correlation_id="corr-orphan",
    )
    vstore.update_task_state(task.id, TaskState.TASK_STATE_WORKING, tenant_id="tenant-a")

    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path), MagicMock()
    )
    reconciled = await disp.reconcile_orphaned_tasks("tenant-a")
    assert len(reconciled) == 1
    assert reconciled[0]["id"] == task.id

    after = await disp.get_task(task.id, tenant_id="tenant-a")
    assert after is not None
    assert after.status.state == TaskState.TASK_STATE_FAILED
    assert after.status.message is not None
    assert "restarted" in (after.status.message.parts[0].text or "").lower()

    assert any(
        stream == "a2a"
        and et == "task.updated"
        and payload.get("task_id") == task.id
        and payload.get("state") == "TASK_STATE_FAILED"
        for stream, et, payload in published
    )
    for _ in range(30):
        if any(a.get("event_type") == "a2a.task.state_changed" for a in audited):
            break
        await asyncio.sleep(0.01)
    assert any(a.get("event_type") == "a2a.task.state_changed" for a in audited)


@pytest.mark.asyncio
async def test_complete_task_db_error_leaves_task_failed_not_completed(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: _exposed(aid),
    )

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("simulated artifact insert failure")

    monkeypatch.setattr(store, "complete_task", _boom)

    async def _ok_execute(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        return AgentRun(
            id=str(uuid.uuid4()),
            agent_id=agent_id,
            status=RunStatus.COMPLETED,
            output_text="done",
        )

    runner = MagicMock()
    runner.execute = _ok_execute
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path), runner
    )

    task = await disp.send_message(
        target_agent_id="agent-beta",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="work")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=5,
    )
    assert task.status.state == TaskState.TASK_STATE_FAILED
    assert task.status.message is not None
    assert "simulated artifact insert failure" in (task.status.message.parts[0].text or "")


@pytest.mark.asyncio
async def test_callee_runs_in_fresh_context_without_leaking_caller_contextvars(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextvars import ContextVar

    caller_var: ContextVar[str | None] = ContextVar("caller_probe_var", default=None)
    observed: list[str | None] = []

    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: _exposed(aid),
    )

    async def _inspect_ctx(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        observed.append(caller_var.get())
        return AgentRun(
            id=str(uuid.uuid4()), agent_id=agent_id, status=RunStatus.COMPLETED, output_text="ok"
        )

    runner = MagicMock()
    runner.execute = _inspect_ctx
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path), runner
    )

    tok = caller_var.set("leaked-deadline-or-sandbox")
    try:
        await disp.send_message(
            target_agent_id="agent-beta",
            message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="isolated")]),
            caller_agent_id="agent-alpha",
            tenant_id="tenant-a",
            wait_seconds=5,
        )
    finally:
        caller_var.reset(tok)

    assert observed == [None]


@pytest.mark.asyncio
async def test_callee_prompt_mentions_a2a_reply_only_when_offered_to_callee(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents = {
        "agent-no-reply": AgentConfig(
            id="agent-no-reply", name="NoReply", a2a=A2AConfig(exposed=True)
        ),
        "agent-opt-in": AgentConfig(
            id="agent-opt-in",
            name="OptIn",
            tools_opt_in=["a2a_reply"],
            a2a=A2AConfig(exposed=True),
        ),
        "agent-allowed": AgentConfig(
            id="agent-allowed",
            name="Allowed",
            tools_allowed=["read_file", "a2a_reply"],
            a2a=A2AConfig(exposed=True),
        ),
    }
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: agents.get(aid),
    )

    prompts: dict[str, str] = {}

    async def _capture_prompt(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        prompts[agent_id] = message
        return AgentRun(
            id=str(uuid.uuid4()), agent_id=agent_id, status=RunStatus.COMPLETED, output_text="ok"
        )

    runner = MagicMock()
    runner.execute = _capture_prompt
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path), runner
    )

    for aid in ("agent-no-reply", "agent-opt-in", "agent-allowed"):
        await disp.send_message(
            target_agent_id=aid,
            message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="hi")]),
            caller_agent_id="agent-alpha",
            tenant_id="tenant-a",
            wait_seconds=5,
        )

    assert "a2a_reply" not in prompts["agent-no-reply"]
    assert "a2a_reply" in prompts["agent-opt-in"]
    assert "a2a_reply" in prompts["agent-allowed"]


@pytest.mark.asyncio
async def test_callee_prompt_ignores_tools_opt_in_when_tools_allowed_is_nonempty(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Matches ToolRegistry._get_filtered_names: tools_opt_in only applies when tools_allowed is empty.
    restricted = AgentConfig(
        id="agent-restricted",
        name="Restricted",
        tools_allowed=["read_file"],
        tools_opt_in=["a2a_reply"],
        a2a=A2AConfig(exposed=True),
    )
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: restricted if aid == "agent-restricted" else None,
    )

    prompts: list[str] = []

    async def _capture(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        prompts.append(message)
        return AgentRun(
            id=str(uuid.uuid4()), agent_id=agent_id, status=RunStatus.COMPLETED, output_text="ok"
        )

    runner = MagicMock()
    runner.execute = _capture
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path), runner
    )

    await disp.send_message(
        target_agent_id="agent-restricted",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="hi")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=5,
    )
    assert len(prompts) == 1
    assert "a2a_reply" not in prompts[0]


@pytest.mark.asyncio
async def test_shadow_caller_propagates_agent_mode_across_fresh_context(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.engine import agent_mode

    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: _exposed(aid),
    )

    seen_modes: list[str | None] = []

    async def _inspect_mode(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        seen_modes.append(agent_mode.current_mode())
        return AgentRun(
            id=str(uuid.uuid4()), agent_id=agent_id, status=RunStatus.COMPLETED, output_text="ok"
        )

    runner = MagicMock()
    runner.execute = _inspect_mode
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path), runner
    )

    with agent_mode.mode_scope(agent_mode.SHADOW):
        await disp.send_message(
            target_agent_id="agent-beta",
            message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="rehearse")]),
            caller_agent_id="agent-alpha",
            tenant_id="tenant-a",
            wait_seconds=5,
        )

    assert seen_modes == [agent_mode.SHADOW]


@pytest.mark.asyncio
async def test_await_if_requested_lends_lane_slot_while_waiting(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import asynccontextmanager

    from robothor.a2a import dispatcher as disp_mod

    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: _exposed(aid),
    )

    events: list[str] = []

    @asynccontextmanager
    async def _spy_lend_slot():
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    monkeypatch.setattr(disp_mod, "lend_slot", _spy_lend_slot)

    async def _ok_execute(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        return AgentRun(
            id=str(uuid.uuid4()), agent_id=agent_id, status=RunStatus.COMPLETED, output_text="ok"
        )

    runner = MagicMock()
    runner.execute = _ok_execute
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path), runner
    )

    await disp.send_message(
        target_agent_id="agent-beta",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="wait for me")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=5,
    )
    assert events == ["enter", "exit"]


def test_a2a_delegate_and_reply_are_self_timed_above_120s() -> None:
    from robothor.engine.tool_timeouts import SELF_TIMED_GRACE_SECONDS, resolve_tool_timeout

    for tool_name in ("a2a_delegate", "a2a_reply"):
        resolved = resolve_tool_timeout(tool_name, 120, {"wait_seconds": 120})
        assert resolved >= 120 + SELF_TIMED_GRACE_SECONDS


def test_a2a_opt_in_tools_are_blocked_by_proxy_denylist() -> None:
    from robothor.engine.proxy_denylist import PROXY_DENIED_TOOLS, proxy_denied
    from robothor.engine.tools.constants import A2A_OPT_IN_TOOLS

    assert A2A_OPT_IN_TOOLS <= PROXY_DENIED_TOOLS
    for tool_name in A2A_OPT_IN_TOOLS:
        assert proxy_denied(tool_name, {}) == tool_name
        assert proxy_denied("tool_call", {"name": tool_name, "arguments": {}}) == tool_name


@pytest.mark.asyncio
async def test_wait_timeout_on_full_background_lane_returns_working_without_blocking(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real ExecutionLanes(background_limit=1): a timed-out caller must NOT queue
    in lend_slot() behind its own callee holding the only background slot."""
    from robothor.engine import lanes as lanes_mod
    from robothor.engine.lanes import ExecutionLanes, Lane, run_slot

    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: _exposed(aid),
    )

    real_lanes = ExecutionLanes(background_limit=1)
    monkeypatch.setattr(lanes_mod, "_LANES", real_lanes)

    callee_acquired_slot = asyncio.Event()
    callee_release = asyncio.Event()

    async def _lane_gated_callee(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        async with run_slot(Lane.BACKGROUND):
            callee_acquired_slot.set()
            await callee_release.wait()
            return AgentRun(
                id=str(uuid.uuid4()),
                agent_id=agent_id,
                status=RunStatus.COMPLETED,
                output_text="done",
            )

    runner = MagicMock()
    runner.execute = _lane_gated_callee
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path), runner
    )

    try:
        async with run_slot(Lane.BACKGROUND):
            # Caller holds the only background slot, lends it to the callee, and
            # times out after 1s while callee still holds the slot. Must return
            # WORKING promptly instead of deadlocking inside lend_slot's re-acquire.
            task = await asyncio.wait_for(
                disp.send_message(
                    target_agent_id="agent-beta",
                    message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="slow")]),
                    caller_agent_id="agent-alpha",
                    tenant_id="tenant-a",
                    wait_seconds=1,
                ),
                timeout=2.5,
            )
            assert callee_acquired_slot.is_set()
            assert task.id
            assert task.status.state == TaskState.TASK_STATE_WORKING
    finally:
        callee_release.set()
        for t in list(disp._active_tasks.values()):
            await asyncio.gather(t, return_exceptions=True)


@pytest.mark.asyncio
async def test_hop_limit_and_loop_prevention(
    tmp_path: Path, vstore: _VersionedMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda aid, *_a, **_kw: _exposed(aid),
    )
    disp = A2ADispatcher(
        EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path), MagicMock()
    )
    msg = Message(role=MessageRole.ROLE_USER, parts=[Part(text="bounce")])

    # Loop: agent-alpha -> agent-beta -> agent-alpha
    with pytest.raises(A2ALoopDetectedError):
        await disp.send_message(
            target_agent_id="agent-alpha",
            message=msg,
            caller_agent_id="agent-beta",
            tenant_id="tenant-a",
            metadata={"callChain": ["tenant-a:agent-alpha", "tenant-a:agent-beta"], "hopCount": 1},
        )

    # Hop limit exceeded (MAX_A2A_HOPS = 3)
    with pytest.raises(A2AHopLimitError):
        await disp.send_message(
            target_agent_id="agent-delta",
            message=msg,
            caller_agent_id="agent-gamma",
            tenant_id="tenant-a",
            metadata={
                "callChain": [
                    "tenant-a:agent-alpha",
                    "tenant-a:agent-beta",
                    "tenant-a:agent-gamma",
                ],
                "hopCount": MAX_A2A_HOPS,
            },
        )


@pytest.mark.asyncio
async def test_a2a_delegate_auto_generates_idempotency_key_and_passes_crm_task_id() -> None:
    from robothor.a2a import dispatcher as disp_mod

    task = Task(
        id=str(uuid.uuid4()),
        context_id="ctx-1",
        status=TaskStatus(state=TaskState.TASK_STATE_SUBMITTED, timestamp=datetime.now(UTC)),
    )
    fake_disp = MagicMock()
    fake_disp.send_message = AsyncMock(return_value=task)
    disp_mod.set_dispatcher(fake_disp)

    crm_id = str(uuid.uuid4())
    ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
    try:
        res = await a2a_handlers.HANDLERS["a2a_delegate"](
            {"target": "agent-beta", "message": "check", "crm_task_id": crm_id}, ctx
        )
        assert res["task"]["id"] == task.id
        kwargs = fake_disp.send_message.await_args.kwargs
        assert kwargs["crm_task_id"] == crm_id
        # Auto-generated UUID when caller omitted idempotency_key
        uuid.UUID(kwargs["idempotency_key"])
    finally:
        disp_mod.set_dispatcher(None)
