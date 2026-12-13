"""Hooks narrowed by ``match:``: every listed payload field must equal its value.

An agent manifest hook and a workflow hook trigger both take an optional
``match`` mapping. A key may be a dotted path into the event payload. A hook
without ``match`` fires on stream and event type alone, as before.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from robothor.engine import hooks as hooks_module
from robothor.engine.config import manifest_to_agent_config
from robothor.engine.hooks import STREAM_PREFIX, EventHooks, build_event_triggers
from robothor.engine.manifest_schema import validate
from robothor.engine.workflow import parse_workflow


def payload_matches(match, envelope):
    return hooks_module.payload_matches(match, envelope)


def _envelope(payload: dict, event_type: str = "platform.order.created") -> dict:
    return {"type": event_type, "payload": json.dumps(payload)}


class TestPayloadMatches:
    def test_no_match_key_always_matches(self):
        assert payload_matches(None, _envelope({"kind": "b"}))
        assert payload_matches({}, _envelope({"kind": "b"}))

    def test_single_field_must_equal(self):
        assert payload_matches({"kind": "a"}, _envelope({"kind": "a"}))
        assert not payload_matches({"kind": "a"}, _envelope({"kind": "b"}))

    def test_missing_field_does_not_match(self):
        assert not payload_matches({"kind": "a"}, _envelope({"other": "a"}))

    def test_dotted_path_walks_nested_objects(self):
        env = _envelope({"order": {"site": {"region": "north"}}})
        assert payload_matches({"order.site.region": "north"}, env)
        assert not payload_matches({"order.site.region": "south"}, env)
        assert not payload_matches({"order.missing.region": "north"}, env)

    def test_every_entry_must_match(self):
        env = _envelope({"kind": "a", "priority": "high"})
        assert payload_matches({"kind": "a", "priority": "high"}, env)
        assert not payload_matches({"kind": "a", "priority": "low"}, env)

    def test_non_string_values_compare_by_equality(self):
        env = _envelope({"count": 3, "urgent": True})
        assert payload_matches({"count": 3, "urgent": True}, env)
        assert not payload_matches({"count": 4}, env)

    def test_list_field_matches_when_it_contains_the_value(self):
        env = _envelope({"tags": ["desk", "urgent"]})
        assert payload_matches({"tags": "desk"}, env)
        assert not payload_matches({"tags": "billing"}, env)

    def test_list_expected_needs_every_element_present(self):
        env = _envelope({"tags": ["support", "urgent", "renewal"]})
        assert payload_matches({"tags": ["support", "renewal"]}, env)
        assert not payload_matches({"tags": ["desk", "billing"]}, env)

    def test_dotted_path_into_a_list_field(self):
        env = _envelope({"task": {"tags": ["desk"]}})
        assert payload_matches({"task.tags": "desk"}, env)
        assert not payload_matches({"task.tags": "other"}, env)

    def test_scalar_field_keeps_exact_equality(self):
        env = _envelope({"kind": "desk"})
        assert payload_matches({"kind": "desk"}, env)
        assert not payload_matches({"kind": ["desk"]}, env)
        assert not payload_matches({"tags": "desk"}, env)

    def test_unparseable_payload_matches_only_without_match(self):
        env = {"type": "x", "payload": "not json"}
        assert payload_matches(None, env)
        assert not payload_matches({"kind": "a"}, env)


class TestManifestHookMatch:
    def test_hook_match_is_parsed(self):
        config = manifest_to_agent_config(
            {
                "id": "order-desk",
                "hooks": [
                    {
                        "stream": "platform",
                        "event_type": "platform.order.created",
                        "match": {"kind": "a", "order.site": "north"},
                    }
                ],
            }
        )
        assert config.hooks[0].match == {"kind": "a", "order.site": "north"}

    def test_hook_without_match_has_none(self):
        config = manifest_to_agent_config(
            {"id": "order-desk", "hooks": [{"stream": "platform", "event_type": "e"}]}
        )
        assert not config.hooks[0].match

    def test_build_event_triggers_carries_match(self, tmp_path):
        agents_dir = tmp_path / "agents"
        agents_dir.mkdir()
        (agents_dir / "order-desk.yaml").write_text(
            yaml.dump(
                {
                    "id": "order-desk",
                    "hooks": [
                        {
                            "stream": "platform",
                            "event_type": "platform.order.created",
                            "match": {"kind": "a"},
                        }
                    ],
                }
            )
        )
        triggers = build_event_triggers(agents_dir)
        assert triggers["platform"][0]["match"] == {"kind": "a"}

    def test_schema_accepts_match_under_strict(self):
        manifest = {
            "id": "ticket-router",
            "name": "Ticket Router",
            "description": "Routes inbound tickets to the right queue",
            "version": "2026-09-11",
            "department": "operations",
            "model": {"primary": "openrouter/x/y", "fallbacks": ["openrouter/x/z"]},
            "schedule": {"cron": "0 * * * *", "timezone": "UTC", "max_iterations": 10},
            "delivery": {"mode": "none"},
            "hooks": [
                {
                    "stream": "crm",
                    "event_type": "task.assigned",
                    "match": {"assigned_to_agent": "ticket-router"},
                }
            ],
        }
        issues = validate(manifest, strict=True)
        assert not [i for i in issues if "match" in i.path], issues


class TestWorkflowTriggerMatch:
    def test_workflow_trigger_match_is_parsed(self):
        wf = parse_workflow(
            {
                "id": "wf",
                "triggers": [
                    {"type": "hook", "stream": "platform", "event_type": "e", "match": {"k": 1}}
                ],
                "steps": [{"id": "s", "type": "noop"}],
            }
        )
        assert wf.triggers[0].match == {"k": 1}

    def test_a_trigger_whose_match_is_not_a_mapping_is_skipped(self):
        wf = parse_workflow(
            {
                "id": "wf",
                "triggers": [
                    {"type": "hook", "stream": "platform", "event_type": "e", "match": "kind=a"},
                    {"type": "cron", "cron": "0 * * * *"},
                ],
                "steps": [{"id": "s", "type": "noop"}],
            }
        )
        assert [t.type for t in wf.triggers] == ["cron"]


def _make_run(status: str = "completed") -> MagicMock:
    run = MagicMock()
    run.status = SimpleNamespace(value=status)
    return run


class TestAgentHookFiltering:
    """Acceptance 1: given match {kind: a}, events kind a and kind b: only a starts a run."""

    def _hooks(self, engine_config, triggers):
        hooks = EventHooks(engine_config, MagicMock())
        hooks._event_triggers = {"platform": triggers}
        hooks._prefixed_to_bare = {f"{STREAM_PREFIX}platform": "platform"}
        hooks.runner.execute = AsyncMock(return_value=_make_run())
        return hooks

    async def _fire(self, hooks, payload, msg_id=b"1-0"):
        data = {
            b"type": b"platform.order.created",
            b"payload": json.dumps(payload).encode(),
        }
        with (
            patch("robothor.engine.hooks.try_acquire", return_value=True),
            patch("robothor.engine.hooks.release", new_callable=AsyncMock),
            patch("robothor.engine.hooks.deliver", new_callable=AsyncMock),
            patch("robothor.engine.config.load_agent_config", return_value=None),
        ):
            await hooks._handle_event(
                f"{STREAM_PREFIX}platform", msg_id, data, AsyncMock(), "engine"
            )

    @pytest.mark.asyncio
    async def test_only_matching_event_starts_a_run(self, engine_config):
        trigger = {
            "event_type": "platform.order.created",
            "agent_id": "order-desk",
            "message": "m",
            "match": {"kind": "a"},
        }
        hooks = self._hooks(engine_config, [trigger])
        await self._fire(hooks, {"kind": "a"}, b"1-0")
        await self._fire(hooks, {"kind": "b"}, b"2-0")
        assert hooks.runner.execute.await_count == 1

    @pytest.mark.asyncio
    async def test_trigger_without_match_runs_for_every_event(self, engine_config):
        trigger = {"event_type": "platform.order.created", "agent_id": "audit", "message": "m"}
        hooks = self._hooks(engine_config, [trigger])
        await self._fire(hooks, {"kind": "a"}, b"1-0")
        await self._fire(hooks, {"kind": "b"}, b"2-0")
        assert hooks.runner.execute.await_count == 2


class TestWorkflowHookFiltering:
    @pytest.mark.asyncio
    async def test_workflow_tag_match_against_a_tags_list(self, engine_config):
        wf = parse_workflow(
            {
                "id": "wf-desk",
                "triggers": [
                    {
                        "type": "hook",
                        "stream": "crm",
                        "event_type": "task.due",
                        "match": {"tags": "desk"},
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
        hooks._run_workflow = AsyncMock(return_value=None)

        for msg_id, tags in ((b"1-0", ["desk", "x"]), (b"2-0", ["other"])):
            data = {b"type": b"task.due", b"payload": json.dumps({"tags": tags}).encode()}
            await hooks._handle_event(f"{STREAM_PREFIX}crm", msg_id, data, AsyncMock(), "engine")

        assert hooks._run_workflow.await_count == 1

    @pytest.mark.asyncio
    async def test_workflow_runs_only_for_matching_payload(self, engine_config):
        wf = parse_workflow(
            {
                "id": "wf-a",
                "triggers": [
                    {
                        "type": "hook",
                        "stream": "platform",
                        "event_type": "platform.order.created",
                        "match": {"kind": "a"},
                    }
                ],
                "steps": [{"id": "s", "type": "noop"}],
            }
        )
        hooks = EventHooks(engine_config, MagicMock())
        hooks._event_triggers = {"platform": []}
        hooks._prefixed_to_bare = {f"{STREAM_PREFIX}platform": "platform"}
        hooks.workflow_engine = MagicMock()
        hooks.workflow_engine.get_workflows_for_event.return_value = [wf]
        hooks._run_workflow = AsyncMock(return_value=None)

        for msg_id, kind in ((b"1-0", "a"), (b"2-0", "b")):
            data = {
                b"type": b"platform.order.created",
                b"payload": json.dumps({"kind": kind}).encode(),
            }
            await hooks._handle_event(
                f"{STREAM_PREFIX}platform", msg_id, data, AsyncMock(), "engine"
            )

        assert hooks._run_workflow.await_count == 1
        envelope = hooks._run_workflow.await_args.args[3]
        assert json.loads(envelope["payload"]) == {"kind": "a"}
