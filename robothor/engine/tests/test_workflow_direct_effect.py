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
        loaded = WorkflowEngine._load_suspended_run(WorkflowEngine.__new__(WorkflowEngine), run_id)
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
