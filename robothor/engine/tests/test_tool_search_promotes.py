"""A ``tool_search`` hit becomes a real tool for the rest of the run.

On a deferred run every non-core tool used to be reachable only through
``tool_call``, whose declared schema is ``arguments: {"type": "object"}`` with
no properties. Some models do not manage that free-form nested call: one wrote
multilingual token salad with JSON shards into the arguments instead. So the
top hits of a search (at most three, from the run's own allow-set) join the
advertised toolset with their REAL schemas, and the next model call carries
them: the model calls ``gws_gmail_search`` with ``gws_gmail_search``'s
parameters. ``tool_call`` stays as the fallback and ``tool_describe`` is
unchanged.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml

from robothor.engine.runner import AgentRunner
from robothor.engine.stall_watchdog import _StallWatchdog
from robothor.engine.tools.constants import TOOLSEARCH_TOOLS
from robothor.engine.tools.registry import ToolRegistry, wire_schema

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ROBOTHOR_DEFERRED_TOOLS_THRESHOLD", "ROBOTHOR_DEFERRED_TOOLS_RECENT_RUNS"):
        monkeypatch.delenv(name, raising=False)


def _config(manifest: dict[str, Any]):
    from robothor.engine.config import manifest_to_agent_config

    cfg = manifest_to_agent_config(manifest)
    cfg.planning_enabled = False
    cfg.scratchpad_enabled = False
    cfg.error_feedback = False
    cfg.timeout_seconds = 60
    return cfg


def _broad(registry: ToolRegistry, *, drop: tuple[str, ...] = ()):
    allowed = [n for n in sorted(registry._schemas) if n not in TOOLSEARCH_TOOLS and n not in drop]
    return _config({"id": "broad", "name": "broad", "tools_allowed": allowed})


def _main():
    text = (REPO / "templates/agents/core/main/manifest.template.yaml").read_text()
    return _config(yaml.safe_load(text.replace("{{ timezone }}", "UTC")))


def _response(content=None, tool_calls=None):
    response = MagicMock()
    response.model = "test-model"
    choice = MagicMock()
    choice.message.content = content
    choice.message.tool_calls = tool_calls
    response.choices = [choice]
    usage = MagicMock()
    usage.prompt_tokens = 10
    usage.completion_tokens = 5
    response.usage = usage
    return response


def _call(i: int, name: str, arguments: dict[str, Any]):
    call = MagicMock()
    call.id = f"call_{i}"
    call.function.name = name
    call.function.arguments = json.dumps(arguments)
    return call


async def _drive(
    cfg,
    registry: ToolRegistry,
    calls: list[tuple[str, dict[str, Any]]],
    engine_config,
    **execute_kw: Any,
):
    """Run ``cfg`` with a model that makes ``calls`` in turn, then answers.

    Returns the tool schemas each model call carried, and every tool result.
    """
    from robothor.engine.session import AgentSession

    seen: list[list[dict[str, Any]]] = []
    results: list[dict[str, Any]] = []

    async def llm(**kw):
        if not kw.get("tools"):
            # Not the loop's call: a side call (a classifier, a summary) or the
            # text-only final turn. Neither is what this file is about.
            return _response(content="done")
        seen.append(list(kw["tools"]))
        for message in kw.get("messages") or []:
            if message.get("role") == "tool":
                with contextlib.suppress(TypeError, ValueError):
                    results.append(json.loads(message.get("content") or "{}"))
        i = len(seen) - 1
        if i < len(calls):
            name, args = calls[i]
            return _response(tool_calls=[_call(i, name, args)])
        return _response(content="done")

    async def no_recent(*_a, **_k):
        return frozenset()

    with (
        patch("robothor.engine.runner.get_registry", return_value=registry),
        patch("robothor.engine.tools.registry.get_registry", return_value=registry),
        patch("robothor.engine.recent_tools.recent_tool_names", no_recent),
        patch("asyncio.timeout", lambda *_: contextlib.nullcontext()),
        patch.object(_StallWatchdog, "start", lambda self, task: None),
        patch("robothor.engine.runner.create_run"),
        patch("robothor.engine.runner.update_run"),
        patch("robothor.engine.run_finalizer.create_step"),
        patch("robothor.engine.run_finalizer.update_run"),
        patch.object(AgentSession, "flush_new_steps_sync", lambda self: 0),
        patch("litellm.acompletion", side_effect=llm),
    ):
        runner = AgentRunner(engine_config)
        runner.registry = registry
        await asyncio.wait_for(
            runner.execute(cfg.id, "go", agent_config=cfg, **execute_kw), timeout=60
        )
    return seen, results


def _by_name(schemas: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {s["function"]["name"]: s for s in schemas if "function" in s}


def _search_result(results: list[dict[str, Any]]) -> dict[str, Any]:
    return next(r for r in results if "results" in r and "hint" in r)


class TestASearchHitIsPromoted:
    @pytest.mark.asyncio
    async def test_the_next_call_carries_the_hits_real_schemas(self, engine_config) -> None:
        registry = ToolRegistry()
        cfg = _broad(registry)
        seen, results = await _drive(
            cfg, registry, [("tool_search", {"query": "search my email"})], engine_config
        )

        before, after = _by_name(seen[0]), _by_name(seen[1])
        assert "gws_gmail_search" not in before, "precondition: it was deferred"
        expected = wire_schema(registry.get_schema("gws_gmail_search"))
        assert after["gws_gmail_search"] == expected
        assert after["gws_gmail_search"]["function"]["parameters"]["properties"]

        promoted = _search_result(results)["promoted"]
        assert "gws_gmail_search" in promoted
        assert set(after) - set(before) == set(promoted)
        assert len(after) == len(before) + len(promoted)

    @pytest.mark.asyncio
    async def test_at_most_three_hits_are_promoted(self, engine_config) -> None:
        registry = ToolRegistry()
        cfg = _broad(registry)
        seen, results = await _drive(
            cfg, registry, [("tool_search", {"query": "email", "limit": 10})], engine_config
        )

        promoted = _search_result(results)["promoted"]
        assert 0 < len(promoted) <= 3
        assert len(seen[1]) - len(seen[0]) == len(promoted)

    @pytest.mark.asyncio
    async def test_a_tool_outside_the_allow_set_is_never_promoted(self, engine_config) -> None:
        registry = ToolRegistry()
        cfg = _broad(registry, drop=("gws_gmail_search",))
        seen, results = await _drive(
            cfg, registry, [("tool_search", {"query": "search my email"})], engine_config
        )

        assert "gws_gmail_search" not in _by_name(seen[1])
        assert "gws_gmail_search" not in _search_result(results)["promoted"]
        allowed = set(registry.get_tool_names(cfg))
        assert set(_by_name(seen[1])) - set(_by_name(seen[0])) <= allowed

    def test_a_name_marked_outside_the_allow_set_is_refused_by_the_runner(self) -> None:
        """Defence in depth: whatever marks a name, only the allow-set reaches the wire."""
        from robothor.engine.toolset_prep import with_promoted

        registry = ToolRegistry()
        cfg = _broad(registry, drop=("exec",))
        base = registry.build_for_agent(cfg, recent=frozenset())
        out = with_promoted(registry, cfg, base, {"exec", "gws_gmail_search"})
        names = _by_name(out)
        assert "exec" not in names
        assert "gws_gmail_search" in names


class TestARunWithoutSearchesIsUnchanged:
    @pytest.mark.asyncio
    async def test_main_keeps_its_core_on_every_call(self, engine_config) -> None:
        registry = ToolRegistry()
        seen, _results = await _drive(
            _main(),
            registry,
            [("tool_describe", {"name": "gws_calendar_list"})],
            engine_config,
        )

        assert len(seen) == 2
        assert [len(s) for s in seen] == [35, 35]
        assert _by_name(seen[0]) == _by_name(seen[1])


class TestTheRecheckIsTheRunsOwnAllowSet:
    """Both checks read ONE allow-set: the one the run published.

    The search promotes from the deferred allow-set the runner published for
    this run, which can be wider than the manifest's own set (an owner's tier
    may grant an opt-in tool). The runner's recheck derived its own set from
    the manifest alone, so it dropped what the search had just announced:
    the model was told the tool was added, the schema never reached the wire,
    a direct call was refused, and the next search called it in the toolset.
    """

    @staticmethod
    def _published(names: frozenset[str]):
        from robothor.engine.tools.dispatch import set_deferred_allowed

        return set_deferred_allowed(names)

    def test_a_tool_the_run_was_granted_is_advertised_and_admitted(self) -> None:
        from robothor.engine.tools.constants import OPT_IN_TOOLS
        from robothor.engine.tools.dispatch import clear_deferred_allowed
        from robothor.engine.toolset_prep import promote_into, with_promoted

        registry = ToolRegistry()
        cfg = _broad(registry, drop=tuple(OPT_IN_TOOLS))
        assert "web_render" not in registry.deferred_whitelist(cfg), "precondition"
        base = registry.build_for_agent(cfg, recent=frozenset())
        token = self._published(registry.deferred_whitelist(cfg) | {"web_render"})
        try:
            grown = with_promoted(registry, cfg, base, {"web_render"})
            with patch(
                "robothor.engine.tools.dispatch.get_promoted_tools",
                return_value=frozenset({"web_render"}),
            ):
                _schemas, admitted = promote_into(registry, cfg, base, frozenset(_by_name(base)))
        finally:
            clear_deferred_allowed(token)

        assert _by_name(grown)["web_render"] == wire_schema(registry.get_schema("web_render"))
        assert "web_render" in admitted

    @pytest.mark.asyncio
    async def test_a_run_not_granted_it_never_promotes_or_advertises_it(self) -> None:
        from robothor.engine.tools.constants import OPT_IN_TOOLS
        from robothor.engine.tools.dispatch import ToolContext, clear_deferred_allowed
        from robothor.engine.tools.handlers import toolsearch
        from robothor.engine.toolset_prep import (
            publish_toolset,
            with_promoted,
            withdraw_toolset,
        )

        registry = ToolRegistry()
        cfg = _broad(registry, drop=tuple(OPT_IN_TOOLS))
        base = registry.build_for_agent(cfg, recent=frozenset())
        tokens = publish_toolset(registry, cfg, registry.get_tool_names(cfg), _by_name(base))
        try:
            with patch("robothor.engine.tools.registry.get_registry", return_value=registry):
                found = await toolsearch._tool_search(
                    {"query": "render a web page in a headless browser"},
                    ToolContext(agent_id=cfg.id),
                )
            grown = with_promoted(registry, cfg, base, {"web_render"})
        finally:
            withdraw_toolset(tokens)

        assert "web_render" not in found["promoted"]
        assert "web_render" not in _by_name(grown)
        token = self._published(frozenset({"read_file"}))
        try:
            assert "gws_gmail_search" not in _by_name(
                with_promoted(registry, cfg, base, {"gws_gmail_search"})
            ), "a published allow-set is the boundary, not the manifest's own"
        finally:
            clear_deferred_allowed(token)


class TestASubAgentDoesNotInheritItsParentsPromotionSink:
    """``spawn_agent`` awaits the child's run inline in the parent's task, so
    the child starts with the parent's context, promotion sink included. A
    child that is not deferred has no sink of its own: its searches promote
    nothing, the parent's sink is not written to, and the parent's sink is
    back in place once the child has finished."""

    @staticmethod
    def _registry(defer: bool, grant: set[str]):
        from types import SimpleNamespace

        return SimpleNamespace(
            should_defer=lambda config, **_: defer,
            deferred_whitelist=lambda config, **_: frozenset(grant),
        )

    def test_a_non_deferred_child_of_a_deferred_parent_promotes_nothing(self) -> None:
        from robothor.engine.tools.dispatch import (
            get_promoted_tools,
            promote_tools,
        )
        from robothor.engine.toolset_prep import publish_toolset, withdraw_toolset

        parent_cfg = _config({"id": "parent", "name": "parent", "tools_allowed": ["exec"]})
        child_cfg = _config({"id": "child", "name": "child", "tools_allowed": ["read_file"]})
        parent = publish_toolset(self._registry(True, {"exec", "tool_call"}), parent_cfg, ["exec"])
        try:
            assert promote_tools(["exec"]) == ["exec"], "precondition: the parent has a sink"
            child = publish_toolset(self._registry(False, set()), child_cfg, ["read_file"])
            try:
                assert get_promoted_tools() == frozenset()
                assert promote_tools(["read_file"]) == []
            finally:
                withdraw_toolset(child)
            assert get_promoted_tools() == frozenset({"exec"})
        finally:
            withdraw_toolset(parent)
        assert get_promoted_tools() == frozenset()
