from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch

import pytest

from robothor.engine.models import AgentRun, RunStatus
from robothor.engine.runtime import CurrentRuntime, ExecutionContext, RunRequest
from robothor.engine.runtime.budget import MonetaryBudget
from robothor.engine.runtime.contracts import StateEnvelope
from robothor.engine.runtime.current import active_context


def request(**kw):
    return RunRequest(ExecutionContext("tenant", "operator", "request"), "main", "Go", **kw)


async def test_current_preserves_native_arguments_and_does_not_claim_business_success():
    async def execute(*args, **kw):
        assert active_context.get().tenant_id == kw["tenant_id"] == "tenant"
        return AgentRun(status=RunStatus.COMPLETED)

    execute = AsyncMock(side_effect=execute)
    events = AsyncMock()
    result = await CurrentRuntime(execute).run(request(options={"readonly_mode": True}), events)
    assert result.usage.model_calls == 0 and not result.verified
    assert not result.unresolved
    assert execute.call_args.kwargs["readonly_mode"] is True
    assert events.call_args.args[0].phase == "accepted"
    assert active_context.get() is None


async def test_tenant_and_goal_binding_fail_before_execution():
    execute = AsyncMock()
    runtime = CurrentRuntime(execute)
    with pytest.raises(ValueError, match="tenant"):
        await runtime.run(request(options={"tenant_id": "another"}))
    with pytest.raises(ValueError, match="lease"):
        await runtime.run(
            RunRequest(
                ExecutionContext("tenant", "operator", "req", goal_id="g", attempt_id="a"),
                "main",
                "Go",
            )
        )
    execute.assert_not_called()


async def test_incompatible_or_missing_checkpoint_never_reexecutes():
    execute = AsyncMock()
    runtime = CurrentRuntime(execute)
    with pytest.raises(ValueError, match="incompatible"):
        await runtime.run(request(resume_from="old", checkpoint=StateEnvelope(runtime_id="other")))
    with patch("robothor.engine.checkpoint.CheckpointManager.load_latest", return_value=None):
        with pytest.raises(ValueError, match="refusing"):
            await runtime.run(request(resume_from="old", checkpoint=StateEnvelope()))
    execute.assert_not_called()


async def test_delegated_run_preserves_goal_parent_separately_from_run_parent():
    from types import SimpleNamespace

    from robothor.engine.runtime.activity import current
    from robothor.engine.runtime.current import runtime_entrypoint
    from robothor.goals.runtime import Binding, binding

    class Runner:
        config = SimpleNamespace(tenant_id="tenant")

        @runtime_entrypoint
        async def execute(
            self, agent_id, message, tenant_id=None, correlation_id=None, spawn_context=None
        ):
            context = active_context.get()
            assert context.parent_id == "parent-run"
            assert context.parent_goal_id == "parent-goal"
            assert current.get().parent_goal_id == "parent-goal"
            return AgentRun(status=RunStatus.COMPLETED)

    token = binding.set(Binding("tenant", "child-goal", "attempt"))
    try:
        await CurrentRuntime(Runner().execute).run(
            RunRequest(
                ExecutionContext(
                    "tenant",
                    "operator",
                    "request",
                    goal_id="child-goal",
                    attempt_id="attempt",
                    parent_goal_id="parent-goal",
                ),
                "main",
                "Go",
                {"spawn_context": SimpleNamespace(parent_run_id="parent-run")},
            )
        )
    finally:
        binding.reset(token)


def test_concurrent_monetary_budget_records_actual_spend():
    budget = MonetaryBudget(10.0)

    def charge(_i):
        budget.record_cost(0.5)

    with ThreadPoolExecutor(max_workers=20) as workers:
        list(workers.map(charge, range(20)))
    assert budget.spent_usd == pytest.approx(10.0)
    assert budget.exhausted
    with pytest.raises(ValueError, match="monetary budget exhausted"):
        budget.check_admitted()


async def test_goal_provider_enforces_actual_usd_and_never_clips_or_refuses_multimodal(monkeypatch):
    monkeypatch.setattr("robothor.goals.store.assert_goal_spend_authorized", lambda *args: None)
    from robothor.engine.request_budget import RequestBudgetError, bounded_completion
    from robothor.goals.runtime import Binding, binding

    current = Binding("tenant", "goal", "attempt", cost_remaining_usd=1.0)
    token = binding.set(current)
    captured = {}

    async def provider(**kwargs):
        captured.update(kwargs)
        return {"usage": {"total_tokens": 500_000, "cost": 1.0}}

    try:
        await bounded_completion(
            provider,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Hi"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
                    ],
                }
            ],
            tools=[{"type": "web_search_preview"}],
            max_tokens=16384,
        )
        assert captured["max_tokens"] == 16384
        assert current.monetary_budget.spent_usd == pytest.approx(1.0)
        with pytest.raises(RequestBudgetError, match="budget"):
            await bounded_completion(
                provider,
                messages=[{"role": "user", "content": "Next"}],
                max_tokens=16384,
            )
    finally:
        binding.reset(token)


