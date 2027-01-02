"""Bind native business dispatch to the durable effect ledger.

Calendar edits are journalled here like every other write; the retired
attendee draft flow's own ledger no longer receives any. The deferred tool
wrapper is accounted at its actual underlying dispatch.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from robothor.engine.runtime import effects
from robothor.engine.runtime.current import active_context
from robothor.engine.tools.constants import PERSONAL_APP_TOOLS, READONLY_TOOLS
from robothor.engine.wrapped_call import is_read_only_call
from robothor.goals.runtime import RECOVERY_BOOKKEEPING_ACTIONS

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from robothor.engine.runtime.contracts import ExecutionContext
    from robothor.engine.tools.dispatch import ToolContext

logger = logging.getLogger(__name__)

# Only WorkflowEngine sets this around a scheduled direct tool invocation.
# A ToolContext still carries no AgentRun id into the handler; admission may
# use the workflow request id after verifying this exact host-origin scope.
scheduled_workflow_call: ContextVar[tuple[str, str, str, str] | None] = ContextVar(
    "scheduled_workflow_call", default=None
)
# That step's tool, and the event it is called for (effects.begin). None for any
# other run's call, and for one whose arguments do not come from the event alone.
scheduled_workflow_event: ContextVar[tuple[str, tuple[str, str]] | None] = ContextVar(
    "scheduled_workflow_event", default=None
)


def _bypass(name: str, args: dict[str, Any], ctx: ToolContext) -> bool:
    # A read is never journalled: a read cut short by its deadline is not an
    # unresolved write, and journalling it as one fenced every later call of
    # that tool for the principal (claude_code_wait, 2026-10-05).
    # tool_call is bypassed whatever it wraps — its inner dispatch comes back
    # through here under the inner tool's own name. Spawning is the engine's
    # own orchestration (effects.ENGINE_INTERNAL_TOOLS).
    # A person's own apps keep their own record (assistant/actions.py), which
    # only that person reads; this ledger is the operators'.
    return (
        ctx.is_benchmark
        or is_read_only_call(name, args, READONLY_TOOLS)
        or name == "tool_call"
        or name in effects.ENGINE_INTERNAL_TOOLS
        or name in PERSONAL_APP_TOOLS
        or name == "update_pursuit_goal"
        and args.get("action") in RECOVERY_BOOKKEEPING_ACTIONS
    )


def _refused(exc: effects.EffectPendingError) -> dict[str, Any]:
    """A write the fence refused before dispatch. Nothing was sent.

    Only a repeat of the very call whose outcome is unknown carries that
    unknown outcome (it may already have happened). Any other refused write has
    a known outcome: it did not go out, and the result says so.
    """
    refusal = {
        "error": str(exc),
        "not_sent": True,
        "retryable": False,
        "blocked_by": exc.blocked_by(),
    }
    if exc.same_action:
        refusal.update(outcome_unknown=True, effect_id=exc.effect_id)
    return refusal


def _audit_held(
    name: str, args: dict[str, Any], ctx: ToolContext, exc: effects.EffectPendingError
) -> None:
    """A crossing the fence held never reaches its handler, where crossings are
    audited: write its one row here. The uncertain call is named by its effect
    id and a digest (the remote tool's argument digest, else the effect's
    fingerprint), never by its arguments. Nothing for a call that crosses
    nothing (``audit_answered`` decides)."""
    from robothor.engine.tools.cross_tenant import audit_answered
    from robothor.tenancy.remote_contract import OUTCOME_HELD_UNCERTAIN

    digest = exc.target.get("args_digest") or exc.record.get("fingerprint") or ""
    audit_answered(
        name,
        args,
        ctx,
        "denied",
        code=OUTCOME_HELD_UNCERTAIN,
        held={"effect_id": exc.effect_id, "digest": digest},
    )


# PostgreSQL SQLSTATEs for a column or table the code expects but the database
# does not have: the schema is older than this release.
_SCHEMA_BEHIND_CODES = frozenset({"42703", "42P01"})
_SCHEMA_BEHIND_ALERT_ID = "effect-admission-schema-behind"
# After a page that reached no one, wait this long before trying again. An
# undelivered alert records no cooldown, so retrying on every refused write
# would make one full pager attempt (and one fallback row) per write.
_SCHEMA_ALERT_RETRY_SECONDS = 300.0
# True while a page is in flight or once one was delivered: never page again.
_schema_behind_alerted = False
# Monotonic time before which a failed page is not retried.
_schema_behind_retry_at = 0.0


def _schema_behind(exc: BaseException) -> str | None:
    """The missing object's description when ``exc`` (or its cause chain) is an
    undefined-column/table error, else None. Only the error's first line, which
    names the object, never the statement or its parameters."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if getattr(current, "pgcode", None) in _SCHEMA_BEHIND_CODES:
            return (str(current).splitlines() or [""])[0].strip()
        current = current.__cause__ or current.__context__
    return None


