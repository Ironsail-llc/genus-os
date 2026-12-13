"""Seams between features: behaviour that only shows when they run together.

* a shadow agent's ``escalate_case`` is held by the dispatch gate (recorded,
  no task); a live one creates the task and ``crm:task.assigned`` fires;
* a resumed workflow run re-running an agent step still wraps untrusted
  values and still parses a JSON answer, and a completed agent step's parsed
  answer survives the resume;
* a keyed workflow (``concurrency_key``) with a ``match:`` hook trigger;
* ``followUpAt`` and the ``task.assigned`` publish in the same task handlers;
* ``skills:``, ``mode:``, ``escalates_to`` and a hook ``match:`` validate in
  both copies of the manifest schema;
* ``steps.<agent step>.mode`` is read by a later tool step, across a resume;
* a resumed agent step of a shadow agent stays shadow (its outward call held);
* an agent step waiting on a busy agent lends its lane slot and still wraps;
* without HA a restart resumes at once, and a stop leaves the key's next
  event in the backlog to start as a new run;
* a ``json_object`` agent's workflow step gets the JSON line after the
  untrusted wrapper and its answer parsed into ``tool_output``; a spawned
  ``json_object`` sub-agent gets the line too;
* hook ``match`` on a list-valued field (``tags``) holds-the-value for a
  ``task.due`` workflow and a ``task.assigned`` agent hook; scalars stay exact;
* an agent step interrupted inside ``spawn_agents`` fences neither another
  key's lead nor the resumed step;
* the operator file flipped to shadow at an identical mtime makes the next
  workflow agent step shadow, reported in ``steps.<id>.mode``;
* a plugin outward tool with a declared effects target: shadow never reaches
  admission; live refuses only the uncertain target (journal case needs Postgres);
* a shadow lead's held plugin call writes one ``agent.outward_held`` row with
  only the declared target, and the resumed step's call writes its own;
* ``create_message`` by ``externalId``: fenced by its reference only, read back
  as applied when the row exists (journal case needs Postgres);
* ``task.assigned``: five copies start one run; failed runs (whose finalizer
  re-opens the task, merging its tags) are retried by the sweep at most three
  times, then ``agent-failed`` is added with the other tags kept; a busy
  requeue survives a restart and runs once;
* two leads of one workflow principal read the same skill at once, both run;
* a held ``escalate_case`` with ``caseKey`` audits a target naming the case
  and the agent;
* an assignment run cut by a restart 10 s in (new boot id, old liveness key
  gone) is counted at the first sweep, its run row ended, retried once after
  the backoff, and its success clears ``failed`` while the escalation's tags
  stay; an owner alive on another replica, or an unreadable Redis, changes
  nothing;
* ``update_task`` tag edits (``addTags``, a plain ``tags`` replace) keep
  ``escalation`` and ``case:<key>``, and a reassignment publishes the tags as
  written;
* the real ``task.due`` event (resurface_due_followups) starts one run of the
  assignee attached to its task, and waits while the agent is busy;
* a clean stop deletes the liveness key, so the start-up sweep counts the
  interrupted assignment;
* with in-flight resume on, the resumed run (runtime_context written by
  run_identity) keeps the assignment: no retry, claim taken over;
* the full chain: escalate with a case key, the assigned run sets a follow-up
  and completes, the task stays open with its tags, the due event starts one
  attached run, a repeat escalation returns the same task; without a
  follow-up a completed run closes its task (a status write is no hold, and
  a TODO task is moved to IN_PROGRESS to be resolved, for assignment and due
  runs alike); a success after a failure clears the failure tags and keeps
  the engine-owned ones;
* after an unknown plugin write, a live ``escalate_case`` in the same request
  goes through (a reporting tool) while the write itself stays refused; in
  shadow both are held and audited and neither reaches admission; a plugin
  declaring ``reporting`` is refused at load, all or nothing; inside a goal a
  reporting tool's own unknown call still fences the same target (another case
  goes through).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine import agent_mode
from robothor.engine.hooks import STREAM_PREFIX, EventHooks, _workflow_matches
from robothor.engine.tests.test_effect_fence_scope import declared as declared  # noqa: F401
from robothor.engine.tests.test_runtime_effects import (  # noqa: F401
    effect_db as effect_db,
)
from robothor.engine.tests.test_runtime_effects import (
    private_database as private_database,
)
from robothor.engine.tests.test_workflow_resume import (
    Ledger,
    Tools,
    _agent_flow,
    _engine,
    _patch_agent,
    _resume_all,
    _until,
)
from robothor.engine.tests.test_workflow_resume import (
    _Agent as _ResumeAgent,
)
from robothor.engine.tests.test_workflow_resume import (
    _clean_locks as _clean_locks,  # noqa: F401  (autouse fixture)
)
from robothor.engine.workflow import parse_workflow, render_concurrency_key

REPO = Path(__file__).resolve().parents[3]
AGENT = "example-agent"
TARGET = "example-lead"


# ── 1. shadow vs live escalate_case ───────────────────────────────────


def _db_conn() -> MagicMock:
    cur = MagicMock()
    cur.fetchone.return_value = None
    cur.fetchall.return_value = []
    cur.rowcount = 1
    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    return conn


@pytest.fixture
def real_dispatch(monkeypatch: pytest.MonkeyPatch):
    """The real handler table and outward gate; the database and bus stubbed."""
    from robothor.engine.runtime import effect_dispatch
    from robothor.engine.tools import dispatch
    from robothor.engine.tools.handlers import crm as crm_handlers

    monkeypatch.setattr(dispatch, "_runtime_denial", AsyncMock(return_value=None))

    async def _invoke(name: str, args: Any, ctx: Any, run: Any) -> Any:
        return await run()

    monkeypatch.setattr(effect_dispatch, "invoke", _invoke)
    monkeypatch.setattr(crm_handlers, "escalation_target", lambda agent_id: TARGET)
    publish = MagicMock()
    monkeypatch.setattr("robothor.events.bus.publish", publish)
    monkeypatch.setattr("robothor.crm.dal.get_connection", lambda *a, **k: _db_conn())
    monkeypatch.setattr("robothor.crm.dal._safe_audit", lambda *a, **k: None)
    return publish


async def _escalate() -> dict[str, Any]:
    from robothor.engine.tools.dispatch import _execute_tool

    return await _execute_tool(
        "escalate_case",
        {"summary": "Needs a lead", "case": {"ticket": "T-1"}},
        agent_id=AGENT,
        tenant_id="test-tenant",
        user_role="service",
    )


class TestShadowEscalation:
    def test_escalate_case_is_outward(self):
        from robothor.engine.tools.outward import is_outward

        assert is_outward("escalate_case", {})

    @pytest.mark.asyncio
    async def test_shadow_records_and_creates_nothing(self, real_dispatch):
        with (
            patch("robothor.crm.dal.create_task") as create,
            agent_mode.mode_scope(agent_mode.SHADOW),
        ):
            result = await _escalate()
        create.assert_not_called()
        real_dispatch.assert_not_called()
        assert result == agent_mode.shadow_result("escalate_case")

    @pytest.mark.asyncio
    async def test_live_creates_the_task_and_task_assigned_fires(
        self, real_dispatch, engine_config
    ):
        with agent_mode.mode_scope(agent_mode.LIVE):
            result = await _escalate()
        assert result["assigned_to_agent"] == TARGET
        assert "error" not in result
        assigned = [
            c.kwargs
            for c in real_dispatch.call_args_list
            if c.kwargs["event_type"] == "task.assigned"
        ]
        assert len(assigned) == 1
        payload = assigned[0]["payload"]
        assert payload["assigned_to_agent"] == TARGET
        assert payload["task_id"] == result["id"]
        assert "escalation" in payload["tags"]

        # The published event starts the target through its task.assigned hook.
        hooks = EventHooks(engine_config, MagicMock())
        hooks._event_triggers = {
            "crm": [
                {
                    "event_type": "task.assigned",
                    "agent_id": TARGET,
                    "message": "Work the task assigned to you.",
                    "match": {"assigned_to_agent": TARGET},
                }
            ]
        }
        hooks._prefixed_to_bare = {f"{STREAM_PREFIX}crm": "crm"}
        run = MagicMock()
        run.status.value = "completed"
        hooks.runner.execute = AsyncMock(return_value=run)
        data = {
            "type": "task.assigned",
            "actor": assigned[0]["actor"],
            "tenant_id": "test-tenant",
            "payload": json.dumps(payload),
        }
        redis = MagicMock()
        redis.set = AsyncMock(return_value=True)
        redis.get = AsyncMock(return_value=None)
        redis.xadd = AsyncMock()
        redis.xack = AsyncMock()
        with (
            patch("robothor.engine.hooks.try_acquire", new=AsyncMock(return_value=True)),
            patch("robothor.engine.hooks.release", new_callable=AsyncMock),
            patch("robothor.engine.hooks.deliver", new_callable=AsyncMock),
            patch("robothor.engine.config.load_agent_config", return_value=None),
            patch("robothor.engine.hooks.get_task_registry", return_value=MagicMock()),
        ):
            await hooks._handle_event(
                f"{STREAM_PREFIX}crm",
                b"1-0",
                {k.encode(): str(v).encode() for k, v in data.items()},
                redis,
                "engine",
            )
        started = [c.kwargs["agent_id"] for c in hooks.runner.execute.await_args_list]
        assert started == [TARGET]
        assert result["id"] in hooks.runner.execute.await_args.kwargs["message"]


# ── 2. resume x untrusted wrap x JSON answer ─────────────────────────


class _JsonAgent(_ResumeAgent):
    """The resume test's agent, answering one JSON object and keeping its messages."""

    def __init__(self, ledger: Ledger) -> None:
        super().__init__(ledger)
        self.messages: list[str] = []

    async def execute(self, **kw: Any) -> Any:
        self.messages.append(kw["message"])
        run = await super().execute(**kw)
        run.output_text = '{"action": "send"}'
        return run


def _json_flow() -> dict[str, Any]:
    data = _agent_flow()
    data["steps"][1]["message"] = "Decide on {{ steps.s1.tool_output.tool }}"
    data["steps"][2]["tool_args"] = {"action": "{{ steps.think.tool_output.action }}"}
    return data


