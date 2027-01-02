"""Loop setup and the lifetime of per-request observation state."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

from robothor.engine import session_registry
from robothor.engine.context_control import ContextControl, control
from robothor.engine.live_control import claim_conversation
from robothor.engine.performance import ProgressReporter, periodic_progress, record_compactions

logger = logging.getLogger(__name__)


@asynccontextmanager
async def observe_request(session: Any, on_status: Any) -> AsyncIterator[Any]:
    reporter = ProgressReporter(on_status)
    # The conversation this run answers, when a chat surface started it inside
    # `live_control.conversation_scope`; how `/steer` and Stop find it.
    # A verification retry enters here again on the same session; the key was
    # claimed the first time and must survive it.
    claim_conversation(session)
    session_registry.register(session, on_status=reporter.status)
    state = ContextControl(active_request=getattr(session, "originating_message", ""))
    token = control.set(state)
    task = asyncio.create_task(periodic_progress(session, on_status, reporter=reporter))
    try:
        yield reporter.status
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        try:
            record_compactions(session, state.measurements)
        finally:
            control.reset(token)
            session_registry.unregister(session)


def prepare_loop(
    runner: Any, session: Any, agent_config: Any, route: Any, resumed_scratchpad: Any
) -> tuple[Any, Any, Any, Any]:
    # ── v2: Initialize enhancement objects ──
    scratchpad = runner._create_scratchpad(agent_config, route, resumed_scratchpad)
    escalation = runner._create_escalation(agent_config)
    checkpoint = runner._create_checkpoint(agent_config, route, session.run_id)
    guardrail_engine = runner._create_guardrails(agent_config)

    # ── v2: Initialize in-conversation todo list ──
    # Checkpoint recovery can already have restored the checklist and reminder state.
    if agent_config.todo_list_enabled and session.todo_list is None:
        from robothor.engine.todolist import TodoList

        session.todo_list = TodoList(items=[])

    # Inject guardrail awareness into system prompt so LLM self-regulates
    if guardrail_engine and guardrail_engine.enabled_policies:
        from robothor.engine.guardrails import guardrail_summary

        gr_text = guardrail_summary(
            guardrail_engine.enabled_policies,
            rate_limit_per_minute=guardrail_engine.rate_limit_per_minute,
        )
        if gr_text and session.messages and session.messages[0].get("role") == "system":
            session.messages[0]["content"] += f"\n\n---\n\n{gr_text}"

    return scratchpad, escalation, checkpoint, guardrail_engine


async def start_hooks(agent_config: Any, session: Any) -> Any:
    # ── v2: Lifecycle hooks ──
    from robothor.engine.analytics import is_benchmark_run
    from robothor.engine.hook_registry import (
        HookContext,
        HookEvent,
        get_hook_registry,
    )

    hook_registry = get_hook_registry()
    run = getattr(session, "run", None)

    # Dispatch AGENT_START hook. Not for a benchmark run, which fires no
    # AGENT_END either (run_finalizer): the two are a pair for every listener.
    benchmark = is_benchmark_run(
        getattr(run, "trigger_detail", None),
        is_benchmark=getattr(run, "is_benchmark", False) is True,
    )
    if hook_registry and not benchmark:
        try:
            start_ctx = HookContext(
                event=HookEvent.AGENT_START,
                agent_id=agent_config.id,
                run_id=session.run.id,
            )
            await hook_registry.dispatch(HookEvent.AGENT_START, start_ctx)
        except Exception as e:
            logger.warning("AGENT_START hook error: %s", type(e).__name__)

    return hook_registry
