"""Tests for async A2ADispatcher lifecycle, streaming, hooks, and off-loop hygiene."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from robothor.a2a import store
from robothor.a2a.dispatcher import (
    A2AAccessDeniedError,
    A2AAgentNotFoundError,
    A2ADispatcher,
)
from robothor.a2a.models import (
    Artifact,
    Message,
    MessageRole,
    Part,
    Task,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)
from robothor.engine.config import EngineConfig
from robothor.engine.models import A2AConfig, AgentConfig, AgentRun, RunStatus
from robothor.engine.tests.test_offloop_sync_calls import SlowProbe, warm_executor

if TYPE_CHECKING:
    from pathlib import Path


class _InMemoryA2AStore:
    """Thread-safe in-memory fake for robothor.a2a.store functions."""

    def __init__(self) -> None:
        self.tasks: dict[str, Task] = {}
        self.by_idem: dict[tuple[str, str], str] = {}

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
        if idempotency_key and (tenant_id, idempotency_key) in self.by_idem:
            return self.tasks[self.by_idem[(tenant_id, idempotency_key)]], False
        tid = str(uuid.uuid4())
        cid = context_id or str(uuid.uuid4())
        merged_meta = dict(metadata or {})
        merged_meta.update(
            {
                "callerAgentId": caller_agent_id,
                "callerTenantId": caller_tenant_id or tenant_id,
                "calleeAgentId": callee_agent_id,
                "calleeTenantId": callee_tenant_id or tenant_id,
                "correlationId": correlation_id,
                "direction": direction,
                "skillId": skill_id,
                "tenantId": tenant_id,
            }
        )
        if crm_task_id:
            merged_meta["crmTaskId"] = crm_task_id
        msg_copy = message.model_copy(update={"task_id": tid, "context_id": cid})
        task = Task(
            id=tid,
            context_id=cid,
            status=TaskStatus(state=TaskState.TASK_STATE_SUBMITTED, timestamp=datetime.now(UTC)),
            artifacts=[],
            history=[msg_copy],
            metadata=merged_meta,
        )
        self.tasks[tid] = task
        if idempotency_key:
            self.by_idem[(tenant_id, idempotency_key)] = tid
        return task, True

    def get_task(self, task_id: str, *, tenant_id: str = "default") -> Task | None:
        task = self.tasks.get(task_id)
        if task is None:
            return None
        if (task.metadata or {}).get("tenantId") != tenant_id:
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
            and (task.metadata or {}).get("calleeRunId") != expected_callee_run_id
        ):
            raise store.StaleTaskTurnError("callee_run_id changed concurrently")
        if new_state not in VALID_TRANSITIONS[task.status.state]:
            raise store.InvalidStateTransitionError(
                f"invalid transition {task.status.state} -> {new_state}"
            )
        meta = dict(task.metadata or {})
        if callee_run_id:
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

    def reset_outbound_for_retry(self, task_id: str, *, tenant_id: str = "default") -> Task:
        task = self.tasks[task_id]
        meta = task.metadata or {}
        if meta.get("direction") != "outbound" or task.status.state not in {
            TaskState.TASK_STATE_FAILED,
            TaskState.TASK_STATE_REJECTED,
        }:
            raise store.InvalidStateTransitionError(
                f"cannot reset {task_id} ({meta.get('direction')}, {task.status.state})"
            )
        reset = task.model_copy(
            update={
                "status": TaskStatus(
                    state=TaskState.TASK_STATE_SUBMITTED, message=None, timestamp=datetime.now(UTC)
                )
            }
        )
        self.tasks[task_id] = reset
        return reset.model_copy(deep=True)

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
def mem_store(monkeypatch: pytest.MonkeyPatch) -> _InMemoryA2AStore:
    from robothor.engine import dedup

    dedup.clear()
    s = _InMemoryA2AStore()
    monkeypatch.setattr(store, "create_task", s.create_task)
    monkeypatch.setattr(store, "get_task", s.get_task)
    monkeypatch.setattr(store, "update_task_state", s.update_task_state)
    monkeypatch.setattr(store, "append_message", s.append_message)
    monkeypatch.setattr(store, "append_artifact", s.append_artifact)
    monkeypatch.setattr(store, "complete_task", s.complete_task)
    return s


def _make_config(tmp_path: Path) -> EngineConfig:
    return EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path)


def _exposed_agent(agent_id: str = "agent-beta", accepts_from: tuple[str, ...] = ()) -> AgentConfig:
    return AgentConfig(
        id=agent_id,
        name=agent_id,
        description="Exposed worker",
        a2a=A2AConfig(exposed=True, visibility="local", accepts_from=accepts_from),
    )


@pytest.mark.asyncio
async def test_send_message_executes_callee_emits_events_and_completes(
    tmp_path: Path,
    mem_store: _InMemoryA2AStore,
    monkeypatch: pytest.MonkeyPatch,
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
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda agent_id, *_a, **_kw: _exposed_agent(agent_id) if agent_id == "agent-beta" else None,
    )

    runner = MagicMock()

    async def _fake_execute(agent_id: str, message: str, **kwargs: Any) -> AgentRun:
        assert agent_id == "agent-beta"
        assert kwargs["correlation_id"] == "corr-42"
        return AgentRun(
            id=str(uuid.uuid4()),
            agent_id=agent_id,
            status=RunStatus.COMPLETED,
            output_text="Analysis complete: 42 items processed.",
        )

    runner.execute = _fake_execute
    dispatcher = A2ADispatcher(_make_config(tmp_path), runner)

    task = await dispatcher.send_message(
        target_agent_id="agent-beta",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="Run analysis")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        correlation_id="corr-42",
        wait_seconds=5,
    )

    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert len(task.artifacts) == 1
    assert task.artifacts[0].parts[0].text == "Analysis complete: 42 items processed."
    assert any(m.role == MessageRole.ROLE_AGENT for m in task.history)
    assert any(s == "a2a" and et == "task.submitted" for s, et, _ in published)
    assert any(s == "a2a" and et == "task.updated" for s, et, _ in published)


@pytest.mark.asyncio
async def test_send_message_rejects_unknown_unexposed_and_unauthorized_caller(
    tmp_path: Path,
    mem_store: _InMemoryA2AStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agents = {
        "agent-hidden": AgentConfig(id="agent-hidden", name="Hidden", a2a=A2AConfig(exposed=False)),
        "agent-strict": _exposed_agent("agent-strict", accepts_from=("agent-alpha",)),
    }
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda agent_id, *_a, **_kw: agents.get(agent_id),
    )
    dispatcher = A2ADispatcher(_make_config(tmp_path), MagicMock())
    msg = Message(role=MessageRole.ROLE_USER, parts=[Part(text="hi")])

    with pytest.raises(A2AAgentNotFoundError):
        await dispatcher.send_message(
            target_agent_id="nonexistent",
            message=msg,
            caller_agent_id="agent-alpha",
            tenant_id="tenant-a",
        )

    with pytest.raises(A2AAccessDeniedError):
        await dispatcher.send_message(
            target_agent_id="agent-hidden",
            message=msg,
            caller_agent_id="agent-alpha",
            tenant_id="tenant-a",
        )

    with pytest.raises(A2AAccessDeniedError):
        await dispatcher.send_message(
            target_agent_id="agent-strict",
            message=msg,
            caller_agent_id="agent-other",
            tenant_id="tenant-a",
        )


@pytest.mark.asyncio
async def test_send_message_wait_timeout_returns_working_without_canceling_background(
    tmp_path: Path,
    mem_store: _InMemoryA2AStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
    monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda agent_id, *_a, **_kw: _exposed_agent(agent_id),
    )

    gate = asyncio.Event()
    runner = MagicMock()

    async def _slow_execute(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        await gate.wait()
        return AgentRun(
            id=str(uuid.uuid4()),
            agent_id=agent_id,
            status=RunStatus.COMPLETED,
            output_text="finally done",
        )

    runner.execute = _slow_execute
    dispatcher = A2ADispatcher(_make_config(tmp_path), runner)

    # wait_seconds=0.05 (via float or 1s) — test returns non-terminal without cancelling
    task = await dispatcher.send_message(
        target_agent_id="agent-beta",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="slow work")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=0,
    )
    assert task.status.state in (TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING)

    gate.set()
    # Give background task a moment to complete
    for _ in range(50):
        latest = await dispatcher.get_task(task.id, tenant_id="tenant-a")
        if latest and latest.status.state == TaskState.TASK_STATE_COMPLETED:
            break
        await asyncio.sleep(0.01)
    latest = await dispatcher.get_task(task.id, tenant_id="tenant-a")
    assert latest is not None
    assert latest.status.state == TaskState.TASK_STATE_COMPLETED


@pytest.mark.asyncio
async def test_multi_turn_input_required_and_reply_and_cancel(
    tmp_path: Path,
    mem_store: _InMemoryA2AStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
    monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda agent_id, *_a, **_kw: _exposed_agent(agent_id),
    )

    turn = {"n": 0}
    dispatcher_holder: dict[str, A2ADispatcher] = {}

    async def _multi_turn_execute(agent_id: str, message: str, **kwargs: Any) -> AgentRun:
        turn["n"] += 1
        task_id = kwargs["trigger_detail"].split("a2a:", 1)[1]
        if turn["n"] == 1:
            await dispatcher_holder["d"].reply_task(
                task_id,
                Message(role=MessageRole.ROLE_AGENT, parts=[Part(text="Which quarter?")]),
                caller_agent_id=agent_id,
                tenant_id="tenant-a",
                requested_state=TaskState.TASK_STATE_INPUT_REQUIRED,
            )
            return AgentRun(
                id=str(uuid.uuid4()),
                agent_id=agent_id,
                status=RunStatus.COMPLETED,
                output_text="Asked for quarter.",
            )
        assert "Q3" in message
        return AgentRun(
            id=str(uuid.uuid4()),
            agent_id=agent_id,
            status=RunStatus.COMPLETED,
            output_text="Q3 report ready.",
        )

    runner = MagicMock()
    runner.execute = _multi_turn_execute
    dispatcher = A2ADispatcher(_make_config(tmp_path), runner)
    dispatcher_holder["d"] = dispatcher

    task = await dispatcher.send_message(
        target_agent_id="agent-beta",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="Build quarterly report")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=5,
    )
    assert task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED

    replied = await dispatcher.reply_task(
        task.id,
        Message(role=MessageRole.ROLE_USER, parts=[Part(text="Use Q3")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=5,
    )
    assert replied.status.state == TaskState.TASK_STATE_COMPLETED
    assert any("Q3 report ready." in (p.text or "") for a in replied.artifacts for p in a.parts)


@pytest.mark.asyncio
async def test_cancel_task_cancels_active_runner_and_emits_sse(
    tmp_path: Path,
    mem_store: _InMemoryA2AStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
    monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda agent_id, *_a, **_kw: _exposed_agent(agent_id),
    )

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def _hanging_execute(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return AgentRun(id=str(uuid.uuid4()), agent_id=agent_id, status=RunStatus.COMPLETED)

    runner = MagicMock()
    runner.execute = _hanging_execute
    dispatcher = A2ADispatcher(_make_config(tmp_path), runner)

    task = await dispatcher.send_message(
        target_agent_id="agent-beta",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="long job")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=0,
    )

    events: list[TaskStatusUpdateEvent | TaskArtifactUpdateEvent] = []

    async def _collect_sse() -> None:
        events.extend([ev async for ev in dispatcher.subscribe_task(task.id, tenant_id="tenant-a")])

    sse_task = asyncio.create_task(_collect_sse())
    await asyncio.wait_for(started.wait(), timeout=2.0)

    canceled_task = await dispatcher.cancel_task(
        task.id, caller_agent_id="agent-alpha", tenant_id="tenant-a", reason="user stop"
    )
    assert canceled_task.status.state == TaskState.TASK_STATE_CANCELED
    await asyncio.wait_for(cancelled.wait(), timeout=2.0)
    await asyncio.wait_for(sse_task, timeout=2.0)

    assert any(
        isinstance(e, TaskStatusUpdateEvent) and e.status.state == TaskState.TASK_STATE_CANCELED
        for e in events
    )


@pytest.mark.asyncio
async def test_dispatcher_runs_store_calls_off_the_event_loop(
    tmp_path: Path,
    mem_store: _InMemoryA2AStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await warm_executor()
    loop = asyncio.get_running_loop()

    real_create = mem_store.create_task
    probe = SlowProbe(loop)

    def _slow_create(*args: Any, **kwargs: Any) -> Any:
        probe(*args, **kwargs)
        return real_create(*args, **kwargs)

    monkeypatch.setattr(store, "create_task", _slow_create)
    monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
    monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda agent_id, *_a, **_kw: _exposed_agent(agent_id),
    )

    runner = MagicMock()

    async def _fast_execute(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        return AgentRun(
            id=str(uuid.uuid4()), agent_id=agent_id, status=RunStatus.COMPLETED, output_text="ok"
        )

    runner.execute = _fast_execute
    dispatcher = A2ADispatcher(_make_config(tmp_path), runner)

    await dispatcher.send_message(
        target_agent_id="agent-beta",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="hi")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        wait_seconds=5,
    )

    await probe.settle()
    probe.assert_loop_free()


@pytest.mark.asyncio
async def test_json_output_mode_emits_structured_data_part_when_output_is_json_object(
    tmp_path: Path,
    mem_store: _InMemoryA2AStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a skill's output_modes prefers application/json (or omits text/plain)
    and the callee returns a valid JSON object, emit Part(data=...) instead of Part(text=...).
    """
    from robothor.engine.models import A2ASkillConfig

    monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
    monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)

    json_agent = AgentConfig(
        id="agent-json",
        name="JSON Agent",
        a2a=A2AConfig(
            exposed=True,
            visibility="org",
            skills=(
                A2ASkillConfig(
                    id="file-defect",
                    name="File Defect",
                    input_modes=("application/json",),
                    output_modes=("application/json",),
                ),
            ),
        ),
    )
    text_agent = AgentConfig(
        id="agent-text",
        name="Text Agent",
        a2a=A2AConfig(
            exposed=True,
            visibility="org",
            skills=(
                A2ASkillConfig(
                    id="summarize",
                    name="Summarize",
                    input_modes=("text/plain", "application/json"),
                    output_modes=("text/plain", "application/json"),
                ),
            ),
        ),
    )
    agents = {"agent-json": json_agent, "agent-text": text_agent}
    monkeypatch.setattr(
        "robothor.a2a.dispatcher.load_agent_config",
        lambda agent_id, *_a, **_kw: agents.get(agent_id),
    )

    runner = MagicMock()

    async def _json_execute(agent_id: str, message: str, **_kw: Any) -> AgentRun:
        return AgentRun(
            id=str(uuid.uuid4()),
            agent_id=agent_id,
            status=RunStatus.COMPLETED,
            output_text='{"ticket_id": "ENG-42", "deduplicated": false}',
        )

    runner.execute = _json_execute
    dispatcher = A2ADispatcher(_make_config(tmp_path), runner)

    # 1) application/json-only skill -> Part(data=...) on both message and artifact
    t_json = await dispatcher.send_message(
        target_agent_id="agent-json",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(data={"ref": "r-1"})]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        skill_id="file-defect",
        wait_seconds=5,
    )
    assert t_json.status.state == TaskState.TASK_STATE_COMPLETED
    assert len(t_json.artifacts) == 1
    art_part = t_json.artifacts[0].parts[0]
    assert art_part.data == {"ticket_id": "ENG-42", "deduplicated": False}
    assert art_part.text is None
    agent_msgs = [m for m in t_json.history if m.role == MessageRole.ROLE_AGENT]
    assert agent_msgs[-1].parts[0].data == {"ticket_id": "ENG-42", "deduplicated": False}
    assert agent_msgs[-1].parts[0].text is None

    # 2) text/plain-first skill -> keeps Part(text=...) for backwards compatibility
    t_text = await dispatcher.send_message(
        target_agent_id="agent-text",
        message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="hi")]),
        caller_agent_id="agent-alpha",
        tenant_id="tenant-a",
        skill_id="summarize",
        wait_seconds=5,
    )
    assert t_text.status.state == TaskState.TASK_STATE_COMPLETED
    assert t_text.artifacts[0].parts[0].text == '{"ticket_id": "ENG-42", "deduplicated": false}'
    assert t_text.artifacts[0].parts[0].data is None
