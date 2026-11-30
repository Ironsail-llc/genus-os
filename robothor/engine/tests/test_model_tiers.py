"""Tests for unified fleet model tiers (models.tiers.{fast,standard,reasoning})."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import yaml

if TYPE_CHECKING:
    from pathlib import Path

from robothor.engine import buddy_critic, config, judge, router
from robothor.engine.manifest_schema import validate as validate_manifest
from robothor.engine.model_tiers import (
    ModelTiers,
    fleet_model_tiers,
    resolve_compaction_model,
    resolve_planning_model,
    resolve_tier_model,
    resolve_verification_model,
)
from robothor.engine.models import AgentConfig


def _write_defaults(tmp_path: Path, data: dict) -> Path:
    (tmp_path / "_defaults.yaml").write_text(yaml.safe_dump(data))
    config.reset_defaults_cache()
    return tmp_path


class TestFleetModelTiers:
    def test_reads_models_tiers_from_defaults(self, tmp_path: Path) -> None:
        _write_defaults(
            tmp_path,
            {
                "models": {
                    "tiers": {
                        "fast": "vertex_ai/gemini-2.5-flash",
                        "standard": "openai/gpt-5",
                        "reasoning": "anthropic/claude-sonnet-4-6",
                    }
                }
            },
        )
        tiers = fleet_model_tiers(tmp_path)
        assert tiers == ModelTiers(
            fast="vertex_ai/gemini-2.5-flash",
            standard="openai/gpt-5",
            reasoning="anthropic/claude-sonnet-4-6",
        )

    def test_returns_empty_tiers_when_unconfigured(self, tmp_path: Path) -> None:
        _write_defaults(tmp_path, {"model": {"primary": "openai/gpt-5"}})
        assert fleet_model_tiers(tmp_path) == ModelTiers()

    def test_resolve_tier_model_precedence_and_alias(self, tmp_path: Path) -> None:
        _write_defaults(
            tmp_path,
            {"models": {"tiers": {"fast": "openai/gpt-4o-mini", "reasoning": "openai/o3"}}},
        )
        # Explicit model wins over tier
        assert (
            resolve_tier_model("fast", manifest_dir=tmp_path, explicit="custom/model")
            == "custom/model"
        )
        # Explicit tier alias ("reasoning") resolves to the configured tier model
        assert (
            resolve_tier_model("fast", manifest_dir=tmp_path, explicit="reasoning") == "openai/o3"
        )
        # Missing explicit falls back to requested tier
        assert (
            resolve_tier_model("fast", manifest_dir=tmp_path, fallback="fallback/model")
            == "openai/gpt-4o-mini"
        )
        # Unconfigured tier falls back to fallback
        assert (
            resolve_tier_model("standard", manifest_dir=tmp_path, fallback="fallback/model")
            == "fallback/model"
        )


class TestSubsystemTierWiring:
    def test_planner_verifier_compaction_use_fast_tier_without_mutating_config(
        self, tmp_path: Path
    ) -> None:
        _write_defaults(tmp_path, {"models": {"tiers": {"fast": "vertex_ai/gemini-2.5-flash"}}})
        cfg = AgentConfig(id="worker", name="Worker")
        models = ["openai/gpt-5", "anthropic/claude-sonnet-4-6"]

        assert (
            resolve_planning_model(cfg, models, manifest_dir=tmp_path)
            == "vertex_ai/gemini-2.5-flash"
        )
        assert cfg.planning_model == ""  # must not break explicit-opt-in detection

        assert (
            resolve_verification_model(cfg, models, manifest_dir=tmp_path)
            == "vertex_ai/gemini-2.5-flash"
        )
        assert resolve_compaction_model(cfg, manifest_dir=tmp_path) == "vertex_ai/gemini-2.5-flash"

        # Explicit overrides always take precedence
        cfg_override = AgentConfig(
            id="worker",
            name="Worker",
            planning_model="openai/o3-mini",
            verification_model="anthropic/claude-sonnet-4-6",
            model_compaction="openai/gpt-4o-mini",
        )
        assert (
            resolve_planning_model(cfg_override, models, manifest_dir=tmp_path) == "openai/o3-mini"
        )
        assert (
            resolve_verification_model(cfg_override, models, manifest_dir=tmp_path)
            == "anthropic/claude-sonnet-4-6"
        )
        assert resolve_compaction_model(cfg_override, manifest_dir=tmp_path) == "openai/gpt-4o-mini"

    def test_manifest_schema_accepts_models_tiers_and_verification_model(self) -> None:
        manifest = {
            "id": "demo",
            "name": "Demo",
            "description": "Demo agent",
            "version": "1.0.0",
            "department": "operations",
            "model": {"primary": "openai/gpt-5"},
            "schedule": {"cron": ""},
            "delivery": {"mode": "none"},
            "models": {
                "tiers": {
                    "fast": "vertex_ai/gemini-2.5-flash",
                    "standard": "openai/gpt-5",
                    "reasoning": "anthropic/claude-sonnet-4-6",
                }
            },
            "v2": {
                "verification_enabled": True,
                "verification_model": "vertex_ai/gemini-2.5-flash",
            },
        }
        findings = validate_manifest(manifest)
        errors = [f for f in findings if f.severity == "error"]
        assert errors == []

        cfg = config.manifest_to_agent_config(manifest)
        assert cfg.verification_model == "vertex_ai/gemini-2.5-flash"

    def test_judge_and_buddy_critic_resolve_configured_tier_before_hardcoded_fallback(
        self, tmp_path: Path
    ) -> None:
        _write_defaults(
            tmp_path,
            {"models": {"tiers": {"reasoning": "vertex_ai/gemini-2.5-pro"}}},
        )
        with patch("robothor.engine.judge._default_manifest_dir", return_value=tmp_path):
            chain = judge.judge_chain()
        assert chain[0] == "vertex_ai/gemini-2.5-pro"

        with (
            patch.object(buddy_critic, "AGENTS_DIR", tmp_path),
            patch.object(buddy_critic, "_review_model_cache", None),
        ):
            assert buddy_critic._get_review_model() == "vertex_ai/gemini-2.5-pro"

    def test_router_simple_preset_maps_to_fast_tier(self, tmp_path: Path) -> None:
        _write_defaults(tmp_path, {"models": {"tiers": {"fast": "vertex_ai/gemini-2.5-flash"}}})
        simple = router.get_route_config("Hi", tool_count=2, manual_override="simple")
        assert simple.model_tier == "fast"
        assert (
            router.resolve_route_model(simple, ["openai/gpt-5"], manifest_dir=tmp_path)
            == "vertex_ai/gemini-2.5-flash"
        )
        complex_route = router.get_route_config("Design", tool_count=10, manual_override="complex")
        assert (
            router.resolve_route_model(complex_route, ["openai/gpt-5"], manifest_dir=tmp_path)
            == "openai/gpt-5"
        )
