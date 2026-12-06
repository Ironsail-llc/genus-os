"""Provider admission and actual USD spend accounting for goal attempts.

Requests pass through unmodified: no pre-request token reservations, no
USD-to-token conversion, no ``max_tokens`` clipping, and no refusal of
multimodal payloads or provider-side tools. When an optional monetary cap
(``cost_budget_usd``) is configured on the goal or its parent, actual reported
USD spend is enforced between requests.
"""

from __future__ import annotations

import asyncio
import math
from typing import Any

from robothor.engine.request_budget import RequestBudgetError


class DurableStopError(RequestBudgetError):
    """A committed operator control denied this provider admission."""


class GoalCeilingRefusalError(RequestBudgetError):
    """The goal's optional monetary budget (USD) has been exhausted."""


def usage_cost_usd(response: Any) -> float | None:
    """Extract actual provider-reported USD cost from a response or stream chunk."""
    usage = (
        response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
    )
    raw = usage.get("cost") if isinstance(usage, dict) else getattr(usage, "cost", None)
    if raw is None:
        hidden = (
            response.get("_hidden_params")
            if isinstance(response, dict)
            else getattr(response, "_hidden_params", None)
        )
        headers = hidden.get("additional_headers") if isinstance(hidden, dict) else None
        if isinstance(headers, dict):
            raw = headers.get("llm_provider-x-litellm-response-cost")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value < 0.0:
        return None
    return value


def _ledger_refusal(exc: ValueError) -> RequestBudgetError:
    """Translate a lease/budget ValueError into RequestBudgetError.

    A bare ``ValueError`` would look like a provider fault to the model-fallback
    loop and trip model breakers. Translating it into ``RequestBudgetError``
    (or ``GoalCeilingRefusalError`` when a monetary ceiling was reached) ends
    admission cleanly without blaming a model.
    """
    message = str(exc)
    if "budget" in message.lower():
        return GoalCeilingRefusalError(message)
    return RequestBudgetError(message)


async def _check_budget_admitted(budget: Any) -> None:
    if budget is None:
        return
    async_check = getattr(budget, "check_admitted_async", None)
    sync_check = getattr(budget, "check_admitted", None)
    try:
        if async_check is not None:
            await async_check()
        elif sync_check is not None:
            sync_check()
    except ValueError as exc:
        raise _ledger_refusal(exc) from exc


async def _record_budget_cost(budget: Any, cost_usd: float | None) -> None:
    if budget is None or cost_usd is None:
        return
    async_record = getattr(budget, "record_cost_async", None)
    sync_record = getattr(budget, "record_cost", None)
    try:
        if async_record is not None:
            await async_record(cost_usd)
        elif sync_record is not None:
            sync_record(cost_usd)
    except ValueError as exc:
        raise _ledger_refusal(exc) from exc


async def goal_completion(call: Any, kwargs: dict[str, Any], budget: Any = None) -> Any:
    """Admit and run a provider request for an active goal without token caps."""
    from robothor.goals.runtime import binding, budget_hit
    from robothor.goals.store import assert_goal_spend_authorized

    await _check_budget_admitted(budget)
    current = binding.get()
    if current is not None:
        if budget_hit():
            raise GoalCeilingRefusalError("Goal monetary budget (USD) exhausted")
        try:
            await asyncio.to_thread(
                assert_goal_spend_authorized,
                current.tenant,
                current.goal_id,
                current.attempt,
            )
        except ValueError as exc:
            raise _ledger_refusal(exc) from exc

    response = await call(**kwargs)
    if kwargs.get("stream"):
        return CostStream(response, budget)
    await _record_budget_cost(budget, usage_cost_usd(response))
    return response


class CostStream:
    """Observe actual reported USD cost on a streaming provider response."""

    def __init__(self, source: Any, budget: Any) -> None:
        self.source = source
        self.budget = budget
        self.iterator = source.__aiter__()
        self.actual_cost_usd: float | None = None
        self.done = False

    def __aiter__(self) -> CostStream:
        return self

    async def __anext__(self) -> Any:
        if self.done:
            raise StopAsyncIteration
        try:
            chunk = await self.iterator.__anext__()
        except StopAsyncIteration:
            self.done = True
            await _record_budget_cost(self.budget, self.actual_cost_usd)
            raise
        except BaseException:
            await self.aclose()
            raise
        cost = usage_cost_usd(chunk)
        if cost is not None:
            self.actual_cost_usd = cost
        return chunk

    async def aclose(self) -> None:
        self.done = True
        close = getattr(self.source, "aclose", None)
        if close:
            await close()


async def assert_provider_authorized() -> None:
    """A committed stop also prevents a later provider attempt or fallback.

    Each attempt reads the stop afresh; the tool calls of the iteration it
    opens reuse that read (``controls.stopped_for_iteration``).
    """
    from robothor.engine.resume_claim import current as resume_claim
    from robothor.engine.resume_claim import require_owned
    from robothor.engine.runtime.activity import current
    from robothor.engine.runtime.controls import stopped_for_iteration
    from robothor.engine.runtime.current import active_context
    from robothor.engine.runtime.deadlines import require_time

    require_time()
    if resume_claim.get() is not None:
        await asyncio.to_thread(require_owned)
    activity = current.get()
    context = active_context.get()
    if activity and activity.sessions:
        session = next(iter(activity.sessions.values()))
        if await asyncio.to_thread(
            stopped_for_iteration, session.run.tenant_id, session.run_id, refresh=True
        ):
            raise DurableStopError("Durable stop denies another provider request")
    elif context is not None:
        if await asyncio.to_thread(stopped_for_iteration, context.tenant_id, "", refresh=True):
            raise DurableStopError("Durable stop denies another provider request")