def _page_schema_behind(missing: str) -> None:
    """Page once per process, in the background: the refusal never waits on it."""
    global _schema_behind_alerted
    if _schema_behind_alerted or time.monotonic() < _schema_behind_retry_at:
        return
    _schema_behind_alerted = True
    from robothor.engine.task_registry import get_task_registry

    send = _send_schema_alert(missing)
    try:
        get_task_registry().spawn(send, name="effect-schema-alert")
    except Exception:
        send.close()  # never started; closing an already-closed coroutine is a no-op
        _rearm_after_failed_page()
        logger.warning("Could not schedule the schema-behind alert", exc_info=True)


def _rearm_after_failed_page() -> None:
    """A later refusal may page again, once the retry backoff has passed."""
    global _schema_behind_alerted, _schema_behind_retry_at
    _schema_behind_alerted = False
    _schema_behind_retry_at = time.monotonic() + _SCHEMA_ALERT_RETRY_SECONDS


async def _send_schema_alert(missing: str) -> None:
    """An undelivered page re-arms paging after a backoff; a delivered one is
    never repeated by this process."""
    delivered = False
    try:
        from robothor.engine import alerts

        delivered = await alerts.alert(
            "critical",
            "Database schema behind: every write is refused",
            "Effect admission cannot reserve writes because the database schema is "
            f"older than this release ({missing or 'missing column or table'}). "
            "No write tool is dispatched until an operator runs `genus migrate`.",
            alert_id=_SCHEMA_BEHIND_ALERT_ID,
            kind="schema_behind",
        )
    except Exception:
        logger.warning("Schema-behind alert failed", exc_info=True)
    if not delivered:
        _rearm_after_failed_page()


def _unknown(identifier: Any, message: str) -> dict[str, Any]:
    return {
        "error": message,
        "outcome_unknown": True,
        "retryable": False,
        "effect_id": str(identifier),
    }


def effect_run_id(ctx: ToolContext) -> str | None:
    """The same dispatch identity for admission and native write receipts.

    The engine names the trigger of the step it runs. A handler that reaches a
    second tool through the registry passes the job's identity and may leave
    the trigger out; its call is recorded under the same workflow request. A
    trigger that says something else, or any other identity, is not the job's.
    """
    if ctx.run_id:
        return ctx.run_id
    context = active_context.get()
    if (
        context is not None
        and context.tenant_id == ctx.tenant_id
        and ctx.agent_id
        and scheduled_workflow_call.get()
        == (context.tenant_id, context.principal_id, context.request_id, ctx.agent_id)
        and ctx.user_id == context.principal_id
        and ctx.trigger_type in ("workflow", "")
    ):
        return context.request_id
    return None


