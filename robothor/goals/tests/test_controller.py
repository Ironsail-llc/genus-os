from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from robothor.engine.models import AgentRun, RunStatus
from robothor.goals import store
from robothor.goals.controller import GoalController
from robothor.goals.model import CreateGoal, GoalUpdate
from robothor.goals.runtime import attach_run, binding, budget_hit, stop_at_budget
from robothor.goals.tests.test_store import db, private_database  # noqa: F401


@pytest.mark.asyncio
async def test_actual_controller_continues_then_verifies_completion(db):  # noqa: F811
    g = store.create(
        db,
        CreateGoal(objective="Deliver report", success_criteria=["Delivered"], human_review=True),
        "operator",
    )
    prompts = []

    async def execute(**kwargs):
        prompts.append(kwargs["message"])
        run = AgentRun(
            id=str(uuid4()),
            agent_id="main",
            tenant_id=db,
            trigger_detail=kwargs["trigger_detail"],
            status=RunStatus.COMPLETED,
            input_tokens=5,
            output_tokens=3,
            output_text="Progress saved",
        )
        attach_run(run)
        current = store.control(db, g["id"])
        if len(prompts) == 1:
            store.update(
                db,
                g["id"],
                GoalUpdate(
                    action="progress",
                    version=current["version"],
                    note="Draft saved",
                    next_action="Deliver it",
                ),
                "main",
            )
        else:
            current = store.update(
                db,
                g["id"],
                GoalUpdate(
                    action="evidence",
                    version=current["version"],
                    criterion=0,
                    reference="receipt:report",
                    satisfied=True,
                    note="Checked receipt",
                ),
                "main",
            )
            store.update(
                db,
                g["id"],
                GoalUpdate(action="complete", version=current["version"], note="Delivered"),
                "main",
            )
        return run

    controller = GoalController(
        SimpleNamespace(execute=execute), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    with (
        patch("robothor.engine.config.load_agent_config_or_broken", return_value=SimpleNamespace()),
        patch("robothor.goals.events.capture"),
        # Continuation, not pacing, is what this test is about.
        patch("robothor.goals.controller.MIN_RUN_INTERVAL_SECONDS", 0),
    ):
        await controller.tick()
        await controller.tick()
    result = store.get(db, g["id"])
    assert result["status"] == "review" and result["tokens_used"] == 16
    store.update(
        db,
        g["id"],
        GoalUpdate(action="approve", version=result["version"]),
        "operator",
        operator=True,
    )
    assert store.get(db, g["id"])["status"] == "complete"
    assert len(prompts) == 2 and "Draft saved" in prompts[1]
    assert binding.get() is None


@pytest.mark.asyncio
async def test_waiting_and_disabled_goals_do_not_call_runner(db):  # noqa: F811
    g = store.create(
        db,
        CreateGoal(
            objective="Wait for response", success_criteria=["Response received"], kind="long"
        ),
        "operator",
    )
    store.update(
        db, g["id"], GoalUpdate(action="wait", version=g["version"], note="Check tomorrow"), "main"
    )
    runner = SimpleNamespace(execute=AsyncMock())
    controller = GoalController(runner, SimpleNamespace(tenant_id=db, manifest_dir="unused"))
    with patch("robothor.goals.events.capture"):
        await controller.tick()
        store.set_enabled(db, False, "operator")
        await controller.tick()
    runner.execute.assert_not_called()


@pytest.mark.asyncio
async def test_explicit_monetary_budget_stops_across_spawned_runs(db):  # noqa: F811
    g = store.create(
        db,
        CreateGoal(objective="Deliver report", success_criteria=["Delivered"], cost_budget_usd=1.0),
        "operator",
    )

    async def execute(**kwargs):
        run = AgentRun(
            agent_id="main",
            tenant_id=db,
            trigger_detail=kwargs["trigger_detail"],
            input_tokens=3000,
            output_tokens=2000,
            total_cost_usd=0.6,
            status=RunStatus.COMPLETED,
        )
        attach_run(run)
        child = AgentRun(
            agent_id="worker",
            tenant_id=db,
            input_tokens=4000,
            output_tokens=2000,
            total_cost_usd=0.5,
        )
        attach_run(child)
        assert budget_hit()
        session = SimpleNamespace(run=run, record_error=lambda note: None)
        assert stop_at_budget(session)
        return run

    controller = GoalController(
        SimpleNamespace(execute=execute), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    with (
        patch("robothor.engine.config.load_agent_config_or_broken", return_value=SimpleNamespace()),
        patch("robothor.goals.events.capture"),
    ):
        await controller.tick()
    result = store.get(db, g["id"])
    assert result["status"] == "blocked"
    assert result["tokens_used"] == 11000
    assert result["cost_usd"] == pytest.approx(1.1)


@pytest.mark.asyncio
async def test_missing_progress_stops_after_three_runs(db):  # noqa: F811
    g = store.create(
        db, CreateGoal(objective="Deliver report", success_criteria=["Delivered"]), "operator"
    )
    runner = SimpleNamespace(execute=AsyncMock(return_value=AgentRun(status=RunStatus.COMPLETED)))
    controller = GoalController(runner, SimpleNamespace(tenant_id=db, manifest_dir="unused"))
    with (
        patch("robothor.engine.config.load_agent_config_or_broken", return_value=SimpleNamespace()),
        patch("robothor.goals.events.capture"),
        patch("robothor.goals.controller.MIN_RUN_INTERVAL_SECONDS", 0),
    ):
        for _ in range(4):
            await controller.tick()
    assert runner.execute.call_count == 3
    assert store.get(db, g["id"])["status"] == "blocked"


@pytest.mark.asyncio
async def test_optional_max_attempts_stops_a_goal_that_records_progress_every_run(db):  # noqa: F811
    """When an operator explicitly sets max_attempts, the goal stops at that ceiling."""
    g = store.create(
        db,
        CreateGoal(objective="Deliver report", success_criteria=["Delivered"], max_attempts=3),
        "operator",
    )
    runs = 0

    async def execute(**kwargs):
        nonlocal runs
        runs += 1
        current = store.control(db, g["id"])
        store.update(
            db,
            g["id"],
            GoalUpdate(
                action="progress",
                version=current["version"],
                note=f"Draft revision {runs}",
                next_action="Keep going",
            ),
            "main",
        )
        run = AgentRun(
            id=str(uuid4()),
            agent_id="main",
            tenant_id=db,
            trigger_detail=kwargs["trigger_detail"],
            status=RunStatus.COMPLETED,
            input_tokens=1,
            output_tokens=1,
        )
        attach_run(run)
        return run

    controller = GoalController(
        SimpleNamespace(execute=execute), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    with (
        patch("robothor.engine.config.load_agent_config_or_broken", return_value=SimpleNamespace()),
        patch("robothor.goals.events.capture"),
        patch("robothor.goals.controller.MIN_RUN_INTERVAL_SECONDS", 0),
    ):
        for _ in range(4):
            await controller.tick()
    result = store.get(db, g["id"])
    assert result["status"] == "blocked"
    assert "attempt" in result["blocker"], result["blocker"]
    assert runs == 3


@pytest.mark.asyncio
async def test_one_ready_goal_cannot_occupy_the_loop(db):  # noqa: F811
    """``tick`` used to drain while a goal stayed ready, so ``serve``'s sleep
    was never reached. One tick is now one run."""
    store.create(
        db, CreateGoal(objective="Deliver report", success_criteria=["Delivered"]), "operator"
    )
    runner = SimpleNamespace(execute=AsyncMock(return_value=AgentRun(status=RunStatus.COMPLETED)))
    controller = GoalController(runner, SimpleNamespace(tenant_id=db, manifest_dir="unused"))
    with (
        patch("robothor.engine.config.load_agent_config_or_broken", return_value=SimpleNamespace()),
        patch("robothor.goals.events.capture"),
    ):
        await controller.tick()
        await controller.tick()
    assert runner.execute.call_count == 1


@pytest.mark.asyncio
async def test_unbounded_and_local_zero_cost_goals_have_no_token_cap_or_usd_conversion(db):  # noqa: F811
    """Goals without cost_budget_usd run unbounded; local $0.00 models never trip USD budgets."""
    store.create(
        db, CreateGoal(objective="Deliver report", success_criteria=["Delivered"]), "operator"
    )
    seen = []

    async def execute(**kwargs):
        current = binding.get()
        seen.append(current.cost_remaining_usd)
        run = AgentRun(
            agent_id="main",
            tenant_id=db,
            trigger_detail=kwargs["trigger_detail"],
            input_tokens=5_000_000,
            output_tokens=1_000_000,
            total_cost_usd=0.0,
            status=RunStatus.COMPLETED,
        )
        attach_run(run)
        assert not budget_hit()
        return run

    controller = GoalController(
        SimpleNamespace(execute=execute), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    with (
        patch(
            "robothor.engine.config.load_agent_config_or_broken",
            return_value=SimpleNamespace(model_primary="local/free-model"),
        ),
        patch("robothor.goals.events.capture"),
    ):
        await controller.tick()
    assert seen == [None], seen


@pytest.mark.asyncio
async def test_serve_backs_off_while_pursuit_is_disabled(db):  # noqa: F811
    """A switched-off feature was opening ~86,400 connections a day to read a
    flag that changes a handful of times in a tenant's life."""
    import asyncio

    from robothor.goals.controller import DISABLED_POLL_SECONDS

    controller = GoalController(
        SimpleNamespace(execute=AsyncMock()), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    slept: list[float] = []

    async def sleep(seconds):
        slept.append(seconds)
        raise asyncio.CancelledError

    for enabled, expected in ((False, DISABLED_POLL_SECONDS), (True, 1)):
        slept.clear()
        store.set_enabled(db, enabled, "operator")
        with (
            patch("robothor.goals.controller.asyncio.sleep", sleep),
            patch("robothor.goals.events.capture"),
            pytest.raises(asyncio.CancelledError),
        ):
            await controller.serve()
        assert slept == [expected]


@pytest.mark.asyncio
async def test_controller_failure_stops_runner_before_releasing_lease(db):  # noqa: F811
    import asyncio

    g = store.create(
        db, CreateGoal(objective="Deliver report", success_criteria=["Delivered"]), "operator"
    )
    g, attempt = store.claim(db)
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def execute(**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def wait_for_heartbeat(*args, **kwargs):
        await started.wait()
        return set(), set()

    finish = store.finish

    def finish_after_stop(*args, **kwargs):
        assert stopped.is_set(), "lease released while agent still running"
        return finish(*args, **kwargs)

    controller = GoalController(
        SimpleNamespace(execute=execute), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    with (
        patch("robothor.engine.config.load_agent_config_or_broken", return_value=SimpleNamespace()),
        patch("robothor.goals.controller.asyncio.wait", side_effect=wait_for_heartbeat),
        patch("robothor.goals.store.control", side_effect=RuntimeError("database unavailable")),
        patch("robothor.goals.store.finish", side_effect=finish_after_stop),
    ):
        await controller.execute(g, attempt)
    assert stopped.is_set()


async def _run_child_under_a_nearly_spent_parent(db, spend_usd):  # noqa: F811
    """Run a child with a generous monetary budget under a parent with $1.00 left.

    The child's run spends ``spend_usd`` and stops itself at the budget if
    it reached it, the way the runtime's step hook does.
    """
    parent = store.create(
        db,
        CreateGoal(
            objective="Ship the quarter",
            success_criteria=["Shipped"],
            kind="long",
            cost_budget_usd=1.0,
        ),
        "operator",
    )
    child = store.create(
        db,
        CreateGoal(
            objective="Deliver report",
            success_criteria=["Delivered"],
            cost_budget_usd=100.0,
            parent_goal_id=parent["id"],
        ),
        "operator",
    )
    with store.transaction() as cur:
        cur.execute(
            "UPDATE pursuit_goals SET priority=9 WHERE tenant_id=%s AND id=%s",
            (db, child["id"]),
        )
    claimed, attempt = store.claim(db)
    assert claimed["id"] == child["id"]

    async def execute(**kwargs):
        run = AgentRun(
            agent_id="main",
            tenant_id=db,
            trigger_detail=kwargs["trigger_detail"],
            input_tokens=1000,
            output_tokens=500,
            total_cost_usd=spend_usd,
            status=RunStatus.COMPLETED,
        )
        attach_run(run)
        if not stop_at_budget(SimpleNamespace(run=run, record_error=lambda note: None)):
            # Stopped for a reason of its own -- an agent's smaller per-run
            # budget, say -- not by the goal ceiling.
            run.budget_exhausted = True
        return run

    controller = GoalController(
        SimpleNamespace(execute=execute), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    with (
        patch("robothor.engine.config.load_agent_config_or_broken", return_value=SimpleNamespace()),
        patch("robothor.goals.events.capture"),
    ):
        await controller.execute(claimed, attempt)
    return parent, store.get(db, child["id"])


@pytest.mark.asyncio
async def test_a_child_exhausted_mid_run_by_its_parent_names_the_parent(db):  # noqa: F811
    parent, child = await _run_child_under_a_nearly_spent_parent(db, spend_usd=1.1)
    assert child["status"] == "blocked"
    assert f"bound by parent goal {parent['id']}" in child["blocker"]


@pytest.mark.asyncio
async def test_a_child_stopped_short_of_the_parent_ceiling_does_not_blame_it(db):  # noqa: F811
    _, child = await _run_child_under_a_nearly_spent_parent(db, spend_usd=0.3)
    assert child["status"] == "blocked"
    assert child["blocker"] == "execution budget exhausted"


async def _child_under_parent(db, parent_cost_budget):  # noqa: F811
    """Claim a child goal with an ample ceiling under a parent with ``parent_cost_budget``."""
    parent = store.create(
        db,
        CreateGoal(
            objective="Ship the quarter",
            success_criteria=["Shipped"],
            kind="long",
            cost_budget_usd=parent_cost_budget,
        ),
        "operator",
    )
    child = store.create(
        db,
        CreateGoal(
            objective="Deliver report",
            success_criteria=["Delivered"],
            cost_budget_usd=100.0,
            parent_goal_id=parent["id"],
        ),
        "operator",
    )
    with store.transaction() as cur:
        cur.execute(
            "UPDATE pursuit_goals SET priority=9 WHERE tenant_id=%s AND id=%s",
            (db, child["id"]),
        )
    claimed, attempt = store.claim(db)
    assert claimed["id"] == child["id"]
    return parent, claimed, attempt


async def _execute_goal(db, claimed, attempt, execute):  # noqa: F811
    controller = GoalController(
        SimpleNamespace(execute=execute), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    with (
        patch("robothor.engine.config.load_agent_config_or_broken", return_value=SimpleNamespace()),
        patch("robothor.goals.events.capture"),
    ):
        await controller.execute(claimed, attempt)
    return store.get(db, claimed["id"])


def _session(db, agent_id, trigger_detail=None):  # noqa: F811
    from robothor.engine.session import AgentSession

    session = AgentSession(agent_id, trigger_detail=trigger_detail, tenant_id=db)
    attach_run(session.run)
    return session


_REQUEST = {"messages": [{"role": "user", "content": "Draft the report"}], "max_tokens": 8192}


@pytest.mark.asyncio
async def test_a_parent_already_exhausted_blocks_child_and_names_the_parent(db):  # noqa: F811
    """When the parent has already spent its USD budget, the child is blocked naming the parent."""
    parent, claimed, attempt = await _child_under_parent(db, 1.0)
    with store.transaction() as cur:
        p = store.locked(cur, db, parent["id"])
        p["cost_usd"] = 1.0
        store.save(cur, db, p)

    provider = AsyncMock()
    result = await _execute_goal(db, claimed, attempt, provider)
    provider.assert_not_called()
    assert result["status"] == "blocked"
    assert f"bound by parent goal {parent['id']}" in result["blocker"]


@pytest.mark.asyncio
async def test_goal_completion_allows_multimodal_provider_tools_and_unclipped_max_tokens(db):  # noqa: F811
    """goal_completion must NOT clip max_tokens or refuse images/provider-side tools."""
    from robothor.engine.runtime.provider_budget import goal_completion

    _, claimed, attempt = await _child_under_parent(db, 10.0)
    multimodal_request = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Inspect this"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
                ],
            }
        ],
        "tools": [{"type": "web_search_preview"}],
        "max_tokens": 16384,
    }
    captured_kwargs = {}

    async def provider(**kwargs):
        captured_kwargs.update(kwargs)
        return {"usage": {"total_tokens": 500, "cost": 0.0}}

    async def execute(**kwargs):
        session = _session(db, "main", kwargs["trigger_detail"])
        await goal_completion(provider, multimodal_request, binding.get().monetary_budget)
        session.run.status = RunStatus.COMPLETED
        return session.run

    result = await _execute_goal(db, claimed, attempt, execute)
    assert result["status"] != "blocked", result["blocker"]
    assert captured_kwargs["max_tokens"] == 16384
    assert captured_kwargs["tools"] == [{"type": "web_search_preview"}]


@pytest.mark.asyncio
async def test_goal_completion_blocks_only_after_actual_usd_spend_reaches_ceiling(db):  # noqa: F811
    """Actual USD spend is enforced; a second call after hitting cost_budget_usd is refused."""
    from robothor.engine.request_budget import RequestBudgetError
    from robothor.engine.runtime.failure import failed_or_stopped
    from robothor.engine.runtime.provider_budget import goal_completion

    parent, claimed, attempt = await _child_under_parent(db, 1.0)
    calls = 0

    async def provider(**kwargs):
        nonlocal calls
        calls += 1
        return {"usage": {"total_tokens": 1000, "cost": 1.05}}

    async def execute(**kwargs):
        session = _session(db, "main", kwargs["trigger_detail"])
        budget = binding.get().monetary_budget
        # First call succeeds and spends $1.05 (no pre-request refusal!).
        await goal_completion(provider, _REQUEST, budget)
        session.run.total_cost_usd += 1.05
        # Second call sees actual spend >= $1.00 and refuses.
        try:
            await goal_completion(provider, _REQUEST, budget)
        except RequestBudgetError as exc:
            return failed_or_stopped(session, exc, None)
        return session.run

    result = await _execute_goal(db, claimed, attempt, execute)
    assert calls == 1
    assert result["status"] == "blocked"
    assert f"bound by parent goal {parent['id']}" in result["blocker"]


@pytest.mark.asyncio
async def test_graceful_cancel_does_not_increment_failures_or_require_recovery(db):  # noqa: F811
    """Daemon shutdown / operator cancel leaves failures=0 and recovery_required=False on zero-write run."""
    import asyncio

    g = store.create(
        db, CreateGoal(objective="Deliver report", success_criteria=["Delivered"]), "operator"
    )
    claimed, attempt = store.claim(db)
    started = asyncio.Event()

    async def slow_execute(**kwargs):
        started.set()
        await asyncio.Event().wait()

    controller = GoalController(
        SimpleNamespace(execute=slow_execute), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    with patch(
        "robothor.engine.config.load_agent_config_or_broken", return_value=SimpleNamespace()
    ):
        task = asyncio.create_task(controller.execute(claimed, attempt))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    after = store.get(db, g["id"])
    assert after["status"] == "queued"
    assert after["failures"] == 0
    assert after.get("no_progress_runs", 0) == 0
    assert after["recovery_required"] is False


@pytest.mark.asyncio
async def test_heartbeat_interval_defaults_to_five_seconds_and_is_used(db):  # noqa: F811
    import asyncio

    import robothor.goals.controller as controller_mod

    assert getattr(controller_mod, "HEARTBEAT_INTERVAL_SECONDS", None) == 5

    store.create(
        db, CreateGoal(objective="Deliver report", success_criteria=["Delivered"]), "operator"
    )
    claimed, attempt = store.claim(db)
    timeouts: list[float] = []
    real_wait = asyncio.wait

    async def spy_wait(aws, *, timeout=None, **kwargs):
        timeouts.append(timeout)
        return await real_wait(aws, timeout=timeout, **kwargs)

    async def quick_execute(**kwargs):
        return AgentRun(status=RunStatus.COMPLETED)

    controller = GoalController(
        SimpleNamespace(execute=quick_execute), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    with (
        patch("robothor.engine.config.load_agent_config_or_broken", return_value=SimpleNamespace()),
        patch("robothor.goals.controller.asyncio.wait", side_effect=spy_wait),
    ):
        await controller.execute(claimed, attempt)
    assert timeouts == [5]


@pytest.mark.asyncio
async def test_capture_and_prune_still_run_while_paced(db):  # noqa: F811
    import time

    controller = GoalController(
        SimpleNamespace(execute=AsyncMock()), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    controller._last_run = time.monotonic()  # currently paced
    controller._last_capture = 0.0  # capture/prune overdue
    assert controller._paced()

    with (
        patch("robothor.goals.events.capture") as mock_capture,
        patch("robothor.goals.store.prune") as mock_prune,
        patch("robothor.goals.store.claim") as mock_claim,
    ):
        await controller.tick()

    mock_capture.assert_called_once_with(db)
    mock_prune.assert_called_once_with(db)
    mock_claim.assert_not_called()


@pytest.mark.asyncio
async def test_tick_runs_at_most_one_goal_even_when_pacing_is_zero(db):  # noqa: F811
    """Dead while-True loop is removed: one tick claims at most one goal."""
    store.create(
        db, CreateGoal(objective="Deliver report", success_criteria=["Delivered"]), "operator"
    )
    runner = SimpleNamespace(execute=AsyncMock(return_value=AgentRun(status=RunStatus.COMPLETED)))
    controller = GoalController(runner, SimpleNamespace(tenant_id=db, manifest_dir="unused"))
    with (
        patch("robothor.engine.config.load_agent_config_or_broken", return_value=SimpleNamespace()),
        patch("robothor.goals.events.capture"),
        patch("robothor.goals.controller.MIN_RUN_INTERVAL_SECONDS", 0),
    ):
        await controller.tick()
    assert runner.execute.call_count == 1
