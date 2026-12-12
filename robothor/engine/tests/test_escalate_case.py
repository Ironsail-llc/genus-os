"""``escalates_to`` at runtime: the ``escalate_case`` tool hands a case to that agent.

The tool creates a CRM task assigned to the calling agent's ``escalates_to``
agent, carrying the case in its body and tagged ``escalation``; the
``task.assigned`` event that creates then starts the target agent through its
hook.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine.config import manifest_to_agent_config
from robothor.engine.models import AgentConfig
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers import crm as crm_handlers

PERSON = "00000000-0000-4000-8000-0000000000a1"
COMPANY = "00000000-0000-4000-8000-0000000000c1"
CASE = {"ticket": "T-1", "asks": ["refill"], "facts": {"clinic": "Example Clinic"}}


@pytest.fixture(autouse=True)
def _no_open_escalation():
    """No escalation task exists yet unless a test says otherwise."""
    with patch("robothor.crm.dal.list_tasks", return_value=[]) as listed:
        yield listed


def _row(**over):
    """A task as the DAL returns it (task_to_dict: camelCase keys)."""
    from robothor.crm.models import task_to_dict

    return task_to_dict({"id": "task-x", "assigned_to_agent": "main", **over})


def _ctx(agent_id: str = "example-agent", **kw) -> ToolContext:
    return ToolContext(agent_id=agent_id, tenant_id="test-tenant", **kw)


async def _call(args, ctx=None):
    return await crm_handlers.HANDLERS["escalate_case"](args, ctx or _ctx())


class TestManifest:
    def test_escalates_to_is_parsed(self):
        config = manifest_to_agent_config({"id": "example-agent", "escalates_to": "main"})
        assert config.escalates_to == "main"

    def test_escalates_to_defaults_to_empty(self):
        config = manifest_to_agent_config({"id": "example-agent"})
        assert config.escalates_to == ""

    def test_escalation_target_reads_the_callers_manifest(self):
        cfg = AgentConfig(id="example-agent", name="Example", escalates_to="main")
        with patch("robothor.engine.config.load_agent_config", return_value=cfg):
            assert crm_handlers.escalation_target("example-agent") == "main"
        with patch("robothor.engine.config.load_agent_config", return_value=None):
            assert crm_handlers.escalation_target("example-agent") == ""


class TestRegistration:
    def test_schema_is_a_core_tool(self):
        from robothor.engine.tools.registry import builtin_schemas

        fn = builtin_schemas()["escalate_case"]["function"]
        params = fn["parameters"]
        assert set(params["required"]) == {"summary", "case"}
        assert params["properties"]["case"]["type"] == "object"
        assert params["properties"]["tags"]["type"] == "array"
        assert {"personId", "companyId"} <= set(params["properties"])

    def test_not_opt_in_so_tools_allowed_offers_it(self):
        from robothor.engine.tools.constants import OPT_IN_TOOLS
        from robothor.engine.tools.registry import ToolRegistry

        assert "escalate_case" not in OPT_IN_TOOLS
        config = AgentConfig(
            id="example-agent",
            name="Example",
            model_primary="test/model",
            tools_allowed=["escalate_case"],
        )
        names = {s["function"]["name"] for s in ToolRegistry().build_for_agent(config)}
        assert "escalate_case" in names

    @staticmethod
    def _reachable(**config):
        """Every tool the agent may call, advertised up front or found by tool_search."""
        from robothor.engine.tools.registry import ToolRegistry

        cfg = AgentConfig(id="example-agent", name="Example", model_primary="test/model", **config)
        return set(ToolRegistry().get_tool_names(cfg))

    def test_agent_without_a_tool_list_or_escalates_to_cannot_reach_it(self):
        assert "escalate_case" not in self._reachable()

    def test_agent_without_a_tool_list_but_with_escalates_to_can_reach_it(self):
        assert "escalate_case" in self._reachable(escalates_to="main")

    @pytest.mark.asyncio
    async def test_benchmark_runs_are_refused_like_other_crm_writes(self):
        with patch("robothor.crm.dal.create_task") as create:
            result = await _call({"summary": "s", "case": CASE}, _ctx(is_benchmark=True))
        assert "error" in result
        create.assert_not_called()


class TestEscalateCase:
    @pytest.mark.asyncio
    async def test_creates_a_task_for_escalates_to_with_the_case(self):
        with (
            patch.object(crm_handlers, "escalation_target", return_value="main"),
            patch("robothor.crm.dal.create_task", return_value="task-1") as create,
        ):
            result = await _call(
                {
                    "summary": "Pharmacy cannot fill the order",
                    "case": CASE,
                    "personId": PERSON,
                    "companyId": COMPANY,
                    "tags": ["desk"],
                }
            )

        assert result["id"] == "task-1"
        assert result["assigned_to_agent"] == "main"
        kwargs = create.call_args.kwargs
        assert kwargs["assigned_to_agent"] == "main"
        assert kwargs["created_by_agent"] == "example-agent"
        assert kwargs["person_id"] == PERSON
        assert kwargs["company_id"] == COMPANY
        assert kwargs["tenant_id"] == "test-tenant"
        assert "escalation" in kwargs["tags"] and "desk" in kwargs["tags"]
        assert "Pharmacy cannot fill the order" in kwargs["title"]
        body = kwargs["body"]
        assert "Pharmacy cannot fill the order" in body
        case_json = body.split("```json\n", 1)[1].split("\n```", 1)[0]
        assert json.loads(case_json) == CASE

    @pytest.mark.asyncio
    async def test_no_escalates_to_is_an_error_and_creates_nothing(self):
        """Acceptance 5."""
        with (
            patch.object(crm_handlers, "escalation_target", return_value=""),
            patch("robothor.crm.dal.create_task") as create,
        ):
            result = await _call({"summary": "s", "case": CASE})
        assert "escalates_to" in result["error"]
        create.assert_not_called()

    @pytest.mark.asyncio
    async def test_case_must_be_an_object(self):
        with (
            patch.object(crm_handlers, "escalation_target", return_value="main"),
            patch("robothor.crm.dal.create_task") as create,
        ):
            result = await _call({"summary": "s", "case": "just text"})
        assert "error" in result
        create.assert_not_called()

    @pytest.mark.asyncio
    async def test_handler_always_assigns_shadow_is_the_dispatchers(self):
        """Shadow mode stops an outward tool before its handler runs; the handler has no mode."""
        ctx = _ctx()
        object.__setattr__(ctx, "mode", "shadow")
        with (
            patch.object(crm_handlers, "escalation_target", return_value="main"),
            patch("robothor.crm.dal.create_task", return_value="task-2") as create,
        ):
            result = await _call({"summary": "s", "case": CASE}, ctx)

        assert create.call_args.kwargs["assigned_to_agent"] == "main"
        assert result == {"id": "task-2", "assigned_to_agent": "main", "created": True}

    @pytest.mark.asyncio
    async def test_case_key_is_tagged_on_the_task(self):
        with (
            patch.object(crm_handlers, "escalation_target", return_value="main"),
            patch("robothor.crm.dal.create_task", return_value="task-3") as create,
        ):
            result = await _call({"summary": "s", "case": CASE, "caseKey": "T-1"})
        assert "case:T-1" in create.call_args.kwargs["tags"]
        assert result == {"id": "task-3", "assigned_to_agent": "main", "created": True}

    @pytest.mark.asyncio
    async def test_without_a_case_key_two_cases_with_the_same_tags_make_two_tasks(
        self, _no_open_escalation
    ):
        """Tags are categories, not a case: without caseKey every call is a new case."""
        _no_open_escalation.return_value = [_row(id="task-old")]
        with (
            patch.object(crm_handlers, "escalation_target", return_value="main"),
            patch("robothor.crm.dal.create_task", side_effect=["task-a", "task-b"]) as create,
        ):
            first = await _call({"summary": "Alice", "case": CASE, "tags": ["refill"]})
            second = await _call({"summary": "Bob", "case": CASE, "tags": ["refill"]})
        assert (first["id"], second["id"]) == ("task-a", "task-b")
        assert create.call_count == 2
        _no_open_escalation.assert_not_called()
        assert not [t for t in create.call_args.kwargs["tags"] if t.startswith("case:")]

    @pytest.mark.asyncio
    async def test_an_open_escalation_for_the_case_is_returned_not_duplicated(
        self, _no_open_escalation
    ):
        _no_open_escalation.return_value = [_row(id="task-old")]
        with (
            patch.object(crm_handlers, "escalation_target", return_value="main"),
            patch("robothor.crm.dal.create_task") as create,
        ):
            result = await _call({"summary": "again", "case": CASE, "caseKey": "T-1"})
        create.assert_not_called()
        assert result == {"id": "task-old", "assigned_to_agent": "main", "created": False}
        kwargs = _no_open_escalation.call_args.kwargs
        assert kwargs["tags"] == ["escalation", "case:T-1"]
        assert kwargs["created_by_agent"] == "example-agent"
        assert kwargs["exclude_resolved"] is True

    @pytest.mark.asyncio
    async def test_no_case_key_and_no_tags_always_creates(self, _no_open_escalation):
        with (
            patch.object(crm_handlers, "escalation_target", return_value="main"),
            patch("robothor.crm.dal.create_task", return_value="task-5"),
        ):
            result = await _call({"summary": "s", "case": CASE})
        _no_open_escalation.assert_not_called()
        assert result["created"] is True

    def test_schema_takes_an_optional_case_key(self):
        from robothor.engine.tools.registry import builtin_schemas

        params = builtin_schemas()["escalate_case"]["function"]["parameters"]
        assert params["properties"]["caseKey"]["type"] == "string"
        assert "caseKey" not in params["required"]

    @pytest.mark.asyncio
    async def test_failed_create_is_reported(self):
        with (
            patch.object(crm_handlers, "escalation_target", return_value="main"),
            patch("robothor.crm.dal.create_task", return_value=None),
        ):
            result = await _call({"summary": "s", "case": CASE})
        assert "error" in result


def _conn():
    cur = MagicMock()
    cur.fetchone.return_value = None
    cur.rowcount = 1
    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    return conn


class TestEscalationStartsTheTarget:
    """Acceptance 4: a task for main exists with the case, and a main run starts."""

    @pytest.mark.asyncio
    async def test_escalate_case_then_hook_starts_main(self, engine_config):
        from robothor.engine.hooks import STREAM_PREFIX, EventHooks
        from robothor.events.bus import _make_envelope

        published: list[dict] = []
        with (
            patch.object(crm_handlers, "escalation_target", return_value="main"),
            patch("robothor.crm.dal.get_connection", return_value=_conn()),
            patch("robothor.crm.dal._safe_audit"),
            patch("robothor.events.bus.publish", side_effect=lambda **kw: published.append(kw)),
        ):
            result = await _call({"summary": "Needs a person", "case": CASE})

        assigned = [p for p in published if p["event_type"] == "task.assigned"]
        assert len(assigned) == 1
        assert assigned[0]["payload"]["assigned_to_agent"] == "main"
        envelope = _make_envelope(
            "task.assigned",
            assigned[0]["payload"],
            source=assigned[0]["source"],
            actor=assigned[0]["actor"],
            tenant_id=assigned[0]["tenant_id"],
        )

        hooks = EventHooks(engine_config, MagicMock())
        hooks._event_triggers = {
            "crm": [
                {
                    "event_type": "task.assigned",
                    "agent_id": "main",
                    "message": "A case was escalated to you.",
                    "match": {"assigned_to_agent": "main"},
                }
            ]
        }
        hooks._prefixed_to_bare = {f"{STREAM_PREFIX}crm": "crm"}
        run = MagicMock()
        run.status = SimpleNamespace(value="completed")
        hooks.runner.execute = AsyncMock(return_value=run)
        redis = AsyncMock()
        redis.set = AsyncMock(return_value=True)
        with (
            patch("robothor.engine.hooks.try_acquire", return_value=True),
            patch("robothor.engine.hooks.release", new_callable=AsyncMock),
            patch("robothor.engine.hooks.deliver", new_callable=AsyncMock),
            patch("robothor.engine.config.load_agent_config", return_value=None),
        ):
            await hooks._handle_event(
                f"{STREAM_PREFIX}crm",
                b"1-0",
                {k.encode(): v.encode() for k, v in envelope.items()},
                redis,
                "engine",
            )

        hooks.runner.execute.assert_awaited_once()
        kwargs = hooks.runner.execute.await_args.kwargs
        assert kwargs["agent_id"] == "main"
        assert f"Task id: {result['id']}" in kwargs["message"]
