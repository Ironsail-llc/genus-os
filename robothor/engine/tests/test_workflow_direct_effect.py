"""Scheduled direct workflow writes use the existing durable effect admission."""

from __future__ import annotations

import asyncio
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import psycopg2
import pytest
from psycopg2.extras import Json

from robothor.engine.models import (
    RunStatus,
    WorkflowRun,
    WorkflowStepDef,
    WorkflowStepResult,
    WorkflowStepType,
)
from robothor.engine.runtime import (
    ExecutionContext,
    effect_dispatch,
    effect_results,
    effect_tools,
    effects,
)
from robothor.engine.runtime.current import active_context
from robothor.engine.runtime.effect_recovery import sweep_terminal
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.workflow import WorkflowEngine

pytestmark = pytest.mark.integration


@pytest.fixture
def effect_db(monkeypatch):
    dsn = os.environ.get("ROBOTHOR_TEST_DB_DSN")
    if not dsn:
        pytest.skip("requires an isolated migrated test database")

    @contextmanager
    def connect(autocommit: bool = False, read_only: bool = False):
        conn = psycopg2.connect(dsn)
        try:
            if autocommit or read_only:
                conn.autocommit = True
                yield conn
            else:
                with conn:
                    yield conn
        finally:
            conn.close()

    monkeypatch.setattr(effects, "get_connection", connect)
    monkeypatch.setattr("robothor.db.connection.get_connection", connect)
    return connect


@pytest.mark.parametrize("option", ["read_only", "autocommit"])
def test_effect_store_uses_the_same_connection_modes_as_the_engine(effect_db, option):
    with effect_db(**{option: True}) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1")
        assert cur.fetchone() == (1,)
        assert conn.autocommit
    with effect_db() as conn:
        assert not conn.autocommit


@pytest.mark.asyncio
async def test_uncertain_direct_write_fences_next_interval_but_not_another_target(
    effect_db, monkeypatch
):
    tool = "synthetic_post_message"
    monkeypatch.setattr(
        effect_tools, "plugin_specs", lambda: {tool: effect_tools.EffectSpec(target=("thread_id",))}
    )
    monkeypatch.setattr("robothor.engine.tools.dispatch.builtin_handlers", lambda: {})
    monkeypatch.setattr(
        "robothor.engine.tools.read_only.declared_read_only_tools", lambda: frozenset()
    )

    async def admitted(*_args, **_kwargs):
        return None

    monkeypatch.setattr("robothor.engine.tools.dispatch._runtime_denial", admitted)
    calls: list[str] = []
    tenant = str(uuid4())
    principal = "service:workflow:synthetic-flow"

    async def execute(name, args, **kwargs):
        assert kwargs["tenant_id"] == tenant
        assert kwargs["user_id"] == principal
        assert kwargs["user_role"] == "service"
        ctx = ToolContext(
            agent_id=kwargs["agent_id"],
            run_id=kwargs.get("run_id", ""),
            tenant_id=tenant,
            user_id=principal,
            user_role="service",
            trigger_type=kwargs["trigger_type"],
        )

        async def write():
            calls.append(args["thread_id"])
            return {"error": "answer lost", "outcome_unknown": True}

        return await effect_dispatch.invoke(name, args, ctx, write)

    engine = WorkflowEngine.__new__(WorkflowEngine)
    engine.config = SimpleNamespace(workspace="/tmp/synthetic")
    engine.runner = SimpleNamespace(registry=SimpleNamespace(execute=execute))
    engine._workflows = {}

    async def interval(thread: str, text: str, *, run_id: str | None = None):
        run = WorkflowRun(
            id=run_id or str(uuid4()),
            workflow_id="synthetic-flow",
            tenant_id=tenant,
            trigger_type="cron",
            user_id=principal,
            user_role="service",
        )
        step = WorkflowStepDef(
            id="post",
            type=WorkflowStepType.TOOL,
            tool_name=tool,
            tool_args={"thread_id": thread, "text": text},
        )
        result = WorkflowStepResult(step_id="post", step_type=WorkflowStepType.TOOL)
        await engine._run_tool_step(step, run, result)
        return result

    first_id = str(uuid4())
    first = await interval("alpha", "one", run_id=first_id)
    assert first.tool_output["outcome_unknown"]
    same_interval = await interval("alpha", "one", run_id=first_id)
    assert same_interval.tool_output["not_sent"] is True
    assert calls == ["alpha"]
    second = await interval("alpha", "two")
    assert second.tool_output["not_sent"] is True
    assert calls == ["alpha"]
    third = await interval("beta", "three")
    assert third.tool_output["outcome_unknown"]
    assert calls == ["alpha", "beta"]
    scope = ExecutionContext(tenant, principal, first_id)
    assert effects.attest(
        scope, first.tool_output["effect_id"], actor="synthetic-operator", note="checked outcome"
    )
    assert effects.read(scope, first.tool_output["effect_id"])["resolution"]["source"] == (
        "reconciled"
    )
    released = await interval("alpha", "four")
    assert released.tool_output["outcome_unknown"]
    assert calls == ["alpha", "beta", "alpha"]
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))
        assert cur.fetchone()[0] == 3
        cur.execute("DELETE FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))


def _running_workflow(effect_db, tenant: str, run_id: str) -> None:
    context = {"steps": {}}
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO workflow_runs(id,tenant_id,workflow_id,trigger_type,status,context) "
            "VALUES (%s,%s,'synthetic-flow','cron','running',%s)",
            (run_id, tenant, Json(context)),
        )