async def test_local_stop_interrupts_inflight_provider_and_cleans_activity():
    import asyncio
    from types import SimpleNamespace

    from robothor.engine.runtime.activity import register, runs, stop_local

    started = asyncio.Event()
    interrupted = []
    run = AgentRun(tenant_id="tenant")

    async def execute(**kwargs):
        register(SimpleNamespace(run=run, run_id=run.id, interrupt=interrupted.append))
        started.set()
        await asyncio.Event().wait()

    work = asyncio.create_task(CurrentRuntime(execute).run(request()))
    await started.wait()
    await asyncio.to_thread(stop_local, "tenant", run.id, "Operator stopped execution")
    with pytest.raises(asyncio.CancelledError):
        await work
    assert interrupted == ["Operator stopped execution"]
    assert runs("tenant") == []


async def test_durable_stop_denies_next_provider_or_fallback(monkeypatch):
    from types import SimpleNamespace

    from robothor.engine.request_budget import RequestBudgetError, bounded_completion
    from robothor.engine.runtime.activity import register

    provider = AsyncMock()
    monkeypatch.setattr("robothor.engine.runtime.controls.stopped", lambda *args: True)

    async def execute(**kwargs):
        run = AgentRun(tenant_id="tenant")
        register(SimpleNamespace(run=run, run_id=run.id))
        with pytest.raises(RequestBudgetError, match="Durable stop"):
            await bounded_completion(provider, messages=[])
        return run

    await CurrentRuntime(execute).run(request())
    provider.assert_not_called()


async def test_uncapped_async_goal_ledger_preserves_provider_output_bound():
    from types import SimpleNamespace

    from robothor.engine.runtime.provider_budget import goal_completion

    ledger = SimpleNamespace(
        check_admitted_async=AsyncMock(),
        record_cost_async=AsyncMock(),
    )
    provider = AsyncMock(return_value={"usage": {"total_tokens": 100, "cost": 0.05}})
    await goal_completion(provider, {"messages": [], "max_tokens": 8192}, ledger)
    assert provider.call_args.kwargs["max_tokens"] == 8192
    ledger.check_admitted_async.assert_awaited_once()
    ledger.record_cost_async.assert_awaited_once_with(0.05)


async def test_goal_lease_refusal_is_an_admission_error_not_a_provider_fault():
    """A ledger that has stopped authorizing spend must not read as a model fault."""
    from types import SimpleNamespace

    from robothor.engine.request_budget import RequestBudgetError
    from robothor.engine.runtime.provider_budget import goal_completion

    refusal = "goal lease no longer authorizes provider spending"
    ledger = SimpleNamespace(
        check_admitted_async=AsyncMock(side_effect=ValueError(refusal)),
        record_cost_async=AsyncMock(),
    )
    provider = AsyncMock(return_value={"usage": {"total_tokens": 100}})
    with pytest.raises(RequestBudgetError, match="goal lease no longer authorizes"):
        await goal_completion(provider, {"messages": [], "max_tokens": 100}, ledger)
    provider.assert_not_awaited()
    ledger.record_cost_async.assert_not_awaited()


async def test_goal_lease_lapsing_at_store_check_is_also_an_admission_error():
    """Store lease verification translates ValueError into RequestBudgetError."""
    from types import SimpleNamespace

    from robothor.engine.request_budget import RequestBudgetError
    from robothor.engine.runtime.provider_budget import goal_completion
    from robothor.goals.runtime import binding

    ledger = SimpleNamespace(
        check_admitted_async=AsyncMock(),
        record_cost_async=AsyncMock(),
    )
    provider = AsyncMock(return_value={"usage": {"total_tokens": 100}})
    token = binding.set(SimpleNamespace(tenant="tenant", goal_id="goal", attempt="attempt"))
    try:
        with patch(
            "robothor.goals.store.assert_goal_spend_authorized",
            side_effect=ValueError("goal lease no longer authorizes provider spending"),
        ):
            with pytest.raises(RequestBudgetError, match="goal lease no longer authorizes"):
                await goal_completion(provider, {"messages": [], "max_tokens": 100}, ledger)
    finally:
        binding.reset(token)
    provider.assert_not_awaited()
