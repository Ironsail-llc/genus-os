"""An agent's manifest may name the skills it gets.

Skills are one catalogue for the whole instance, narrowed per agent only by
whether the agent holds the skill tools and by each skill's ``tools_required``.
A fleet of narrow agents wants each one to see only the procedures that are its
job. An optional top-level ``skills: [name, ...]`` does that:

* absent: every skill, exactly as before;
* a list: the catalogue in the system prompt, and what ``list_skills``,
  ``skill_view`` and ``invoke_skill`` answer for that agent, are those skills
  (still intersected with the existing filters);
* an empty list: no skills.

A name no skill on the instance answers to is a manifest check failure, the
same as a tool the registry does not know.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime as _real_datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from robothor.engine import config as engine_config_module
from robothor.engine.config import manifest_to_agent_config
from robothor.engine.manifest_schema import validate
from robothor.engine.models import AgentConfig
from robothor.engine.skills import SkillDefinition, build_skill_catalog

if TYPE_CHECKING:
    from pathlib import Path

SKILL_TOOLS = ["invoke_skill", "skill_view", "list_skills", "read_file"]


class _Ctx:
    agent_id = "example-agent"
    tenant_id = "test-tenant"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A workspace with three bundled skills."""
    import robothor.engine.skills as skills_mod
    from robothor.settings import reset_settings

    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    reset_settings()
    skills_mod._skills_cache = None
    skills_mod._meta_cache.clear()
    skills_mod._state_cache.clear()
    engine_config_module._prompt_cache.clear()
    base = tmp_path / "agents" / "skills"
    for name in ("alpha", "beta", "gamma"):
        d = base / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {name} procedure\n---\n\nDo {name}.\n"
        )
    (tmp_path / "brain").mkdir()
    (tmp_path / "brain" / "example.md").write_text("You are example-agent.")
    with patch("robothor.engine.skills.platform_skills_dir", return_value=None):
        yield tmp_path
    skills_mod._skills_cache = None
    skills_mod._meta_cache.clear()
    skills_mod._state_cache.clear()
    engine_config_module._prompt_cache.clear()
    reset_settings()


def _skill(name: str, tools_required: tuple[str, ...] = ()) -> SkillDefinition:
    return SkillDefinition(
        name=name,
        description=f"{name} procedure",
        content=f"Do {name}.",
        path=f"/skills/{name}/SKILL.md",
        tools_required=tools_required,
    )


def _catalog(**kw: Any) -> str:
    skills = {n: _skill(n) for n in ("alpha", "beta", "gamma")}
    skills["mailer"] = _skill("mailer", tools_required=("send_mail",))
    return build_skill_catalog(skills, granted_tools=frozenset(SKILL_TOOLS), **kw)


# ── The manifest field ────────────────────────────────────────────────


class TestManifestField:
    @staticmethod
    def _manifest(**extra: Any) -> dict[str, Any]:
        return {
            "id": "example-agent",
            "name": "Example",
            "description": "Handles one kind of inbound event",
            "version": "2026-12-01",
            "department": "operations",
            "model": {"primary": "openrouter/x/y", "fallbacks": ["openrouter/x/z"]},
            "schedule": {"timezone": "UTC", "max_iterations": 10},
            "delivery": {"mode": "none"},
            **extra,
        }

    def test_absent_means_no_restriction(self):
        assert manifest_to_agent_config(self._manifest()).skills is None

    def test_a_list_is_read(self):
        config = manifest_to_agent_config(self._manifest(skills=["alpha", "beta"]))
        assert config.skills == ("alpha", "beta")

    def test_an_empty_list_is_kept_empty(self):
        assert manifest_to_agent_config(self._manifest(skills=[])).skills == ()

    def test_the_schema_knows_the_field(self):
        issues = validate(self._manifest(skills=["alpha"]), strict=True)
        assert [i for i in issues if i.severity == "error"] == []

    def test_a_string_is_the_wrong_type(self):
        issues = validate(self._manifest(skills="alpha"))
        assert any(i.path == "skills" and i.severity == "error" for i in issues)