def test_completed_prior_interval_allows_a_new_scheduled_action(effect_db, monkeypatch):
    tool = "synthetic_post_message"
    monkeypatch.setattr(
        effect_tools, "plugin_specs", lambda: {tool: effect_tools.EffectSpec(target=("thread_id",))}
    )
    tenant = str(uuid4())
    principal = "service:workflow:synthetic-flow"
    first_id, later_id = str(uuid4()), str(uuid4())
    first = ExecutionContext(tenant, principal, first_id)
    later = ExecutionContext(tenant, principal, later_id)
    args = {"thread_id": "alpha", "text": "routine update"}
    try:
        initial = effects.begin(first, first_id, "workflow:synthetic-flow", tool, args)
        assert effects.mark_dispatched(first, initial["id"], first_id)
        assert effect_results.record(first, initial["id"], first_id, {"id": "accepted"})
        same = effects.begin(first, first_id, "workflow:synthetic-flow", tool, args)
        assert same["id"] == initial["id"] and same["state"] == "finished"
        next_interval = effects.begin(later, later_id, "workflow:synthetic-flow", tool, args)
        assert next_interval["id"] != initial["id"]
        assert next_interval["state"] == "prepared"
    finally:
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))


@pytest.mark.parametrize(
    "scheduled_role", ["service", "profile-reader", None, " Owner ", "guest", 6]
)
def test_scheduled_approval_resume_keeps_the_workflows_service_principal(effect_db, scheduled_role):
    tenant, run_id = str(uuid4()), str(uuid4())
    _running_workflow(effect_db, tenant, run_id)
    try:
        context = {"_resume_step": "gate"}
        if scheduled_role is not None:
            context["_resume"] = {
                "owner": "first",
                "resumable": True,
                "service_role": scheduled_role,
            }
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE workflow_runs SET status='awaiting_approval', "
                "context=context || %s::jsonb WHERE id=%s",
                (Json(context), run_id),
            )
        engine = WorkflowEngine.__new__(WorkflowEngine)
        engine.config = SimpleNamespace(tenant_id=tenant)
        loaded = engine._load_suspended_run(run_id)
        assert loaded is not None
        run, gate = loaded
        assert gate == "gate"
        assert run.user_id == "service:workflow:synthetic-flow"
        # The original, unmarked suspended row must never acquire a grant.
        assert run.user_role == (
            scheduled_role if scheduled_role in ("service", "profile-reader") else ""
        )
    finally:
        _clean_workflow(effect_db, tenant)


@pytest.mark.asyncio
async def test_wrapped_scheduled_write_inherits_its_inner_effect_admission(effect_db, monkeypatch):
    tool = "synthetic_post_message"
    monkeypatch.setattr(
        effect_tools, "plugin_specs", lambda: {tool: effect_tools.EffectSpec(target=("thread_id",))}
    )
    monkeypatch.setattr("robothor.engine.tools.dispatch.builtin_handlers", lambda: {})
    monkeypatch.setattr(
        "robothor.engine.tools.read_only.declared_read_only_tools", lambda: frozenset()
    )

    async def admitted(*_args, **_kwargs):
        return None

    monkeypatch.setattr("robothor.engine.tools.dispatch._runtime_denial", admitted)
    tenant = str(uuid4())
    principal = "service:workflow:synthetic-flow"
    calls: list[str] = []

    async def execute(name, args, **kwargs):
        assert name == "tool_call"
        ctx = ToolContext(
            agent_id=kwargs["agent_id"],
            run_id=kwargs.get("run_id", ""),
            tenant_id=kwargs["tenant_id"],
            user_id=kwargs["user_id"],
            user_role=kwargs["user_role"],
            trigger_type=kwargs["trigger_type"],
        )

        async def write():
            calls.append(args["arguments"]["thread_id"])
            return {"error": "answer lost", "outcome_unknown": True}

        return await asyncio.create_task(
            effect_dispatch.invoke(args["name"], args["arguments"], ctx, write)
        )

    engine = WorkflowEngine.__new__(WorkflowEngine)
    engine.config = SimpleNamespace(workspace="/tmp/synthetic")
    engine.runner = SimpleNamespace(registry=SimpleNamespace(execute=execute))
    engine._workflows = {}

    async def interval(text: str):
        run = WorkflowRun(
            id=str(uuid4()),
            workflow_id="synthetic-flow",
            tenant_id=tenant,
            trigger_type="cron",
            user_id=principal,
            user_role="service",
        )
        step = WorkflowStepDef(
            id="post",
            type=WorkflowStepType.TOOL,
            tool_name="tool_call",
            tool_args={"name": tool, "arguments": {"thread_id": "alpha", "text": text}},
        )
        result = WorkflowStepResult(step_id="post", step_type=WorkflowStepType.TOOL)
        await engine._run_tool_step(step, run, result)
        return result.tool_output

    try:
        assert (await interval("first"))["outcome_unknown"]
        assert (await interval("second"))["not_sent"] is True
        assert calls == ["alpha"]
    finally:
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["agent_id", "tenant_id", "user_id", "trigger_type", "marker"])
async def test_workflow_effect_identity_requires_the_exact_host_scope(changed):
    tenant, principal, request = str(uuid4()), "service:workflow:synthetic-flow", str(uuid4())
    scope = ExecutionContext(tenant, principal, request)
    kwargs = {
        "agent_id": "workflow:synthetic-flow",
        "tenant_id": tenant,
        "user_id": principal,
        "user_role": "service",
        "trigger_type": "workflow",
    }
    if changed != "marker":
        kwargs[changed] = "wrong"
    calls = []

    async def write():
        calls.append(1)
        return {"ok": True}

    context_token = active_context.set(scope)
    marker_token = effect_dispatch.scheduled_workflow_call.set(
        None if changed == "marker" else (tenant, principal, request, "workflow:synthetic-flow")
    )
    try:
        result = await effect_dispatch.invoke(
            "synthetic_write", {"value": 1}, ToolContext(**kwargs), write
        )
    finally:
        effect_dispatch.scheduled_workflow_call.reset(marker_token)
        active_context.reset(context_token)
    assert result["error"] == "Trusted runtime identity is required for effect admission"
    assert calls == []


