"""Async A2A v1.0 task dispatcher — lifecycle, dedup, confinement, hop limits, SSE, and Valkey hooks.

All synchronous PostgreSQL, manifest-read, and Redis-publish calls are executed
off the asyncio event loop via ``asyncio.to_thread``; audit rows are queued via
``event_writer.get_event_writer().submit(...)``.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import time
import uuid
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from robothor.a2a import store
from robothor.a2a.grants import CROSS_TENANT_VISIBILITIES, SCOPE_A2A_BRIDGE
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
from robothor.engine import agent_mode, dedup, metrics
from robothor.engine.config import load_agent_config
from robothor.engine.lanes import lend_slot
from robothor.engine.models import RunStatus, TriggerType

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from robothor.engine.config import EngineConfig
    from robothor.engine.models import AgentConfig
    from robothor.engine.runner import AgentRunner

logger = logging.getLogger(__name__)

MAX_WAIT_SECONDS = 120
MAX_A2A_HOPS = 3
DEFAULT_DEDUP_RETRY_DELAYS: tuple[float, ...] = (0.25, 0.5, 1.0)

#: Task-local A2A execution context inherited by nested ``a2a_delegate`` calls so
#: hop count and call chain propagate automatically across multi-agent hops.
_current_a2a_context: ContextVar[dict[str, Any] | None] = ContextVar(
    "_current_a2a_context", default=None
)


def _trusted_bridge_callback_url() -> str:
    """Resolve the Bridge callback URL strictly from the callee engine's own config."""
    try:
        from robothor.config import get_config
        from robothor.services import get_service_url

        return (
            get_service_url("bridge", "/api/a2a/v1/callback")
            or f"{get_config().bridge_url.rstrip('/')}/api/a2a/v1/callback"
        )
    except Exception:
        return ""


async def _send_push_callback(
    url: str,
    payload: dict[str, Any],
    tenant_id: str,
    agent_id: str,
) -> None:
    """Deliver an async off-loop HTTP POST callback to Bridge for an inbound A2A task."""
    try:
        from robothor.engine.tools.service_client import bridge_headers
        from robothor.http_clients import shared_async_client

        headers = await asyncio.to_thread(
            bridge_headers,
            f"engine:{agent_id}",
            tenant_id,
            scopes=("bridge:read", "bridge:write", SCOPE_A2A_BRIDGE),
            agent_id=agent_id,
        )
        client = shared_async_client("service_client")
        resp = await client.post(url, json=payload, headers=headers, timeout=10.0)
        if resp.status_code >= 400:
            logger.warning(
                "A2A push callback to %s returned HTTP %d for task %s",
                url,
                resp.status_code,
                payload.get("task_id"),
            )
    except Exception as exc:
        logger.warning(
            "A2A push callback failed for task %s (%s)",
            payload.get("task_id"),
            type(exc).__name__,
        )


class A2AError(Exception):
    """Base error for A2A dispatch operations."""


class A2AAgentNotFoundError(A2AError):
    """Target agent manifest does not exist."""


class A2AAccessDeniedError(A2AError):
    """Target agent is not exposed or denies the caller."""


class A2AHopLimitError(A2AAccessDeniedError):
    """Delegation exceeded ``MAX_A2A_HOPS``."""


class A2ALoopDetectedError(A2AAccessDeniedError):
    """Delegation would cycle back to an agent already in ``callChain``."""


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


def _prefers_json_output(agent_cfg: Any, skill_id: str | None) -> bool:
    """Return True when the matched A2A skill prefers ``application/json`` output."""
    a2a_cfg = getattr(agent_cfg, "a2a", None)
    skills = getattr(a2a_cfg, "skills", None) or ()
    if not skills:
        return False
    matched = None
    if skill_id:
        for sk in skills:
            if getattr(sk, "id", None) == skill_id:
                matched = sk
                break
    elif len(skills) == 1:
        matched = skills[0]
    if matched is None:
        return False
    raw_modes = getattr(matched, "output_modes", None) or ()
    modes = [str(m).strip().lower() for m in raw_modes if str(m).strip()]
    return "application/json" in modes and (
        "text/plain" not in modes or modes[0] == "application/json"
    )


