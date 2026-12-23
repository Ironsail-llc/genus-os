"""AgentCard compiler — compiles A2A v1.0 AgentCards from YAML agent manifests."""

from __future__ import annotations

from typing import TYPE_CHECKING

from robothor.a2a.models import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from robothor.engine.config import load_all_manifests, manifest_to_agent_config

if TYPE_CHECKING:
    from pathlib import Path

    from robothor.engine.models import AgentConfig


def compile_agent_card(config: AgentConfig, base_url: str, tenant_id: str) -> AgentCard:
    """Compile an A2A v1.0 :class:`AgentCard` from an :class:`AgentConfig`.

    If ``config.a2a.skills`` is empty, synthesizes a default skill from the
    agent's ``id``, ``name``, ``description``, and ``department``.
    """
    endpoint_url = f"{base_url.rstrip('/')}/a2a/v1/agents/{config.id}"
    skills: list[AgentSkill] = []
    for skill_cfg in config.a2a.skills:
        tags = list(skill_cfg.tags) or ([config.department] if config.department else ["general"])
        skills.append(
            AgentSkill(
                id=skill_cfg.id,
                name=skill_cfg.name or skill_cfg.id,
                description=skill_cfg.description or f"Execute {skill_cfg.name or skill_cfg.id}",
                tags=tags,
                input_modes=list(skill_cfg.input_modes) or ["text/plain", "application/json"],
                output_modes=list(skill_cfg.output_modes) or ["text/plain", "application/json"],
                examples=list(skill_cfg.examples),
            )
        )

    if not skills:
        default_tags = [config.department] if config.department else ["general"]
        skills.append(
            AgentSkill(
                id=config.id,
                name=config.name or config.id,
                description=config.description or f"Delegate tasks to {config.name or config.id}",
                tags=default_tags,
            )
        )

    return AgentCard(
        name=config.name or config.id,
        description=config.description or f"Agent {config.id}",
        version="1.0.0",
        supported_interfaces=[
            AgentInterface(
                url=endpoint_url,
                protocol_binding="HTTP+JSON",
                protocol_version="1.0",
                tenant=tenant_id,
            )
        ],
        capabilities=AgentCapabilities(streaming=True, push_notifications=False),
        security_schemes={
            "bearerAuth": SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(
                    scheme="bearer",
                    bearer_format="JWT",
                    description="Signed Genus access token",
                )
            )
        },
        security_requirements=[SecurityRequirement(schemes={"bearerAuth": StringList(list=[])})],
        skills=skills,
    )


def list_exposed_agent_entries(
    manifest_dir: Path,
    base_url: str,
    tenant_id: str,
    visibility: str | None = None,
) -> list[tuple[str, str, AgentCard]]:
    """Scan *manifest_dir* and return ``(agent_id, visibility, AgentCard)`` tuples.

    *visibility* may be a single visibility name or a comma-separated list
    (e.g. ``"org,federated"``).
    """
    allowed_vis: set[str] | None = None
    if visibility is not None:
        allowed_vis = {v.strip().lower() for v in visibility.split(",") if v.strip()}
    entries: list[tuple[str, str, AgentCard]] = []
    for raw in load_all_manifests(manifest_dir):
        cfg = manifest_to_agent_config(raw)
        if not cfg.a2a.exposed:
            continue
        if allowed_vis is not None and cfg.a2a.visibility.lower() not in allowed_vis:
            continue
        entries.append(
            (
                cfg.id,
                cfg.a2a.visibility,
                compile_agent_card(cfg, base_url=base_url, tenant_id=tenant_id),
            )
        )
    entries.sort(key=lambda item: item[0])
    return entries


def list_exposed_agent_cards(
    manifest_dir: Path,
    base_url: str,
    tenant_id: str,
    visibility: str | None = None,
) -> list[AgentCard]:
    """Scan *manifest_dir* and return AgentCards for all ``a2a.exposed`` agents."""
    return [
        card
        for _, _, card in list_exposed_agent_entries(
            manifest_dir, base_url=base_url, tenant_id=tenant_id, visibility=visibility
        )
    ]