@pytest.mark.asyncio
async def test_scheduled_read_keeps_empty_handler_run_and_no_effect_row(effect_db):
    tenant, principal = str(uuid4()), "service:workflow:synthetic-flow"
    seen = []

    async def execute(name, args, **kwargs):
        ctx = ToolContext(
            agent_id=kwargs["agent_id"],
            tenant_id=kwargs["tenant_id"],
            user_id=kwargs["user_id"],
            user_role=kwargs["user_role"],
            trigger_type=kwargs["trigger_type"],
        )
        seen.append(ctx.run_id)

        async def read():
            return {"value": "synthetic"}

        return await effect_dispatch.invoke(name, args, ctx, read)

    engine = WorkflowEngine.__new__(WorkflowEngine)
    engine.config = SimpleNamespace(workspace="/tmp/synthetic")
    engine.runner = SimpleNamespace(registry=SimpleNamespace(execute=execute))
    engine._workflows = {}
    run = WorkflowRun(
        id=str(uuid4()),
        workflow_id="synthetic-flow",
        tenant_id=tenant,
        trigger_type="cron",
        user_id=principal,
        user_role="service",
    )
    step = WorkflowStepDef(
        id="read",
        type=WorkflowStepType.TOOL,
        tool_name="search_memory",
        tool_args={"query": "synthetic"},
    )
    result = WorkflowStepResult(step_id="read", step_type=WorkflowStepType.TOOL)
    await engine._run_tool_step(step, run, result)
    assert result.tool_output == {"value": "synthetic"}
    assert seen == [""]
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))
        assert cur.fetchone()[0] == 0


@pytest.mark.asyncio
async def test_manual_direct_step_keeps_its_existing_context_and_identity():
    seen = []

    async def execute(name, args, **kwargs):
        seen.append((active_context.get(), effect_dispatch.scheduled_workflow_call.get(), kwargs))
        return {"ok": True}

    engine = WorkflowEngine.__new__(WorkflowEngine)
    engine.config = SimpleNamespace(workspace="/tmp/synthetic")
    engine.runner = SimpleNamespace(registry=SimpleNamespace(execute=execute))
    engine._workflows = {}
    run = WorkflowRun(
        workflow_id="synthetic-flow",
        tenant_id=str(uuid4()),
        trigger_type="manual",
        user_id="synthetic-operator",
        user_role="owner",
    )
    step = WorkflowStepDef(id="post", type=WorkflowStepType.TOOL, tool_name="synthetic_write")
    result = WorkflowStepResult(step_id="post", step_type=WorkflowStepType.TOOL)
    await engine._run_tool_step(step, run, result)
    assert result.tool_output == {"ok": True}
    context, marker, kwargs = seen.pop()
    assert context is None and marker is None
    assert kwargs["user_id"] == "synthetic-operator" and kwargs["user_role"] == "owner"
    assert kwargs.get("run_id", "") == ""


def _unsettled(tenant: str, run_id: str):
    scope = ExecutionContext(tenant, "service:workflow:synthetic-flow", run_id)
    prepared = effects.begin(scope, run_id, "workflow:synthetic-flow", "create_note", {"body": "a"})
    dispatching = effects.begin(
        scope, run_id, "workflow:synthetic-flow", "create_note", {"body": "b"}
    )
    assert effects.mark_dispatched(scope, dispatching["id"], run_id)
    return scope, prepared, dispatching


def _clean_workflow(effect_db, tenant: str) -> None:
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))
        cur.execute(
            "DELETE FROM workflow_run_steps WHERE run_id IN "
            "(SELECT id FROM workflow_runs WHERE tenant_id=%s)",
            (tenant,),
        )
        cur.execute("DELETE FROM workflow_runs WHERE tenant_id=%s", (tenant,))


def test_terminal_workflow_settles_unfinished_effects_at_checkpoint(effect_db):
    tenant, run_id = str(uuid4()), str(uuid4())
    _running_workflow(effect_db, tenant, run_id)
    scope, prepared, dispatching = _unsettled(tenant, run_id)
    run = WorkflowRun(
        id=run_id,
        workflow_id="synthetic-flow",
        tenant_id=tenant,
        trigger_type="cron",
        user_id="service:workflow:synthetic-flow",
        user_role="service",
        status=RunStatus.FAILED,
        completed_at=datetime.now(UTC),
        context={"steps": {}},
    )
    try:
        assert WorkflowEngine._persist_run_end(WorkflowEngine.__new__(WorkflowEngine), run)
        assert effects.read(scope, prepared["id"])["state"] == "not_applied"
        assert effects.read(scope, dispatching["id"])["state"] == "uncertain"
    finally:
        _clean_workflow(effect_db, tenant)


def test_terminal_recovery_sweeps_stranded_workflow_effect(effect_db, monkeypatch):
    tenant, run_id = str(uuid4()), str(uuid4())
    _running_workflow(effect_db, tenant, run_id)
    scope, prepared, dispatching = _unsettled(tenant, run_id)
    unrelated_request = effects.begin(
        ExecutionContext(tenant, scope.principal_id, "other-" + run_id),
        run_id,
        "workflow:synthetic-flow",
        "create_note",
        {"body": "other request"},
    )
    monkeypatch.setattr(effect_tools, "sweep", lambda tenant_id: None)
    try:
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute("UPDATE workflow_runs SET status='failed' WHERE id=%s", (run_id,))
        assert sweep_terminal(tenant) >= 2
        assert effects.read(scope, prepared["id"])["state"] == "not_applied"
        assert effects.read(scope, dispatching["id"])["state"] == "uncertain"
        assert effects.read(scope, unrelated_request["id"])["state"] == "prepared"
    finally:
        _clean_workflow(effect_db, tenant)