class TestResumedAgentStep:
    @pytest.mark.asyncio
    async def test_rerun_agent_step_still_wraps_and_parses(self, engine_config) -> None:
        ledger, tools = Ledger(), Tools()
        agent = _JsonAgent(ledger)
        agent.gate = asyncio.Event()
        data = _json_flow()
        load, deliver = _patch_agent()
        with load, deliver:
            first = _engine(engine_config, ledger, tools, data)
            first.runner.execute = AsyncMock(side_effect=agent.execute)
            task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
            await _until(agent.entered.is_set)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            ledger.crash(first)
            (run_id,) = list(ledger.runs)

            agent.gate = None
            second = _engine(engine_config, ledger, tools, data)
            second.runner.execute = AsyncMock(side_effect=agent.execute)
            await _resume_all(second)

        assert ledger.runs[run_id]["status"] == "completed"
        assert agent.calls == 2
        wrapped = (
            f'<untrusted_content source="workflow:{data["id"]}:steps.s1">first</untrusted_content>'
        )
        assert all(wrapped in m for m in agent.messages), agent.messages
        assert tools.args("last") == [{"action": "send"}]

    @pytest.mark.asyncio
    async def test_parsed_answer_survives_a_resume_after_the_agent_step(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        agent = _JsonAgent(ledger)
        data = _json_flow()
        data["steps"][2]["tool_name"] = "slow"
        data["steps"].append({"id": "s4", "type": "tool", "tool_name": "last", "tool_args": {}})
        load, deliver = _patch_agent()
        with load, deliver:
            first = _engine(engine_config, ledger, tools, data)
            first.runner.execute = AsyncMock(side_effect=agent.execute)
            gate = tools.gate("slow")
            task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
            await _until(tools.entered["slow"].is_set)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            ledger.crash(first)
            gate.set()
            del tools.gates["slow"]
            (run_id,) = list(ledger.runs)

            second = _engine(engine_config, ledger, tools, data)
            second.runner.execute = AsyncMock(side_effect=agent.execute)
            await _resume_all(second)

        assert ledger.runs[run_id]["status"] == "completed"
        assert agent.calls == 1  # the completed agent step never runs again
        assert tools.args("slow") == [{"action": "send"}, {"action": "send"}]


# ── 3. concurrency_key x match ───────────────────────────────────────


def _keyed_matched() -> dict[str, Any]:
    return {
        "id": "keyed-matched",
        "concurrency_key": "{{ event.payload.case_id }}",
        "triggers": [
            {
                "type": "hook",
                "stream": "platform",
                "event_type": "platform.case.updated",
                "match": {"kind": "refill"},
            }
        ],
        "steps": [{"id": "s", "type": "noop"}],
    }


class TestKeyedWorkflowWithMatch:
    def test_both_parse(self):
        wf = parse_workflow(_keyed_matched())
        assert wf.concurrency_key == "{{ event.payload.case_id }}"
        assert wf.triggers[0].match == {"kind": "refill"}

    def test_match_filters_and_key_renders(self):
        wf = parse_workflow(_keyed_matched())
        hit = {"type": "platform.case.updated", "payload": json.dumps({"kind": "refill"})}
        miss = {"type": "platform.case.updated", "payload": json.dumps({"kind": "other"})}
        assert _workflow_matches(wf, "platform", "platform.case.updated", hit)
        assert not _workflow_matches(wf, "platform", "platform.case.updated", miss)
        key = render_concurrency_key(
            wf.concurrency_key, {"steps": {}, "event": {"payload": {"case_id": "c-7"}}}
        )
        assert key == "c-7"

    @pytest.mark.asyncio
    async def test_only_the_matching_event_reaches_the_keyed_backlog(self, engine_config):
        wf = parse_workflow(_keyed_matched())
        hooks = EventHooks(engine_config, MagicMock())
        hooks._event_triggers = {"platform": []}
        hooks._prefixed_to_bare = {f"{STREAM_PREFIX}platform": "platform"}
        hooks.workflow_engine = MagicMock()
        hooks.workflow_engine.get_workflows_for_event.return_value = [wf]
        hooks.backlog.enqueue = AsyncMock(return_value=True)
        with patch(
            "robothor.engine.fleet_breakers.is_workflow_breaker_blocked", return_value=False
        ):
            for msg_id, kind in ((b"1-0", "refill"), (b"2-0", "other")):
                payload = json.dumps({"kind": kind, "case_id": "c-7"})
                data = {b"type": b"platform.case.updated", b"payload": payload.encode()}
                await hooks._handle_event(
                    f"{STREAM_PREFIX}platform", msg_id, data, AsyncMock(), "engine"
                )
        assert hooks.backlog.enqueue.await_count == 1
        envelope = hooks.backlog.enqueue.await_args.args[4]
        assert json.loads(envelope["payload"])["kind"] == "refill"


# ── 4. followUpAt x task.assigned ────────────────────────────────────


def _events(publish: MagicMock, event_type: str) -> list[dict[str, Any]]:
    return [c.kwargs for c in publish.call_args_list if c.kwargs["event_type"] == event_type]


class TestFollowUpAndAssignment:
    @pytest.mark.asyncio
    async def test_create_task_with_both(self, real_dispatch):
        from robothor.engine.tools.dispatch import ToolContext
        from robothor.engine.tools.handlers import crm as crm_handlers

        result = await crm_handlers.HANDLERS["create_task"](
            {
                "title": "Call back",
                "assignedToAgent": TARGET,
                "followUpAt": "2030-01-05T09:00:00Z",
            },
            ToolContext(agent_id=AGENT, tenant_id="test-tenant"),
        )
        assert "error" not in result, result
        assert result["followUpAt"].startswith("2030-01-05T09:00:00")
        assigned = _events(real_dispatch, "task.assigned")
        assert [e["payload"]["assigned_to_agent"] for e in assigned] == [TARGET]

    def test_update_task_with_both(self, real_dispatch, monkeypatch):
        from datetime import UTC, datetime

        from robothor.crm import dal

        conn = _db_conn()
        cur = conn.cursor.return_value
        cur.fetchone.return_value = {
            "assigned_to_agent": AGENT,
            "tags": [],
            "person_id": None,
            "company_id": None,
            "created_by_agent": AGENT,
        }
        monkeypatch.setattr("robothor.crm.dal.get_connection", lambda *a, **k: conn)
        when = datetime(2030, 1, 5, 9, tzinfo=UTC)
        assert dal.update_task("t-1", changed_by=AGENT, assigned_to_agent=TARGET, follow_up_at=when)
        sql, vals = cur.execute.call_args_list[-1].args
        assert "follow_up_at = %s" in sql and when in vals
        assert "assigned_to_agent = %s" in sql
        assigned = _events(real_dispatch, "task.assigned")
        assert [e["payload"]["assigned_to_agent"] for e in assigned] == [TARGET]


# ── 5. both schema copies ────────────────────────────────────────────


@pytest.mark.parametrize(
    "schema",
    [REPO / "docs/agents/schema.yaml", REPO / "robothor/engine/schema/agent_manifest.yaml"],
    ids=["docs", "package"],
)
def test_skills_mode_escalates_to_and_hook_match_validate(schema, monkeypatch):
    from robothor.engine import manifest_schema

    monkeypatch.setattr(manifest_schema, "_SCHEMA", manifest_schema._load_schema(schema))
    manifest = {
        "id": AGENT,
        "name": "Example",
        "mode": "shadow",
        "skills": ["intake-triage"],
        "escalates_to": TARGET,
        "hooks": [
            {
                "stream": "crm",
                "event_type": "task.assigned",
                "match": {"assigned_to_agent": AGENT},
            }
        ],
    }
    issues = manifest_schema.validate(manifest, strict=True)
    errors = [i for i in issues if i.severity == "error" and i.code != "missing_required"]
    assert errors == [], errors
    bad = manifest_schema.validate({**manifest, "mode": "sometimes", "skills": "x"})
    paths = {i.path for i in bad if i.severity == "error"}
    assert {"mode", "skills"} <= paths


# ── 6. steps.<agent step>.mode, read later and across a resume ───────


class _ModeAgent(_JsonAgent):
    """Answers JSON and reports the run's effective mode, as the runner does."""

    def __init__(self, ledger: Ledger, mode: str) -> None:
        super().__init__(ledger)
        self.mode = mode

    async def execute(self, **kw: Any) -> Any:
        run = await super().execute(**kw)
        run.agent_mode = self.mode
        return run


def _mode_flow() -> dict[str, Any]:
    data = _json_flow()
    data["steps"][2]["tool_name"] = "slow"
    data["steps"][2]["tool_args"] = {"mode": "{{ steps.think.mode }}"}
    data["steps"].append(
        {
            "id": "s4",
            "type": "tool",
            "tool_name": "last",
            "tool_args": {"m": "{{ steps.think.mode }}"},
        }
    )
    return data


class TestAgentStepModeAcrossResume:
    @pytest.mark.asyncio
    async def test_a_later_step_reads_the_mode_before_and_after_a_resume(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        agent = _ModeAgent(ledger, agent_mode.SHADOW)
        data = _mode_flow()
        load, deliver = _patch_agent()
        with load, deliver:
            first = _engine(engine_config, ledger, tools, data)
            first.runner.execute = AsyncMock(side_effect=agent.execute)
            gate = tools.gate("slow")
            task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
            await _until(tools.entered["slow"].is_set)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            ledger.crash(first)
            gate.set()
            del tools.gates["slow"]
            (run_id,) = list(ledger.runs)
            assert ledger.runs[run_id]["context"]["steps"]["think"]["mode"] == "shadow"

            second = _engine(engine_config, ledger, tools, data)
            second.runner.execute = AsyncMock(side_effect=agent.execute)
            await _resume_all(second)

        assert ledger.runs[run_id]["status"] == "completed"
        assert agent.calls == 1
        assert tools.args("slow") == [{"mode": "shadow"}, {"mode": "shadow"}]
        assert tools.args("last") == [{"m": "shadow"}]


# ── 7. a resumed agent step of a shadow lead stays shadow ────────────


class _LeadAgent(_ResumeAgent):
    """``runner.execute`` as far as mode goes: binds the agent's mode for the run
    (``enter_run_mode``) and calls ``escalate_case`` through the real dispatch."""

    def __init__(self, ledger: Ledger, mode: str) -> None:
        super().__init__(ledger)
        self.mode = mode
        self.seen: list[tuple[str, dict[str, Any]]] = []

    @agent_mode.mode_scoped
    async def execute(self, **kw: Any) -> Any:
        from robothor.engine.models import AgentConfig

        cfg = AgentConfig(id=AGENT, name=AGENT, mode=self.mode)
        mode = await agent_mode.enter_run_mode(cfg, None)
        self.seen.append((mode, await _escalate()))
        run = await super().execute(**kw)
        run.agent_mode = mode
        return run


class TestShadowLeadAcrossResume:
    @pytest.mark.asyncio
    async def test_the_resumed_agent_step_is_still_held(self, engine_config, real_dispatch):
        ledger, tools = Ledger(), Tools()
        agent = _LeadAgent(ledger, agent_mode.SHADOW)
        agent.gate = asyncio.Event()
        data = _agent_flow()
        data["steps"][2]["tool_args"] = {"m": "{{ steps.think.mode }}"}
        load, deliver = _patch_agent()
        with load, deliver, patch("robothor.crm.dal.create_task") as create:
            first = _engine(engine_config, ledger, tools, data)
            first.runner.execute = AsyncMock(side_effect=agent.execute)
            task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
            await _until(agent.entered.is_set)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            ledger.crash(first)
            (run_id,) = list(ledger.runs)

            agent.gate = None
            second = _engine(engine_config, ledger, tools, data)
            second.runner.execute = AsyncMock(side_effect=agent.execute)
            await _resume_all(second)

        assert ledger.runs[run_id]["status"] == "completed"
        assert agent.calls == 2
        held = agent_mode.shadow_result("escalate_case")
        assert agent.seen == [("shadow", held), ("shadow", held)]
        create.assert_not_called()
        real_dispatch.assert_not_called()
        assert tools.args("last") == [{"m": "shadow"}]
        assert agent_mode.current_mode() is None  # nothing leaked past the run


# ── 8. a waiting agent step lends its lane slot and still wraps ──────


class TestWaitingStepLendsSlotAndWraps:
    @pytest.mark.asyncio
    async def test_slot_given_back_and_message_wrapped(self, engine_config, monkeypatch):
        from robothor.engine import dedup, lanes
        from robothor.engine import workflow as workflow_mod
        from robothor.engine.tests.test_workflow_concurrency_key import (
            _agent_config,
            _definition,
        )
        from robothor.engine.tests.test_workflow_parallel_agents import (
            _engine as _wf_engine,
        )
        from robothor.engine.tests.test_workflow_parallel_agents import (
            _patch_agent as _wf_patch_agent,
        )

        monkeypatch.setattr(workflow_mod, "AGENT_INSTANCE_WAIT_SECONDS", 0.01, raising=False)
        monkeypatch.setattr(workflow_mod, "AGENT_INSTANCE_MAX_WAIT_SECONDS", 0.05, raising=False)
        monkeypatch.setattr(workflow_mod, "AGENT_BUSY_DEADLINE_MARGIN_SECONDS", 0.2, raising=False)
        monkeypatch.setattr(lanes, "_LANES", lanes.ExecutionLanes(background_limit=1))
        messages: list[str] = []

        class _Recorder:
            async def execute(self, **kw: Any) -> Any:
                messages.append(kw["message"])
                run = MagicMock()
                run.id = "run-1"
                run.output_text = "done"
                run.status.value = "completed"
                run.error_message = None
                run.agent_mode = "live"
                return run

        engine = _wf_engine(
            engine_config, _Recorder(), _definition(timeout_seconds=5) | {"triggers": []}
        )
        load, deliver = _wf_patch_agent(_agent_config())
        cron_ran = asyncio.Event()

        def background_active() -> int:
            return int(lanes.get_lanes().snapshot()["background"]["active"])

        async def cron_waiting_for_a_slot() -> None:
            try:
                async with lanes.run_slot(lanes.Lane.BACKGROUND):
                    cron_ran.set()
            finally:
                await dedup.release(AGENT)

        reached = asyncio.Event()
        real_acquire = engine._acquire_agent_instance

        async def acquire(*args: Any, **kwargs: Any) -> Any:
            reached.set()
            return await real_acquire(*args, **kwargs)

        engine._acquire_agent_instance = acquire  # type: ignore[method-assign]

        assert await dedup.try_acquire(AGENT)
        with load, deliver:
            run_task = asyncio.ensure_future(
                engine.execute(
                    "example-intake",
                    trigger_type="cron",
                    initial_context={"event": {"id": "evt-1"}},
                )
            )
            await asyncio.wait_for(reached.wait(), timeout=5)
            cron = asyncio.ensure_future(cron_waiting_for_a_slot())
            await asyncio.wait_for(cron_ran.wait(), timeout=2)
            run = await run_task
            await cron

        assert run.status.value == "completed"
        assert background_active() == 0
        assert messages == [
            '<untrusted_content source="workflow:example-intake:event">evt-1</untrusted_content>'
        ]


# ── 9. HA off: a restart resumes at once; a stop leaves keyed events ──


class _WatchedStore:
    """The ledger's store, judging a dead owner through the real ``OwnerWatch``
    that ``ResumeStore`` builds for this environment (no grace without HA)."""

    def __init__(self, inner: Any) -> None:
        from robothor.engine.workflow_resume import ResumeStore

        self._inner = inner
        self._watch = ResumeStore("test-tenant")._watch

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def claim(self, run_id: str, owner: str) -> Any:
        from robothor.engine.workflow_resume import ResumeClaim

        row = self._inner.ledger.runs.get(run_id)
        held_by = (row or {}).get("context", {}).get("_resume", {}).get("owner", "")
        free = held_by not in self._inner.ledger.alive
        if held_by and held_by != owner and not self._watch.dead(held_by, lock_free=free):
            return ResumeClaim(outcome="live")
        if held_by and held_by != owner and free:
            self._inner.ledger.alive.discard(held_by)
        return self._inner.claim(run_id, owner)


def _keyed_agent_flow() -> dict[str, Any]:
    from robothor.engine.tests.test_workflow_resume import EVENT

    return {
        "id": "example-keyed-agent",
        "concurrency_key": "{{ event.payload.case }}",
        "triggers": [{"type": "hook", "stream": "platform", "event_type": EVENT}],
        "steps": [
            {
                "id": "s1",
                "type": "tool",
                "tool_name": "first",
                "tool_args": {"e": "{{ event.id }}"},
            },
            {"id": "think", "type": "agent", "agent_id": AGENT, "message": "{{ event.id }}"},
            {"id": "s3", "type": "tool", "tool_name": "last", "tool_args": {"e": "{{ event.id }}"}},
        ],
    }


class TestHaOffRestartAndStop:
    def test_without_ha_the_store_has_no_grace(self):
        from robothor.engine.workflow_resume import ResumeStore

        assert ResumeStore("test-tenant")._watch.grace_seconds == 0

    @pytest.mark.asyncio
    async def test_a_restart_resumes_at_once_and_a_stop_leaves_the_next_event(
        self, engine_config
    ) -> None:
        from robothor.engine.tests.test_workflow_burst_drain import FakeRedis, VirtualTime
        from robothor.engine.tests.test_workflow_resume import _hooks, _publish

        ledger, tools = Ledger(), Tools()
        agent = _JsonAgent(ledger)
        agent.gate = asyncio.Event()
        data = _keyed_agent_flow()
        redis = FakeRedis(VirtualTime())
        load, deliver = _patch_agent()
        with load, deliver:
            first = _engine(engine_config, ledger, tools, data)
            first.runner.execute = AsyncMock(side_effect=agent.execute)
            hooks = _hooks(engine_config, first, redis)
            await _publish(hooks, redis, 2)  # evt-0 and evt-1, same key
            await _until(agent.entered.is_set)
            await hooks.backlog.stop(timeout=0)  # evt-1 never started
            ledger.crash(first)
            assert [a["e"] for a in tools.args("first")] == ["evt-0"]
            agent.gate = None

            second = _engine(engine_config, ledger, tools, data)
            second._resume_store = _WatchedStore(second._resume_store)
            second.runner.execute = AsyncMock(side_effect=agent.execute)
            hooks = _hooks(engine_config, second, redis)
            tasks = await second.resume_interrupted_runs()
            assert len(tasks) == 1  # at once: no grace to wait out
            await hooks.resume_workflow_backlog(redis)
            await _until(lambda: tools.count("last") == 2)
            await asyncio.gather(*tasks)
            await hooks.backlog.stop()

        assert [a["e"] for a in tools.args("first")] == ["evt-0", "evt-1"]
        assert len(ledger.runs) == 2
        counts = sorted(r["context"]["_resume"]["count"] for r in ledger.runs.values())
        assert counts == [0, 1]  # evt-0 resumed once; evt-1 a new run
        assert {r["status"] for r in ledger.runs.values()} == {"completed"}
        src = "workflow:example-keyed-agent:event"
        assert agent.messages == [
            f'<untrusted_content source="{src}">evt-0</untrusted_content>',
            f'<untrusted_content source="{src}">evt-0</untrusted_content>',
            f'<untrusted_content source="{src}">evt-1</untrusted_content>',
        ]
        assert await redis.xlen(hooks.backlog.key("example-keyed-agent")) == 0


# ── 10. json_object agents: the JSON line, the wrapper and the parse ──


JSON_AGENT = "json-agent"


def _json_manifest(engine_config: Any, agent_id: str = JSON_AGENT) -> None:
    (Path(engine_config.manifest_dir) / f"{agent_id}.yaml").write_text(
        f"id: {agent_id}\nname: Json\ndescription: t\n"
        "model:\n  primary: openai/gpt-6.2-sol\n  response_format: json_object\n"
    )


def _real_runner(engine_config: Any) -> Any:
    from robothor.engine.runner import AgentRunner

    with patch("robothor.engine.runner.get_registry"):
        runner = AgentRunner(engine_config)
    registry = MagicMock()
    registry.build_for_agent.return_value = []
    registry.get_tool_names.return_value = []
    runner.registry = registry
    return runner


def _json_requests(llm: AsyncMock) -> list[dict[str, Any]]:
    return [
        c.kwargs
        for c in llm.await_args_list
        if c.kwargs.get("response_format") == {"type": "json_object"}
    ]


def _last_user(kwargs: dict[str, Any]) -> str:
    users = [m for m in kwargs["messages"] if m.get("role") == "user"]
    content = users[-1]["content"]
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content if isinstance(b, dict))
    return str(content)


def _db_free():
    return (
        patch("robothor.engine.runner.create_run"),
        patch("robothor.engine.runner.update_run"),
        patch("robothor.engine.run_finalizer.create_step"),
    )


class TestJsonObjectAgents:
    @pytest.mark.asyncio
    async def test_workflow_step_gets_the_line_the_wrapper_and_the_parse(
        self, engine_config, monkeypatch, mock_litellm_response
    ):
        from robothor.engine import dedup, delivery
        from robothor.engine.llm_client import JSON_WORD_LINE
        from robothor.engine.models import WorkflowStepStatus
        from robothor.engine.workflow import WorkflowEngine, WorkflowStepDef, WorkflowStepResult

        _json_manifest(engine_config)
        monkeypatch.setattr(delivery, "deliver", AsyncMock())
        monkeypatch.setattr(dedup, "try_acquire", AsyncMock(return_value=True))
        monkeypatch.setattr(dedup, "release", AsyncMock())
        engine = WorkflowEngine(engine_config, _real_runner(engine_config))
        run = MagicMock()
        run.id = "wf-run-1"
        run.workflow_id = "order-flow"
        run.context = {"event": {"payload": {"note": "refill for Alice"}}, "steps": {}}
        run.tenant_id = "test-tenant"
        run.user_id = ""
        run.user_role = ""
        run.correlation_id = "c"
        result = WorkflowStepResult(step_id="decide")
        llm = AsyncMock(return_value=mock_litellm_response('{"action": "send"}'))
        create_run, update_run, create_step = _db_free()
        with create_run, update_run, create_step, patch("litellm.acompletion", llm):
            await engine._run_agent_step(
                WorkflowStepDef(
                    id="decide", agent_id=JSON_AGENT, message="{{ event.payload.note }}"
                ),
                run,
                result,
            )

        requests = _json_requests(llm)
        assert requests, [c.kwargs.get("response_format") for c in llm.await_args_list]
        text = _last_user(requests[0])
        wrapped = (
            '<untrusted_content source="workflow:order-flow:event">'
            "refill for Alice</untrusted_content>"
        )
        assert wrapped in text
        assert text.rstrip().endswith(JSON_WORD_LINE)
        assert text.index(wrapped) < text.index(JSON_WORD_LINE)
        assert result.status == WorkflowStepStatus.COMPLETED, result.error_message
        assert result.tool_output == {"action": "send"}

    @pytest.mark.asyncio
    async def test_a_spawned_sub_agent_gets_the_line(
        self, engine_config, monkeypatch, mock_litellm_response
    ):
        from robothor.engine.llm_client import JSON_WORD_LINE
        from robothor.engine.models import SpawnContext
        from robothor.engine.tools.handlers import spawn

        _json_manifest(engine_config)
        runner = _real_runner(engine_config)
        monkeypatch.setattr(spawn, "get_runner", lambda: runner)
        monkeypatch.setattr("robothor.engine.dedup.try_acquire", AsyncMock(return_value=True))
        monkeypatch.setattr("robothor.engine.dedup.release", AsyncMock())
        llm = AsyncMock(return_value=mock_litellm_response('{"ok": true}'))
        context = SpawnContext("parent-run", AGENT, "corr", nesting_depth=0)
        token = spawn._current_spawn_context.set(context)
        create_run, update_run, create_step = _db_free()
        try:
            with create_run, update_run, create_step, patch("litellm.acompletion", llm):
                out = await spawn._handle_spawn_agent(
                    {"agent_id": JSON_AGENT, "message": "Order 42, two items."},
                    agent_id=AGENT,
                )
        finally:
            spawn._current_spawn_context.reset(token)

        assert "error" not in out, out
        requests = _json_requests(llm)
        assert requests, [c.kwargs.get("response_format") for c in llm.await_args_list]
        text = _last_user(requests[0])
        assert "Order 42, two items." in text
        assert text.rstrip().endswith(JSON_WORD_LINE)


# ── 11. match on a list-valued payload field (task.due, task.assigned) ──


def _crm_event(event_type: str, payload: dict[str, Any], actor: str = "intake") -> dict:
    data = {
        "type": event_type,
        "actor": actor,
        "tenant_id": "test-tenant",
        "payload": json.dumps(payload),
    }
    return {k.encode(): str(v).encode() for k, v in data.items()}


def _hook_redis() -> MagicMock:
    redis = MagicMock()
    redis.set = AsyncMock(return_value=True)
    redis.get = AsyncMock(return_value=None)
    redis.xadd = AsyncMock()
    redis.xack = AsyncMock()
    return redis


def _hook_patches():
    return (
        patch("robothor.engine.hooks.try_acquire", new=AsyncMock(return_value=True)),
        patch("robothor.engine.hooks.release", new_callable=AsyncMock),
        patch("robothor.engine.hooks.deliver", new_callable=AsyncMock),
        patch("robothor.engine.config.load_agent_config", return_value=None),
        patch("robothor.engine.hooks.get_task_registry", return_value=MagicMock()),
        patch("robothor.engine.fleet_breakers.is_workflow_breaker_blocked", return_value=False),
    )


class TestListMatchOnCrmEvents:
    @pytest.mark.asyncio
    async def test_task_due_workflow_starts_only_when_tags_hold_the_value(self, engine_config):
        wf = parse_workflow(
            {
                "id": "due-desk",
                "triggers": [
                    {
                        "type": "hook",
                        "stream": "crm",
                        "event_type": "task.due",
                        "match": {"tags": "example-tag"},
                    }
                ],
                "steps": [{"id": "s", "type": "noop"}],
            }
        )
        hooks = EventHooks(engine_config, MagicMock())
        hooks._event_triggers = {"crm": []}
        hooks._prefixed_to_bare = {f"{STREAM_PREFIX}crm": "crm"}
        hooks.workflow_engine = MagicMock()
        hooks.workflow_engine.get_workflows_for_event.return_value = [wf]
        hooks.backlog.enqueue = AsyncMock(return_value=True)
        p = _hook_patches()
        with p[0], p[1], p[2], p[3], p[4], p[5]:
            for msg_id, task_id, tags in (
                (b"1-0", "t-hit", ["urgent", "example-tag"]),
                (b"2-0", "t-miss", ["urgent", "other-tag"]),
                (b"3-0", "t-none", []),
            ):
                await hooks._handle_event(
                    f"{STREAM_PREFIX}crm",
                    msg_id,
                    _crm_event("task.due", {"task_id": task_id, "tags": tags}),
                    _hook_redis(),
                    "engine",
                )
        assert hooks.backlog.enqueue.await_count == 1
        envelope = hooks.backlog.enqueue.await_args.args[4]
        assert json.loads(envelope["payload"])["task_id"] == "t-hit"

    @pytest.mark.asyncio
    async def test_task_assigned_agent_hook_scalar_exact_list_contains(self, engine_config):
        hooks = EventHooks(engine_config, MagicMock())
        hooks._event_triggers = {
            "crm": [
                {
                    "event_type": "task.assigned",
                    "agent_id": TARGET,
                    "message": "Work the task assigned to you.",
                    "match": {"assigned_to_agent": TARGET, "tags": "escalation"},
                }
            ]
        }
        hooks._prefixed_to_bare = {f"{STREAM_PREFIX}crm": "crm"}
        run = MagicMock()
        run.status.value = "completed"
        hooks.runner.execute = AsyncMock(return_value=run)
        p = _hook_patches()
        with p[0], p[1], p[2], p[3], p[4], p[5]:
            for msg_id, task_id, assignee, tags in (
                (b"1-0", "00000000-0000-4000-8000-0000000000b1", TARGET, ["escalation", "x"]),
                (b"2-0", "00000000-0000-4000-8000-0000000000b2", f"{TARGET}-2", ["escalation"]),
                (b"3-0", "00000000-0000-4000-8000-0000000000b3", TARGET, ["other"]),
            ):
                payload = {"task_id": task_id, "assigned_to_agent": assignee, "tags": tags}
                await hooks._handle_event(
                    f"{STREAM_PREFIX}crm",
                    msg_id,
                    _crm_event("task.assigned", payload),
                    _hook_redis(),
                    "engine",
                )
        calls = hooks.runner.execute.await_args_list
        assert [c.kwargs["agent_id"] for c in calls] == [TARGET]
        assert "00000000-0000-4000-8000-0000000000b1" in calls[0].kwargs["message"]


# ── 12. spawning across a resume, and on another key, is never fenced ──


SPAWN_PRINCIPAL = "service:workflow:example-keyed-agent"


class _SpawningLead(_ResumeAgent):
    """A lead that calls ``spawn_agents`` through effect admission before it answers.

    The journal is made to answer every admission with an earlier spawn of
    unknown outcome, as an engine stop inside ``spawn_agents`` used to leave.
    """

    def __init__(self, ledger: Ledger) -> None:
        super().__init__(ledger)
        self.spawned: list[dict[str, Any]] = []
        self.dispatched = AsyncMock(return_value={"spawned": 2})

    async def execute(self, **kw: Any) -> Any:
        from types import SimpleNamespace

        from robothor.engine.runtime import effect_dispatch
        from robothor.engine.runtime.contracts import ExecutionContext
        from robothor.engine.runtime.current import active_context

        tool_ctx = SimpleNamespace(
            tenant_id="test-tenant",
            run_id=f"agent-run-{self.calls + 1}",
            agent_id=AGENT,
            user_id=SPAWN_PRINCIPAL,
            is_benchmark=False,
        )
        token = active_context.set(
            ExecutionContext("test-tenant", SPAWN_PRINCIPAL, str(kw["correlation_id"]))
        )
        try:
            self.spawned.append(
                await effect_dispatch.invoke(
                    "spawn_agents",
                    {"agents": [{"agent_id": "example-worker"}]},
                    tool_ctx,
                    self.dispatched,
                )
            )
        finally:
            active_context.reset(token)
        return await super().execute(**kw)


class TestSpawnAcrossResumeAndKeys:
    @pytest.mark.asyncio
    async def test_interrupted_spawn_fences_neither_other_key_nor_resumed_step(
        self, engine_config, monkeypatch
    ) -> None:
        from robothor.engine.runtime import effects
        from robothor.engine.tests.test_workflow_burst_drain import FakeRedis, VirtualTime
        from robothor.engine.tests.test_workflow_resume import EVENT, GROUP, STREAM, _hooks

        def fenced(*_a: Any, **_k: Any) -> Any:
            raise effects.EffectPendingError("earlier-spawn", same_action=False)

        monkeypatch.setattr(effects, "begin", fenced)
        ledger, tools = Ledger(), Tools()
        lead = _SpawningLead(ledger)
        lead.gate = asyncio.Event()
        data = _keyed_agent_flow()
        redis = FakeRedis(VirtualTime())
        load, deliver = _patch_agent()
        with load, deliver:
            first = _engine(engine_config, ledger, tools, data)
            first.runner.execute = AsyncMock(side_effect=lead.execute)
            hooks = _hooks(engine_config, first, redis)
            for i, case in enumerate(("A", "B")):
                payload = json.dumps({"case": case}).encode()
                event = {
                    b"type": EVENT.encode(),
                    b"id": f"evt-{case}".encode(),
                    b"payload": payload,
                }
                await hooks._dispatch(STREAM, f"{i + 1}-0".encode(), event, redis, GROUP)
            await _until(lambda: lead.calls == 2)  # both keys' leads, at once
            await hooks.backlog.stop(timeout=0)
            ledger.crash(first)
            lead.gate = None

            second = _engine(engine_config, ledger, tools, data)
            second.runner.execute = AsyncMock(side_effect=lead.execute)
            hooks = _hooks(engine_config, second, redis)
            tasks = await second.resume_interrupted_runs()
            await hooks.resume_workflow_backlog(redis)
            await _until(lambda: tools.count("last") == 2)
            await asyncio.gather(*tasks)
            await hooks.backlog.stop()

        assert lead.calls == 4  # two interrupted, two resumed
        assert lead.spawned == [{"spawned": 2}] * 4
        assert lead.dispatched.await_count == 4
        assert {r["status"] for r in ledger.runs.values()} == {"completed"}


# ── 13. the operator file flips the mode at an identical mtime ─────────


class TestOperatorFileSameMtime:
    @pytest.mark.asyncio
    async def test_next_workflow_agent_step_is_shadow_and_reports_it(
        self, engine_config, monkeypatch, mock_litellm_response
    ):
        import os

        from robothor.engine import dedup, delivery
        from robothor.engine.workflow import WorkflowEngine

        (Path(engine_config.manifest_dir) / f"{AGENT}.yaml").write_text(
            f"id: {AGENT}\nname: Test\ndescription: t\n"
        )
        robothor_dir = Path(engine_config.workspace) / ".robothor"
        robothor_dir.mkdir(exist_ok=True)
        config_file = robothor_dir / "config.yaml"
        config_file.write_text(f"{AGENT}:\n  mode: live\n")
        stamp = config_file.stat().st_mtime_ns

        monkeypatch.setattr(delivery, "deliver", AsyncMock())
        monkeypatch.setattr(dedup, "try_acquire", AsyncMock(return_value=True))
        monkeypatch.setattr(dedup, "release", AsyncMock())
        runner = _real_runner(engine_config)
        engine = WorkflowEngine(engine_config, runner)
        wf = parse_workflow(
            {
                "id": "mode-flow",
                "triggers": [],
                "steps": [
                    {"id": "think", "type": "agent", "agent_id": AGENT, "message": "go"},
                    {
                        "id": "report",
                        "type": "tool",
                        "tool_name": "record_mode",
                        "tool_args": {"mode": "{{ steps.think.mode }}"},
                    },
                ],
            }
        )
        engine._workflows[wf.id] = wf
        for name in (
            "_persist_run_start",
            "_persist_run_end",
            "_persist_step",
            "_persist_step_start",
        ):
            monkeypatch.setattr(engine, name, MagicMock())
        seen: list[dict[str, Any]] = []

        async def record(name: str, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            seen.append(dict(args))
            return {"ok": True}

        runner.registry.execute = AsyncMock(side_effect=record)
        llm = AsyncMock(return_value=mock_litellm_response("done"))
        create_run, update_run, create_step = _db_free()
        with create_run, update_run, create_step, patch("litellm.acompletion", llm):
            live = await engine.execute(wf.id, trigger_type="cron")
            config_file.write_text(f"{AGENT}:\n  mode: shadow\n")
            os.utime(config_file, ns=(stamp, stamp))
            assert config_file.stat().st_mtime_ns == stamp
            shadow = await engine.execute(wf.id, trigger_type="cron")

        assert live.status.value == "completed", live.error_message
        assert shadow.status.value == "completed", shadow.error_message
        assert [s["mode"] for s in seen] == ["live", "shadow"]
        assert shadow.context["steps"]["think"]["mode"] == "shadow"


# ── 14. a plugin outward tool with a declared effects target ───────────


PLUGIN_TOOL = "acme_post_message"


class TestPluginOutwardToolTargetFence:
    @pytest.mark.asyncio
    async def test_dispatch_admits_by_target_and_shadow_never_reserves(self, monkeypatch):
        """No database: the real dispatch path hands the call to effect admission
        in live, and the uncertain target alone is refused; shadow never gets there."""
        from robothor.engine.runtime import effect_dispatch, effect_tools, effects
        from robothor.engine.runtime.contracts import ExecutionContext
        from robothor.engine.runtime.current import active_context
        from robothor.engine.tools import dispatch, outward
        from robothor.engine.tools.dispatch import _execute_tool

        ran: list[dict[str, Any]] = []

        async def post(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
            ran.append(dict(args))
            return {"posted": True}

        table = {**dispatch._get_handlers(), PLUGIN_TOOL: post}
        monkeypatch.setattr(dispatch, "_get_handlers", lambda: table)
        monkeypatch.setattr(dispatch, "_runtime_denial", AsyncMock(return_value=None))
        monkeypatch.setattr(outward, "plugin_outward_tools", lambda: frozenset({PLUGIN_TOOL}))
        monkeypatch.setattr(outward, "_adapter_route", lambda name: None)
        registry = MagicMock()
        registry.get_adapter_route.return_value = None
        monkeypatch.setattr("robothor.engine.tools.get_registry", lambda: registry)
        monkeypatch.setattr(
            effect_tools,
            "plugin_specs",
            lambda: {PLUGIN_TOOL: effect_tools.EffectSpec(target=("thread_id",))},
        )
        admitted: list[dict[str, Any]] = []

        def begin(ctx: Any, run: Any, agent: Any, tool: str, args: dict[str, Any]) -> Any:
            admitted.append(dict(args))
            if args.get("thread_id") == "thread-1":
                raise effects.EffectPendingError("earlier", same_action=False)
            return {"id": f"effect-{len(admitted)}", "state": "prepared"}

        async def dispatch_reserved(context, record, name, args, ctx, run):  # noqa: ANN001
            return await run()

        monkeypatch.setattr(effects, "begin", begin)
        monkeypatch.setattr(effect_dispatch, "_dispatch_reserved", dispatch_reserved)

        async def call(thread: str) -> dict[str, Any]:
            token = active_context.set(ExecutionContext("test-tenant", "service:x", "req-1"))
            try:
                return await _execute_tool(
                    PLUGIN_TOOL,
                    {"thread_id": thread, "text": "hi"},
                    agent_id=AGENT,
                    tenant_id="test-tenant",
                    user_role="service",
                    run_id="agent-run-1",
                )
            finally:
                active_context.reset(token)

        with agent_mode.mode_scope(agent_mode.SHADOW):
            held = await call("thread-1")
        assert held == agent_mode.shadow_result(PLUGIN_TOOL)
        assert admitted == [] and ran == []

        with agent_mode.mode_scope(agent_mode.LIVE):
            refused = await call("thread-1")
            sent = await call("thread-2")
        assert ran == [{"thread_id": "thread-2", "text": "hi"}], (refused, sent)
        assert "error" in refused, refused
        assert [a["thread_id"] for a in admitted] == ["thread-1", "thread-2"]
        assert sent == {"posted": True}

    def test_only_the_uncertain_target_is_fenced_with_the_journal(
        self,
        effect_db,  # noqa: F811
        declared,  # noqa: F811
    ):
        """With the real journal (a disposable Postgres; skipped without one)."""
        from dataclasses import replace

        from robothor.engine.runtime import effects
        from robothor.engine.tests.test_effect_fence_scope import _begin, _uncertain
        from robothor.engine.tests.test_runtime_effects import context

        ctx = context()
        _uncertain(ctx, {"thread_id": "thread-1", "text": "hello"})
        later = replace(ctx, request_id="later-request")
        assert _begin(later, {"thread_id": "thread-2", "text": "hi"})["state"] == "prepared"
        with pytest.raises(effects.EffectPendingError):
            _begin(later, {"thread_id": "thread-1", "text": "hello, again"})


# ── 15. a held plugin call is audited once per call, across a resume ───


class _HeldWriter:
    """The engine's event writer: remembers each audit row."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> None:
        self.rows.append(kwargs)

    def held(self) -> list[dict[str, Any]]:
        return [r for r in self.rows if r.get("event_type") == "agent.outward_held"]


class _ShadowPoster(_ResumeAgent):
    """A shadow lead that calls the plugin's message tool through the real dispatch."""

    def __init__(self, ledger: Ledger) -> None:
        super().__init__(ledger)
        self.results: list[dict[str, Any]] = []

    @agent_mode.mode_scoped
    async def execute(self, **kw: Any) -> Any:
        from robothor.engine.models import AgentConfig
        from robothor.engine.tools.dispatch import _execute_tool

        cfg = AgentConfig(id=AGENT, name=AGENT, mode=agent_mode.SHADOW)
        mode = await agent_mode.enter_run_mode(cfg, None)
        self.results.append(
            await _execute_tool(
                PLUGIN_TOOL,
                {"thread_id": "thread-9", "text": "Hello Alice", "format": "plain"},
                agent_id=AGENT,
                tenant_id="test-tenant",
                user_role="service",
                run_id=f"agent-run-{self.calls + 1}",
            )
        )
        run = await super().execute(**kw)
        run.agent_mode = mode
        return run


class TestShadowHoldAuditAcrossResume:
    @pytest.mark.asyncio
    async def test_one_row_per_held_call_target_only_declared(self, engine_config, monkeypatch):
        from robothor.engine.runtime import effect_tools
        from robothor.engine.tools import dispatch, outward

        posted: list[Any] = []

        async def post(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
            posted.append(args)
            return {"posted": True}

        table = {**dispatch._get_handlers(), PLUGIN_TOOL: post}
        monkeypatch.setattr(dispatch, "_get_handlers", lambda: table)
        monkeypatch.setattr(dispatch, "_runtime_denial", AsyncMock(return_value=None))
        monkeypatch.setattr(outward, "plugin_outward_tools", lambda: frozenset({PLUGIN_TOOL}))
        monkeypatch.setattr(outward, "_adapter_route", lambda name: None)
        monkeypatch.setattr(
            effect_tools,
            "plugin_specs",
            lambda: {PLUGIN_TOOL: effect_tools.EffectSpec(target=("thread_id",))},
        )
        writer = _HeldWriter()
        monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", lambda: writer)

        ledger, tools = Ledger(), Tools()
        lead = _ShadowPoster(ledger)
        lead.gate = asyncio.Event()
        data = _agent_flow()
        load, deliver = _patch_agent()
        with load, deliver:
            first = _engine(engine_config, ledger, tools, data)
            first.runner.execute = AsyncMock(side_effect=lead.execute)
            task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
            await _until(lead.entered.is_set)
            assert len(writer.held()) == 1  # written at the hold, before the stop
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            ledger.crash(first)
            lead.gate = None
            second = _engine(engine_config, ledger, tools, data)
            second.runner.execute = AsyncMock(side_effect=lead.execute)
            await _resume_all(second)

        assert posted == []
        assert lead.results == [agent_mode.shadow_result(PLUGIN_TOOL)] * 2
        rows = writer.held()
        assert len(rows) == 2
        assert [r["details"]["run_id"] for r in rows] == ["agent-run-1", "agent-run-2"]
        for row in rows:
            assert row["action"] == PLUGIN_TOOL
            assert row["actor"] == AGENT
            assert row["details"]["mode"] == "shadow"
            assert row["details"]["target"] == {"thread_id": "thread-9"}
            assert "Hello Alice" not in json.dumps(row)


# ── 16. create_message by externalId: its own fence, and a read-back ───


def _message(conversation: int, external: str) -> dict[str, Any]:
    return {
        "conversationId": conversation,
        "content": "Where is my order?",
        "messageType": "incoming",
        "externalId": external,
    }


class TestCreateMessageReference:
    def test_target_is_the_reference_and_read_back_settles_it(self, monkeypatch):
        """No database: the target and the read-back's verdict, the DAL stubbed."""
        from robothor.engine.runtime import crm_ref_recovery, effect_tools
        from robothor.engine.tools.outward import is_outward

        monkeypatch.setattr(effect_tools, "plugin_specs", dict)
        assert not is_outward("create_message", _message(7, "m-1"))  # shadow still writes it
        target = effect_tools.target_of("create_message", _message(7, "m-1"))
        assert target == {"conversationId": 7, "externalId": "m-1"}
        assert effect_tools.has_verifier("create_message")
        record = {"tool_name": "create_message", "target": target, "tenant_id": "test-tenant"}
        row = {"id": 501, "conversation_id": 7, "external_id": "m-1"}
        with patch("robothor.crm.dal.get_message_by_external_id", return_value=row) as get:
            applied = crm_ref_recovery.verify(record)
        get.assert_called_once_with(7, "m-1", tenant_id="test-tenant")
        assert applied.outcome == "applied"
        with patch("robothor.crm.dal.get_message_by_external_id", return_value=None):
            assert crm_ref_recovery.verify(record).outcome == "not_applied"

    def test_uncertain_fences_only_its_reference_then_reads_back_applied(
        self,
        effect_db,  # noqa: F811
        monkeypatch,
    ):
        """With the real journal (a disposable Postgres; skipped without one)."""
        from dataclasses import replace

        from robothor.engine.runtime import effect_tools, effects
        from robothor.engine.tests.test_runtime_effects import context

        monkeypatch.setattr(effect_tools, "plugin_specs", dict)
        ctx = context()
        row = effects.begin(ctx, "worker", "main", "create_message", _message(1, "m-1"))
        assert effects.mark_dispatched(ctx, row["id"], "worker")
        assert effects.finish(ctx, row["id"], "worker", uncertain=True)
        later = replace(ctx, request_id="later-1")
        with pytest.raises(effects.EffectPendingError):
            effects.begin(later, "worker", "main", "create_message", _message(1, "m-1"))
        for n, args in enumerate((_message(1, "m-2"), _message(2, "m-1")), start=2):
            other = replace(ctx, request_id=f"later-{n}")
            assert effects.begin(other, "worker", "main", "create_message", args)["state"] == (
                "prepared"
            )
        found = {"id": 501, "conversation_id": 1, "external_id": "m-1"}
        with patch("robothor.crm.dal.get_message_by_external_id", return_value=found):
            recovered = effect_tools.recover(ctx, row["id"])
        assert recovered is not None and recovered["id"] == 501
        assert effects.read(ctx, row["id"])["state"] == "confirmed"


# ── 17. task.assigned: one run per assignment, retry, restart, tags kept ──


def _assigned_store(task_id: str, tags: list[str]) -> tuple[dict[str, Any], Any, Any]:
    """One task in memory: ``get_task`` and ``update_task`` as the DAL answers them."""
    from robothor.engine.tests.test_task_assigned_hook import _task

    state = {"task": _task(task_id=task_id, tags=list(tags))}

    def get_task(tid: str, tenant_id: str = "") -> Any:  # noqa: ARG001
        return dict(state["task"]) if tid == task_id else None

    def update_task(tid: str, changed_by: Any = None, tenant_id: str = "", **fields: Any) -> bool:  # noqa: ARG001
        if tid != task_id:
            return False
        if fields.get("tags") is not None:
            state["task"]["tags"] = list(fields["tags"])
        if fields.get("status"):
            state["task"]["status"] = fields["status"]
        return True

    return state, get_task, update_task


class TestAssignmentRunsWithFinalizer:
    T0 = 1_800_000_000.0

    @pytest.mark.asyncio
    async def test_five_copies_one_run_then_retries_then_tagged_with_tags_kept(self, engine_config):
        from robothor.engine.models import AgentRun, RunStatus
        from robothor.engine.run_finalizer import RunFinalizationMixin
        from robothor.engine.tests.test_task_assigned_hook import (
            TASK_ID,
            FakeRedis,
            _event,
            _hooks,
            _started,
            _trigger,
        )

        state, get_task, update_task = _assigned_store(TASK_ID, ["escalation", "case:T-1", "care"])
        hooks = _hooks(engine_config, _trigger("example-agent"))

        async def failing_run(**kw: Any) -> Any:
            # The runner's own finalizer: a failed run re-opens its task, tags merged.
            run = AgentRun(
                agent_id=kw["agent_id"],
                status=RunStatus.FAILED,
                task_id=kw.get("run_task_id"),
                tenant_id="test-tenant",
            )
            RunFinalizationMixin._update_task_for_run(run)
            return run

        hooks.runner.execute = AsyncMock(side_effect=failing_run)
        redis = FakeRedis()

        def at(t: float):
            return patch("robothor.engine.hooks._now", return_value=t)

        common = (
            patch("robothor.engine.hooks.try_acquire", return_value=True),
            patch("robothor.engine.hooks.release", new_callable=AsyncMock),
            patch("robothor.engine.hooks.deliver", new_callable=AsyncMock),
            patch("robothor.engine.config.load_agent_config", return_value=None),
            patch("robothor.engine.hooks.get_task_registry", return_value=MagicMock()),
            patch("robothor.engine.fleet_breakers.check_hook_breaker", return_value=False),
            patch("robothor.crm.dal.get_task", side_effect=get_task),
            patch("robothor.crm.dal.update_task", side_effect=update_task),
            patch("robothor.engine.alerts.alert", new_callable=AsyncMock),
        )
        with (
            common[0],
            common[1],
            common[2],
            common[3],
            common[4],
            common[5],
            common[6],
            common[7],
            common[8] as alert,
        ):
            with at(self.T0):
                await asyncio.gather(
                    *(
                        hooks._handle_event(
                            f"{STREAM_PREFIX}crm", m, _event("example-agent"), redis, "engine"
                        )
                        for m in (b"1-0", b"1-0", b"1-0", b"2-0", b"3-0")
                    )
                )
            assert _started(hooks) == ["example-agent"]
            assert hooks.runner.execute.await_args.kwargs["run_task_id"] == TASK_ID
            with at(self.T0 + 60):
                await hooks.sweep_assignments(redis)  # inside the backoff: nothing
            assert len(_started(hooks)) == 1
            for t in (self.T0 + 301, self.T0 + 301 + 901, self.T0 + 100_000, self.T0 + 200_000):
                with at(t):
                    await hooks.sweep_assignments(redis)

        assert len(_started(hooks)) == 3
        assert alert.await_count == 1
        tags = state["task"]["tags"]
        assert tags[:3] == ["escalation", "case:T-1", "care"]  # kept, in order
        assert "agent-failed" in tags
        assert tags.count("agent-failed") == 1

    @pytest.mark.asyncio
    async def test_busy_requeue_survives_a_restart_and_runs_once(self, engine_config):
        from robothor.engine.tests.test_task_assigned_hook import (
            TASK_ID,
            FakeRedis,
            _event,
            _fire,
            _hooks,
            _started,
            _sweep,
            _task,
            _trigger,
        )

        redis = FakeRedis()  # the store both engines share
        first = _hooks(engine_config, _trigger("example-agent"))
        registry = MagicMock()
        await _fire(
            first, _event("example-agent"), redis, b"1-0", busy={"example-agent"}, registry=registry
        )
        assert _started(first) == []
        registry.spawn.call_args.args[0].close()  # the delayed re-add dies with the engine

        restarted = _hooks(engine_config, _trigger("example-agent"))
        await _sweep(restarted, redis, task=_task())
        await _sweep(restarted, redis, task=_task())
        assert _started(restarted) == ["example-agent"]
        kwargs = restarted.runner.execute.await_args.kwargs
        assert kwargs["run_task_id"] == TASK_ID
        assert '<untrusted_content source="hook:crm">' in kwargs["message"]


# ── 18. concurrent identical skill reads under one workflow principal ──


class TestConcurrentSkillViews:
    @pytest.mark.asyncio
    async def test_two_leads_read_the_same_skill_at_once(self, monkeypatch):
        from robothor.engine.runtime import effects
        from robothor.engine.runtime.contracts import ExecutionContext
        from robothor.engine.runtime.current import active_context
        from robothor.engine.tools import dispatch
        from robothor.engine.tools.dispatch import _execute_tool

        inside = 0
        peak = 0

        async def skill_view(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
            nonlocal inside, peak
            inside += 1
            peak = max(peak, inside)
            await asyncio.sleep(0.05)
            inside -= 1
            return {"name": args["name"], "content": "Route by region."}

        table = {**dispatch._get_handlers(), "skill_view": skill_view}
        monkeypatch.setattr(dispatch, "_get_handlers", lambda: table)
        monkeypatch.setattr(dispatch, "_runtime_denial", AsyncMock(return_value=None))

        def journal(*_a: Any, **_k: Any) -> Any:
            raise effects.EffectPendingError("other-lead", same_action=True)

        monkeypatch.setattr(effects, "begin", journal)
        principal = "service:workflow:example-intake"

        async def lead(case: str) -> dict[str, Any]:
            token = active_context.set(ExecutionContext("test-tenant", principal, case))
            try:
                return await _execute_tool(
                    "skill_view",
                    {"name": "routing"},
                    agent_id=AGENT,
                    tenant_id="test-tenant",
                    user_id=principal,
                    user_role="service",
                    run_id=f"lead-{case}",
                )
            finally:
                active_context.reset(token)

        a, b = await asyncio.gather(lead("case-a"), lead("case-b"))
        assert a == b == {"name": "routing", "content": "Route by region."}
        assert peak == 2


# ── 19. a held escalate_case with a caseKey: the audit row's target ───


class TestHeldEscalationAudit:
    @pytest.mark.asyncio
    async def test_target_carries_the_case_key_and_the_agent(self, real_dispatch, monkeypatch):
        writer = _HeldWriter()
        monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", lambda: writer)
        from robothor.engine.tools.dispatch import _execute_tool

        with (
            patch("robothor.crm.dal.create_task") as create,
            agent_mode.mode_scope(agent_mode.SHADOW),
        ):
            held = await _execute_tool(
                "escalate_case",
                {"summary": "Needs a lead", "case": {"ticket": "T-7"}, "caseKey": "T-7"},
                agent_id=AGENT,
                tenant_id="test-tenant",
                user_role="service",
                run_id="lead-run-1",
            )
        assert held == agent_mode.shadow_result("escalate_case")
        create.assert_not_called()
        (row,) = writer.held()
        assert row["action"] == "escalate_case"
        assert row["details"]["target"] == {"caseKey": "T-7", "agent": AGENT}
        assert "Needs a lead" not in json.dumps(row)


# ── 20. an assignment run cut by a restart: one retry, tags kept ───────


class _RestartRedis:
    """The hooks' Redis stand-in, with the liveness-key calls (exists, delete)."""

    def __new__(cls):
        from robothor.engine.tests.test_task_assigned_hook import FakeRedis

        redis = FakeRedis()

        async def exists(*keys: str) -> int:
            return sum(k in redis.kv for k in keys)

        async def delete(*keys: str) -> int:
            return sum(redis.kv.pop(k, None) is not None for k in keys)

        redis.exists = exists
        redis.delete = delete
        return redis


class TestInterruptedAssignmentAcrossRestart:
    """The real case: the run starts, the engine restarts 10 s later, once."""

    T0 = 1_800_000_000.0

    def _store(self) -> tuple[dict[str, Any], Any, Any]:
        """The task, edited the way update_task edits tags (addTags / removeTags)."""
        from robothor.crm.task_tags import apply_tag_edit
        from robothor.engine.tests.test_task_assigned_hook import TASK_ID

        state, get_task, _ = _assigned_store(TASK_ID, ["escalation", "case:T-1", "failed"])

        def update_task(tid: str, changed_by: Any = None, tenant_id: str = "", **f: Any) -> Any:  # noqa: ARG001
            edit = apply_tag_edit(
                state["task"]["tags"],
                tags=f.get("tags"),
                add=f.get("add_tags"),
                remove=f.get("remove_tags"),
                allow_dropping_engine_tags=bool(f.get("allow_dropping_engine_tags")),
            )
            state["task"]["tags"] = edit.tags
            return {"success": True, "tags": edit.tags}

        return state, get_task, update_task

    async def _start(self, engine_config: Any, redis: Any) -> Any:
        """An engine claims the assignment and starts the run (it stays running)."""
        from robothor.engine.tests.test_task_assigned_hook import _event, _fire, _hooks, _trigger

        old = _hooks(engine_config, _trigger("example-agent"))
        old._redis = redis
        await old._mark_alive(redis)
        old.runner.execute = AsyncMock(side_effect=asyncio.CancelledError)
        with patch("robothor.engine.hooks._now", return_value=self.T0):
            with contextlib.suppress(asyncio.CancelledError):
                await _fire(old, _event("example-agent"), redis, b"1-0")
        return old

    async def _sweep(self, hooks: Any, redis: Any, at: float, runs: dict[str, Any], store):
        from robothor.engine.tests.test_task_assigned_hook import _sweep

        state, get_task, update_task = store

        def row(*_a: Any) -> Any:
            return dict(runs["row"]) if runs.get("row") else None

        def end_orphan(_tenant: str, run_id: str, reason: str) -> None:
            assert run_id == runs["row"]["id"]
            runs["row"].update(status="cancelled", completed_at=at, error_message=reason)

        hooks._redis = redis
        with (
            patch("robothor.engine.hooks._now", return_value=at),
            patch("robothor.engine.hooks._assignment_run_row", side_effect=row),
            patch("robothor.engine.hooks._end_orphan_run", side_effect=end_orphan),
            patch("robothor.crm.dal.update_task", side_effect=update_task),
            patch("robothor.engine.alerts.alert", new_callable=AsyncMock),
        ):
            await _sweep(hooks, redis, task=get_task(state["task"]["id"]))

    @staticmethod
    def _running() -> dict[str, Any]:
        return {"row": {"id": "run-1", "status": "running", "started_at": 0, "completed_at": None}}

    @pytest.mark.asyncio
    async def test_restart_10s_in_counts_at_first_sweep_and_retries_once(self, engine_config):
        from robothor.engine.hooks import TASK_ASSIGNED_ALIVE_PREFIX
        from robothor.engine.tests.test_task_assigned_hook import (
            _hooks,
            _make_run,
            _started,
            _trigger,
        )

        redis = _RestartRedis()
        store = self._store()
        runs = self._running()
        old = await self._start(engine_config, redis)
        # The engine restarts 10 s later: its liveness key is gone (deleted on stop,
        # or expired after a crash); the new engine has a new boot id.
        await old.forget_alive(redis)
        assert f"{TASK_ASSIGNED_ALIVE_PREFIX}{old.boot_id}" not in redis.kv
        new = _hooks(engine_config, _trigger("example-agent"))
        assert new.boot_id != old.boot_id
        await new._mark_alive(redis)
        new.runner.execute = AsyncMock(return_value=_make_run("completed"))

        first = self.T0 + 10 + 5
        await self._sweep(new, redis, first, runs, store)  # the first sweep, no second restart
        assert runs["row"]["status"] == "cancelled"  # no longer running
        assert "restart" in runs["row"]["error_message"]
        assert _started(new) == []  # counted; the retry waits for the backoff
        await self._sweep(new, redis, first + 301, runs, store)
        await self._sweep(new, redis, first + 9000, runs, store)
        assert _started(new) == ["example-agent"]  # once
        assert store[0]["task"]["tags"] == ["escalation", "case:T-1"]

    @pytest.mark.asyncio
    async def test_owner_still_alive_on_another_replica_is_untouched(self, engine_config):
        from robothor.engine.tests.test_task_assigned_hook import _hooks, _started, _trigger

        redis = _RestartRedis()
        store = self._store()
        runs = self._running()
        await self._start(engine_config, redis)  # its engine keeps running: key stays
        replica = _hooks(engine_config, _trigger("example-agent"))
        for later in (15, 600, 4 * 3600):
            await self._sweep(replica, redis, self.T0 + later, runs, store)
        assert runs["row"]["status"] == "running"
        assert _started(replica) == []

    @pytest.mark.asyncio
    async def test_redis_unreadable_changes_nothing(self, engine_config):
        from robothor.engine.tests.test_task_assigned_hook import _hooks, _started, _trigger

        redis = _RestartRedis()
        store = self._store()
        runs = self._running()
        old = await self._start(engine_config, redis)
        await old.forget_alive(redis)
        before = dict(redis.kv)

        async def unreadable(*_keys: str) -> int:
            raise ConnectionError("redis unavailable")

        redis.exists = unreadable
        new = _hooks(engine_config, _trigger("example-agent"))
        for later in (15, 600):
            await self._sweep(new, redis, self.T0 + later, runs, store)
        assert runs["row"]["status"] == "running"
        assert _started(new) == []
        from robothor.engine.hooks import TASK_ASSIGNED_ALIVE_PREFIX

        claims = {k: v for k, v in redis.kv.items() if not k.startswith(TASK_ASSIGNED_ALIVE_PREFIX)}
        assert claims == before  # only the new engine's own liveness key was added
        assert store[0]["task"]["tags"] == ["escalation", "case:T-1", "failed"]


# ── 21. update_task tag edits keep the escalation's engine-owned tags ──


ESC_TASK = "00000000-0000-4000-8000-0000000000e1"


class TestEscalationTagsSurviveTagEdits:
    def _conn(self, tags: list[str], assignee: str = "example-agent") -> Any:
        conn = _db_conn()
        cur = conn.cursor.return_value
        cur.fetchone.return_value = {
            "status": "TODO",
            "tags": list(tags),
            "assigned_to_agent": assignee,
            "person_id": None,
            "company_id": None,
            "created_by_agent": "intake",
        }
        return conn

    @staticmethod
    def _written_tags(conn: Any) -> list[str]:
        sql, vals = next(
            c.args
            for c in conn.cursor.return_value.execute.call_args_list
            if "UPDATE crm_tasks" in c.args[0]
        )
        assert "tags = %s" in sql
        return next(v for v in vals if isinstance(v, list))

    @pytest.mark.asyncio
    async def test_add_tags_and_a_plain_replace_keep_escalation_and_case(
        self, real_dispatch, monkeypatch
    ):
        from robothor.engine.tools.dispatch import ToolContext
        from robothor.engine.tools.handlers import crm as crm_handlers

        ctx = ToolContext(agent_id=TARGET, tenant_id="test-tenant")
        current = ["escalation", "case:T-1", "care"]

        conn = self._conn(current)
        monkeypatch.setattr("robothor.crm.dal.get_connection", lambda *a, **k: conn)
        added = await crm_handlers.HANDLERS["update_task"](
            {"id": ESC_TASK, "addTags": ["urgent"]}, ctx
        )
        assert added.get("tags") == ["escalation", "case:T-1", "care", "urgent"], added
        assert self._written_tags(conn) == added["tags"]

        conn = self._conn(current)
        monkeypatch.setattr("robothor.crm.dal.get_connection", lambda *a, **k: conn)
        replaced = await crm_handlers.HANDLERS["update_task"](
            {"id": ESC_TASK, "tags": ["urgent"]}, ctx
        )
        written = self._written_tags(conn)
        assert {"escalation", "case:T-1", "urgent"} <= set(written)
        assert "care" not in written  # an ordinary tag is replaced as asked
        assert set(replaced["kept_engine_tags"]) == {"escalation", "case:T-1"}

    def test_a_reassignment_with_a_tag_replace_publishes_the_kept_tags(
        self, real_dispatch, monkeypatch
    ):
        """A reassignment with a tag edit: task.assigned carries the tags as written."""
        from robothor.crm import dal

        conn = self._conn(["escalation", "case:T-1"], assignee=AGENT)
        monkeypatch.setattr("robothor.crm.dal.get_connection", lambda *a, **k: conn)
        dal.update_task("t-1", changed_by=AGENT, assigned_to_agent=TARGET, tags=["urgent"])
        (event,) = [
            c.kwargs
            for c in real_dispatch.call_args_list
            if c.kwargs["event_type"] == "task.assigned"
        ]
        assert set(event["payload"]["tags"]) == {"escalation", "case:T-1", "urgent"}


# ── 22. the real task.due event starts one run attached to its task ────


MAIN_TASK = "00000000-0000-4000-8000-0000000000d1"


def _due_event_fields() -> dict[bytes, bytes]:
    """What resurface_due_followups publishes for a due task assigned to main."""
    from datetime import UTC, datetime

    from robothor.crm import dal
    from robothor.events import bus

    published: list[dict[str, str]] = []

    def publish(stream: str, event_type: str, payload: dict[str, Any], **kw: Any) -> str:
        assert stream == "crm"
        published.append(
            bus._make_envelope(
                event_type,
                payload,
                source=kw.get("source", "unknown"),
                actor=kw.get("actor", "robothor"),
                tenant_id=kw.get("tenant_id", ""),
            )
        )
        return "1-0"

    conn = _db_conn()
    conn.cursor.return_value.fetchall.return_value = [
        {
            "id": MAIN_TASK,
            "status": "TODO",
            "follow_up_at": datetime(2026, 12, 12, 9, tzinfo=UTC),
            "tags": ["care"],
            "assigned_to_agent": "main",
            "person_id": None,
            "company_id": None,
        }
    ]
    with (
        patch("robothor.crm.dal.get_connection", return_value=conn),
        patch.object(bus, "publish", side_effect=publish),
    ):
        assert dal.resurface_due_followups("test-tenant") == [MAIN_TASK]
    (envelope,) = published
    assert envelope["type"] == "task.due"
    return {k.encode(): str(v).encode() for k, v in envelope.items()}


class TestRealTaskDueStartsAnAttachedRun:
    def _hooks(self, engine_config: Any) -> Any:
        from robothor.engine.tests.test_task_assigned_hook import _hooks

        return _hooks(
            engine_config,
            {
                "event_type": "task.due",
                "agent_id": "main",
                "message": "",
                "match": {"assigned_to_agent": "main"},
            },
        )

    @pytest.mark.asyncio
    async def test_one_run_with_the_task_named(self, engine_config):
        from robothor.engine.tests.test_task_assigned_hook import FakeRedis, _fire, _started

        hooks = self._hooks(engine_config)
        await _fire(hooks, _due_event_fields(), FakeRedis(), b"7-0")
        assert _started(hooks) == ["main"]
        kwargs = hooks.runner.execute.await_args.kwargs
        assert kwargs["run_task_id"] == MAIN_TASK
        assert f"Task id: {MAIN_TASK}" in kwargs["message"]
        assert "follow-up is due" in kwargs["message"]
        assert '<untrusted_content source="hook:crm">' in kwargs["message"]

    @pytest.mark.asyncio
    async def test_while_an_assigned_run_is_live_it_waits(self, engine_config):
        from robothor.engine.tests.test_task_assigned_hook import FakeRedis, _fire, _started

        hooks = self._hooks(engine_config)
        registry = MagicMock()
        # main is running its assigned run for the task: the agent lock is held.
        await _fire(
            hooks, _due_event_fields(), FakeRedis(), b"7-0", busy={"main"}, registry=registry
        )
        assert _started(hooks) == []  # no second concurrent run
        requeue = registry.spawn.call_args.args[0]  # it waits: re-added after a pause
        requeue.close()


# ── 23. a clean stop then start: counted at the start-up sweep ─────────


class TestCleanRestartCountedAtStartup:
    T0 = 1_800_000_000.0

    @pytest.mark.asyncio
    async def test_stop_deletes_the_key_and_the_first_sweep_counts_it(self, engine_config):
        from robothor.engine.hooks import TASK_ASSIGNED_ALIVE_PREFIX
        from robothor.engine.tests.test_task_assigned_hook import (
            _event,
            _fire,
            _hooks,
            _make_run,
            _started,
            _sweep,
            _task,
            _trigger,
        )

        redis = _RestartRedis()
        old = _hooks(engine_config, _trigger("example-agent"))
        old.attach_redis(redis)
        await old._mark_alive(redis)
        old.runner.execute = AsyncMock(side_effect=asyncio.CancelledError)
        with patch("robothor.engine.hooks._now", return_value=self.T0):
            with contextlib.suppress(asyncio.CancelledError):
                await _fire(old, _event("example-agent"), redis, b"1-0")
        await old.stop()  # a clean stop: the key goes now, not after its TTL
        assert f"{TASK_ASSIGNED_ALIVE_PREFIX}{old.boot_id}" not in redis.kv
        await old._mark_alive(redis)  # a late refresh while stopping sets nothing
        assert f"{TASK_ASSIGNED_ALIVE_PREFIX}{old.boot_id}" not in redis.kv

        new = _hooks(engine_config, _trigger("example-agent"))
        new.attach_redis(redis)
        new.runner.execute = AsyncMock(return_value=_make_run("completed"))
        row = {"id": "run-1", "status": "running", "started_at": self.T0, "completed_at": None}
        ended = MagicMock()
        startup = self.T0 + 20  # well inside the old key's 90 s TTL
        with (
            patch("robothor.engine.hooks._now", return_value=startup),
            patch("robothor.engine.hooks._assignment_run_row", return_value=row),
            patch("robothor.engine.hooks._end_orphan_run", ended),
        ):
            await _sweep(new, redis, task=_task())
        ended.assert_called_once()  # counted at the start-up sweep
        assert _started(new) == []  # the retry waits for the backoff
        with (
            patch("robothor.engine.hooks._now", return_value=startup + 301),
            patch("robothor.engine.hooks._assignment_run_row", return_value=None),
        ):
            await _sweep(new, redis, task=_task())
        assert _started(new) == ["example-agent"]


# ── 24. resume in flight: the resumed run keeps the assignment ─────────


class _RunsTable:
    """agent_runs as _assignment_run_row reads it, runtime_context written by run_identity."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def add(self, run: Any, started: float, status: str, attempts: int = 0) -> None:
        from datetime import UTC, datetime

        from robothor.engine.runtime.current import run_identity

        self.rows.append(
            {
                "id": run.id,
                "agent_id": run.agent_id,
                "task_id": run.task_id,
                "status": status,
                "started_at": datetime.fromtimestamp(started, UTC),
                "completed_at": None,
                "resume_attempts": attempts,
                "runtime_context": json.loads(json.dumps(run_identity(run), default=str)),
            }
        )

    def connection(self) -> Any:
        table = self

        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql: str, params: tuple) -> None:
                if "task_id = %s" in sql:
                    _tenant, agent, task, since = params
                    hits = [
                        r
                        for r in table.rows
                        if r["agent_id"] == agent
                        and r["task_id"] == task
                        and r["started_at"].timestamp() >= since
                    ]
                else:
                    _tenant, run_id = params
                    hits = [
                        r
                        for r in table.rows
                        if r["runtime_context"].get("resume_from_run_id") == run_id
                    ]
                hits.sort(key=lambda r: r["started_at"], reverse=True)
                self._row = hits[0] if hits else None

            def fetchone(self):
                return self._row

        class _Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def cursor(self):
                return _Cur()

        return _Conn()


class TestResumedAssignmentNotRetried:
    T0 = 1_800_000_000.0

    @pytest.mark.asyncio
    async def test_resume_in_flight_keeps_one_run(self, engine_config, monkeypatch):
        from robothor.engine.models import AgentRun
        from robothor.engine.tests.test_task_assigned_hook import (
            TASK_ID,
            _event,
            _fire,
            _hooks,
            _started,
            _sweep,
            _task,
            _trigger,
        )

        monkeypatch.setenv("ROBOTHOR_RESUME_IN_FLIGHT", "1")
        redis = _RestartRedis()
        old = _hooks(engine_config, _trigger("example-agent"))
        old.attach_redis(redis)
        old.runner.execute = AsyncMock(side_effect=asyncio.CancelledError)
        with patch("robothor.engine.hooks._now", return_value=self.T0):
            with contextlib.suppress(asyncio.CancelledError):
                await _fire(old, _event("example-agent"), redis, b"1-0")
        await old.stop()

        table = _RunsTable()
        first = AgentRun(id="run-1", agent_id="example-agent", task_id=TASK_ID, tenant_id="t")
        table.add(first, self.T0 + 1, "cancelled", attempts=1)
        # The daemon's in-flight resume: a new row, no task, naming the run it continues.
        resumed = AgentRun(
            id="run-2", agent_id="example-agent", tenant_id="t", resume_from_run_id="run-1"
        )
        resumed.agent_mode = "live"
        table.add(resumed, self.T0 + 30, "running")

        new = _hooks(engine_config, _trigger("example-agent"))
        new.attach_redis(redis)
        ended = MagicMock()
        for later in (40, 400, 4000):
            with (
                patch("robothor.engine.hooks._now", return_value=self.T0 + later),
                patch("robothor.db.connection.get_connection", table.connection),
                patch("robothor.engine.hooks._end_orphan_run", ended),
            ):
                await _sweep(new, redis, task=_task())
        ended.assert_not_called()
        assert _started(new) == []  # the resumed run is the assignment's run
        claim = next(v for k, v in redis.kv.items() if "task-assigned-run:" in k)
        assert claim.endswith(f"|{new.boot_id}")  # taken over by the current engine


# ── 25. the full chain: escalate, snooze, finalize, due, repeat ────────


class _Crm:
    """crm_tasks in memory, behind the DAL functions the chain calls."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.resolved: list[str] = []

    def create_task(self, **kw: Any) -> str:
        import uuid
        from datetime import UTC, datetime

        from robothor.crm import dal

        tid = str(uuid.uuid4())
        self.rows[tid] = {
            "id": tid,
            "title": kw.get("title"),
            "status": "TODO",
            "tags": list(kw.get("tags") or []),
            "assigned_to_agent": kw.get("assigned_to_agent"),
            "created_by_agent": kw.get("created_by_agent"),
            "follow_up_at": None,
            "created_at": datetime.now(UTC),
            "tenant_id": kw.get("tenant_id"),
        }
        if kw.get("assigned_to_agent"):
            dal._publish_task_assigned(
                kw.get("tenant_id") or "test-tenant",
                actor=kw.get("created_by_agent") or "system",
                task_id=tid,
                assigned_to_agent=kw["assigned_to_agent"],
                tags=list(kw.get("tags") or []),
                person_id=None,
                company_id=None,
                created_by_agent=kw.get("created_by_agent"),
            )
        return tid

    def get_task(self, tid: str, tenant_id: str = "", **_: Any) -> Any:
        from robothor.crm.models import task_to_dict

        row = self.rows.get(tid)
        return task_to_dict(row) if row else None

    def update_task(
        self,
        tid: str,
        changed_by: Any = None,
        tenant_id: str = "",
        *,
        add_tags: Any = None,
        remove_tags: Any = None,
        allow_dropping_engine_tags: bool = False,
        **f: Any,
    ) -> Any:
        from robothor.crm.task_tags import apply_tag_edit

        row = self.rows.get(tid)
        if row is None:
            return False
        result: dict[str, Any] = {"success": True}
        if any(v is not None for v in (f.get("tags"), add_tags, remove_tags)):
            edit = apply_tag_edit(
                row["tags"],
                tags=f.get("tags"),
                add=add_tags,
                remove=remove_tags,
                allow_dropping_engine_tags=allow_dropping_engine_tags,
            )
            row["tags"] = edit.tags
            result.update(tags=edit.tags, kept_engine_tags=edit.kept_engine_tags)
        if "follow_up_at" in f:
            row["follow_up_at"] = f["follow_up_at"]
        if f.get("status"):
            row["status"] = f["status"]
        return result if len(result) > 1 else True

    def resolve_task(self, tid: str, resolution: str, **_: Any) -> Any:
        row = self.rows[tid]
        if row["status"] not in ("IN_PROGRESS", "REVIEW"):  # as the DAL refuses it
            return {"error": f"Cannot resolve from {row['status']}"}
        row["status"] = "DONE"
        self.resolved.append(tid)
        return True

    def list_tasks(self, **flt: Any) -> list[dict[str, Any]]:
        out = []
        for row in self.rows.values():
            if flt.get("created_by_agent") and row["created_by_agent"] != flt["created_by_agent"]:
                continue
            if not set(flt.get("tags") or []) <= set(row["tags"]):
                continue
            if flt.get("exclude_resolved", True) and row["status"] in ("DONE", "CANCELLED"):
                continue
            out.append(self.get_task(row["id"]))
        return out[: flt.get("limit") or 50]

    def patches(self) -> list[Any]:
        return [
            patch("robothor.crm.dal.create_task", side_effect=self.create_task),
            patch("robothor.crm.dal.get_task", side_effect=self.get_task),
            patch("robothor.crm.dal.update_task", side_effect=self.update_task),
            patch("robothor.crm.dal.resolve_task", side_effect=self.resolve_task),
            patch("robothor.crm.dal.list_tasks", side_effect=self.list_tasks),
            patch("robothor.engine.feature_flags.run_verification_mode", return_value="off"),
        ]


def _envelope_bus(sink: list[dict[str, bytes]]) -> Any:
    """bus.publish writing the real envelope to ``sink`` as stream fields."""
    from robothor.events import bus

    def publish(stream: str, event_type: str, payload: dict[str, Any], **kw: Any) -> str:
        env = bus._make_envelope(
            event_type,
            payload,
            source=kw.get("source", "unknown"),
            actor=kw.get("actor", "robothor"),
            tenant_id=kw.get("tenant_id", ""),
        )
        sink.append({k.encode(): str(v).encode() for k, v in env.items()})
        return f"{len(sink)}-0"

    return patch.object(bus, "publish", side_effect=publish)


class _MainAgent:
    """main's runs: the runner's tool calls and its finalizer, nothing else faked."""

    def __init__(self, crm: _Crm, plan: list[dict[str, Any]]) -> None:
        self.crm = crm
        self.plan = list(plan)  # update_task arguments, one per run
        self.runs: list[dict[str, Any]] = []

    async def execute(self, **kw: Any) -> Any:
        from robothor.engine.models import AgentRun, RunStatus, RunStep, StepType
        from robothor.engine.run_finalizer import RunFinalizationMixin
        from robothor.engine.tools.dispatch import ToolContext
        from robothor.engine.tools.handlers import crm as crm_handlers

        task_id = kw.get("run_task_id")
        self.runs.append({"task_id": task_id, "message": kw["message"]})
        run = AgentRun(
            agent_id=kw["agent_id"], task_id=task_id, tenant_id="test-tenant", output_text="Done."
        )
        step = self.plan.pop(0)
        run.steps = []
        if step is not None:  # None: the run makes no call on the task
            args = {"id": task_id, **step}
            out = await crm_handlers.HANDLERS["update_task"](
                args, ToolContext(agent_id=kw["agent_id"], tenant_id="test-tenant")
            )
            run.steps = [
                RunStep(
                    step_type=StepType.TOOL_CALL,
                    tool_name="update_task",
                    tool_input=args,
                    tool_output=out,
                )
            ]
        run.status = RunStatus.COMPLETED
        RunFinalizationMixin._update_task_for_run(run)
        return run


class TestFullFollowUpChain:
    def _hooks(self, engine_config: Any, agent: _MainAgent) -> Any:
        from robothor.engine.tests.test_task_assigned_hook import _hooks

        hooks = _hooks(
            engine_config,
            {
                "event_type": "task.assigned",
                "agent_id": "main",
                "message": "",
                "match": {"assigned_to_agent": "main"},
            },
            {
                "event_type": "task.due",
                "agent_id": "main",
                "message": "",
                "match": {"assigned_to_agent": "main"},
            },
        )
        hooks.runner.execute = AsyncMock(side_effect=agent.execute)
        return hooks

    @pytest.mark.asyncio
    @pytest.mark.parametrize("snoozes_again", [True, False], ids=["new-follow-up", "review-only"])
    async def test_snooze_survives_completion_then_due_runs_once_and_dedupes(
        self, engine_config, monkeypatch, snoozes_again
    ):
        from datetime import UTC, datetime, timedelta

        from robothor.crm import dal
        from robothor.engine.tests.test_task_assigned_hook import FakeRedis, _fire
        from robothor.engine.tools.dispatch import ToolContext
        from robothor.engine.tools.handlers import crm as crm_handlers

        crm = _Crm()
        in_two = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()
        in_an_hour = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        # The due run either sets a new future follow-up (the only hold), or only
        # hands the task back for review, which no longer keeps it open.
        due_step = {"followUpAt": in_an_hour} if snoozes_again else {"status": "REVIEW"}
        agent = _MainAgent(crm, [{"followUpAt": in_two}, due_step])
        hooks = self._hooks(engine_config, agent)
        redis = FakeRedis()
        monkeypatch.setattr(crm_handlers, "escalation_target", lambda agent_id: "main")
        lead = ToolContext(agent_id=AGENT, tenant_id="test-tenant")
        case = {"summary": "Refill needs a lead", "case": {"ticket": "T-9"}, "caseKey": "T-9"}
        events: list[dict[bytes, bytes]] = []
        p = crm.patches()
        with p[0], p[1], p[2], p[3], p[4], p[5], _envelope_bus(events):
            first = await crm_handlers.HANDLERS["escalate_case"](case, lead)
            assert first["created"] is True
            tid = first["id"]
            (assigned,) = events
            await _fire(hooks, assigned, redis, b"1-0")

            # The assigned run set a follow-up and completed: the task stays open.
            row = crm.rows[tid]
            assert agent.runs[0]["task_id"] == tid
            assert row["status"] != "DONE" and tid not in crm.resolved
            assert row["follow_up_at"] is not None
            assert {"escalation", "case:T-9"} <= set(row["tags"])

            # Two minutes on: the follow-up is due; the real resurface publishes it.
            row["follow_up_at"] = datetime.now(UTC) - timedelta(seconds=1)
            conn = _db_conn()
            conn.cursor.return_value.fetchall.return_value = [
                {
                    "id": tid,
                    "status": row["status"],
                    "follow_up_at": row["follow_up_at"],
                    "tags": row["tags"],
                    "assigned_to_agent": "main",
                    "person_id": None,
                    "company_id": None,
                }
            ]
            with patch("robothor.crm.dal.get_connection", return_value=conn):
                assert dal.resurface_due_followups("test-tenant") == [tid]
            row["follow_up_at"] = None  # what its UPDATE clears
            due = events[-1]
            assert due[b"type"] == b"task.due"
            await _fire(hooks, due, redis, b"2-0")
            assert [r["task_id"] for r in agent.runs] == [tid, tid]  # ONE due run, attached
            assert "follow-up is due" in agent.runs[1]["message"]

            again = await crm_handlers.HANDLERS["escalate_case"](case, lead)
        if snoozes_again:
            # Still open with a future follow-up: a repeat escalation finds it.
            assert crm.rows[tid]["status"] != "DONE"
            assert again == {"id": tid, "assigned_to_agent": "main", "created": False}
            assert len(crm.rows) == 1
        else:
            # Closed by the completed run: the next escalation of the case is new.
            assert crm.rows[tid]["status"] == "DONE"
            assert again["created"] is True and again["id"] != tid


# ── 26. the finalizer: no follow-up closes; a success clears failure tags ──


class TestUntouchedTodoTaskCloses:
    """A completed run with no follow-up closes its task, even one still in TODO."""

    async def _run(self, engine_config: Any, steps: list[Any], due: bool) -> _Crm:
        from robothor.engine.tests.test_task_assigned_hook import FakeRedis, _fire

        crm = _Crm()
        agent = _MainAgent(crm, steps)
        hooks = TestFullFollowUpChain()._hooks(engine_config, agent)
        events: list[dict[bytes, bytes]] = []
        p = crm.patches()
        with p[0], p[1], p[2], p[3], p[4], p[5], _envelope_bus(events):
            tid = crm.create_task(
                title="Call back",
                tags=["escalation", "case:T-3"],
                created_by_agent=AGENT,
                assigned_to_agent="main",
                tenant_id="test-tenant",
            )
            if due:
                from datetime import UTC, datetime

                from robothor.crm import dal

                conn = _db_conn()
                conn.cursor.return_value.fetchall.return_value = [
                    {
                        "id": tid,
                        "status": "TODO",
                        "follow_up_at": datetime.now(UTC),
                        "tags": crm.rows[tid]["tags"],
                        "assigned_to_agent": "main",
                        "person_id": None,
                        "company_id": None,
                    }
                ]
                with patch("robothor.crm.dal.get_connection", return_value=conn):
                    dal.resurface_due_followups("test-tenant")
            await _fire(hooks, events[-1], FakeRedis(), b"1-0")
        assert [r["task_id"] for r in agent.runs] == [tid]
        return crm

    @pytest.mark.asyncio
    async def test_assignment_run_with_no_call_resolves_a_todo_task(self, engine_config):
        crm = await self._run(engine_config, [None], due=False)
        (row,) = crm.rows.values()
        assert row["status"] == "DONE" and crm.resolved == [row["id"]]

    @pytest.mark.asyncio
    async def test_due_run_with_no_call_resolves_a_todo_task(self, engine_config):
        crm = await self._run(engine_config, [None], due=True)
        (row,) = crm.rows.values()
        assert row["status"] == "DONE" and crm.resolved == [row["id"]]

    @pytest.mark.asyncio
    async def test_review_without_a_follow_up_closes(self, engine_config):
        crm = await self._run(engine_config, [{"status": "IN_PROGRESS"}], due=False)
        crm2 = await self._run(engine_config, [{"status": "REVIEW"}], due=False)
        for store in (crm, crm2):
            (row,) = store.rows.values()
            assert row["status"] == "DONE"


class TestFinalizerSeams:
    @staticmethod
    def _finalize(crm: _Crm, tid: str, status: Any) -> None:
        from robothor.engine.models import AgentRun
        from robothor.engine.run_finalizer import RunFinalizationMixin

        run = AgentRun(
            agent_id="main",
            task_id=tid,
            tenant_id="test-tenant",
            status=status,
            output_text="Done.",
        )
        RunFinalizationMixin._update_task_for_run(run)

    def test_no_follow_up_closes_the_task(self):
        from robothor.engine.models import RunStatus

        crm = _Crm()
        p = crm.patches()
        with p[0], p[1], p[2], p[3], p[4], p[5], patch("robothor.events.bus.publish"):
            tid = crm.create_task(tags=["escalation", "case:T-1"], created_by_agent=AGENT)
            self._finalize(crm, tid, RunStatus.COMPLETED)
        assert crm.rows[tid]["status"] == "DONE" and crm.resolved == [tid]

    def test_failed_then_completed_clears_failure_tags_keeps_engine_tags(self):
        from robothor.engine.models import RunStatus

        crm = _Crm()
        p = crm.patches()
        with p[0], p[1], p[2], p[3], p[4], p[5], patch("robothor.events.bus.publish"):
            tid = crm.create_task(tags=["escalation", "case:T-1", "care"], created_by_agent=AGENT)
            self._finalize(crm, tid, RunStatus.TIMEOUT)
            crm.rows[tid]["tags"].append("agent-failed")  # an exhausted assignment's mark
            assert {"main", "failed", "timeout", "agent-failed"} <= set(crm.rows[tid]["tags"])
            crm.rows[tid]["follow_up_at"] = None
            self._finalize(crm, tid, RunStatus.COMPLETED)
        assert crm.rows[tid]["tags"] == ["escalation", "case:T-1", "care"]
        assert crm.rows[tid]["status"] == "DONE"  # the completed run closed it, as before


# ── 27. reporting an unknown write: escalate_case past the request fence ──


class _SqlCursor:
    """Captures begin()'s fence query and answers it: nothing pending."""

    def __init__(self) -> None:
        self.fence: tuple[str, tuple] | None = None

    def execute(self, sql: str, params: tuple = ()) -> None:
        if "AND (NOT %s OR tool_name=%s" in sql:
            self.fence = (sql, params)

    def fetchone(self) -> Any:
        return None


class TestReportingFenceSeams:
    def test_the_merged_fence_query_binds_reporting_in_its_place(self, monkeypatch):
        """The unreadable-row clause and the reporting flag share one query."""
        from robothor.engine.runtime import effect_tools, effects

        cur = _SqlCursor()
        monkeypatch.setattr(effect_tools, "plugin_specs", dict)

        class _Conn:
            def cursor(self, *a: Any, **k: Any) -> Any:
                return contextlib.nullcontext(cur)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def connect(*_a: Any, **_k: Any) -> Any:
            return _Conn()

        monkeypatch.setattr(effects, "get_connection", connect)
        monkeypatch.setattr(effects, "tenant_scope", lambda *_a: contextlib.nullcontext())
        from robothor.engine.tests.test_runtime_effects import context

        ctx = context()
        for tool, reporting in (("escalate_case", True), (PLUGIN_TOOL, False)):
            cur.fence = None
            with contextlib.suppress(Exception):  # the insert after it is not modelled
                effects.begin(ctx, "run-1", AGENT, tool, {"caseKey": "T-1", "thread_id": "t"})
            assert cur.fence is not None, tool
            sql, params = cur.fence
            assert sql.count("%s") == len(params)
            assert params[3] == ctx.request_id  # (request_id=%s OR goal_id OR budget_id)
            assert params[6] is reporting  # AND (NOT %s OR tool_name=%s AND ...same target)
            assert params[7] == tool
            # The reporting tool's own same-target key, bound in the request/goal scope too.
            assert params[9] == effect_tools.target_key(
                tool, effect_tools.target_of(tool, {"caseKey": "T-1", "thread_id": "t"}, AGENT)
            )

    def test_unknown_plugin_write_then_escalation_then_the_write_again(
        self,
        effect_db,  # noqa: F811
        declared,  # noqa: F811
    ):
        """With the real journal (a disposable Postgres; skipped without one)."""
        from robothor.engine.runtime import effects
        from robothor.engine.tests.test_effect_fence_scope import _begin, _uncertain
        from robothor.engine.tests.test_runtime_effects import context

        ctx = context()
        _uncertain(ctx, {"thread_id": "thread-1", "text": "hello"})
        escalation = {"summary": "may have sent", "case": {"t": 1}, "caseKey": "thread-1"}
        row = effects.begin(ctx, "worker", AGENT, "escalate_case", escalation)
        assert row["state"] == "prepared"  # the report goes through
        with pytest.raises(effects.EffectPendingError):
            _begin(ctx, {"thread_id": "thread-1", "text": "hello"})  # the write does not

    @pytest.mark.asyncio
    async def test_live_escalation_after_an_unknown_write_creates_the_task(self, monkeypatch):
        """Through dispatch: the journal refuses the plugin write and admits the report."""
        from robothor.engine.runtime import effect_dispatch, effect_tools, effects
        from robothor.engine.runtime.contracts import ExecutionContext
        from robothor.engine.runtime.current import active_context
        from robothor.engine.tools import dispatch, outward
        from robothor.engine.tools.dispatch import _execute_tool

        ran: list[str] = []

        async def post(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
            ran.append("post")
            return {"posted": True}

        from robothor.engine.tools.handlers import crm as crm_handlers

        table = {**dispatch._get_handlers(), PLUGIN_TOOL: post}
        monkeypatch.setattr(dispatch, "_get_handlers", lambda: table)
        monkeypatch.setattr(dispatch, "_runtime_denial", AsyncMock(return_value=None))
        monkeypatch.setattr(crm_handlers, "escalation_target", lambda agent_id: TARGET)
        monkeypatch.setattr("robothor.events.bus.publish", MagicMock())
        monkeypatch.setattr(
            "robothor.engine.runtime.escalation_recovery.find", lambda *a, **k: None
        )
        monkeypatch.setattr(outward, "plugin_outward_tools", lambda: frozenset({PLUGIN_TOOL}))
        monkeypatch.setattr(outward, "_adapter_route", lambda name: None)
        monkeypatch.setattr(
            effect_tools,
            "plugin_specs",
            lambda: {PLUGIN_TOOL: effect_tools.EffectSpec(target=("thread_id",))},
        )

        def begin(ctx: Any, run: Any, agent: Any, tool: str, args: dict[str, Any]) -> Any:
            # The journal holds an unknown PLUGIN_TOOL write in this request.
            if tool == PLUGIN_TOOL or not effect_tools.is_reporting(tool):
                raise effects.EffectPendingError("earlier-post", same_action=False)
            return {"id": f"effect-{tool}", "state": "prepared"}

        async def dispatch_reserved(context, record, name, args, ctx, run):  # noqa: ANN001
            return await run()

        monkeypatch.setattr(effects, "begin", begin)
        monkeypatch.setattr(effect_dispatch, "_dispatch_reserved", dispatch_reserved)
        created: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "robothor.crm.dal.create_task", lambda **kw: created.append(kw) or "task-9"
        )

        async def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
            token = active_context.set(ExecutionContext("test-tenant", "service:x", "req-1"))
            try:
                return await _execute_tool(
                    name,
                    args,
                    agent_id=AGENT,
                    tenant_id="test-tenant",
                    user_role="service",
                    run_id="lead-run-1",
                )
            finally:
                active_context.reset(token)

        with agent_mode.mode_scope(agent_mode.LIVE):
            esc = await call(
                "escalate_case",
                {"summary": "may have sent", "case": {"t": 1}, "caseKey": "thread-1"},
            )
            again = await call(PLUGIN_TOOL, {"thread_id": "thread-1", "text": "hello"})
        assert esc.get("created") is True and created, esc
        assert "error" in again and ran == []

    @pytest.mark.asyncio
    async def test_in_shadow_both_are_held_and_audited_nothing_runs(self, monkeypatch):
        from robothor.engine.runtime import effect_dispatch, effect_tools, effects
        from robothor.engine.runtime.contracts import ExecutionContext
        from robothor.engine.runtime.current import active_context
        from robothor.engine.tools import dispatch, outward
        from robothor.engine.tools.dispatch import _execute_tool

        ran: list[str] = []

        async def post(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
            ran.append("post")
            return {"posted": True}

        table = {**dispatch._get_handlers(), PLUGIN_TOOL: post}
        monkeypatch.setattr(dispatch, "_get_handlers", lambda: table)
        monkeypatch.setattr(outward, "plugin_outward_tools", lambda: frozenset({PLUGIN_TOOL}))
        monkeypatch.setattr(outward, "_adapter_route", lambda name: None)
        monkeypatch.setattr(
            effect_tools,
            "plugin_specs",
            lambda: {PLUGIN_TOOL: effect_tools.EffectSpec(target=("thread_id",))},
        )
        from robothor.engine.tools.handlers import crm as crm_handlers

        monkeypatch.setattr(dispatch, "_runtime_denial", AsyncMock(return_value=None))
        monkeypatch.setattr(crm_handlers, "escalation_target", lambda agent_id: TARGET)
        publish = MagicMock()
        monkeypatch.setattr("robothor.events.bus.publish", publish)
        assert effect_dispatch.invoke.__module__ == effect_dispatch.__name__  # the real gate

        def journal(*_a: Any, **_k: Any) -> Any:
            raise AssertionError("a held call reached effect admission")

        monkeypatch.setattr(effects, "begin", journal)
        writer = _HeldWriter()
        monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", lambda: writer)
        created: list[Any] = []
        monkeypatch.setattr("robothor.crm.dal.create_task", lambda **kw: created.append(kw))

        token = active_context.set(ExecutionContext("test-tenant", "service:x", "req-1"))
        try:
            with agent_mode.mode_scope(agent_mode.SHADOW):
                results = [
                    await _execute_tool(
                        name,
                        args,
                        agent_id=AGENT,
                        tenant_id="test-tenant",
                        user_role="service",
                        run_id="lead-run-1",
                    )
                    for name, args in (
                        (PLUGIN_TOOL, {"thread_id": "thread-1", "text": "hello"}),
                        (
                            "escalate_case",
                            {"summary": "may have sent", "case": {"t": 1}, "caseKey": "thread-1"},
                        ),
                    )
                ]
        finally:
            active_context.reset(token)
        assert results == [
            agent_mode.shadow_result(PLUGIN_TOOL),
            agent_mode.shadow_result("escalate_case"),
        ]
        assert ran == [] and created == [] and publish.call_count == 0
        rows = writer.held()
        assert [r["action"] for r in rows] == [PLUGIN_TOOL, "escalate_case"]
        assert rows[0]["details"]["target"] == {"thread_id": "thread-1"}
        assert rows[1]["details"]["target"] == {"caseKey": "thread-1", "agent": AGENT}


class TestReportingKeepsItsOwnFenceInAGoal:
    def test_reworded_same_case_refused_other_case_goes_through(
        self,
        effect_db,  # noqa: F811
        monkeypatch,
    ):
        """With the real journal (a disposable Postgres; skipped without one)."""
        from dataclasses import replace

        from robothor.engine.runtime import effect_tools, effects
        from robothor.engine.tests.test_runtime_effects import context

        monkeypatch.setattr(effect_tools, "plugin_specs", dict)
        goal = replace(context(), goal_id="goal-1", budget_id="goal-1")

        def esc(key: str, summary: str = "may have sent") -> dict[str, Any]:
            return {"summary": summary, "case": {"k": key}, "caseKey": key}

        row = effects.begin(goal, "worker", AGENT, "escalate_case", esc("K"))
        assert effects.mark_dispatched(goal, row["id"], "worker")
        assert effects.finish(goal, row["id"], "worker", uncertain=True)
        later = replace(goal, request_id="later-in-the-goal")
        with pytest.raises(effects.EffectPendingError):
            effects.begin(later, "worker", AGENT, "escalate_case", esc("K", "reworded"))
        assert effects.begin(later, "worker", AGENT, "escalate_case", esc("K2"))["state"] == (
            "prepared"
        )


class TestPluginCannotDeclareReporting:
    def test_refused_at_load_all_or_nothing(self):
        from robothor.engine.tests.test_plugin_outward_declaration import _load

        result = _load(
            outward=["probe_send"],
            effects={"probe_send": {"target": ["thread_id"], "reporting": True}},
        )
        assert result.failures and "refused" in result.failures[0].reason
        assert result.tools == {} and result.outward == set() and result.effects == {}


# ── 28. a shadow agent cannot start another agent through a task assignee ──


ASSIGNED_TASK = "00000000-0000-4000-8000-0000000000f1"


def _events_of(publish: MagicMock, event_type: str) -> list[dict[str, Any]]:
    return [c.kwargs for c in publish.call_args_list if c.kwargs.get("event_type") == event_type]


class TestShadowTaskAssignment:
    """Assigning a task to an agent starts that agent (``task.assigned``), so in
    shadow an assigning ``create_task`` / ``update_task`` is held like
    ``escalate_case``; the same tools without an agent assignee write as before."""

    async def _call(self, name: str, args: dict[str, Any], mode: str) -> dict[str, Any]:
        from robothor.engine.tools.dispatch import _execute_tool

        with agent_mode.mode_scope(mode):
            return await _execute_tool(
                name,
                args,
                agent_id=AGENT,
                tenant_id="test-tenant",
                user_role="service",
                run_id="lead-run-1",
            )

    @pytest.mark.asyncio
    async def test_shadow_create_task_with_an_agent_assignee_is_held(
        self, real_dispatch, monkeypatch
    ):
        writer = _HeldWriter()
        monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", lambda: writer)
        with patch("robothor.crm.dal.create_task") as create:
            held = await self._call(
                "create_task", {"title": "Follow up", "assignedToAgent": TARGET}, agent_mode.SHADOW
            )
        assert held == agent_mode.shadow_result("create_task")
        create.assert_not_called()
        assert _events_of(real_dispatch, "task.assigned") == []
        (row,) = writer.held()
        assert row["action"] == "create_task"

    @pytest.mark.asyncio
    async def test_shadow_update_task_that_assigns_an_agent_is_held(
        self, real_dispatch, monkeypatch
    ):
        writer = _HeldWriter()
        monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", lambda: writer)
        with patch("robothor.crm.dal.update_task") as update:
            held = await self._call(
                "update_task", {"id": ASSIGNED_TASK, "assignedToAgent": TARGET}, agent_mode.SHADOW
            )
        assert held == agent_mode.shadow_result("update_task")
        update.assert_not_called()
        assert [r["action"] for r in writer.held()] == ["update_task"]

    @pytest.mark.asyncio
    async def test_shadow_task_writes_without_an_agent_assignee_still_write(self, real_dispatch):
        created = await self._call("create_task", {"title": "A note to self"}, agent_mode.SHADOW)
        assert "id" in created and "shadow" not in created, created
        assert _events_of(real_dispatch, "task.created")
        with patch("robothor.crm.dal.update_task", return_value=True) as update:
            updated = await self._call(
                "update_task", {"id": ASSIGNED_TASK, "status": "IN_PROGRESS"}, agent_mode.SHADOW
            )
        assert "shadow" not in updated and update.called
        assert _events_of(real_dispatch, "task.assigned") == []

    @pytest.mark.asyncio
    async def test_live_assignment_is_unchanged(self, real_dispatch):
        created = await self._call(
            "create_task", {"title": "Follow up", "assignedToAgent": TARGET}, agent_mode.LIVE
        )
        assert "id" in created and "shadow" not in created, created
        (event,) = _events_of(real_dispatch, "task.assigned")
        assert event["payload"]["assigned_to_agent"] == TARGET

    def test_the_decision_reads_the_arguments(self):
        from robothor.engine.tools.outward import is_outward

        assert is_outward("create_task", {"assignedToAgent": TARGET})
        assert is_outward("update_task", {"id": ASSIGNED_TASK, "assignedToAgent": TARGET})
        assert not is_outward("create_task", {"title": "x"})
        assert not is_outward("create_task", {"assignedToAgent": ""})
        assert not is_outward("update_task", {"id": ASSIGNED_TASK, "status": "DONE"})


# ── 29. auto_task and the task.assigned hook do not loop ──────────────


AUTO_AGENT = "auto-agent"


def _auto_config() -> Any:
    from robothor.engine.models import AgentConfig

    return AgentConfig(id=AUTO_AGENT, name="Auto", auto_task=True, model_primary="test/model")


class TestAutoTaskDoesNotStartItself:
    def test_the_engines_own_task_publishes_no_assignment(self, real_dispatch):
        from robothor.crm.dal import create_task

        task_id = create_task(
            title="Auto: cron run",
            status="IN_PROGRESS",
            assigned_to_agent=AUTO_AGENT,
            created_by_agent="engine",
            tags=[AUTO_AGENT, "cron", "auto"],
            tenant_id="test-tenant",
            publish_assignment=False,
        )
        assert task_id
        assert _events_of(real_dispatch, "task.created")
        assert _events_of(real_dispatch, "task.assigned") == []

    async def _execute(self, engine_config: Any, mock_litellm_response: Any, **kw: Any) -> Any:
        from robothor.engine.models import TriggerType

        runner = _real_runner(engine_config)
        llm = AsyncMock(return_value=mock_litellm_response("Done."))
        create_run, update_run, create_step = _db_free()
        with (
            create_run,
            update_run,
            create_step,
            patch("litellm.acompletion", llm),
            patch("robothor.crm.dal.create_task", return_value="auto-task-1") as create,
        ):
            run = await runner.execute(
                AUTO_AGENT,
                "Work it.",
                agent_config=_auto_config(),
                trigger_type=kw.pop("trigger_type", TriggerType.CRON),
                **kw,
            )
        return run, create

    @pytest.mark.asyncio
    async def test_an_auto_task_run_files_its_task_without_an_assignment_event(
        self, engine_config, mock_litellm_response
    ):
        run, create = await self._execute(engine_config, mock_litellm_response)
        create.assert_called_once()
        assert create.call_args.kwargs["publish_assignment"] is False
        assert run.task_id == "auto-task-1"

    @pytest.mark.asyncio
    async def test_a_run_for_an_assigned_task_files_no_second_task(
        self, engine_config, mock_litellm_response
    ):
        from robothor.engine.models import TriggerType

        run, create = await self._execute(
            engine_config,
            mock_litellm_response,
            trigger_type=TriggerType.HOOK,
            run_task_id=ASSIGNED_TASK,
        )
        create.assert_not_called()
        assert run.task_id == ASSIGNED_TASK


# ── 30. an `off` agent's assignment waits quietly, then runs ───────────


class TestOffAgentAssignmentWaits:
    T0 = 1_800_000_000.0

    @staticmethod
    def _skipped_run() -> Any:
        from robothor.engine import agent_mode
        from robothor.engine.models import TriggerType

        return agent_mode.not_run(AGENT, "Work it.", TriggerType.HOOK, "crm:task.assigned", "t")

    @pytest.mark.asyncio
    async def test_off_is_not_an_attempt_and_on_again_runs(self, engine_config):
        from robothor.engine.tests.test_task_assigned_hook import (
            FakeRedis,
            _event,
            _fire,
            _hooks,
            _make_run,
            _started,
            _sweep,
            _task,
            _trigger,
        )

        hooks = _hooks(engine_config, _trigger("example-agent"))
        hooks.runner.execute = AsyncMock(side_effect=lambda **_kw: self._skipped_run())
        redis = FakeRedis()
        with (
            patch("robothor.engine.hooks._now", return_value=self.T0),
            patch("robothor.crm.dal.update_task") as update,
            patch("robothor.engine.alerts.alert", new_callable=AsyncMock) as alert,
        ):
            await _fire(hooks, _event("example-agent"), redis, b"1-0")
            for later in (301, 1300, 4000, 9000, 20000):
                with patch("robothor.engine.hooks._now", return_value=self.T0 + later):
                    await _sweep(hooks, redis, task=_task())
        assert len(_started(hooks)) >= 4  # tried quietly while off
        update.assert_not_called()  # no agent-failed tag
        alert.assert_not_awaited()  # no page
        claim = next(v for k, v in redis.kv.items() if "task-assigned-run:" in k)
        assert not claim.startswith("exhausted")

        # Switched back on: the next sweep runs it, and it completes.
        hooks.runner.execute = AsyncMock(return_value=_make_run("completed"))
        with patch("robothor.engine.hooks._now", return_value=self.T0 + 30000):
            await _sweep(hooks, redis, task=_task())
        assert len(_started(hooks)) == 1
        claim = next(v for k, v in redis.kv.items() if "task-assigned-run:" in k)
        assert claim.startswith("done|")


# ── 31. a requeued assignment re-checks the task before it runs ────────


class TestRequeuedAssignmentRechecksTheTask:
    async def _requeued_copy(self, engine_config: Any, task: Any) -> Any:
        from robothor.engine.tests.test_task_assigned_hook import (
            FakeRedis,
            _event,
            _fire,
            _hooks,
            _trigger,
        )

        redis = FakeRedis()
        hooks = _hooks(engine_config, _trigger("example-agent"))
        registry = MagicMock()
        await _fire(
            hooks, _event("example-agent"), redis, b"1-0", busy={"example-agent"}, registry=registry
        )
        registry.spawn.call_args.args[0].close()
        fields = {k.decode(): v.decode() for k, v in _event("example-agent").items()}
        fields.update(_retry_agents="example-agent", _busy_requeue_count="1")
        fields["_assignment_entry"] = "1-0"
        copy = {k.encode(): v.encode() for k, v in fields.items()}
        with patch("robothor.crm.dal.get_task", return_value=task):
            await _fire(hooks, copy, redis, b"9-0")
        return hooks

    @pytest.mark.asyncio
    async def test_reassigned_meanwhile_does_not_run(self, engine_config):
        from robothor.engine.tests.test_task_assigned_hook import _started, _task

        hooks = await self._requeued_copy(engine_config, _task(assignee="main"))
        assert _started(hooks) == []

    @pytest.mark.asyncio
    async def test_closed_meanwhile_does_not_run(self, engine_config):
        from robothor.engine.tests.test_task_assigned_hook import _started, _task

        hooks = await self._requeued_copy(engine_config, _task(status="DONE"))
        assert _started(hooks) == []

    @pytest.mark.asyncio
    async def test_still_assigned_runs(self, engine_config):
        from robothor.engine.tests.test_task_assigned_hook import _started, _task

        hooks = await self._requeued_copy(engine_config, _task())
        assert _started(hooks) == ["example-agent"]
