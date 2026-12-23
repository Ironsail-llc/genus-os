"""Async A2A v1.0 task dispatcher — manages lifecycle, Valkey hooks, SSE, and runner execution.

All synchronous PostgreSQL, manifest-read, and Redis-publish calls are executed
off the asyncio event loop via ``asyncio.to_thread``; audit rows are queued via
``event_writer.get_event_writer().submit(...)``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import TYPE_CHECKING, Any

from robothor.a2a import store
from robothor.a2a.models import (
    INTERRUPTED_STATES,
    TERMINAL_STATES,
    Artifact,
    Message,
    MessageRole,
    Part,
    Task,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatusUpdateEvent,
)
from robothor.engine import metrics
from robothor.engine.config import load_agent_config
from robothor.engine.models import RunStatus, TriggerType

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from robothor.engine.config import EngineConfig
    from robothor.engine.models import AgentConfig
    from robothor.engine.runner import AgentRunner

logger = logging.getLogger(__name__)

MAX_WAIT_SECONDS = 120


class A2AError(Exception):
    """Base error for A2A dispatch operations."""


class A2AAgentNotFoundError(A2AError):
    """Target agent manifest does not exist."""


class A2AAccessDeniedError(A2AError):
    """Target agent is not exposed or denies the caller."""


class A2ATaskNotFoundError(A2AError):
    """Requested A2A task does not exist in this tenant."""


_dispatcher: A2ADispatcher | None = None


def get_dispatcher() -> A2ADispatcher | None:
    """Return the process-wide A2A dispatcher, or None if not initialized."""
    return _dispatcher


def set_dispatcher(dispatcher: A2ADispatcher | None) -> None:
    """Register (or clear) the process-wide A2A dispatcher."""
    global _dispatcher
    _dispatcher = dispatcher


def _submit_audit(
    event_type: str,
    action: str,
    actor: str,
    details: dict[str, Any],
    *,
    status: str = "ok",
) -> None:
    """Queue an A2A audit row off the event loop. Never raises."""
    try:
        from robothor.audit.logger import log_event
        from robothor.engine.event_writer import get_event_writer

        get_event_writer().submit(
            log_event,
            event_type=event_type,
            action=action,
            category="a2a",
            actor=actor or "unknown",
            details=details,
            status=status,
        )
    except Exception:
        logger.debug("A2A audit submit skipped", exc_info=True)


def _publish_a2a_event_sync(
    event_type: str,
    payload: dict[str, Any],
    *,
    actor: str,
    correlation_id: str | None,
    tenant_id: str,
) -> str | None:
    """Publish one event onto the ``a2a`` Redis Stream. Never raises."""
    try:
        from robothor.events.bus import publish

        return publish(
            "a2a",
            event_type,
            payload,
            source="a2a_dispatcher",
            actor=actor,
            correlation_id=correlation_id,
            tenant_id=tenant_id,
        )
    except Exception:
        logger.debug("A2A event bus publish failed", exc_info=True)
        return None


def _render_parts(parts: list[Part]) -> str:
    """Format A2A message parts as readable prompt text for the callee agent."""
    chunks: list[str] = []
    for part in parts:
        if part.text:
            chunks.append(part.text)
        if part.data is not None:
            chunks.append(f"```json\n{json.dumps(part.data, indent=2, default=str)}\n```")
        if part.url:
            label = f" ({part.filename})" if part.filename else ""
            chunks.append(f"Reference URL{label}: {part.url}")
    return "\n\n".join(chunks) if chunks else "(empty message)"


def _build_callee_prompt(task: Task, *, caller_agent_id: str, skill_id: str | None) -> str:
    """Construct the callee agent's prompt including A2A task handle and full history."""
    header_lines = [
        f"[A2A Task {task.id}]",
        f"Caller: {caller_agent_id}",
        f"Context: {task.context_id}",
    ]
    if skill_id:
        header_lines.append(f"Requested skill: {skill_id}")
    header_lines.append(
        "If you need additional information from the caller before finishing, call "
        f'a2a_reply(task_id="{task.id}", message="<question>", state="TASK_STATE_INPUT_REQUIRED").'
    )

    turns: list[str] = []
    for msg in task.history:
        speaker = "Caller" if msg.role == MessageRole.ROLE_USER else "Agent"
        turns.append(f"{speaker}:\n{_render_parts(msg.parts)}")

    return "\n".join(header_lines) + "\n\n" + "\n\n---\n\n".join(turns)