def _scheduled_tool(engine_config, tenant, handler):
    """Keep the handler's real context at the tool dispatch boundary."""
    from robothor.engine.tools import dispatch

    async def execute(name, args, **kwargs):
        kwargs.pop("timeout")
        ctx = ToolContext(**kwargs)
        assert not ctx.run_id

        async def work():
            if handler is not None:
                return await handler(name, args)
            return await dispatch._dispatch_admitted(name, args, ctx)

        return await effect_dispatch.invoke(name, args, ctx, work)

    engine = WorkflowEngine(
        engine_config, runner=SimpleNamespace(registry=SimpleNamespace(execute=execute))
    )
    run = WorkflowRun(
        id=str(uuid4()),
        tenant_id=tenant,
        workflow_id="synthetic-flow",
        user_id="service:workflow:synthetic-flow",
        user_role="service",
        trigger_type="cron",
        context={"steps": {}},
    )
    return engine, run


@pytest.mark.parametrize("kind", ["task", "note"])
async def test_native_scheduled_write_receives_its_reserved_id(
    effect_db, monkeypatch, engine_config, kind
):
    from robothor.crm import dal

    tenant = str(uuid4())
    monkeypatch.setattr(dal, "get_connection", effect_db)
    engine, run = _scheduled_tool(engine_config, tenant, None)
    table = {"note": "crm_notes", "task": "crm_tasks"}[kind]
    step = WorkflowStepDef(
        id="record",
        type=WorkflowStepType.TOOL,
        tool_name=f"create_{kind}",
        tool_args={"title": "Queue inventory", "body": "Count paper"},
    )
    result = WorkflowStepResult(step_id="record", step_type=WorkflowStepType.TOOL)
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Example')", (tenant,))
    try:
        await engine._run_tool_step(step, run, result)
        assert not result.error_message, result.tool_output
        assert result.tool_output["id"]
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT w.id::text,e.run_id,e.state FROM {table} w "
                "JOIN agent_runtime_effects e ON e.id=w.id AND e.tenant_id=w.tenant_id "
                "WHERE w.tenant_id=%s",
                (tenant,),
            )
            assert cur.fetchall() == [(str(result.tool_output["id"]), run.id, "confirmed")]
    finally:
        with effect_db() as conn, conn.cursor() as cur:
            if kind == "task":
                cur.execute(
                    "DELETE FROM crm_task_history WHERE task_id IN "
                    "(SELECT id FROM crm_tasks WHERE tenant_id=%s)",
                    (tenant,),
                )
            cur.execute(f"DELETE FROM {table} WHERE tenant_id=%s", (tenant,))
            cur.execute("DELETE FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))
            cur.execute("DELETE FROM crm_tenants WHERE id=%s", (tenant,))


@pytest.mark.parametrize("tool", ["exec", "browser"])
async def test_scheduled_step_uses_a_new_result_on_a_deliberate_visit(
    effect_db, engine_config, monkeypatch, tool
):
    from robothor.engine.models import WorkflowDef

    tenant = str(uuid4())
    calls = []

    async def work(name, args):
        calls.append(name)
        return {"stdout": str(len(calls)), "exit_code": int(name == "exec" and len(calls) == 1)}

    engine, run = _scheduled_tool(engine_config, tenant, work)
    monkeypatch.setattr("robothor.engine.workflow._RETRY_BACKOFF_SECONDS", (0, 0))
    monkeypatch.setattr(engine, "_persist_step_start", lambda *a, **kw: True)
    monkeypatch.setattr(engine, "_persist_step", lambda *a, **kw: True)
    step = WorkflowStepDef(
        id="check",
        type=WorkflowStepType.TOOL,
        tool_name=tool,
        tool_args={"command": "check"},
        retry_count=1,
    )
    wf = WorkflowDef(id=run.workflow_id, name="Local check", steps=[step])
    try:
        await engine._execute_steps(run, wf)
        if tool == "browser":
            await engine._execute_steps(run, wf)
        assert calls == [tool, tool]
        assert run.context["steps"]["check"]["tool_output"]["stdout"] == "2"
    finally:
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("pr_review_work", {}),
        ("pr_review_intake", {"poll": True}),
        ("sales_process_queue", {"stage": "scout"}),
    ],
)
async def test_interrupted_queue_worker_leaves_its_next_tick_to_the_queue(
    effect_db, engine_config, tool, args
):
    tenant = str(uuid4())
    calls = []

    async def work(name, args):
        calls.append(name)
        if len(calls) == 1:
            raise asyncio.CancelledError
        return {"handled": 1}

    step = WorkflowStepDef(
        id="review",
        type=WorkflowStepType.TOOL,
        tool_name=tool,
        tool_args=args,
    )

    async def tick():
        engine, run = _scheduled_tool(engine_config, tenant, work)
        result = WorkflowStepResult(step_id="review", step_type=WorkflowStepType.TOOL)
        await engine._run_tool_step(step, run, result)
        return result.tool_output

    try:
        with pytest.raises(asyncio.CancelledError):
            await tick()
        assert await tick() == {"handled": 1}
        assert calls == [tool, tool]
    finally:
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))


@pytest.mark.parametrize("tool", ["exec", "browser"])
async def test_scheduled_polling_tools_still_hold_an_unresolved_dispatch(
    effect_db, engine_config, tool
):
    tenant = str(uuid4())
    calls = []

    async def work(name, args):
        calls.append(name)
        return {"error": "lost reply", "outcome_unknown": True}

    step = WorkflowStepDef(
        id="check", type=WorkflowStepType.TOOL, tool_name=tool, tool_args={"command": "check"}
    )
    try:
        for attempt in range(2):
            engine, run = _scheduled_tool(engine_config, tenant, work)
            result = WorkflowStepResult(step_id="check", step_type=WorkflowStepType.TOOL)
            await engine._run_tool_step(step, run, result)
            if attempt:
                assert result.tool_output["not_sent"] is True
        assert calls == [tool]
    finally:
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))