class TestManifestCheck:
    def test_an_unknown_skill_fails_like_an_unknown_tool(self):
        from robothor.templates.manifest_checks import check_skills_exist

        result = check_skills_exist({"id": "a", "skills": ["alpha", "nope"]}, {"alpha", "beta"})
        assert result.status == "FAIL"
        assert result.faults == ["unknown skill in skills: 'nope'"]

    def test_known_skills_pass(self):
        from robothor.templates.manifest_checks import check_skills_exist

        result = check_skills_exist({"id": "a", "skills": ["alpha"]}, {"alpha", "beta"})
        assert result.status == "PASS"

    def test_no_list_passes(self):
        from robothor.templates.manifest_checks import check_skills_exist

        assert check_skills_exist({"id": "a"}, {"alpha"}).status == "PASS"

    def test_skipped_when_the_catalogue_is_unavailable(self):
        from robothor.templates.manifest_checks import check_skills_exist

        assert check_skills_exist({"id": "a", "skills": ["x"]}, set()).status == "SKIP"

    def test_validate_agent_runs_it(self, workspace):
        from robothor.templates.manifest_checks import validate_agent

        manifest = {"id": "a", "skills": ["alpha", "nope"]}
        results = validate_agent(manifest, {"a": manifest}, set(), repo_root=workspace, ci=True)
        (skills,) = [r for r in results if r.check_id == "S"]
        assert skills.status == "FAIL"


# ── The catalogue in the system prompt ────────────────────────────────


class TestCatalog:
    def test_absent_list_shows_every_skill(self):
        out = _catalog()
        for name in ("alpha", "beta", "gamma"):
            assert f"/{name} " in out

    def test_a_list_limits_the_catalogue(self):
        out = _catalog(allowed_skills=("alpha", "gamma"))
        assert "/alpha " in out and "/gamma " in out
        assert "/beta " not in out

    def test_an_empty_list_emits_no_catalogue(self):
        assert _catalog(allowed_skills=()) == ""

    def test_the_list_does_not_grant_a_skill_the_tools_rule_out(self):
        out = _catalog(allowed_skills=("alpha", "mailer"))
        assert "/alpha " in out
        assert "/mailer " not in out


