"""Tests for AgentCard compilation from agent manifests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import yaml

from robothor.a2a.card import compile_agent_card, list_exposed_agent_cards
from robothor.engine.models import A2AConfig, A2ASkillConfig, AgentConfig

if TYPE_CHECKING:
    from pathlib import Path


def test_compile_agent_card_uses_declared_skills() -> None:
    cfg = AgentConfig(
        id="agent-beta",
        name="Agent Beta",
        description="Runs structured checks",
        department="operations",
        a2a=A2AConfig(
            exposed=True,
            visibility="local",
            accepts_from=("agent-alpha",),
            skills=(
                A2ASkillConfig(
                    id="verify-data",
                    name="Verify Data",
                    description="Check record consistency",
                    tags=("verification", "data"),
                    examples=("Verify tenant-a records",),
                ),
            ),
        ),
    )

    card = compile_agent_card(cfg, base_url="http://127.0.0.1:18800", tenant_id="tenant-a")
    assert card.name == "Agent Beta"
    assert card.description == "Runs structured checks"
    assert len(card.supported_interfaces) == 1
    iface = card.supported_interfaces[0]
    assert iface.url == "http://127.0.0.1:18800/a2a/v1/agents/agent-beta"
    assert iface.protocol_binding == "HTTP+JSON"
    assert iface.protocol_version == "1.0"
    assert iface.tenant == "tenant-a"
    assert len(card.skills) == 1
    assert card.skills[0].id == "verify-data"
    assert card.skills[0].tags == ["verification", "data"]
    assert "bearerAuth" in card.security_schemes


def test_compile_agent_card_synthesizes_default_skill_when_empty() -> None:
    cfg = AgentConfig(
        id="agent-alpha",
        name="Agent Alpha",
        description="General assistant",
        department="core",
        a2a=A2AConfig(exposed=True),
    )

    card = compile_agent_card(cfg, base_url="https://engine.example.com/", tenant_id="tenant-a")
    assert (
        card.supported_interfaces[0].url == "https://engine.example.com/a2a/v1/agents/agent-alpha"
    )
    assert len(card.skills) == 1
    skill = card.skills[0]
    assert skill.id == "agent-alpha"
    assert skill.name == "Agent Alpha"
    assert skill.description == "General assistant"
    assert skill.tags == ["core"]


def test_list_exposed_agent_cards_filters_by_exposed_and_visibility(tmp_path: Path) -> None:
    manifests = [
        {
            "id": "agent-alpha",
            "name": "Agent Alpha",
            "description": "Local exposed",
            "version": "2026-01-01",
            "department": "core",
            "a2a": {"exposed": True, "visibility": "local"},
        },
        {
            "id": "agent-beta",
            "name": "Agent Beta",
            "description": "Federation exposed",
            "version": "2026-01-01",
            "department": "operations",
            "a2a": {"exposed": True, "visibility": "federation"},
        },
        {
            "id": "agent-gamma",
            "name": "Agent Gamma",
            "description": "Not exposed",
            "version": "2026-01-01",
            "department": "operations",
            "a2a": {"exposed": False},
        },
    ]
    for m in manifests:
        (tmp_path / f"{m['id']}.yaml").write_text(yaml.safe_dump(m))

    all_cards = list_exposed_agent_cards(
        tmp_path, base_url="http://127.0.0.1:18800", tenant_id="tenant-a"
    )
    assert [c.name for c in all_cards] == ["Agent Alpha", "Agent Beta"]

    local_only = list_exposed_agent_cards(
        tmp_path,
        base_url="http://127.0.0.1:18800",
        tenant_id="tenant-a",
        visibility="local",
    )
    assert [c.name for c in local_only] == ["Agent Alpha"]