@pytest.mark.parametrize("unknown", [False, True])
async def test_overlapping_intervals_wait_for_live_write_and_recheck(
    effect_db, engine_config, monkeypatch, unknown
):
    """A different interval can run once the first finishes with a known answer."""
    tenant = str(uuid4())
    entered, settle, conflict = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []
    original = effect_dispatch._reserve

    async def reserve(*a, **kw):
        try:
            return await original(*a, **kw)
        except effects.EffectPendingError:
            conflict.set()
            raise

    async def work(name, args):
        calls.append(name)
        if len(calls) == 1:
            entered.set()
            await settle.wait()
            if unknown:
                return {"error": "lost reply", "outcome_unknown": True}
        return {"id": str(len(calls))}

    monkeypatch.setattr(effect_dispatch, "_reserve", reserve)
    step = WorkflowStepDef(
        id="repeat", type=WorkflowStepType.TOOL, tool_name="exec", tool_args={"command": "check"}
    )

    async def tick():
        engine, run = _scheduled_tool(engine_config, tenant, work)
        result = WorkflowStepResult(step_id="repeat", step_type=WorkflowStepType.TOOL)
        await engine._run_tool_step(step, run, result)
        return result.tool_output

    first = asyncio.create_task(tick())
    second = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        second = asyncio.create_task(tick())
        await asyncio.wait_for(conflict.wait(), 5)
        assert calls == ["exec"]
        assert not second.done()
        settle.set()
        await asyncio.wait_for(first, 5)
        answer = await asyncio.wait_for(second, 5)
        if unknown:
            assert answer["not_sent"] and answer["outcome_unknown"]
            assert calls == ["exec"]
        else:
            assert answer == {"id": "2"}
            assert calls == ["exec", "exec"]
    finally:
        settle.set()
        await asyncio.gather(*(t for t in (first, second) if t), return_exceptions=True)
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))


def _plugin_tool(monkeypatch, tool, spec=None, others=None):
    """One installed plugin, through the loader every reader of it uses."""
    declared = {**({tool: spec} if spec else {}), **(others or {})}
    plugins = SimpleNamespace(tools={tool: None}, effects=declared, fresh_read_actions={})
    monkeypatch.setattr("robothor.plugins.load_plugins", lambda **_kw: plugins)
    for cache in ("_cache", "_undeclared_cache", "_fresh_read_cache"):
        monkeypatch.setattr(effect_tools, cache, None)


async def _tick(engine_config, tenant, tool, args, handler, *, run_id=None):
    engine, run = _scheduled_tool(engine_config, tenant, handler)
    if run_id:
        run.id = run_id
    step = WorkflowStepDef(id="work", type=WorkflowStepType.TOOL, tool_name=tool, tool_args=args)
    result = WorkflowStepResult(step_id="work", step_type=WorkflowStepType.TOOL)
    await engine._run_tool_step(step, run, result)
    return result.tool_output


def _forget(effect_db, tenant):
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))


@pytest.mark.parametrize("args", [{}, {"sweep": True}, {"sweep": True, "limit": 20}])
@pytest.mark.parametrize("cut", ["cancelled", "timeout", "unknown"])
async def test_a_sweep_that_was_cut_short_does_not_hold_the_next_tick(
    effect_db, engine_config, monkeypatch, args, cut
):
    """Every tick of a sweep finds its own work: the next one repeats nothing."""
    _plugin_tool(monkeypatch, "synthetic_sweep")
    tenant, calls = str(uuid4()), []

    async def work(name, args):
        calls.append(name)
        if len(calls) > 1:
            return {"handled": 1}
        if cut == "unknown":
            return {"error": "lost reply", "outcome_unknown": True}
        raise asyncio.CancelledError if cut == "cancelled" else TimeoutError

    try:
        if cut == "unknown":
            assert (await _tick(engine_config, tenant, "synthetic_sweep", args, work))[
                "outcome_unknown"
            ]
        else:
            with pytest.raises((asyncio.CancelledError, TimeoutError)):
                await _tick(engine_config, tenant, "synthetic_sweep", args, work)
        assert await _tick(engine_config, tenant, "synthetic_sweep", args, work) == {"handled": 1}
        assert len(calls) == 2
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT state,resolution->>'source',resolution->>'verified' "
                "FROM agent_runtime_effects WHERE tenant_id=%s ORDER BY created_at",
                (tenant,),
            )
            # The interrupted tick keeps saying that nobody verified it.
            first, second = cur.fetchall()
            assert first == ("finished", "superseded", "false")
            assert second[:2] == ("finished", "tool_response")
    finally:
        _forget(effect_db, tenant)


async def test_a_retry_inside_the_same_run_still_waits_for_the_lost_sweep(
    effect_db, engine_config, monkeypatch
):
    _plugin_tool(monkeypatch, "synthetic_sweep")
    tenant, run_id, calls = str(uuid4()), str(uuid4()), []

    async def work(name, args):
        calls.append(name)
        return {"error": "lost reply", "outcome_unknown": True}

    try:
        for _ in range(2):
            answer = await _tick(
                engine_config, tenant, "synthetic_sweep", {"sweep": True}, work, run_id=run_id
            )
        assert answer["not_sent"] is True
        assert len(calls) == 1
    finally:
        _forget(effect_db, tenant)


@pytest.mark.parametrize(
    ("tool", "args", "spec"),
    [
        ("synthetic_sweep", {"sweep": True, "to": "someone"}, None),
        ("synthetic_sweep", {"record": 41}, None),
        ("synthetic_sweep", {"ids": [41]}, None),
        ("synthetic_sweep", {}, effect_tools.EffectSpec(target=("thread_id",))),
        ("synthetic_sweep", {}, effect_tools.EffectSpec(fence="tool")),
        ("exec", {}, None),
    ],
)
async def test_a_call_that_names_something_or_is_declared_still_holds_the_next_tick(
    effect_db, engine_config, monkeypatch, tool, args, spec
):
    _plugin_tool(monkeypatch, "synthetic_sweep", spec)
    tenant, calls = str(uuid4()), []

    async def work(name, args):
        calls.append(name)
        return {"error": "lost reply", "outcome_unknown": True}

    try:
        await _tick(engine_config, tenant, tool, args, work)
        assert (await _tick(engine_config, tenant, tool, args, work))["not_sent"] is True
        assert len(calls) == 1
    finally:
        _forget(effect_db, tenant)