def _static(config: AgentConfig, workspace: Path) -> str:
    class _Frozen(_real_datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return _real_datetime(2026, 3, 4, 9, 41, tzinfo=tz)

    with patch.object(engine_config_module, "datetime", _Frozen):
        return engine_config_module.build_system_prompt(config, workspace).static_body


def _agent(**kw: Any) -> AgentConfig:
    return AgentConfig(
        id="example-agent",
        name="Example",
        instruction_file="brain/example.md",
        tools_allowed=list(SKILL_TOOLS),
        timezone="UTC",
        **kw,
    )


class TestSystemPrompt:
    def test_the_prompt_lists_only_the_agents_skills(self, workspace):
        body = _static(_agent(skills=("beta",)), workspace)
        assert "/beta " in body
        assert "/alpha " not in body

    def test_without_a_list_the_prompt_is_unchanged(self, workspace):
        body = _static(_agent(), workspace)
        for name in ("alpha", "beta", "gamma"):
            assert f"/{name} " in body

    def test_the_skill_list_is_part_of_the_cache_stamp(self, workspace):
        # Same agent id, same files: only the list changed. The cached body
        # must not be served for the new list.
        first = _static(_agent(skills=("alpha",)), workspace)
        second = _static(_agent(skills=("gamma",)), workspace)
        assert "/alpha " in first and "/gamma " not in first
        assert "/gamma " in second and "/alpha " not in second


# ── The skill tools ───────────────────────────────────────────────────


def _call(tool: str, args: dict[str, Any], skills: tuple[str, ...] | None) -> dict[str, Any]:
    from robothor.engine.skills import clear_agent_skills, set_agent_skills
    from robothor.engine.tools.handlers.skills import HANDLERS

    async def go() -> dict[str, Any]:
        token = set_agent_skills(skills)
        try:
            return await HANDLERS[tool](args, _Ctx())
        finally:
            clear_agent_skills(token)

    return asyncio.run(go())


class TestSkillTools:
    def test_list_skills_shows_only_the_listed(self, workspace):
        out = _call("list_skills", {}, ("alpha",))
        assert [r["name"] for r in out["skills"]] == ["alpha"]

    def test_list_skills_without_a_list_shows_all(self, workspace):
        out = _call("list_skills", {}, None)
        assert sorted(r["name"] for r in out["skills"]) == ["alpha", "beta", "gamma"]

    def test_an_empty_list_lists_nothing(self, workspace):
        assert _call("list_skills", {}, ())["skills"] == []

    def test_skill_view_accepts_the_name_copied_from_the_catalog(self, workspace):
        catalog = build_skill_catalog(granted_tools={"skill_view"}, allowed_skills=("alpha",))
        line = next(line for line in catalog.splitlines() if line.startswith("- /alpha "))
        displayed = line.split()[1]
        result = _call("skill_view", {"name": displayed}, ("alpha",))
        assert result.get("name") == "alpha"
        assert "Do alpha." in result["content"]

    @pytest.mark.parametrize("name", ["/beta", "//alpha", "/../alpha", "/"])
    def test_catalog_spelling_keeps_the_same_skill_scope(self, workspace, name):
        result = _call("skill_view", {"name": name}, ("alpha",))
        assert "error" in result and "content" not in result

    def test_skill_view_refuses_an_unlisted_skill(self, workspace):
        assert _call("skill_view", {"name": "beta"}, ("alpha",)) == {
            "error": "Skill 'beta' not found"
        }
        assert _call("skill_view", {"name": "alpha"}, ("alpha",))["name"] == "alpha"

    def test_invoke_skill_refuses_an_unlisted_skill(self, workspace):
        out = _call("invoke_skill", {"name": "beta"}, ("alpha",))
        assert out["error"] == "Skill 'beta' not found"
        assert out["available_skills"] == ["alpha"]  # never names what it hides
        assert "Do alpha." in _call("invoke_skill", {"name": "alpha"}, ("alpha",))["content"]

    def test_without_a_list_every_skill_is_invocable(self, workspace):
        assert "Do beta." in _call("invoke_skill", {"name": "beta"}, None)["content"]

    def test_a_refused_skill_counts_no_use(self, workspace):
        _call("skill_view", {"name": "beta"}, ("alpha",))
        state = workspace / "brain" / "skills" / "beta" / "state.json"
        assert not state.exists() or json.loads(state.read_text()).get("usage_count", 0) == 0


class TestPublishedPerRun:
    def test_plan_can_read_skills_from_its_full_grant_without_gaining_write_tools(self, workspace):
        from robothor.engine import skills as skills_mod
        from robothor.engine.tools.dispatch import (
            clear_agent_toolset,
            get_agent_toolset,
            set_agent_toolset,
        )
        from robothor.engine.tools.registry import ToolRegistry
        from robothor.engine.toolset_prep import publish_toolset, withdraw_toolset

        documents = {
            "direct": ("tools_required: [write_file]", "Read the write procedure."),
            "included": ("tools_required: [write_file]", "Read the prerequisite."),
            "parent": ("depends_on: [included]", "Read the parent procedure."),
            "unavailable": ("tools_required: [never_granted]", "Do not show this."),
            "blocked-parent": ("depends_on: [unavailable]", "Do not show this parent."),
        }
        for name, (frontmatter, body) in documents.items():
            path = workspace / "agents" / "skills" / name / "SKILL.md"
            path.parent.mkdir()
            path.write_text(
                f"---\nname: {name}\ndescription: {name} procedure\n{frontmatter}\n---\n\n{body}\n"
            )
        skills_mod._skills_cache = None
        registry = ToolRegistry()
        config = manifest_to_agent_config(
            {
                "id": "example-agent",
                "name": "Example",
                "tools_allowed": ["skill_view", "list_skills", "read_file", "write_file"],
                "skills": ["direct", "parent", "unavailable", "blocked-parent"],
            }
        )
        full = registry.get_tool_names(config)
        readonly = registry.get_readonly_tool_names(config)
        assert "write_file" in full and "write_file" not in readonly
        assert "/direct " in build_skill_catalog(granted_tools=full, allowed_skills=config.skills)
        assert "/parent " in build_skill_catalog(granted_tools=full, allowed_skills=config.skills)
        assert "/unavailable " not in build_skill_catalog(
            granted_tools=full, allowed_skills=config.skills
        )
        assert "/blocked-parent " not in build_skill_catalog(
            granted_tools=full, allowed_skills=config.skills
        )

        tokens = publish_toolset(registry, config, readonly, readonly=True)
        try:
            assert get_agent_toolset() == frozenset(readonly)
            assert (
                "Read the write procedure."
                in _call("skill_view", {"name": "direct"}, config.skills)["content"]
            )
            parent = _call("skill_view", {"name": "parent"}, config.skills)
            assert "Read the parent procedure." in parent["content"]
            assert _call("skill_view", {"name": "included"}, config.skills) == {
                "error": "Skill 'included' not found"
            }
            assert _call("skill_view", {"name": "unavailable"}, config.skills) == {
                "error": "Skill 'unavailable' not found"
            }
            assert _call("skill_view", {"name": "blocked-parent"}, config.skills) == {
                "error": "Skill 'blocked-parent' not found"
            }
            assert get_agent_toolset() == frozenset(readonly)
        finally:
            withdraw_toolset(tokens)
        assert get_agent_toolset() is None
        next_run = set_agent_toolset(frozenset({"skill_view"}))
        try:
            assert _call("skill_view", {"name": "direct"}, config.skills) == {
                "error": "Skill 'direct' not found"
            }
        finally:
            clear_agent_toolset(next_run)

    def test_editor_excludes_a_skill_with_an_unavailable_prerequisite(self, workspace):
        from robothor.engine import operator_skills
        from robothor.engine import skills as skills_mod

        manifest = workspace / "docs" / "agents" / "example-agent.yaml"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            "id: example-agent\nname: Example\n"
            "tools_allowed: [skill_view, read_file]\n"
            "skills: [alpha, beta]\n"
        )
        parent = workspace / "agents" / "skills" / "alpha" / "SKILL.md"
        parent.write_text(
            "---\nname: alpha\ndescription: Parent procedure\n"
            "depends_on: [gamma]\n---\n\nRead the parent.\n"
        )
        prerequisite = workspace / "agents" / "skills" / "gamma" / "SKILL.md"
        prerequisite.write_text(
            "---\nname: gamma\ndescription: Prerequisite procedure\n"
            "tools_required: [write_file]\n---\n\nWrite the record.\n"
        )
        skills_mod._skills_cache = None

        available = operator_skills._available("example-agent")

        assert "beta" in available
        assert "alpha" not in available
        assert operator_skills._available("example-agent", "alpha") == {}

    def test_skill_read_requires_its_declared_tool(self, workspace):
        from robothor.engine import skills as skills_mod
        from robothor.engine.tools.dispatch import clear_agent_toolset, set_agent_toolset

        path = workspace / "agents" / "skills" / "restricted" / "SKILL.md"
        path.parent.mkdir()
        path.write_text(
            "---\nname: restricted\ndescription: Local procedure\n"
            "tools_required: [read_file]\n---\n\nRead the local guide.\n"
        )
        skills_mod._skills_cache = None
        denied = set_agent_toolset(frozenset({"list_skills", "skill_view", "invoke_skill"}))
        try:
            assert "restricted" not in [
                row["name"] for row in _call("list_skills", {}, None)["skills"]
            ]
            assert _call("skill_view", {"name": "restricted"}, None) == {
                "error": "Skill 'restricted' not found"
            }
            assert "error" in _call("skill_view", {"name": "/restricted"}, None)
            invoked = _call("invoke_skill", {"name": "restricted"}, None)
            assert invoked["error"] == "Skill 'restricted' not found"
            assert "restricted" not in invoked["available_skills"]
        finally:
            clear_agent_toolset(denied)

        allowed = set_agent_toolset(frozenset(SKILL_TOOLS))
        try:
            assert "restricted" in [row["name"] for row in _call("list_skills", {}, None)["skills"]]
            assert (
                "Read the local guide."
                in _call("skill_view", {"name": "restricted"}, None)["content"]
            )
            assert (
                "Read the local guide."
                in _call("invoke_skill", {"name": "restricted"}, None)["content"]
            )
        finally:
            clear_agent_toolset(allowed)

    def test_included_skill_requires_its_tool_in_catalog_and_read(self, workspace):
        from robothor.engine import skills as skills_mod
        from robothor.engine.tools.dispatch import clear_agent_toolset, set_agent_toolset

        main = workspace / "agents" / "skills" / "alpha" / "SKILL.md"
        main.write_text(
            "---\nname: alpha\ndescription: Main procedure\n"
            "depends_on: [gamma]\n---\n\nFinish the check.\n"
        )
        included = workspace / "agents" / "skills" / "gamma" / "SKILL.md"
        included.write_text(
            "---\nname: gamma\ndescription: Reference procedure\n"
            "tools_required: [read_file]\n---\n\nRead the local reference.\n"
        )
        skills_mod._skills_cache = None
        names = ("alpha",)
        denied = frozenset({"list_skills", "skill_view", "invoke_skill"})
        assert "/alpha " not in build_skill_catalog(granted_tools=denied, allowed_skills=names)
        token = set_agent_toolset(denied)
        try:
            assert _call("list_skills", {}, names)["skills"] == []
            assert _call("skill_view", {"name": "alpha"}, names) == {
                "error": "Skill 'alpha' not found"
            }
            result = _call("invoke_skill", {"name": "alpha"}, names)
            assert result["error"] == "Skill 'alpha' not found"
            assert result["available_skills"] == []
        finally:
            clear_agent_toolset(token)

        assert "/alpha " in build_skill_catalog(granted_tools=SKILL_TOOLS, allowed_skills=names)
        token = set_agent_toolset(frozenset(SKILL_TOOLS))
        try:
            result = _call("invoke_skill", {"name": "alpha"}, names)
            assert result["content"].index("Read the local reference.") < result["content"].index(
                "Finish the check."
            )
            assert _call("skill_view", {"name": "gamma"}, names) == {
                "error": "Skill 'gamma' not found"
            }
        finally:
            clear_agent_toolset(token)

    def test_the_run_publishes_the_agents_list_and_withdraws_it(self):
        from robothor.engine.skills import agent_skills
        from robothor.engine.tools.registry import ToolRegistry
        from robothor.engine.toolset_prep import publish_toolset, withdraw_toolset

        registry = ToolRegistry()
        cfg = manifest_to_agent_config(
            {"id": "narrow", "name": "narrow", "tools_allowed": SKILL_TOOLS, "skills": ["alpha"]}
        )
        assert agent_skills() is None
        tokens = publish_toolset(registry, cfg, registry.get_tool_names(cfg))
        try:
            assert agent_skills() == frozenset({"alpha"})
        finally:
            withdraw_toolset(tokens)
        assert agent_skills() is None

    def test_an_agent_without_a_list_publishes_no_restriction(self):
        from robothor.engine.skills import agent_skills
        from robothor.engine.tools.registry import ToolRegistry
        from robothor.engine.toolset_prep import publish_toolset, withdraw_toolset

        registry = ToolRegistry()
        cfg = manifest_to_agent_config({"id": "broad", "name": "broad"})
        tokens = publish_toolset(registry, cfg, registry.get_tool_names(cfg))
        try:
            assert agent_skills() is None
        finally:
            withdraw_toolset(tokens)
