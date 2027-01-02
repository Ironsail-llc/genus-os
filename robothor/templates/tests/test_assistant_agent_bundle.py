"""The shipped `assistant`: installs cleanly, reads, and writes only files in its chat."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml

from robothor.assistant.agent import ensure_assistant_agent
from robothor.assistant.keys import ASSISTANT_AGENT
from robothor.engine.config import load_agent_config
from robothor.engine.tools.registry import ToolRegistry
from robothor.templates.catalog import Catalog
from robothor.templates.manifest_checks import load_schema, validate_agent

REPO = Path(__file__).resolve().parents[3]
SCHEMA = REPO / "docs" / "agents" / "schema.yaml"
#: What migrations 088 and 218 let an ordinary member run.
MEMBER_MAY = ("search_", "get_", "list_", "create_chat_document")


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    manifests = tmp_path / "docs" / "agents"
    manifests.mkdir(parents=True)
    (manifests / "schema.yaml").write_text(SCHEMA.read_text())
    (manifests / "_defaults.yaml").write_text("model:\n  primary: openrouter/test/model\n")
    return tmp_path


def _tools(workspace: Path) -> set[str]:
    config = load_agent_config(ASSISTANT_AGENT, workspace / "docs" / "agents")
    assert config is not None
    return {t["function"]["name"] for t in ToolRegistry().build_for_agent(config)}


def test_every_preset_has_it() -> None:
    catalog = Catalog(REPO / "templates" / "agents")
    for preset in catalog.presets:
        assert ASSISTANT_AGENT in catalog.get_preset_agents(preset), preset


def test_it_installs_and_passes_the_manifest_checks(workspace) -> None:
    assert ensure_assistant_agent(workspace, workspace / "docs" / "agents") is True
    raw = (workspace / "docs" / "agents" / "assistant.yaml").read_text()
    assert "{{" not in raw
    manifest = yaml.safe_load(raw)
    load_schema(SCHEMA)
    results = validate_agent(
        manifest, all_manifests={"assistant": manifest}, registered_tools=set(), repo_root=workspace
    )
    assert [(r.check_id, r.details) for r in results if r.status == "FAIL"] == []
    words = (workspace / manifest["instruction_file"]).read_text()
    assert "{{" not in words and len(words.split()) < 500


def test_it_looks_up_what_is_missing_and_hands_over_a_text_that_is_ready() -> None:
    template = REPO / "templates" / "agents" / "core" / "assistant" / "instructions.template.md"
    parts = template.read_text(encoding="utf-8").split("\n## ")
    sections = {part.split("\n", 1)[0]: part for part in parts}
    work = sections["How you work"]
    assert "without a look-up" in work, "what the message holds is not searched for again"
    assert "Look up what is missing" in work
    assert "Name the source" in work and "say so; never guess" in work, "still honest"
    writing = sections["Writing for them"]
    assert "ready to paste" in writing
    assert "Never add that you searched" in writing
    assert "State only what they or the material say" in writing


def test_it_changes_no_record_and_a_member_may_run_all_of_it(workspace) -> None:
    ensure_assistant_agent(workspace, workspace / "docs" / "agents")
    manifest = yaml.safe_load((workspace / "docs" / "agents" / "assistant.yaml").read_text())
    tools = _tools(workspace)
    assert tools == set(manifest["tools_allowed"]), "nothing missing, nothing added"
    assert [t for t in sorted(tools) if not t.startswith(MEMBER_MAY)] == []
    assert tools >= {"list_chat_files", "get_chat_file", "create_chat_document"}
    assert not manifest.get("heartbeat") and not manifest["schedule"].get("cron")


def test_an_instance_that_has_its_own_keeps_it(workspace) -> None:
    mine = workspace / "docs" / "agents" / "assistant.yaml"
    mine.write_text("id: assistant\n")
    assert ensure_assistant_agent(workspace, mine.parent) is False
    assert mine.read_text() == "id: assistant\n"


def test_an_assistant_kept_under_another_file_name_is_the_instances_own(workspace) -> None:
    mine = workspace / "docs" / "agents" / "our-helper.yaml"
    mine.write_text("id: assistant\nname: Ours\n")
    assert ensure_assistant_agent(workspace, mine.parent) is False
    assert [f.name for f in mine.parent.glob("*.yaml") if "assistant" in f.name] == []


def test_an_empty_file_in_its_place_retires_it(workspace) -> None:
    empty = workspace / "docs" / "agents" / "assistant.yaml"
    empty.write_text("")
    assert ensure_assistant_agent(workspace, empty.parent) is False
    assert load_agent_config(ASSISTANT_AGENT, empty.parent) is None


def test_a_failed_install_does_not_stop_the_engine(workspace, monkeypatch, caplog) -> None:
    def broken(*_a, **_k):
        raise PermissionError("read-only")

    monkeypatch.setattr("robothor.templates.installer.install", broken)
    assert ensure_assistant_agent(workspace, workspace / "docs" / "agents") is False
    assert "assistant" in caplog.text


def test_the_daemon_installs_it_before_it_reads_the_manifests(workspace) -> None:
    from types import SimpleNamespace

    from robothor.engine import daemon

    config = SimpleNamespace(workspace=workspace, manifest_dir=workspace / "docs" / "agents")

    async def step(_name, work):
        return await work

    clock = SimpleNamespace(step=step)
    scan = asyncio.run(daemon._scan_fleet_and_warm_prompts(config, clock))
    assert ASSISTANT_AGENT in [m["id"] for m in scan.manifests]