async def test_an_unreadable_plugin_declaration_keeps_the_fence(monkeypatch):
    def broken(**_kw):
        raise RuntimeError("cannot read plugins")

    _plugin_tool(monkeypatch, "synthetic_sweep")
    assert effect_tools.is_standing_pass("synthetic_sweep", {})
    monkeypatch.setattr(effect_tools, "_undeclared_cache", None)
    monkeypatch.setattr("robothor.plugins.load_plugins", broken)
    assert not effect_tools.is_standing_pass("synthetic_sweep", {})


async def test_a_tool_no_plugin_provides_is_not_a_sweep(monkeypatch):
    """An MCP adapter's tool cannot declare its writes, so it keeps the fence."""
    _plugin_tool(monkeypatch, "synthetic_sweep")
    assert not effect_tools.is_standing_pass("adapter_sync", {})


def _inner(tenant, tool, args, dispatch, **changed):
    """A handler's call of a second tool, as plugins make it: no trigger type."""
    identity = {
        "agent_id": "workflow:synthetic-flow",
        "tenant_id": tenant,
        "user_id": "service:workflow:synthetic-flow",
        "user_role": "service",
        **changed,
    }
    return effect_dispatch.invoke(tool, args, ToolContext(**identity), dispatch)


@pytest.mark.parametrize("wrong", ["agent_id", "tenant_id", "user_id", "trigger_type"])
async def test_a_scheduled_tool_cannot_call_another_tool_as_someone_else(
    effect_db, engine_config, monkeypatch, wrong
):
    _plugin_tool(monkeypatch, "synthetic_sweep")
    tenant, inner = str(uuid4()), []

    async def lookup():
        inner.append(1)
        return {"rows": [1]}

    async def work(name, args):
        return await _inner(tenant, "synthetic_lookup", {"q": "open"}, lookup, **{wrong: "wrong"})

    try:
        answer = await _tick(engine_config, tenant, "synthetic_sweep", {}, work)
        assert answer["error"] == "Trusted runtime identity is required for effect admission"
        assert inner == []
    finally:
        _forget(effect_db, tenant)


async def test_a_scheduled_tool_can_read_through_another_tool(
    effect_db, engine_config, monkeypatch
):
    _plugin_tool(monkeypatch, "synthetic_sweep")
    monkeypatch.setattr(
        "robothor.engine.tools.read_only.declared_read_only_tools",
        lambda: frozenset({"synthetic_lookup"}),
    )
    tenant, reads = str(uuid4()), []

    async def lookup():
        reads.append(1)
        return {"rows": len(reads)}

    async def work(name, args):
        await _inner(tenant, "synthetic_lookup", {"q": "open"}, lookup)
        return await _inner(tenant, "synthetic_lookup", {"q": "open"}, lookup)

    try:
        # Fresh each time, and no record of its own.
        assert await _tick(engine_config, tenant, "synthetic_sweep", {}, work) == {"rows": 2}
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute("SELECT tool_name FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))
            assert cur.fetchall() == [("synthetic_sweep",)]
    finally:
        _forget(effect_db, tenant)


async def test_an_identical_inner_write_runs_once_in_a_tick_and_again_in_the_next(
    effect_db, engine_config, monkeypatch
):
    _plugin_tool(monkeypatch, "synthetic_sweep")
    tenant, writes = str(uuid4()), []

    async def write():
        writes.append(1)
        return {"n": len(writes)}

    async def work(name, args):
        first = await _inner(tenant, "synthetic_write", {"q": "open"}, write)
        second = await _inner(tenant, "synthetic_write", {"q": "open"}, write)
        return {"first": first["n"], "second": second["n"]}

    try:
        tick = [await _tick(engine_config, tenant, "synthetic_sweep", {}, work) for _ in range(2)]
        assert tick == [{"first": 1, "second": 1}, {"first": 2, "second": 2}]
    finally:
        _forget(effect_db, tenant)


async def test_the_next_sweep_never_repeats_a_send_the_lost_one_may_have_made(
    effect_db, engine_config, monkeypatch
):
    """The sweep goes on; the message whose answer was lost stays held."""
    _plugin_tool(
        monkeypatch,
        "synthetic_sweep",
        others={"synthetic_send": effect_tools.EffectSpec(target=("to",))},
    )
    tenant, sent, ids, answers = str(uuid4()), [], [], []

    async def work(name, args):
        outer = effects.active_effect.get()["id"]
        people = ["ada"] if not answers else ["ada", "bo"]
        for person in people:

            async def send(person=person):
                sent.append(person)
                ids.append(effects.active_effect.get()["id"])
                if person == "ada":
                    raise asyncio.CancelledError
                return {"id": person}

            answers.append(None)
            answers[-1] = await _inner(tenant, "synthetic_send", {"to": person}, send)
        assert outer not in ids
        assert effects.active_effect.get()["id"] == outer
        return {"handled": len(people)}

    try:
        with pytest.raises(asyncio.CancelledError):
            await _tick(engine_config, tenant, "synthetic_sweep", {}, work)
        assert await _tick(engine_config, tenant, "synthetic_sweep", {}, work) == {"handled": 2}
        assert sent == ["ada", "bo"]
        assert answers[1]["not_sent"] is True
        assert answers[2] == {"id": "bo"}
    finally:
        _forget(effect_db, tenant)


# ── an event's run that was cut short ────────────────────────────────────


async def _event(
    engine_config, tenant, args, handler, *, tool="synthetic_work", run_id=None, said=None, **ev
):
    """One event-triggered workflow run's tool step; ``ev`` is the event it runs for,
    ``said`` what an earlier step of the run answered."""
    engine, run = _scheduled_tool(engine_config, tenant, handler)
    run.trigger_type = ev.pop("trigger", "hook")
    entry = {"_event_entry": ev.pop("entry")} if "entry" in ev else {}
    run.context = {"event": {"id": "", "type": "record.created", "delivery_id": "", **ev}, **entry}
    run.context["steps"] = {"draft": {"output_text": said}}
    if run_id:
        run.id = run_id
    step = WorkflowStepDef(id="work", type=WorkflowStepType.TOOL, tool_name=tool, tool_args=args)
    result = WorkflowStepResult(step_id="work", step_type=WorkflowStepType.TOOL)
    await engine._run_tool_step(step, run, result)
    return result.tool_output


def _cut_short(calls):
    """A handler the engine stops inside its first call; every later one answers."""

    async def work(name, args):
        calls.append(args)
        if len(calls) == 1:
            raise asyncio.CancelledError
        return {"handled": 1}

    return work


@pytest.mark.parametrize("key", ["delivery_id", "entry"])
async def test_an_event_cut_short_does_not_hold_another_event(
    effect_db, engine_config, monkeypatch, key
):
    """The arguments come from the event, not from a model: another event is other work."""
    _plugin_tool(monkeypatch, "synthetic_work")
    tenant, calls = str(uuid4()), []
    work = _cut_short(calls)
    try:
        with pytest.raises(asyncio.CancelledError):
            await _event(engine_config, tenant, {"record": "one"}, work, **{key: "event-1"})
        answer = await _event(engine_config, tenant, {"record": "two"}, work, **{key: "event-2"})
        assert answer == {"handled": 1}
        with effect_db() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT state FROM agent_runtime_effects WHERE tenant_id=%s ORDER BY created_at",
                (tenant,),
            )
            # Nobody learned how the first one ended: it stays on record.
            assert cur.fetchall() == [("uncertain",), ("finished",)]
    finally:
        _forget(effect_db, tenant)


