from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from robothor.engine.models import AgentRun, RunStatus
from robothor.goals import store
from robothor.goals.controller import GoalController
from robothor.goals.model import DEFAULT_MAX_ATTEMPTS, CreateGoal, GoalUpdate
from robothor.goals.runtime import attach_run, binding, budget_hit, stop_at_budget
from robothor.goals.tests.test_store import db, private_database  # noqa: F401


@pytest.mark.asyncio
async def test_actual_controller_continues_then_verifies_completion(db):  # noqa: F811
    g = store.create(
        db, CreateGoal(objective="Deliver report", success_criteria=["Delivered"]), "operator"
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
        # Continuation, not pacing, is what this test is about: without the
        # gap the drain loop is the pre-ceiling one.
        patch("robothor.goals.controller.MIN_RUN_INTERVAL_SECONDS", 0),
    ):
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
async def test_explicit_budget_stops_across_spawned_runs(db):  # noqa: F811
    g = store.create(
        db,
        CreateGoal(objective="Deliver report", success_criteria=["Delivered"], token_budget=10),
        "operator",
    )

    async def execute(**kwargs):
        run = AgentRun(
            agent_id="main",
            tenant_id=db,
            trigger_detail=kwargs["trigger_detail"],
            input_tokens=3,
            output_tokens=2,
            status=RunStatus.COMPLETED,
        )
        attach_run(run)
        child = AgentRun(agent_id="worker", tenant_id=db, input_tokens=4, output_tokens=2)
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
    assert result["status"] == "blocked" and result["tokens_used"] == 11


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
        await controller.tick()
    assert runner.execute.call_count == 3
    assert store.get(db, g["id"])["status"] == "blocked"


@pytest.mark.asyncio
async def test_a_goal_that_records_progress_every_run_still_stops(db):  # noqa: F811
    """PURSUIT_INSTRUCTIONS orders a progress note every run, and a differing
    note resets ``no_progress_runs``. Before the ceilings that was the whole
    guard: a probe drove 201 agent runs and 6.4M tokens out of a single tick.
    """
    g = store.create(
        db, CreateGoal(objective="Deliver report", success_criteria=["Delivered"]), "operator"
    )
    runs = 0

    async def execute(**kwargs):
        nonlocal runs
        runs += 1
        assert runs <= 200, "the controller never stopped a goal that reports progress"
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
        await controller.tick()
    result = store.get(db, g["id"])
    assert result["status"] == "blocked"
    assert "attempt" in result["blocker"], result["blocker"]
    assert runs <= DEFAULT_MAX_ATTEMPTS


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
async def test_the_run_budget_is_capped_by_the_money_not_just_the_tokens(db):  # noqa: F811
    """A first run could spend the whole 1M-token budget before anything read
    the $5.00 ceiling — $15 of Opus output, 3x the ceiling, in one run."""
    store.create(
        db, CreateGoal(objective="Deliver report", success_criteria=["Delivered"]), "operator"
    )
    seen = []

    async def execute(**kwargs):
        seen.append(binding.get().token_remaining)
        return AgentRun(status=RunStatus.COMPLETED)

    controller = GoalController(
        SimpleNamespace(execute=execute), SimpleNamespace(tenant_id=db, manifest_dir="unused")
    )
    limits = SimpleNamespace(output_cost_per_token=0.000_015)  # $15/M
    with (
        patch(
            "robothor.engine.config.load_agent_config_or_broken",
            return_value=SimpleNamespace(model_primary="expensive-model"),
        ),
        patch("robothor.engine.model_registry.get_model_limits", return_value=limits),
        patch("robothor.goals.events.capture"),
    ):
        await controller.tick()
    assert seen == [333_333], seen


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