class A2ADispatcher:
    """Coordinates A2A v1.0 task lifecycle, background runs, SSE streams, and Valkey hooks."""

    def __init__(
        self,
        config: EngineConfig,
        runner: AgentRunner | None,
        *,
        base_url: str = "",
    ) -> None:
        self.config = config
        self.runner = runner
        self.base_url = base_url or f"http://127.0.0.1:{config.port}"
        self._active_tasks: dict[str, asyncio.Task[None]] = {}
        self._waiters: dict[str, asyncio.Event] = {}
        self._subscribers: dict[
            str, set[asyncio.Queue[TaskStatusUpdateEvent | TaskArtifactUpdateEvent | None]]
        ] = {}
        self._run_state_overrides: dict[str, TaskState] = {}

    @staticmethod
    def _is_target_allowed(
        target_cfg: AgentConfig,
        caller_agent_id: str,
        *,
        require_exposed: bool = True,
    ) -> tuple[bool, str]:
        if require_exposed and not target_cfg.a2a.exposed:
            return False, f"Agent '{target_cfg.id}' is not exposed for A2A delegation"
        if (
            target_cfg.a2a.accepts_from
            and "*" not in target_cfg.a2a.accepts_from
            and caller_agent_id not in target_cfg.a2a.accepts_from
        ):
            return (
                False,
                f"Agent '{target_cfg.id}' does not accept A2A tasks from '{caller_agent_id}'",
            )
        return True, ""

    def _notify_subscribers(
        self,
        task_id: str,
        event: TaskStatusUpdateEvent | TaskArtifactUpdateEvent,
        *,
        close: bool = False,
    ) -> None:
        queues = list(self._subscribers.get(task_id, ()))
        for q in queues:
            q.put_nowait(event)
            if close:
                q.put_nowait(None)

    def _signal_waiter(self, task_id: str) -> None:
        waiter = self._waiters.get(task_id)
        if waiter is not None:
            waiter.set()

    async def get_task(self, task_id: str, *, tenant_id: str | None = None) -> Task | None:
        resolved_tenant = tenant_id or self.config.tenant_id
        return await asyncio.to_thread(store.get_task, task_id, tenant_id=resolved_tenant)

    async def send_message(
        self,
        *,
        target_agent_id: str,
        message: Message,
        caller_agent_id: str,
        tenant_id: str | None = None,
        context_id: str | None = None,
        correlation_id: str | None = None,
        idempotency_key: str | None = None,
        skill_id: str | None = None,
        direction: str = "local",
        wait_seconds: int = 0,
        metadata: dict[str, Any] | None = None,
    ) -> Task:
        """Submit a new A2A task and dispatch the target agent in the background."""
        resolved_tenant = tenant_id or self.config.tenant_id
        target_cfg = await asyncio.to_thread(
            load_agent_config, target_agent_id, self.config.manifest_dir
        )
        if target_cfg is None:
            raise A2AAgentNotFoundError(f"Unknown target agent: {target_agent_id}")

        allowed, reason = self._is_target_allowed(target_cfg, caller_agent_id, require_exposed=True)
        if not allowed:
            raise A2AAccessDeniedError(reason)

        task, created = await asyncio.to_thread(
            store.create_task,
            tenant_id=resolved_tenant,
            caller_agent_id=caller_agent_id,
            callee_agent_id=target_agent_id,
            message=message,
            context_id=context_id,
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            direction=direction,
            skill_id=skill_id,
            metadata=metadata,
        )
        if not created:
            return task

        metrics.record_a2a_task(target_agent_id, direction, task.status.state.value)
        _submit_audit(
            "a2a.task.created",
            "send_message",
            caller_agent_id,
            {
                "task_id": task.id,
                "context_id": task.context_id,
                "callee_agent_id": target_agent_id,
                "tenant_id": resolved_tenant,
                "correlation_id": correlation_id,
            },
        )
        await asyncio.to_thread(
            _publish_a2a_event_sync,
            "task.submitted",
            {
                "task_id": task.id,
                "context_id": task.context_id,
                "caller_agent_id": caller_agent_id,
                "callee_agent_id": target_agent_id,
                "state": task.status.state.value,
                "direction": direction,
            },
            actor=caller_agent_id,
            correlation_id=correlation_id,
            tenant_id=resolved_tenant,
        )

        self._launch_callee_task(
            task,
            target_agent_id=target_agent_id,
            caller_agent_id=caller_agent_id,
            tenant_id=resolved_tenant,
            correlation_id=correlation_id,
            skill_id=skill_id,
            direction=direction,
        )

        return await self._await_if_requested(task, wait_seconds, resolved_tenant)

    def _launch_callee_task(
        self,
        task: Task,
        *,
        target_agent_id: str,
        caller_agent_id: str,
        tenant_id: str,
        correlation_id: str | None,
        skill_id: str | None,
        direction: str,
    ) -> None:
        waiter = asyncio.Event()
        self._waiters[task.id] = waiter
        self._run_state_overrides.pop(task.id, None)
        bg = asyncio.create_task(
            self._run_callee(
                task_id=task.id,
                context_id=task.context_id,
                target_agent_id=target_agent_id,
                caller_agent_id=caller_agent_id,
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                skill_id=skill_id,
                direction=direction,
            ),
            name=f"a2a-task-{task.id[:8]}",
        )
        self._active_tasks[task.id] = bg

    async def _await_if_requested(
        self,
        task: Task,
        wait_seconds: int,
        tenant_id: str,
    ) -> Task:
        bounded = max(0, min(int(wait_seconds or 0), MAX_WAIT_SECONDS))
        if bounded <= 0:
            latest = await self.get_task(task.id, tenant_id=tenant_id)
            return latest or task
        waiter = self._waiters.get(task.id)
        if waiter is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(waiter.wait(), timeout=bounded)
        latest = await self.get_task(task.id, tenant_id=tenant_id)
        return latest or task

    async def _run_callee(
        self,
        *,
        task_id: str,
        context_id: str,
        target_agent_id: str,
        caller_agent_id: str,
        tenant_id: str,
        correlation_id: str | None,
        skill_id: str | None,
        direction: str,
    ) -> None:
        started = time.monotonic()
        try:
            working = await asyncio.to_thread(
                store.update_task_state,
                task_id,
                TaskState.TASK_STATE_WORKING,
                tenant_id=tenant_id,
            )
            self._notify_subscribers(
                task_id,
                TaskStatusUpdateEvent(
                    task_id=task_id,
                    context_id=context_id,
                    status=working.status,
                    final=False,
                ),
            )

            if self.runner is None:
                raise RuntimeError("AgentRunner is unavailable for A2A execution")

            prompt = _build_callee_prompt(
                working, caller_agent_id=caller_agent_id, skill_id=skill_id
            )
            run = await self.runner.execute(
                target_agent_id,
                prompt,
                trigger_type=TriggerType.EVENT,
                trigger_detail=f"a2a:{task_id}",
                correlation_id=correlation_id,
                tenant_id=tenant_id,
            )

            # Respect explicit callee-requested state (e.g. INPUT_REQUIRED) or cancelation
            override_state = self._run_state_overrides.pop(task_id, None)
            if override_state in INTERRUPTED_STATES:
                self._signal_waiter(task_id)
                return

            current = await self.get_task(task_id, tenant_id=tenant_id)
            if current is None or current.status.state in TERMINAL_STATES | INTERRUPTED_STATES:
                self._signal_waiter(task_id)
                return

            if run.status == RunStatus.COMPLETED:
                output_text = (run.output_text or "").strip() or "(completed with no text output)"
                reply_msg = Message(
                    role=MessageRole.ROLE_AGENT,
                    parts=[Part(text=output_text)],
                    context_id=context_id,
                    task_id=task_id,
                )
                await asyncio.to_thread(
                    store.append_message, task_id, reply_msg, tenant_id=tenant_id
                )
                artifact = Artifact(
                    name=f"{target_agent_id}-output",
                    parts=[Part(text=output_text)],
                    last_chunk=True,
                )
                await asyncio.to_thread(
                    store.append_artifact, task_id, artifact, tenant_id=tenant_id
                )
                self._notify_subscribers(
                    task_id,
                    TaskArtifactUpdateEvent(
                        task_id=task_id,
                        context_id=context_id,
                        artifact=artifact,
                        last_chunk=True,
                    ),
                )
                final_task = await asyncio.to_thread(
                    store.update_task_state,
                    task_id,
                    TaskState.TASK_STATE_COMPLETED,
                    tenant_id=tenant_id,
                    callee_run_id=run.id,
                )
            else:
                err_msg = run.error_message or f"Agent run ended with status {run.status}"
                final_task = await asyncio.to_thread(
                    store.update_task_state,
                    task_id,
                    TaskState.TASK_STATE_FAILED,
                    tenant_id=tenant_id,
                    status_message=err_msg,
                    callee_run_id=run.id,
                )

            await self._finalize_notification(
                final_task,
                target_agent_id=target_agent_id,
                caller_agent_id=caller_agent_id,
                direction=direction,
                correlation_id=correlation_id,
                tenant_id=tenant_id,
                duration_s=time.monotonic() - started,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("A2A task %s execution failed", task_id)
            with contextlib.suppress(Exception):
                current = await self.get_task(task_id, tenant_id=tenant_id)
                if current is not None and current.status.state not in TERMINAL_STATES:
                    failed_task = await asyncio.to_thread(
                        store.update_task_state,
                        task_id,
                        TaskState.TASK_STATE_FAILED,
                        tenant_id=tenant_id,
                        status_message=f"{type(exc).__name__}: {exc}",
                    )
                    await self._finalize_notification(
                        failed_task,
                        target_agent_id=target_agent_id,
                        caller_agent_id=caller_agent_id,
                        direction=direction,
                        correlation_id=correlation_id,
                        tenant_id=tenant_id,
                        duration_s=time.monotonic() - started,
                    )
        finally:
            self._active_tasks.pop(task_id, None)
            self._signal_waiter(task_id)

    async def _finalize_notification(
        self,
        task: Task,
        *,
        target_agent_id: str,
        caller_agent_id: str,
        direction: str,
        correlation_id: str | None,
        tenant_id: str,
        duration_s: float,
    ) -> None:
        is_terminal = task.status.state in TERMINAL_STATES
        metrics.record_a2a_task(target_agent_id, direction, task.status.state.value)
        metrics.record_a2a_task_duration(target_agent_id, direction, duration_s)
        self._notify_subscribers(
            task.id,
            TaskStatusUpdateEvent(
                task_id=task.id,
                context_id=task.context_id,
                status=task.status,
                final=is_terminal,
            ),
            close=is_terminal,
        )
        _submit_audit(
            "a2a.task.updated",
            "update_state",
            target_agent_id,
            {
                "task_id": task.id,
                "state": task.status.state.value,
                "tenant_id": tenant_id,
                "correlation_id": correlation_id,
            },
            status="error" if task.status.state == TaskState.TASK_STATE_FAILED else "ok",
        )
        await asyncio.to_thread(
            _publish_a2a_event_sync,
            "task.updated",
            {
                "task_id": task.id,
                "context_id": task.context_id,
                "caller_agent_id": caller_agent_id,
                "callee_agent_id": target_agent_id,
                "state": task.status.state.value,
                "direction": direction,
            },
            actor=target_agent_id,
            correlation_id=correlation_id,
            tenant_id=tenant_id,
        )
        if is_terminal or task.status.state in INTERRUPTED_STATES:
            self._signal_waiter(task.id)

    async def reply_task(
        self,
        task_id: str,
        message: Message,
        *,
        caller_agent_id: str,
        tenant_id: str | None = None,
        requested_state: TaskState | None = None,
        wait_seconds: int = 0,
    ) -> Task:
        """Append a reply to an existing A2A task and advance/resume its lifecycle."""
        resolved_tenant = tenant_id or self.config.tenant_id
        task = await self.get_task(task_id, tenant_id=resolved_tenant)
        if task is None:
            raise A2ATaskNotFoundError(f"Unknown A2A task: {task_id}")
        if task.status.state in TERMINAL_STATES:
            raise store.InvalidStateTransitionError(
                f"Cannot reply to terminal A2A task {task_id} ({task.status.state})"
            )

        await asyncio.to_thread(store.append_message, task_id, message, tenant_id=resolved_tenant)
        meta = task.metadata or {}
        callee_agent_id = str(meta.get("calleeAgentId") or "")
        orig_caller = str(meta.get("callerAgentId") or caller_agent_id)
        correlation_id = meta.get("correlationId")
        skill_id = meta.get("skillId")
        direction = str(meta.get("direction") or "local")

        # Case 1: Explicit state transition (e.g. callee requesting INPUT_REQUIRED)
        if requested_state is not None and requested_state != TaskState.TASK_STATE_WORKING:
            status_text = _render_parts(message.parts)
            updated = await asyncio.to_thread(
                store.update_task_state,
                task_id,
                requested_state,
                tenant_id=resolved_tenant,
                status_message=status_text,
            )
            if requested_state in INTERRUPTED_STATES:
                self._run_state_overrides[task_id] = requested_state
            is_terminal = requested_state in TERMINAL_STATES
            self._notify_subscribers(
                task_id,
                TaskStatusUpdateEvent(
                    task_id=task_id,
                    context_id=updated.context_id,
                    status=updated.status,
                    final=is_terminal,
                ),
                close=is_terminal,
            )
            await asyncio.to_thread(
                _publish_a2a_event_sync,
                "task.updated",
                {
                    "task_id": task_id,
                    "context_id": updated.context_id,
                    "caller_agent_id": orig_caller,
                    "callee_agent_id": callee_agent_id,
                    "state": updated.status.state.value,
                    "direction": direction,
                },
                actor=caller_agent_id,
                correlation_id=correlation_id,
                tenant_id=resolved_tenant,
            )
            if requested_state in INTERRUPTED_STATES or is_terminal:
                self._signal_waiter(task_id)
            return updated

        # Case 2: Caller replying to an interrupted task -> re-dispatch callee with full history
        if task.status.state in INTERRUPTED_STATES and callee_agent_id:
            self._launch_callee_task(
                task,
                target_agent_id=callee_agent_id,
                caller_agent_id=orig_caller,
                tenant_id=resolved_tenant,
                correlation_id=correlation_id,
                skill_id=skill_id,
                direction=direction,
            )
            return await self._await_if_requested(task, wait_seconds, resolved_tenant)

        latest = await self.get_task(task_id, tenant_id=resolved_tenant)
        return latest or task

    async def cancel_task(
        self,
        task_id: str,
        *,
        tenant_id: str | None = None,
        reason: str | None = None,
    ) -> Task:
        """Cancel an in-flight A2A task and transition it to ``TASK_STATE_CANCELED``."""
        resolved_tenant = tenant_id or self.config.tenant_id
        task = await self.get_task(task_id, tenant_id=resolved_tenant)
        if task is None:
            raise A2ATaskNotFoundError(f"Unknown A2A task: {task_id}")

        canceled = await asyncio.to_thread(
            store.update_task_state,
            task_id,
            TaskState.TASK_STATE_CANCELED,
            tenant_id=resolved_tenant,
            status_message=reason or "Canceled by caller",
        )

        active = self._active_tasks.pop(task_id, None)
        if active is not None and not active.done():
            active.cancel()

        meta = canceled.metadata or {}
        callee_agent_id = str(meta.get("calleeAgentId") or "")
        orig_caller = str(meta.get("callerAgentId") or "")
        correlation_id = meta.get("correlationId")
        direction = str(meta.get("direction") or "local")

        metrics.record_a2a_task(callee_agent_id, direction, TaskState.TASK_STATE_CANCELED.value)
        self._notify_subscribers(
            task_id,
            TaskStatusUpdateEvent(
                task_id=task_id,
                context_id=canceled.context_id,
                status=canceled.status,
                final=True,
            ),
            close=True,
        )
        _submit_audit(
            "a2a.task.canceled",
            "cancel_task",
            orig_caller or "unknown",
            {
                "task_id": task_id,
                "reason": reason,
                "tenant_id": resolved_tenant,
            },
        )
        await asyncio.to_thread(
            _publish_a2a_event_sync,
            "task.updated",
            {
                "task_id": task_id,
                "context_id": canceled.context_id,
                "caller_agent_id": orig_caller,
                "callee_agent_id": callee_agent_id,
                "state": TaskState.TASK_STATE_CANCELED.value,
                "direction": direction,
            },
            actor=orig_caller or "system",
            correlation_id=correlation_id,
            tenant_id=resolved_tenant,
        )
        self._signal_waiter(task_id)
        return canceled

    async def subscribe_task(
        self,
        task_id: str,
        *,
        tenant_id: str | None = None,
    ) -> AsyncIterator[TaskStatusUpdateEvent | TaskArtifactUpdateEvent]:
        """Yield SSE status and artifact updates until the task reaches a terminal state."""
        resolved_tenant = tenant_id or self.config.tenant_id
        queue: asyncio.Queue[TaskStatusUpdateEvent | TaskArtifactUpdateEvent | None] = (
            asyncio.Queue()
        )
        subs = self._subscribers.setdefault(task_id, set())
        subs.add(queue)
        try:
            current = await self.get_task(task_id, tenant_id=resolved_tenant)
            if current is None:
                raise A2ATaskNotFoundError(f"Unknown A2A task: {task_id}")

            is_terminal = current.status.state in TERMINAL_STATES
            yield TaskStatusUpdateEvent(
                task_id=current.id,
                context_id=current.context_id,
                status=current.status,
                final=is_terminal,
            )
            if is_terminal:
                return

            while True:
                event = await queue.get()
                if event is None:
                    break
                yield event
                if isinstance(event, TaskStatusUpdateEvent) and event.final:
                    break
        finally:
            subs.discard(queue)
            if not subs:
                self._subscribers.pop(task_id, None)