async def test_the_same_event_again_is_held_however_it_is_worded(
    effect_db, engine_config, monkeypatch
):
    _plugin_tool(monkeypatch, "synthetic_work")
    tenant, calls = str(uuid4()), []
    work = _cut_short(calls)
    try:
        with pytest.raises(asyncio.CancelledError):
            await _event(engine_config, tenant, {"record": "one"}, work, delivery_id="event-1")
        for args in ({"record": "one"}, {"record": "one", "attempt": 2}):
            # A redelivery is a new stream entry with the same delivery id.
            answer = await _event(
                engine_config, tenant, args, work, delivery_id="event-1", entry=str(uuid4())
            )
            assert answer["not_sent"] is True
        assert len(calls) == 1
    finally:
        _forget(effect_db, tenant)


@pytest.mark.parametrize(
    "template", ["{{ steps.draft.output_text }}", "{{ event.type or steps.draft.output_text }}"]
)
async def test_an_earlier_steps_wording_still_holds_the_whole_tool(
    effect_db, engine_config, monkeypatch, template
):
    """A relay names one record again in a new event, and the draft reads differently."""
    _plugin_tool(monkeypatch, "synthetic_work")
    tenant, calls = str(uuid4()), []
    work = _cut_short(calls)
    args = {"record": "{{ event.record }}", "text": template}
    try:
        with pytest.raises(asyncio.CancelledError):
            await _event(
                engine_config, tenant, args, work, said="Hello", delivery_id="event-1", record="one"
            )
        for event, record in (("event-2", "one"), ("event-3", "two")):
            answer = await _event(
                engine_config, tenant, args, work, said="Hi", delivery_id=event, record=record
            )
            assert answer["not_sent"] is True
        # Nor does a call that does come from its event pass the lost one.
        plain = await _event(engine_config, tenant, {"record": "3"}, work, delivery_id="event-4")
        assert plain["not_sent"] is True
        assert len(calls) == 1
    finally:
        _forget(effect_db, tenant)


@pytest.mark.parametrize(
    ("args", "same_record", "other_record"),
    [
        (
            {"record": "{{ event.payload.record }}", "delivery_id": "{{ event.delivery_id }}"},
            "held",
            "sent",
        ),
        ({"event": "{{ event }}"}, "held", "sent"),
        # Nothing but the event itself is named: each is other work.
        ({"kind": "{{ event.type }}", "delivery_id": "{{ event.delivery_id }}"}, "sent", "sent"),
    ],
    ids=["record and delivery", "whole event", "delivery only"],
)
async def test_a_call_that_names_its_event_is_compared_without_it(
    effect_db, engine_config, monkeypatch, args, same_record, other_record
):
    """A relay names one record again under a new delivery id."""
    _plugin_tool(monkeypatch, "synthetic_work")
    tenant, calls = str(uuid4()), []
    work = _cut_short(calls)
    one, two = ({"record": r} for r in ("one", "two"))
    try:
        with pytest.raises(asyncio.CancelledError):
            await _event(engine_config, tenant, args, work, delivery_id="event-1", payload=one)
        for event, payload, expected in (
            ("event-2", one, same_record),
            ("event-3", two, other_record),
        ):
            answer = await _event(
                engine_config, tenant, args, work, delivery_id=event, payload=payload
            )
            assert ("held" if answer.get("not_sent") else "sent") == expected
    finally:
        _forget(effect_db, tenant)


async def test_arguments_with_keys_that_are_not_text_still_reach_the_tool(engine_config):
    """YAML reads an unquoted ``on:`` or ``1:`` as something other than text."""
    args = {"rules": {1: "a", "b": "c"}, "record": "{{ event.payload.record }}"}
    engine, run = _scheduled_tool(engine_config, str(uuid4()), None)
    run.trigger_type, seen = "hook", []
    run.context["event"] = {"delivery_id": "event-1", "payload": {"record": "one"}}

    async def read(name, got, **kwargs):
        seen.append(got)
        return {"rows": []}

    engine.runner.registry.execute = read
    step = WorkflowStepDef(
        id="look", type=WorkflowStepType.TOOL, tool_name="synthetic_read", tool_args=args
    )
    result = WorkflowStepResult(step_id="look", step_type=WorkflowStepType.TOOL)
    await engine._run_tool_step(step, run, result)
    assert result.tool_output == {"rows": []}
    assert seen[0]["record"] == "one"


