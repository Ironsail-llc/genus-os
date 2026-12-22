"""Unified fleet model tier resolution (``models.tiers.{fast,standard,reasoning}``).

Reads tier assignments from ``_defaults.yaml`` via :func:`robothor.engine.config._load_defaults`
and provides consistent precedence across planner, verifier, compaction, judge,
buddy critic, router, memory generation, and lightweight workflow steps:

    explicit override > configured tier in ``_defaults.yaml`` > caller fallback
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from robothor.engine.models import AgentConfig

TIER_NAMES: tuple[str, ...] = ("fast", "standard", "reasoning")


@dataclass(frozen=True)
class ModelTiers:
    """Fleet-wide model tier defaults declared under ``models.tiers``."""

    fast: str = ""
    standard: str = ""
    reasoning: str = ""

    def get(self, tier: str) -> str:
        """Return the model assigned to ``tier`` (empty string if unset)."""
        name = (tier or "").strip().lower()
        if name == "fast":
            return self.fast
        if name == "standard":
            return self.standard
        if name == "reasoning":
            return self.reasoning
        return ""


def _resolve_manifest_dir(manifest_dir: Path | str | None) -> Path | None:
    if manifest_dir is not None:
        return Path(manifest_dir)
    from robothor.engine.config import EngineConfig

    return EngineConfig.from_env().manifest_dir


def fleet_model_tiers(manifest_dir: Path | str | None = None) -> ModelTiers:
    """Load ``models.tiers`` (or alias ``model.tiers``) from ``_defaults.yaml``."""
    from robothor.engine.config import _load_defaults

    directory = _resolve_manifest_dir(manifest_dir)
    if directory is None:
        return ModelTiers()
    defaults = _load_defaults(directory)
    models_block = defaults.get("models")
    tiers = models_block.get("tiers") if isinstance(models_block, dict) else None
    if not isinstance(tiers, dict):
        model_block = defaults.get("model")
        tiers = model_block.get("tiers") if isinstance(model_block, dict) else None
    if not isinstance(tiers, dict):
        return ModelTiers()
    return ModelTiers(
        fast=str(tiers.get("fast") or "").strip(),
        standard=str(tiers.get("standard") or "").strip(),
        reasoning=str(tiers.get("reasoning") or "").strip(),
    )


def resolve_tier_model(
    tier: str,
    *,
    manifest_dir: Path | str | None = None,
    explicit: str = "",
    fallback: str = "",
) -> str:
    """Resolve a model ID using precedence: explicit > tier > fallback.

    If ``explicit`` is itself one of ``("fast", "standard", "reasoning")``, it is
    treated as a tier alias and resolved against ``_defaults.yaml`` before falling
    back to ``fallback``.
    """
    tiers = fleet_model_tiers(manifest_dir)
    cleaned = (explicit or "").strip()
    if cleaned:
        lower = cleaned.lower()
        if lower in TIER_NAMES:
            return tiers.get(lower) or fallback
        return cleaned
    return tiers.get(tier) or fallback


def resolve_planning_model(
    agent_config: AgentConfig,
    models: list[str],
    *,
    manifest_dir: Path | str | None = None,
) -> str:
    """Resolve the planner/replan model without mutating ``agent_config.planning_model``."""
    primary = models[0] if models else ""
    return resolve_tier_model(
        "fast",
        manifest_dir=manifest_dir,
        explicit=str(getattr(agent_config, "planning_model", "") or ""),
        fallback=primary,
    )


def resolve_verification_model(
    agent_config: AgentConfig,
    models: list[str],
    *,
    manifest_dir: Path | str | None = None,
) -> str:
    """Resolve the post-execution verifier model (explicit > fast tier > primary)."""
    primary = models[0] if models else ""
    return resolve_tier_model(
        "fast",
        manifest_dir=manifest_dir,
        explicit=str(getattr(agent_config, "verification_model", "") or ""),
        fallback=primary,
    )


def resolve_compaction_model(
    agent_config: AgentConfig,
    *,
    manifest_dir: Path | str | None = None,
) -> str:
    """Resolve the compaction preferred model (explicit > fast tier > empty)."""
    return resolve_tier_model(
        "fast",
        manifest_dir=manifest_dir,
        explicit=str(getattr(agent_config, "model_compaction", "") or ""),
        fallback="",
    )


def resolve_review_model(fallback: str, *, manifest_dir: Path | str | None = None) -> str:
    """Resolve the model that grades other agents' runs (judge, buddy critic).

    ``models.tiers.reasoning``, then ``standard``, then the first model of the
    fleet's own chain (which ends in the instance's last-resort model), and
    ``fallback`` only when the instance configures nothing at all: run traces
    must not reach a provider the operator never named.

    A grader should differ from the agent it grades. The two tiers are how an
    operator arranges that. Without one the grader is usually the very model
    under review, because the fleet names no other, and grades should be read
    with that in mind.
    """
    from robothor.engine.config import fleet_model_chain

    tiers = fleet_model_tiers(manifest_dir)
    if tiers.reasoning or tiers.standard:
        return tiers.reasoning or tiers.standard
    chain = fleet_model_chain(manifest_dir)
    return chain[0] if chain else fallback
