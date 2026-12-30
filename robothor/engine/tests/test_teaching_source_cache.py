"""Warm prompts and skills must agree with the sources the operator selected."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from robothor.engine import config, skills
from robothor.engine.models import AgentConfig

if TYPE_CHECKING:
    from pathlib import Path

_TIME = 1_700_000_000_000_000_000


def _restore(path: Path, contents: str, seconds: int = 0) -> None:
    """Replace a file as a backup restore does, preserving its saved timestamp."""
    path.parent.mkdir(exist_ok=True, parents=True)
    new = path.with_name(path.name + ".new")
    new.write_text(contents)
    when = _TIME + seconds * 1_000_000_000
    os.utime(new, ns=(when, when))
    new.replace(path)


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_prompt_cache", {})
    monkeypatch.setattr(skills, "_skills_cache", None)
    monkeypatch.setattr(skills, "skill_search_paths", lambda: (tmp_path / "skills",))
    return AgentConfig(id="example", name="Example", tools_allowed=["invoke_skill", "skill_view"])


def _body(agent: AgentConfig, path: Path) -> str:
    return config.build_system_prompt(agent, path).static_body


def test_restoring_standing_instructions_with_same_size_and_time(tmp_path, agent):
    fragment = config.operator_fragment_path(agent.id, tmp_path)
    _restore(fragment, "Use the cedar queue.")
    assert "cedar queue" in _body(agent, tmp_path)
    _restore(fragment, "Use the maple queue.")
    body = _body(agent, tmp_path)
    assert "maple queue" in body
    assert "cedar queue" not in body
    _restore(fragment, "")
    assert config.OPERATOR_HEADING not in _body(agent, tmp_path)


def test_an_agent_id_can_have_distinct_workspaces_with_identical_timestamps(tmp_path, agent):
    left, right = tmp_path / "left", tmp_path / "right"
    _restore(config.operator_fragment_path(agent.id, left), "Use the cedar queue.")
    _restore(config.operator_fragment_path(agent.id, right), "Use the maple queue.")
    assert "cedar queue" in _body(agent, left)
    assert "cedar queue" not in _body(agent, right)
    assert "maple queue" in _body(agent, right)
    assert "maple queue" not in _body(agent, left)


@pytest.mark.parametrize("bootstrap", [False, True])
def test_switch_to_another_source_with_the_same_time(tmp_path, agent, bootstrap):
    _restore(tmp_path / "one.md", "Use the cedar queue.")
    _restore(tmp_path / "two.md", "Use the maple queue.")

    def select(name: str):
        if bootstrap:
            agent.bootstrap_files = [name]
        else:
            agent.instruction_file = name
        return _body(agent, tmp_path)

    assert "cedar queue" in select("one.md")
    assert "maple queue" in select("two.md")


def _skill(name: str, queue: str) -> str:
    return f"---\nname: {name}\ndescription: {queue} routing\n---\n\nUse the {queue} queue.\n"


@pytest.mark.parametrize("restored_time", [0, 10])
def test_a_newer_neighbor_cannot_mask_a_changed_skill(tmp_path, agent, restored_time):
    root = tmp_path / "skills"
    article = root / "route" / "SKILL.md"
    _restore(article, _skill("route", "cedar"))
    _restore(root / "other" / "SKILL.md", _skill("other", "birch"), 20)
    agent.skills = ("route",)
    assert "cedar routing" in _body(agent, tmp_path)
    assert "cedar queue" in skills.load_skills()["route"].content
    _restore(article, _skill("route", "maple"), restored_time)
    body = _body(agent, tmp_path)
    assert "maple routing" in body
    assert "cedar routing" not in body
    assert "birch routing" not in body
    assert "maple queue" in skills.load_skills()["route"].content


def test_unchanged_sources_still_hit_both_caches(tmp_path, agent):
    _restore(config.operator_fragment_path(agent.id, tmp_path), "Use the cedar queue.")
    _restore(tmp_path / "skills" / "route" / "SKILL.md", _skill("route", "cedar"))
    first = _body(agent, tmp_path)
    catalog = skills.load_skills()
    assert _body(agent, tmp_path) is first
    assert skills.load_skills() is catalog