async def invoke(
    name: str,
    args: dict[str, Any],
    ctx: ToolContext,
    dispatch: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    # The event vouches for the step's own call only. What its handler calls in
    # turn has arguments of the handler's making, so the event is taken down here.
    step_tool, event = scheduled_workflow_event.get() or ("", None)
    token = scheduled_workflow_event.set(None)
    try:
        return await _invoke(name, args, ctx, dispatch, event if name == step_tool else None)
    finally:
        scheduled_workflow_event.reset(token)


async def _invoke(
    name: str,
    args: dict[str, Any],
    ctx: ToolContext,
    dispatch: Callable[[], Awaitable[dict[str, Any]]],
    event: tuple[str, str] | None,
) -> dict[str, Any]:
    context = active_context.get()
    from robothor.engine.runtime.resume_effects import ResumeReconciliationError

    if context is None or _bypass(name, args, ctx):
        return await dispatch()
    if context.tenant_id != ctx.tenant_id or not ctx.agent_id:
        return {
            "error": "Trusted runtime identity is required for effect admission",
            "retryable": False,
        }
    scheduled = not ctx.run_id
    if scheduled:
        scheduled_id = effect_run_id(ctx)
        if not scheduled_id:
            return {
                "error": "Trusted runtime identity is required for effect admission",
                "retryable": False,
            }
        # These native queue workers claim and resume individual tasks.
        # The same stage or poll on the next tick can refer to different work.
        if name in {"pr_review_work", "pr_review_intake", "sales_process_queue"}:
            return await dispatch()
        ctx = replace(ctx, run_id=scheduled_id)
    # Native admission resolves delegated/restored identity after the outer runtime
    # context is constructed. Use the executor's authenticated business principal.
    context = replace(context, principal_id=ctx.user_id or context.principal_id)
    from robothor.engine.tools.dispatch import builtin_handlers
    from robothor.engine.tools.read_only import declared_read_only_tools

    # Core reads already bypassed above. Extensions cannot own or reclassify a
    # core write, so avoid rediscovering plugins for those authoritative names.
    if name not in builtin_handlers() and name in await asyncio.to_thread(declared_read_only_tools):
        return await dispatch()
    try:
        # Wait only for another live interval of this workflow. The
        # registry deadline still bounds the call. Admission must recheck
        # after the wait: a live write can become uncertain as it finishes.
        delay = 0.1
        while True:
            try:
                record = await _reserve(context, name, args, ctx, event)
                break
            except effects.EffectPendingError as exc:
                if (
                    scheduled
                    and exc.same_action
                    and exc.record.get("state") in {"prepared", "dispatching"}
                    and exc.record.get("request_id") != context.request_id
                ):
                    await asyncio.sleep(delay)
                    delay = min(2.0, delay * 2)
                    continue
                _audit_held(name, args, ctx, exc)
                return _refused(exc)
    except ResumeReconciliationError as exc:
        return {"error": str(exc), "not_sent": True, "retryable": False}
    except Exception as exc:
        missing = _schema_behind(exc)
        if missing is not None:
            logger.error("Database schema is behind this release; dispatch refused", exc_info=True)
            _page_schema_behind(missing)
            return {
                "error": (
                    "Could not record action admission; no action was dispatched. "
                    "The database schema is behind this release: an operator must "
                    "run `genus migrate`"
                ),
                "retryable": False,
            }
        logger.warning("Effect admission unavailable; dispatch refused", exc_info=True)
        return {
            "error": "Could not record action admission; no action was dispatched",
            "retryable": False,
        }
    if record["state"] in ("confirmed", "finished"):
        from robothor.engine.tools.cross_tenant import audit_answered

        audit_answered(name, args, ctx, "replay")
    if record["state"] == "confirmed":
        if name == "create_task":
            from robothor.engine.runtime.task_report import publish

            await publish(context, record["id"], args, ctx, replayed=True)
        return {**record["resolution"]["result"], "effect_id": str(record["id"]), "recovered": True}
    if record["state"] == "finished":
        return {
            **record["resolution"]["result"],
            "effect_id": str(record["id"]),
            "recovered": True,
            "verification": "reported",
        }
    result = await _dispatch_reserved(context, record, name, args, ctx, dispatch)
    if name == "create_task":
        from robothor.engine.runtime.task_report import publish

        await publish(context, record["id"], args, ctx)
    return result


def _begin_outcome(
    context: ExecutionContext,
    run_id: str,
    agent_id: str,
    name: str,
    args: dict[str, Any],
    event: tuple[str, str] | None = None,
) -> dict[str, Any] | effects.EffectPendingError:
    from robothor.engine.runtime.effect_tools import is_standing_pass

    scheduled = scheduled_workflow_call.get() == (
        context.tenant_id,
        context.principal_id,
        context.request_id,
        agent_id,
    )
    try:
        if scheduled and is_standing_pass(name, args):
            return effects.begin(context, run_id, agent_id, name, args, standing_pass=True)
        if scheduled and event:
            return effects.begin(context, run_id, agent_id, name, args, event=event)
        return effects.begin(context, run_id, agent_id, name, args)
    except effects.EffectPendingError as exc:
        return exc


async def _reserve(
    context: ExecutionContext,
    name: str,
    args: dict[str, Any],
    ctx: ToolContext,
    event: tuple[str, str] | None = None,
) -> dict[str, Any]:
    from robothor.engine.task_registry import get_task_registry

    registry = get_task_registry()
    pending = registry.spawn(
        asyncio.to_thread(_begin_outcome, context, ctx.run_id, ctx.agent_id, name, args, event),
        name="effect-admission",
    )
    try:
        # The task registry hands back an untyped task, so state what
        # `_begin_outcome` actually returns rather than let Any leak out.
        result: dict[str, Any] | effects.EffectPendingError = await asyncio.shield(pending)
        if isinstance(result, effects.EffectPendingError):
            raise result
        return result
    except asyncio.CancelledError:
        registry.spawn(
            _withdraw_pending(pending, context, ctx.run_id), name="effect-admission-cleanup"
        )
        raise


async def _withdraw_pending(
    pending: Awaitable[dict[str, Any] | effects.EffectPendingError],
    context: ExecutionContext,
    run_id: str,
) -> None:
    record = await pending
    if isinstance(record, effects.EffectPendingError):
        return
    if record["state"] == "prepared":
        await asyncio.to_thread(effects.finish, context, record["id"], run_id, uncertain=False)


async def _dispatch_reserved(
    context: ExecutionContext,
    record: dict[str, Any],
    name: str,
    args: dict[str, Any],
    ctx: ToolContext,
    dispatch: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    from robothor.engine.tools.dispatch import _runtime_denial

    started = False
    try:
        # Reservation may wait. Recheck stop (afresh), lease and deadline before dispatch.
        denial = await _runtime_denial(name, args, ctx, fresh_stop=True)
        if denial:
            await asyncio.to_thread(
                effects.finish, context, record["id"], ctx.run_id, uncertain=False
            )
            return denial
        if not await asyncio.to_thread(effects.mark_dispatched, context, record["id"], ctx.run_id):
            return {
                "error": "Effect admission was withdrawn; no action was dispatched",
                "retryable": False,
            }
        started = True
        token = effects.active_effect.set(record)
        try:
            result = await dispatch()
        finally:
            effects.active_effect.reset(token)
    except BaseException:
        # Before invoking the handler we can prove no effect was dispatched.
        # Afterwards cancellation does not prove the provider cancelled its work.
        try:
            await asyncio.shield(
                asyncio.to_thread(
                    effects.finish, context, record["id"], ctx.run_id, uncertain=started
                )
            )
        except Exception:
            logger.warning("Interrupted effect record requires recovery", exc_info=True)
        raise
    uncertain = isinstance(result, dict) and (
        result.get("outcome_unknown") is True or result.get("tool_crashed") is True
    )
    verify_success = (
        record.get("_native_readback") is True
        and isinstance(result, dict)
        and not result.get("error")
    )
    try:
        from robothor.engine.runtime import effect_results

        # A scheduled poll or retry needs a fresh handler result. Keep the
        # intent and terminal state, including the fence on an unknown write.
        revisit = name in {"exec", "browser"} and scheduled_workflow_call.get() == (
            context.tenant_id,
            context.principal_id,
            context.request_id,
            ctx.agent_id,
        )
        if (
            not uncertain
            and not verify_success
            and not revisit
            and effect_results.cacheable(result, name)
        ):
            recorded = await asyncio.to_thread(
                effect_results.record, context, record["id"], ctx.run_id, result
            )
        elif not uncertain and effect_results.not_applied(result):
            # The tool proved nothing was written: keep that as the receipt.
            recorded = await asyncio.to_thread(
                effect_results.record,
                context,
                record["id"],
                ctx.run_id,
                result,
                state="not_applied",
            )
        else:
            recorded = await asyncio.to_thread(
                effects.finish,
                context,
                record["id"],
                ctx.run_id,
                uncertain=uncertain or verify_success,
            )
        if not recorded:
            return _unknown(
                record["id"],
                "Action ownership changed; its recorded outcome requires reconciliation",
            )
    except Exception:
        logger.warning("Effect result persistence failed", exc_info=True)
        return _unknown(
            record["id"], "The action was dispatched, but its outcome could not be recorded"
        )
    if uncertain or verify_success:
        from robothor.engine.runtime import effect_tools

        recovered = (
            await asyncio.to_thread(effect_tools.recover, context, record["id"])
            if effect_tools.has_verifier(name)
            else None
        )
        if recovered is not None:
            if verify_success and not uncertain:
                # First-call acknowledgement plus host readback is verification,
                # not recovery of an interrupted or previously recorded action.
                return {**result, **recovered, "recovered": False}
            return {**result, **recovered} if verify_success else recovered
        return {
            **result,
            **_unknown(record["id"], result.get("error") or "Action outcome is unknown"),
        }
    return result