def _build_completion_parts(output_text: str, *, prefer_json: bool) -> list[Part]:
    """Build reply/artifact Parts, emitting structured ``Part(data=...)`` when preferred."""
    if prefer_json:
        try:
            parsed = json.loads(output_text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return [Part(data=parsed, media_type="application/json")]
    return [Part(text=output_text)]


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


def _callee_can_reply(target_cfg: AgentConfig | None) -> bool:
    """Whether *target_cfg* is offered the opt-in ``a2a_reply`` tool.

    Matches ``ToolRegistry._get_filtered_names``: ``tools_opt_in`` is additive
    only when ``tools_allowed`` is empty; an explicit ``tools_allowed`` list is
    strict and must name ``a2a_reply`` directly.
    """
    if target_cfg is None:
        return False
    if "a2a_reply" in (target_cfg.tools_denied or ()):
        return False
    if target_cfg.tools_allowed:
        return "a2a_reply" in target_cfg.tools_allowed
    return "a2a_reply" in (target_cfg.tools_opt_in or ())


def _build_callee_prompt(
    task: Task,
    *,
    caller_agent_id: str,
    skill_id: str | None,
    can_reply: bool = False,
) -> str:
    """Construct the callee agent's prompt including A2A task handle and full history."""
    header_lines = [
        f"[A2A Task {task.id}]",
        f"Caller: {caller_agent_id}",
        f"Context: {task.context_id}",
    ]
    if skill_id:
        header_lines.append(f"Requested skill: {skill_id}")
    if can_reply:
        header_lines.append(
            "If you need additional information from the caller before finishing, call "
            f'a2a_reply(task_id="{task.id}", message="<question>", state="TASK_STATE_INPUT_REQUIRED").'
        )

    turns: list[str] = []
    for msg in task.history:
        speaker = "Caller" if msg.role == MessageRole.ROLE_USER else "Agent"
        turns.append(f"{speaker}:\n{_render_parts(msg.parts)}")

    return "\n".join(header_lines) + "\n\n" + "\n\n---\n\n".join(turns)


async def reconcile_orphaned_tasks_for_tenant(
    tenant_id: str,
    *,
    active_task_ids: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Reconcile stranded tasks on startup and emit wake hooks + audit rows for each."""
    rows = await asyncio.to_thread(
        store.reconcile_orphaned_tasks,
        tenant_id,
        active_task_ids=active_task_ids,
    )
    callback_coros = []
    for row in rows:
        _submit_audit(
            "a2a.task.state_changed",
            "reconcile_orphaned",
            "system",
            {
                "task_id": row["id"],
                "context_id": row["context_id"],
                "caller_agent_id": row["caller_agent_id"],
                "callee_agent_id": row["callee_agent_id"],
                "state": TaskState.TASK_STATE_FAILED.value,
                "reason": "engine restarted while task was in progress",
                "tenant_id": tenant_id,
                "correlation_id": row.get("correlation_id"),
            },
            status="error",
        )
        await asyncio.to_thread(
            _publish_a2a_event_sync,
            "task.updated",
            {
                "task_id": row["id"],
                "context_id": row["context_id"],
                "caller_agent_id": row["caller_agent_id"],
                "callee_agent_id": row["callee_agent_id"],
                "state": TaskState.TASK_STATE_FAILED.value,
                "direction": row["direction"],
            },
            actor="system",
            correlation_id=row.get("correlation_id"),
            tenant_id=tenant_id,
        )
        if row.get("direction") == "inbound":
            push_url = _trusted_bridge_callback_url()
            if push_url:
                raw_meta = row.get("metadata")
                meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
                callee_tenant = str(row.get("tenant_id") or tenant_id)
                payload = {
                    "task_id": row["id"],
                    "caller_task_id": meta.get("callerTaskId"),
                    "caller_tenant_id": row.get("caller_tenant_id") or meta.get("callerTenantId"),
                    "caller_agent_id": row["caller_agent_id"],
                    "callee_tenant_id": callee_tenant,
                    "callee_agent_id": row["callee_agent_id"],
                    "state": TaskState.TASK_STATE_FAILED.value,
                    "status_message": "engine restarted while task was in progress",
                    "artifacts": [],
                    "history": [],
                    "correlation_id": row.get("correlation_id"),
                    "grant_id": meta.get("grantId"),
                }
                callback_coros.append(
                    _send_push_callback(
                        push_url,
                        payload,
                        callee_tenant,
                        str(row.get("callee_agent_id") or "unknown"),
                    )
                )
    if callback_coros:
        await asyncio.gather(*callback_coros, return_exceptions=True)
    return rows


def _extract_hop_and_chain(
    metadata: dict[str, Any] | None,
) -> tuple[int, list[str], str | None]:
    """Read hop count, call chain, and inherited CRM task link from metadata or ContextVar."""
    inherited = _current_a2a_context.get() or {}
    meta = metadata or {}

    raw_hops = meta.get("hopCount")
    if raw_hops is None:
        raw_hops = inherited.get("hop_count", 0)
    try:
        hop_count = max(0, int(raw_hops))
    except (TypeError, ValueError):
        hop_count = 0

    raw_chain = meta.get("callChain")
    if not isinstance(raw_chain, list):
        raw_chain = list(inherited.get("call_chain") or [])
    chain = [str(entry) for entry in raw_chain if str(entry).strip()]

    inherited_crm = inherited.get("crm_task_id")
    return hop_count, chain, str(inherited_crm) if inherited_crm else None


class A2ADispatcher:
    """Coordinates A2A v1.0 task lifecycle, background runs, SSE streams, and Valkey hooks."""

    def __init__(
        self,
        config: EngineConfig,
        runner: AgentRunner | None,
        *,
        base_url: str = "",
        dedup_retry_delays: tuple[float, ...] = DEFAULT_DEDUP_RETRY_DELAYS,
    ) -> None:
        self.config = config
        self.runner = runner
        self.base_url = base_url or f"http://127.0.0.1:{config.port}"
        self.dedup_retry_delays = dedup_retry_delays
        self._active_tasks: dict[str, asyncio.Task[None]] = {}
        self._active_generations: dict[str, str] = {}
        self._waiters: dict[str, asyncio.Event] = {}
        self._subscribers: dict[
            str, set[asyncio.Queue[TaskStatusUpdateEvent | TaskArtifactUpdateEvent | None]]
        ] = {}
        # Tracks dedup locks currently owned by a specific generation_id so an
        # early release on INPUT_REQUIRED never causes double-release of turn 2.
        self._held_dedup_owners: dict[str, str] = {}

    @staticmethod
    def _is_target_allowed(
        target_cfg: AgentConfig,
        caller_agent_id: str,
        *,
        require_exposed: bool = True,
        caller_tenant_id: str | None = None,
        direction: str = "local",
    ) -> tuple[bool, str]:
        if require_exposed and not target_cfg.a2a.exposed:
            return False, f"Agent '{target_cfg.id}' is not exposed for A2A delegation"
        if target_cfg.a2a.accepts_from and "*" not in target_cfg.a2a.accepts_from:
            # Cross-tenant inbound calls must match a tenant-qualified entry
            # (e.g. "tenant-a:main"), never a bare local agent name like "main".
            effective_caller = (
                f"{caller_tenant_id}:{caller_agent_id}"
                if direction == "inbound" and caller_tenant_id
                else caller_agent_id
            )
            if effective_caller not in target_cfg.a2a.accepts_from:
                return (
                    False,
                    f"Agent '{target_cfg.id}' does not accept A2A tasks from '{effective_caller}'",
                )
        return True, ""

    @staticmethod
    def _assert_participant(
        task: Task,
        actor_agent_id: str,
        *,
        allow_privileged: bool = False,
    ) -> None:
        if allow_privileged:
            return
        meta = task.metadata or {}
        participants = {
            str(meta.get("callerAgentId") or ""),
            str(meta.get("calleeAgentId") or ""),
        }
        participants.discard("")
        if not actor_agent_id or actor_agent_id not in participants:
            raise PermissionError(
                f"Agent '{actor_agent_id or 'unknown'}' is not a participant in A2A task {task.id}"
            )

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

    def _signal_waiter(self, task_id: str, *, remove: bool = False) -> None:
        waiter = self._waiters.pop(task_id, None) if remove else self._waiters.get(task_id)
        if waiter is not None:
            waiter.set()

    async def _acquire_agent_dedup(self, target_agent_id: str, generation_id: str) -> bool:
        """Acquire the per-agent dedup lock with bounded retry backoff."""
        if await dedup.try_acquire(target_agent_id):
            self._held_dedup_owners[generation_id] = target_agent_id
            return True
        for delay in self.dedup_retry_delays:
            await asyncio.sleep(delay)
            if await dedup.try_acquire(target_agent_id):
                self._held_dedup_owners[generation_id] = target_agent_id
                return True
        return False

    async def _release_agent_dedup(self, generation_id: str) -> None:
        """Release the dedup lock owned by *generation_id*, if still held."""
        agent_id = self._held_dedup_owners.pop(generation_id, None)
        if agent_id is not None:
            await dedup.release(agent_id)

    async def get_task(
        self,
        task_id: str,
        *,
        tenant_id: str | None = None,
        caller_agent_id: str | None = None,
        allow_privileged: bool = False,
    ) -> Task | None:
        """Fetch an A2A task; when *caller_agent_id* is given, enforce participant ownership."""
        resolved_tenant = tenant_id or self.config.tenant_id
        task = await asyncio.to_thread(store.get_task, task_id, tenant_id=resolved_tenant)
        if task is not None and caller_agent_id is not None:
            self._assert_participant(task, caller_agent_id, allow_privileged=allow_privileged)
        return task

    async def reconcile_orphaned_tasks(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        """Mark tasks left in ``SUBMITTED`` or ``WORKING`` after a restart as ``FAILED``.

        Emits ``a2a:task.updated`` and an ``a2a.task.state_changed`` audit row for
        every reconciled task so hook-driven callers wake up cleanly.
        """
        resolved_tenant = tenant_id or self.config.tenant_id
        active_ids = tuple(self._active_tasks.keys())
        return await reconcile_orphaned_tasks_for_tenant(
            resolved_tenant,
            active_task_ids=active_ids,
        )

    async def send_message(
        self,
        *,
        target_agent_id: str,
        message: Message,
        caller_agent_id: str,
        tenant_id: str | None = None,
        caller_tenant_id: str | None = None,
        callee_tenant_id: str | None = None,
        context_id: str | None = None,
        correlation_id: str | None = None,
        idempotency_key: str | None = None,
        skill_id: str | None = None,
        crm_task_id: str | None = None,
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

        allowed, reason = self._is_target_allowed(
            target_cfg,
            caller_agent_id,
            require_exposed=True,
            caller_tenant_id=caller_tenant_id,
            direction=direction,
        )
        if not allowed:
            raise A2AAccessDeniedError(reason)
        if direction == "inbound" and target_cfg.a2a.visibility not in CROSS_TENANT_VISIBILITIES:
            raise A2AAccessDeniedError(
                f"Agent '{target_agent_id}' visibility '{target_cfg.a2a.visibility}' "
                "does not allow cross-tenant A2A delegation"
            )

        # Hop limit & cycle prevention
        hop_count, chain, inherited_crm = _extract_hop_and_chain(metadata)
        caller_node = f"{caller_tenant_id or resolved_tenant}:{caller_agent_id}"
        target_node = f"{resolved_tenant}:{target_agent_id}"
        if caller_node not in chain:
            chain.append(caller_node)
        if target_node in chain:
            raise A2ALoopDetectedError(
                f"A2A delegation loop detected: '{target_node}' is already in call chain {chain}"
            )
        if hop_count >= MAX_A2A_HOPS:
            raise A2AHopLimitError(
                f"A2A hop limit ({MAX_A2A_HOPS}) exceeded for target '{target_agent_id}'"
            )

        next_hop = hop_count + 1
        next_chain = [*chain, target_node]
        resolved_crm_task_id = crm_task_id or inherited_crm

        merged_metadata = dict(metadata or {})
        merged_metadata["hopCount"] = next_hop
        merged_metadata["callChain"] = next_chain

        create_kwargs: dict[str, Any] = {
            "tenant_id": resolved_tenant,
            "caller_agent_id": caller_agent_id,
            "callee_agent_id": target_agent_id,
            "message": message,
            "context_id": context_id,
            "correlation_id": correlation_id,
            "idempotency_key": idempotency_key,
            "direction": direction,
            "skill_id": skill_id,
            "crm_task_id": resolved_crm_task_id,
            "metadata": merged_metadata,
        }
        if caller_tenant_id is not None:
            create_kwargs["caller_tenant_id"] = caller_tenant_id
        if callee_tenant_id is not None:
            create_kwargs["callee_tenant_id"] = callee_tenant_id

        task, created = await asyncio.to_thread(store.create_task, **create_kwargs)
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
                "hop_count": next_hop,
                "crm_task_id": resolved_crm_task_id,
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

        await self._launch_callee_task(
            task,
            target_agent_id=target_agent_id,
            caller_agent_id=caller_agent_id,
            tenant_id=resolved_tenant,
            correlation_id=correlation_id,
            skill_id=skill_id,
            direction=direction,
            hop_count=next_hop,
            call_chain=next_chain,
            crm_task_id=resolved_crm_task_id,
            can_reply=_callee_can_reply(target_cfg),
        )

        return await self._await_if_requested(task, wait_seconds, resolved_tenant)

    async def _launch_callee_task(
        self,
        task: Task,
        *,
        target_agent_id: str,
        caller_agent_id: str,
        tenant_id: str,
        correlation_id: str | None,
        skill_id: str | None,
        direction: str,
        hop_count: int = 1,
        call_chain: list[str] | None = None,
        crm_task_id: str | None = None,
        can_reply: bool = False,
    ) -> None:
        generation_id = str(uuid.uuid4())
        # Supersede any prior generation immediately before draining prior task.
        prior_gen = self._active_generations.get(task.id)
        self._active_generations[task.id] = generation_id
        if prior_gen:
            await self._release_agent_dedup(prior_gen)

        prior_task = self._active_tasks.get(task.id)
        if prior_task is not None and not prior_task.done():
            with contextlib.suppress(TimeoutError, asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(prior_task), timeout=0.05)
            if not prior_task.done():
                prior_task.cancel()
                with contextlib.suppress(TimeoutError, asyncio.CancelledError, Exception):
                    await asyncio.wait_for(asyncio.shield(prior_task), timeout=0.05)

        # Capture parent agent mode BEFORE entering the fresh Context so a shadow
        # caller's delegated run stays in shadow mode without leaking other ContextVars.
        parent_mode = agent_mode.current_mode()
        waiter = asyncio.Event()
        self._waiters[task.id] = waiter
        coro = self._run_callee(
            task_id=task.id,
            generation_id=generation_id,
            context_id=task.context_id,
            target_agent_id=target_agent_id,
            caller_agent_id=caller_agent_id,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            skill_id=skill_id,
            direction=direction,
            hop_count=hop_count,
            call_chain=list(call_chain or []),
            crm_task_id=crm_task_id,
            can_reply=can_reply,
            parent_mode=parent_mode,
        )
        task_name = f"a2a:{task.id}:{generation_id[:8]}"
        # Spawn in a fresh Context so caller ContextVars (deadlines, whitelists,
        # sandbox/effect admission state) never leak into the background callee run.
        registry = None
        with contextlib.suppress(Exception):
            from robothor.engine.task_registry import get_task_registry

            registry = get_task_registry()
        if registry is not None:
            bg = contextvars.Context().run(registry.spawn, coro, name=task_name)
        else:
            bg = contextvars.Context().run(asyncio.create_task, coro, name=task_name)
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
            # TimeoutError must exit lend_slot() rather than being suppressed
            # inside it, so a timed-out wait never queues to re-acquire a full
            # background lane before returning the WORKING task handle.
            with contextlib.suppress(TimeoutError):
                async with lend_slot():
                    await asyncio.wait_for(waiter.wait(), timeout=bounded)
        latest = await self.get_task(task.id, tenant_id=tenant_id)
        return latest or task

    async def _run_callee(
        self,
        *,
        task_id: str,
        generation_id: str,
        context_id: str,
        target_agent_id: str,
        caller_agent_id: str,
        tenant_id: str,
        correlation_id: str | None,
        skill_id: str | None,
        direction: str,
        hop_count: int,
        call_chain: list[str],
        crm_task_id: str | None,
        can_reply: bool = False,
        parent_mode: str | None = None,
    ) -> None:
        started = time.monotonic()
        ctx_token = None
        is_terminal_done = False
        try:
            if self._active_generations.get(task_id) != generation_id:
                return

            acquired = await self._acquire_agent_dedup(target_agent_id, generation_id)
            if not acquired:
                if self._active_generations.get(task_id) != generation_id:
                    return
                busy_task = await asyncio.to_thread(
                    store.update_task_state,
                    task_id,
                    TaskState.TASK_STATE_FAILED,
                    tenant_id=tenant_id,
                    status_message=f"Target agent '{target_agent_id}' is busy (retryable)",
                    metadata_patch={"retryable": True, "errorCode": "agent_busy"},
                )
                is_terminal_done = True
                await self._finalize_notification(
                    busy_task,
                    target_agent_id=target_agent_id,
                    caller_agent_id=caller_agent_id,
                    direction=direction,
                    correlation_id=correlation_id,
                    tenant_id=tenant_id,
                    duration_s=time.monotonic() - started,
                )
                return

            if self._active_generations.get(task_id) != generation_id:
                return

            working = await asyncio.to_thread(
                store.update_task_state,
                task_id,
                TaskState.TASK_STATE_WORKING,
                tenant_id=tenant_id,
                callee_run_id=generation_id,
            )
            self._notify_subscribers(
                task_id,
                TaskStatusUpdateEvent(
                    task_id=task_id,
                    context_id=context_id,
                    status=working.status,
                ),
            )

            if self.runner is None:
                raise RuntimeError("AgentRunner is unavailable for A2A execution")

            prompt = _build_callee_prompt(
                working,
                caller_agent_id=caller_agent_id,
                skill_id=skill_id,
                can_reply=can_reply,
            )
            ctx_token = _current_a2a_context.set(
                {
                    "task_id": task_id,
                    "hop_count": hop_count,
                    "call_chain": call_chain,
                    "crm_task_id": crm_task_id,
                }
            )
            # CRITICAL SECURITY INVARIANT: every A2A callee run is confined to its
            # own tenant with user_id=None so delegation can never pivot across tenants,
            # and inherits a cautious parent mode (e.g. shadow) across the fresh Context.
            mode_ctx = (
                agent_mode.mode_scope(parent_mode)
                if parent_mode is not None
                else contextlib.nullcontext()
            )
            with mode_ctx:
                run = await self.runner.execute(
                    target_agent_id,
                    prompt,
                    trigger_type=TriggerType.EVENT,
                    trigger_detail=f"a2a:{task_id}",
                    correlation_id=correlation_id,
                    tenant_id=tenant_id,
                    user_id=None,
                    accessible_tenant_ids=(tenant_id,),
                )

            # Guard against early-completion race: only finalize if THIS generation
            # still owns the task in-memory AND in PostgreSQL (WORKING + callee_run_id).
            if self._active_generations.get(task_id) != generation_id:
                return
            current = await self.get_task(task_id, tenant_id=tenant_id)
            if (
                current is None
                or current.status.state != TaskState.TASK_STATE_WORKING
                or (current.metadata or {}).get("calleeRunId") != generation_id
            ):
                return

            if run.status == RunStatus.COMPLETED:
                output_text = (run.output_text or "").strip() or "(completed with no text output)"
                target_cfg = await asyncio.to_thread(
                    load_agent_config, target_agent_id, self.config.manifest_dir
                )
                completion_parts = _build_completion_parts(
                    output_text,
                    prefer_json=_prefers_json_output(target_cfg, skill_id),
                )
                reply_msg = Message(
                    role=MessageRole.ROLE_AGENT,
                    parts=completion_parts,
                    context_id=context_id,
                    task_id=task_id,
                )
                artifact = Artifact(
                    name=f"{target_agent_id}-output",
                    parts=completion_parts,
                )
                try:
                    final_task = await asyncio.to_thread(
                        store.complete_task,
                        task_id,
                        tenant_id=tenant_id,
                        expected_callee_run_id=generation_id,
                        reply_message=reply_msg,
                        artifact=artifact,
                        callee_run_id=run.id,
                    )
                except store.StaleTaskTurnError:
                    return
                self._notify_subscribers(
                    task_id,
                    TaskArtifactUpdateEvent(
                        task_id=task_id,
                        context_id=context_id,
                        artifact=artifact,
                        append=False,
                        last_chunk=True,
                    ),
                )
            else:
                err_msg = run.error_message or f"Agent run ended with status {run.status}"
                try:
                    final_task = await asyncio.to_thread(
                        store.update_task_state,
                        task_id,
                        TaskState.TASK_STATE_FAILED,
                        tenant_id=tenant_id,
                        status_message=err_msg,
                        expected_state=TaskState.TASK_STATE_WORKING,
                        expected_callee_run_id=generation_id,
                        callee_run_id=run.id,
                    )
                except store.StaleTaskTurnError:
                    return

            is_terminal_done = final_task.status.state in TERMINAL_STATES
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
            if self._active_generations.get(task_id) != generation_id:
                return
            with contextlib.suppress(Exception):
                try:
                    failed_task = await asyncio.to_thread(
                        store.update_task_state,
                        task_id,
                        TaskState.TASK_STATE_FAILED,
                        tenant_id=tenant_id,
                        status_message=f"{type(exc).__name__}: {exc}",
                        expected_state=TaskState.TASK_STATE_WORKING,
                        expected_callee_run_id=generation_id,
                    )
                except (store.StaleTaskTurnError, store.InvalidStateTransitionError):
                    return
                is_terminal_done = True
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
            if ctx_token is not None:
                _current_a2a_context.reset(ctx_token)
            await self._release_agent_dedup(generation_id)
            if self._active_generations.get(task_id) == generation_id:
                self._active_generations.pop(task_id, None)
                self._active_tasks.pop(task_id, None)
                self._signal_waiter(task_id, remove=is_terminal_done)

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
        await self._maybe_push_callback(task, tenant_id=tenant_id)
        if is_terminal or task.status.state in INTERRUPTED_STATES:
            self._signal_waiter(task.id, remove=is_terminal)

    async def _maybe_push_callback(self, task: Task, *, tenant_id: str) -> None:
        """Notify Bridge via push callback for inbound tasks entering terminal/INPUT_REQUIRED.

        Always dials the callee engine's own trusted Bridge URL — never a
        caller-supplied header or task metadata field.
        """
        meta = task.metadata or {}
        if meta.get("direction") != "inbound":
            return
        if task.status.state not in (TERMINAL_STATES | {TaskState.TASK_STATE_INPUT_REQUIRED}):
            return
        push_url = _trusted_bridge_callback_url()
        if not push_url:
            return
        status_text = (
            _render_parts(task.status.message.parts) if task.status.message is not None else None
        )
        payload = {
            "task_id": task.id,
            "caller_task_id": meta.get("callerTaskId"),
            "caller_tenant_id": meta.get("callerTenantId"),
            "caller_agent_id": meta.get("callerAgentId"),
            "callee_tenant_id": tenant_id,
            "callee_agent_id": str(meta.get("calleeAgentId") or ""),
            "state": task.status.state.value,
            "status_message": status_text,
            "artifacts": [a.to_wire_dict() for a in task.artifacts],
            "history": [m.to_wire_dict() for m in task.history],
            "correlation_id": meta.get("correlationId"),
            "grant_id": meta.get("grantId"),
        }
        await _send_push_callback(
            push_url,
            payload,
            tenant_id,
            str(meta.get("calleeAgentId") or "unknown"),
        )

    async def reply_task(
        self,
        task_id: str,
        message: Message,
        *,
        caller_agent_id: str,
        tenant_id: str | None = None,
        requested_state: TaskState | None = None,
        wait_seconds: int = 0,
        allow_privileged: bool = False,
    ) -> Task:
        """Append a reply to an existing A2A task and advance/resume its lifecycle."""
        resolved_tenant = tenant_id or self.config.tenant_id
        task = await self.get_task(task_id, tenant_id=resolved_tenant)
        if task is None:
            raise A2ATaskNotFoundError(f"Unknown A2A task: {task_id}")
        self._assert_participant(task, caller_agent_id, allow_privileged=allow_privileged)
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
        hop_count = int(meta.get("hopCount") or 1)
        call_chain = list(meta.get("callChain") or [])
        crm_task_id = meta.get("crmTaskId")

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
                # Release current generation's dedup lock immediately so a fast caller
                # reply can launch turn 2 without blocking behind turn 1's unwind.
                active_gen = self._active_generations.get(task_id)
                if active_gen:
                    await self._release_agent_dedup(active_gen)
            is_terminal = requested_state in TERMINAL_STATES
            self._notify_subscribers(
                task_id,
                TaskStatusUpdateEvent(
                    task_id=task_id,
                    context_id=updated.context_id,
                    status=updated.status,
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
            await self._maybe_push_callback(updated, tenant_id=resolved_tenant)
            if requested_state in INTERRUPTED_STATES or is_terminal:
                self._signal_waiter(task_id, remove=is_terminal)
            return updated

        # Case 2: Caller replying to an interrupted task -> re-dispatch callee with full history
        if task.status.state in INTERRUPTED_STATES and callee_agent_id:
            target_cfg = await asyncio.to_thread(
                load_agent_config, callee_agent_id, self.config.manifest_dir
            )
            await self._launch_callee_task(
                task,
                target_agent_id=callee_agent_id,
                caller_agent_id=orig_caller,
                tenant_id=resolved_tenant,
                correlation_id=correlation_id,
                skill_id=skill_id,
                direction=direction,
                hop_count=hop_count,
                call_chain=call_chain,
                crm_task_id=crm_task_id,
                can_reply=_callee_can_reply(target_cfg),
            )
            return await self._await_if_requested(task, wait_seconds, resolved_tenant)

        latest = await self.get_task(task_id, tenant_id=resolved_tenant)
        return latest or task

    async def cancel_task(
        self,
        task_id: str,
        *,
        caller_agent_id: str = "",
        tenant_id: str | None = None,
        reason: str | None = None,
        allow_privileged: bool = False,
    ) -> Task:
        """Cancel an in-flight A2A task and transition it to ``TASK_STATE_CANCELED``."""
        resolved_tenant = tenant_id or self.config.tenant_id
        task = await self.get_task(task_id, tenant_id=resolved_tenant)
        if task is None:
            raise A2ATaskNotFoundError(f"Unknown A2A task: {task_id}")
        self._assert_participant(task, caller_agent_id, allow_privileged=allow_privileged)

        canceled = await asyncio.to_thread(
            store.update_task_state,
            task_id,
            TaskState.TASK_STATE_CANCELED,
            tenant_id=resolved_tenant,
            status_message=reason or "Canceled by caller",
        )

        active = self._active_tasks.pop(task_id, None)
        gen_id = self._active_generations.pop(task_id, None)
        if gen_id:
            await self._release_agent_dedup(gen_id)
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
            ),
            close=True,
        )
        _submit_audit(
            "a2a.task.canceled",
            "cancel_task",
            caller_agent_id or orig_caller or "unknown",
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
            actor=caller_agent_id or orig_caller or "system",
            correlation_id=correlation_id,
            tenant_id=resolved_tenant,
        )
        await self._maybe_push_callback(canceled, tenant_id=resolved_tenant)
        self._signal_waiter(task_id, remove=True)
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
            )
            if is_terminal:
                return

            while True:
                event = await queue.get()
                if event is None:
                    break
                yield event
                if (
                    isinstance(event, TaskStatusUpdateEvent)
                    and event.status.state in TERMINAL_STATES
                ):
                    break
        finally:
            subs.discard(queue)
            if not subs:
                self._subscribers.pop(task_id, None)