async def test_another_event_with_the_very_same_call_is_held(effect_db, engine_config, monkeypatch):
    """A relay that names one record again in a new event repeats the call."""
    _plugin_tool(monkeypatch, "synthetic_work")
    tenant, calls = str(uuid4()), []
    work = _cut_short(calls)
    try:
        with pytest.raises(asyncio.CancelledError):
            await _event(engine_config, tenant, {"record": "one"}, work, entry="event-1")
        answer = await _event(engine_config, tenant, {"record": "one"}, work, entry="event-2")
        assert answer["not_sent"] is True
        assert len(calls) == 1
    finally:
        _forget(effect_db, tenant)


@pytest.mark.parametrize(
    ("tool", "spec", "first", "second"),
    [
        # An event that cannot be told from the next one.
        ("synthetic_work", None, {}, {}),
        ("synthetic_work", None, {}, {"delivery_id": "event-2"}),
        # The plugin asked for the whole tool.
        (
            "synthetic_work",
            effect_tools.EffectSpec(fence="tool"),
            {"delivery_id": "event-1"},
            {"delivery_id": "event-2"},
        ),
        # A tool no plugin provides: an adapter's or a built-in one.
        ("adapter_send", None, {"delivery_id": "event-1"}, {"delivery_id": "event-2"}),
        # Not an event's run.
        (
            "synthetic_work",
            None,
            {"delivery_id": "event-1", "trigger": "cron"},
            {"delivery_id": "event-2", "trigger": "cron"},
        ),
    ],
)
async def test_every_other_lost_call_still_holds_the_whole_tool(
    effect_db, engine_config, monkeypatch, tool, spec, first, second
):
    _plugin_tool(monkeypatch, "synthetic_work", spec)
    tenant, calls = str(uuid4()), []
    work = _cut_short(calls)
    try:
        with pytest.raises(asyncio.CancelledError):
            await _event(engine_config, tenant, {"record": "one"}, work, tool=tool, **first)
        answer = await _event(engine_config, tenant, {"record": "two"}, work, tool=tool, **second)
        assert answer["not_sent"] is True
        assert len(calls) == 1
    finally:
        _forget(effect_db, tenant)


async def test_a_declared_target_still_decides_across_events(effect_db, engine_config, monkeypatch):
    _plugin_tool(monkeypatch, "synthetic_work", effect_tools.EffectSpec(target=("record",)))
    tenant, calls = str(uuid4()), []
    work = _cut_short(calls)
    try:
        with pytest.raises(asyncio.CancelledError):
            await _event(engine_config, tenant, {"record": "one"}, work, delivery_id="event-1")
        again = {"record": "one", "note": "again"}
        held = await _event(engine_config, tenant, again, work, delivery_id="event-2")
        assert held["not_sent"] is True
        other = await _event(engine_config, tenant, {"record": "two"}, work, delivery_id="event-3")
        assert other == {"handled": 1}
    finally:
        _forget(effect_db, tenant)


@pytest.mark.parametrize(
    ("before", "after"),
    [(None, ("record",)), (("record",), None)],
    ids=["starts to declare", "stops declaring"],
)
async def test_a_changed_declaration_does_not_free_a_lost_call(
    effect_db, engine_config, monkeypatch, before, after
):
    """The restart that installs the new plugin version is what cut the call off."""
    tenant, calls = str(uuid4()), []
    work = _cut_short(calls)

    def declare(target):
        spec = effect_tools.EffectSpec(target=target) if target else None
        _plugin_tool(monkeypatch, "synthetic_work", spec)

    try:
        declare(before)
        with pytest.raises(asyncio.CancelledError):
            await _event(engine_config, tenant, {"record": "one"}, work, delivery_id="event-1")
        declare(after)
        again = {"record": "one", "note": "again"}
        held = await _event(engine_config, tenant, again, work, delivery_id="event-2")
        assert held["not_sent"] is True
        assert len(calls) == 1
    finally:
        _forget(effect_db, tenant)


async def test_what_the_tool_calls_in_turn_still_holds_the_whole_tool(
    effect_db, engine_config, monkeypatch
):
    """The event fills in the step's own call, not the ones its handler words."""
    _plugin_tool(monkeypatch, "synthetic_work")
    outer = effect_tools.undeclared_plugin_tools()
    monkeypatch.setattr(
        effect_tools, "undeclared_plugin_tools", lambda: frozenset({*outer, "synthetic_send"})
    )
    tenant, sent, answers = str(uuid4()), [], []

    async def work(name, args):
        text = {"text": f"wording {len(answers)}"}
        workflow = effect_dispatch.scheduled_workflow_call.get()
        ctx = ToolContext(tenant_id=tenant, user_id=workflow[1], agent_id=workflow[3])

        async def send():
            sent.append(text)
            return {"error": "lost reply", "outcome_unknown": True}

        answers.append(await effect_dispatch.invoke("synthetic_send", text, ctx, send))
        return {"handled": 1}

    try:
        for event in ("event-1", "event-2"):
            await _event(engine_config, tenant, {"record": event}, work, delivery_id=event)
        assert len(sent) == 1
        assert answers[-1]["not_sent"] is True
    finally:
        _forget(effect_db, tenant)


async def test_a_retry_inside_the_events_own_run_still_waits(effect_db, engine_config, monkeypatch):
    _plugin_tool(monkeypatch, "synthetic_work")
    tenant, run_id, calls = str(uuid4()), str(uuid4()), []

    async def work(name, args):
        calls.append(name)
        return {"error": "lost reply", "outcome_unknown": True}

    try:
        for _ in range(2):
            answer = await _event(
                engine_config, tenant, {"record": "one"}, work, run_id=run_id, delivery_id="event-1"
            )
        assert answer["not_sent"] is True
        assert len(calls) == 1
    finally:
        _forget(effect_db, tenant)