async def _run_child_under_a_nearly_spent_parent(db, spend):  # noqa: F811
    """Run a child with a generous ceiling under a parent with 10 tokens left.

    The child's run spends ``spend`` tokens and stops itself at the budget if
    it reached it, the way the runtime's step hook does.
    """
    parent = store.create(
        db,
        CreateGoal(
            objective="Ship the quarter", success_criteria=["Shipped"], kind="long", token_budget=10
        ),
        "operator",
    )
    child = store.create(
        db,
        CreateGoal(
            objective="Deliver report",
            success_criteria=["Delivered"],
            token_budget=1_000,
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
            input_tokens=spend,
            output_tokens=0,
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
    parent, child = await _run_child_under_a_nearly_spent_parent(db, spend=11)
    assert child["status"] == "blocked"
    assert f"bound by parent goal {parent['id']}" in child["blocker"]


@pytest.mark.asyncio
async def test_a_child_stopped_short_of_the_parent_ceiling_does_not_blame_it(db):  # noqa: F811
    _, child = await _run_child_under_a_nearly_spent_parent(db, spend=3)
    assert child["status"] == "blocked"
    assert child["blocker"] == "execution budget exhausted"


async def _child_under_parent(db, parent_budget):  # noqa: F811
    """Claim a child goal with an ample ceiling under a parent with ``parent_budget``."""
    parent = store.create(
        db,
        CreateGoal(
            objective="Ship the quarter",
            success_criteria=["Shipped"],
            kind="long",
            token_budget=parent_budget,
        ),
        "operator",
    )
    child = store.create(
        db,
        CreateGoal(
            objective="Deliver report",
            success_criteria=["Delivered"],
            token_budget=100_000,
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


_REQUEST = {"messages": [{"role": "user", "content": "Draft the report"}]}


@pytest.mark.asyncio
async def test_a_parent_too_spent_to_admit_one_request_is_named(db):  # noqa: F811
    """The parent has 100 tokens left; one request's framing allowance alone is
    more. Provider admission refuses before reserving anything, so nothing is
    spent -- and the blocker still has to say which goal needs a higher ceiling.
    The refusal ends the coordinator run the way the runner ends it.
    """
    from robothor.engine.request_budget import RequestBudgetError
    from robothor.engine.runtime.failure import failed_or_stopped
    from robothor.engine.runtime.provider_budget import goal_completion

    parent, claimed, attempt = await _child_under_parent(db, 100)
    provider = AsyncMock()

    async def execute(**kwargs):
        session = _session(db, "main", kwargs["trigger_detail"])
        try:
            await goal_completion(provider, _REQUEST, binding.get().provider_budget)
        except RequestBudgetError as exc:
            return failed_or_stopped(session, exc, None)
        return session.run

    result = await _execute_goal(db, claimed, attempt, execute)
    provider.assert_not_called()
    assert result["status"] == "blocked"
    assert f"bound by parent goal {parent['id']}" in result["blocker"]


@pytest.mark.asyncio
async def test_a_swallowed_refusal_does_not_block_a_run_that_carried_on(db):  # noqa: F811
    """An auxiliary call (compaction, the planner) that is refused and caught
    does not stop the run; a run that then ends normally is not budget-blocked.
    """
    from robothor.engine.request_budget import RequestBudgetError
    from robothor.engine.runtime.provider_budget import goal_completion

    _, claimed, attempt = await _child_under_parent(db, 100)

    async def execute(**kwargs):
        session = _session(db, "main", kwargs["trigger_detail"])
        with suppress(RequestBudgetError):
            await goal_completion(AsyncMock(), _REQUEST, binding.get().provider_budget)
        session.run.status = RunStatus.COMPLETED
        return session.run

    result = await _execute_goal(db, claimed, attempt, execute)
    assert result["status"] != "blocked", result["blocker"]


@pytest.mark.asyncio
async def test_a_sibling_refused_while_another_is_in_flight_does_not_block(db):  # noqa: F811
    """Two spawned children share the allowance. The first reserves most of it,
    the second is refused, then the first settles below its reservation and the
    coordinator finishes normally: the sibling's refusal must not block the goal.
    """
    import asyncio

    from robothor.engine.request_budget import RequestBudgetError
    from robothor.engine.runtime.failure import failed_or_stopped
    from robothor.engine.runtime.provider_budget import goal_completion

    _, claimed, attempt = await _child_under_parent(db, 2_000)
    release = asyncio.Event()

    async def in_flight(**kwargs):
        await release.wait()
        return {"usage": {"total_tokens": 600}}

    async def execute(**kwargs):
        coordinator = _session(db, "main", kwargs["trigger_detail"])
        budget = binding.get().provider_budget
        first = _session(db, "worker")
        call = asyncio.create_task(
            goal_completion(in_flight, {**_REQUEST, "max_tokens": 1_000}, budget)
        )
        while budget.charged == 0:
            await asyncio.sleep(0)
        second = _session(db, "worker")
        try:
            await goal_completion(AsyncMock(), _REQUEST, budget)
        except RequestBudgetError as exc:
            failed_or_stopped(second, exc, None)
        assert second.run.status == RunStatus.FAILED
        release.set()
        await call
        first.run.status = RunStatus.COMPLETED
        assert budget.charged == 600
        coordinator.run.status = RunStatus.COMPLETED
        return coordinator.run

    result = await _execute_goal(db, claimed, attempt, execute)
    assert result["status"] != "blocked", result["blocker"]
