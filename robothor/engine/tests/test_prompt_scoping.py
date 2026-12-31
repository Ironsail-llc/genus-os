"""Tests for capability-scoped behavioral rules, skill catalog, principals note, and capability block."""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from robothor.engine.models import AgentConfig, DeliveryMode
from robothor.engine.skills import SkillDefinition, build_skill_catalog
from robothor.engine.toolset_prep import PreparedToolset, principals_note, with_discovery_note

if TYPE_CHECKING:
    from pathlib import Path


def _skill(name: str, desc: str, tools_required: tuple[str, ...] = ()) -> SkillDefinition:
    return SkillDefinition(
        name=name,
        description=desc,
        content=f"# {name}",
        path=f"/tmp/skills/{name}/SKILL.md",
        tools_required=tools_required,
    )


class TestCapabilityScopedBehavioralRules:
    """BEHAVIORAL_RULES split into Universal Core + tool/mode-gated packs."""

    def test_default_call_is_backward_compatible(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_RUN_VERIFICATION_MODE", "off")
        from robothor.engine.prompts import BEHAVIORAL_RULES, behavioral_rules

        assert behavioral_rules() == BEHAVIORAL_RULES

    def test_zero_tool_noninteractive_gets_universal_core_only(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_RUN_VERIFICATION_MODE", "off")
        from robothor.engine.prompts import BEHAVIORAL_RULES, behavioral_rules

        core = behavioral_rules(tools=frozenset(), interactive=False)
        assert len(core) < len(BEHAVIORAL_RULES)
        # Universal core rules present
        assert "Diagnose before pivoting" in core
        assert "Report outcomes faithfully" in core
        assert "Observed evidence outranks names" in core
        assert "Relay a refusal as stated" in core
        # Capability-gated packs absent
        assert "Read before modifying" not in core
        assert "No speculative abstractions" not in core
        assert "execute_code" not in core
        assert "Consult memory for current state" not in core
        assert "send_file" not in core
        assert "In a conversation, look it up" not in core

    def test_coding_tools_unlock_coding_pack(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_RUN_VERIFICATION_MODE", "off")
        from robothor.engine.prompts import behavioral_rules

        rules = behavioral_rules(tools=frozenset({"read_file", "edit_file"}), interactive=False)
        assert "Read before modifying" in rules
        assert "No speculative abstractions" in rules
        assert "No security vulnerabilities" in rules
        assert "Preserve existing patterns" in rules
        assert "Consult memory for current state" not in rules
        assert "send_file" not in rules

    def test_execute_code_unlocks_batching_clause(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_RUN_VERIFICATION_MODE", "off")
        from robothor.engine.prompts import behavioral_rules

        without = behavioral_rules(tools=frozenset({"list_tasks"}), interactive=False)
        with_exec = behavioral_rules(tools=frozenset({"execute_code"}), interactive=False)
        assert "genus_tools" not in without
        assert "execute_code" in with_exec
        assert "genus_tools" in with_exec

    def test_memory_tools_unlock_memory_pack(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_RUN_VERIFICATION_MODE", "off")
        from robothor.engine.prompts import behavioral_rules

        rules = behavioral_rules(tools=frozenset({"search_memory"}), interactive=False)
        assert "Consult memory for current state" in rules

    def test_vision_and_file_tools_unlock_vision_pack(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_RUN_VERIFICATION_MODE", "off")
        from robothor.engine.prompts import behavioral_rules

        rules = behavioral_rules(tools=frozenset({"view_image"}), interactive=False)
        assert "send_file" in rules
        assert "analyze_image" in rules

    def test_interactive_unlocks_conversational_pack(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_RUN_VERIFICATION_MODE", "off")
        from robothor.engine.prompts import behavioral_rules

        non_interactive = behavioral_rules(tools=frozenset(), interactive=False)
        interactive = behavioral_rules(tools=frozenset(), interactive=True)
        assert "In a conversation, look it up" not in non_interactive
        assert "In a conversation, look it up" in interactive
        assert "(rule 22)" not in non_interactive


class TestToolScopedSkillCatalog:
    """build_skill_catalog gates on invoke_skill/skill_view and filters by tools_required."""

    def test_emits_nothing_without_skill_tools(self):
        skills = {"daily-check": _skill("daily-check", "Run daily health check")}
        out = build_skill_catalog(skills, granted_tools=frozenset({"read_file", "list_tasks"}))
        assert out == ""

    def test_filters_skills_by_tools_required(self):
        skills = {
            "pure-skill": _skill("pure-skill", "No extra tools needed"),
            "mail-skill": _skill("mail-skill", "Triage mail", tools_required=("gws_gmail_search",)),
            "code-skill": _skill("code-skill", "Review PR", tools_required=("read_file", "exec")),
        }
        granted = frozenset({"invoke_skill", "read_file"})
        with patch.dict(os.environ, {}, clear=True):
            out = build_skill_catalog(skills, granted_tools=granted)
        assert "pure-skill" in out
        assert "mail-skill" not in out
        assert "code-skill" not in out

    def test_lean_catalog_is_default_on(self):
        skills = {"triage": _skill("triage", "Triage incoming alerts")}
        with patch.dict(os.environ, {}, clear=True):
            out = build_skill_catalog(skills, granted_tools=frozenset({"skill_view"}))
        assert "- /triage — Triage incoming alerts" in out
        assert "**triage**" not in out

    def test_invoke_skill_without_skill_view_uses_legacy_catalog(self):
        skills = {"triage": _skill("triage", "Triage incoming alerts")}
        with patch.dict(os.environ, {}, clear=True):
            out = build_skill_catalog(skills, granted_tools=frozenset({"invoke_skill"}))
        assert "**triage**" in out
        assert "skill_view" not in out

    @pytest.mark.parametrize("lean", ["1", "0"])
    def test_view_only_prompt_after_invoke_is_removed(self, tmp_path: Path, monkeypatch, lean):
        from robothor.engine import config as engine_config
        from robothor.engine import skills as skills_mod

        monkeypatch.setenv("ROBOTHOR_RIP_3_ENABLED", lean)
        monkeypatch.delenv("ROBOTHOR_DISABLE_ALL_RIPS", raising=False)
        monkeypatch.setattr(engine_config, "_prompt_cache", {})
        skills = {
            "triage": _skill("triage", "Triage incoming alerts"),
            "other": _skill("other", "Other instructions"),
        }
        monkeypatch.setattr(skills_mod, "load_skills", lambda: skills)
        agent = AgentConfig(
            id="reader",
            name="Reader",
            tools_allowed=["invoke_skill", "skill_view"],
            skills=("triage",),
        )

        def prompt() -> str:
            return engine_config.build_system_prompt(agent, tmp_path).static_body

        assert "invoke_skill" in prompt()
        agent.tools_allowed = ["skill_view"]
        current = prompt()
        assert "triage" in current
        assert "Other instructions" not in current
        assert "invoke_skill" not in current
        assert "skill_view" in current
        agent.tools_allowed = ["invoke_skill"]
        assert "invoke_skill" in prompt()
        assert "skill_view" not in prompt()

    def test_prompt_cache_invalidates_on_skill_change(self, tmp_path: Path, monkeypatch):
        from robothor.engine import config as engine_config
        from robothor.engine import skills as skills_mod

        brain = tmp_path / "brain"
        brain.mkdir()
        (brain / "agent.md").write_text("You are an assistant.")
        skill_dir = tmp_path / "skills"
        s1 = skill_dir / "alpha"
        s1.mkdir(parents=True)
        (s1 / "SKILL.md").write_text("---\nname: alpha\ndescription: First skill\n---\nBody")

        monkeypatch.setattr(skills_mod, "skill_search_paths", lambda: (skill_dir,))
        engine_config._prompt_cache.clear()
        skills_mod._skills_cache = None

        cfg = AgentConfig(
            id="skill-cache-test",
            name="Skill Cache Test",
            instruction_file="brain/agent.md",
            tools_allowed=["invoke_skill", "skill_view"],
            timezone="UTC",
        )
        first = engine_config.build_system_prompt(cfg, tmp_path).static_body
        assert "alpha" in first

        # Add a second skill without touching brain/agent.md
        time.sleep(0.02)
        s2 = skill_dir / "beta"
        s2.mkdir(parents=True)
        (s2 / "SKILL.md").write_text("---\nname: beta\ndescription: Second skill\n---\nBody")

        second = engine_config.build_system_prompt(cfg, tmp_path).static_body
        assert "beta" in second
        engine_config._prompt_cache.clear()


class TestPrincipalsNoteGating:
    """principals_note is gated on mail/calendar/drive tools when tools are known."""

    def test_unknown_tools_preserves_existing_note(self):
        note = principals_note()
        assert "separate principal" in note

    def test_non_workspace_tools_returns_empty(self):
        assert principals_note(tools=["read_file", "list_tasks", "exec"]) == ""

    @pytest.mark.parametrize("tool", ["gws_gmail_search", "gws_calendar_list", "drive_list"])
    def test_workspace_tools_emit_note(self, tool: str):
        note = principals_note(tools=["read_file", tool])
        assert "separate principal" in note

    def test_with_discovery_note_skips_principals_for_non_workspace_agent(self):
        prepared = PreparedToolset(
            tool_schemas=[],
            tool_names=["read_file", "list_tasks"],
            system_prompt="",
        )
        assert with_discovery_note("", prepared) == ""

    def test_with_discovery_note_includes_principals_for_workspace_agent(self):
        prepared = PreparedToolset(
            tool_schemas=[],
            tool_names=["gws_calendar_list"],
            system_prompt="",
        )
        assert "separate principal" in with_discovery_note("", prepared)


class TestCapabilityBlockSuppression:
    """capability_block suppresses itself for prompt_minimal or 0-tool agents."""

    def test_suppressed_for_prompt_minimal(self):
        from robothor.engine.capabilities import capability_block

        cfg = AgentConfig(
            id="minimal-agent",
            name="Minimal",
            tools_allowed=["read_file"],
            prompt_minimal=True,
        )
        assert capability_block(cfg) == ""

    def test_suppressed_for_zero_tool_agent(self):
        from robothor.engine.capabilities import capability_block

        cfg = AgentConfig(
            id="zero-tool-agent",
            name="Zero Tool",
            tools_denied=["*"],
        )
        assert capability_block(cfg) == ""

    def test_build_system_prompt_omits_empty_capability_block(self, tmp_path: Path):
        from robothor.engine import config as engine_config

        (tmp_path / "brain").mkdir()
        (tmp_path / "brain" / "min.md").write_text("You classify alerts.")
        engine_config._prompt_cache.clear()
        cfg = AgentConfig(
            id="min-prompt-agent",
            name="Minimal Prompt",
            instruction_file="brain/min.md",
            tools_denied=["*"],
            delivery_mode=DeliveryMode.NONE,
            cron_expr="*/5 * * * *",
            prompt_minimal=True,
            timezone="UTC",
        )
        body = engine_config.build_system_prompt(cfg, tmp_path).static_body
        assert "## What you can do here" not in body
        assert "Read before modifying" not in body
        assert "## Available Skills" not in body
        engine_config._prompt_cache.clear()
