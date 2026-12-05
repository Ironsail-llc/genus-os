"""Tests for Phase 2 inference observability, self-hosted token kit, and extended benchmarks."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from robothor.engine import endpoints as ep_mod
from robothor.llm import local_gate as lg

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _clean_inference_state(monkeypatch):
    monkeypatch.delenv("ROBOTHOR_INFERENCE_PROFILE", raising=False)
    monkeypatch.delenv("ROBOTHOR_INFERENCE_ENDPOINTS", raising=False)
    ep_mod.reset_endpoints_cache()
    if hasattr(ep_mod, "reset_inference_telemetry"):
        ep_mod.reset_inference_telemetry()
    yield
    ep_mod.reset_endpoints_cache()
    if hasattr(ep_mod, "reset_inference_telemetry"):
        ep_mod.reset_inference_telemetry()


class TestLocalityInferenceLogging:
    def test_inferred_non_local_locality_logs_info_message(self, monkeypatch, caplog):
        cfg = [
            {
                "id": "lan-alias-missing-loc",
                "base_url": "http://gpu-box:8000/v1",
                "models": ["qwen4"],
            }
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(cfg))
        with caplog.at_level(logging.INFO, logger="robothor.engine.endpoints"):
            eps = ep_mod.get_endpoints()

        assert eps["lan-alias-missing-loc"].locality is ep_mod.Locality.SELF_HOSTED_CLOUD
        assert any(
            "lan-alias-missing-loc" in rec.message and "inferred" in rec.message.lower()
            for rec in caplog.records
        )


class TestInferenceTelemetryAndSnapshot:
    def test_spillover_increments_snapshot_and_prometheus_counters(self, monkeypatch):
        from prometheus_client import REGISTRY

        cfg = [
            {
                "id": "local-qwen4",
                "base_url": "http://127.0.0.1:8000/v1",
                "locality": "local",
                "models": ["Qwen4-35B-A3B"],
            },
            {
                "id": "cloud-qwen4",
                "base_url": "https://tokens.example.com/v1",
                "api_key_env": "CLOUD_GPU_KEY",
                "locality": "self_hosted_cloud",
                "models": ["Qwen4-35B-A3B"],
            },
            {
                "id": "claude-direct",
                "protocol": "anthropic",
                "locality": "commercial",
                "input_cost_per_token": 0.000003,
                "output_cost_per_token": 0.000015,
                "models": ["claude-sonnet-4-6"],
            },
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(cfg))
        ep_mod.reset_endpoints_cache()

        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 86.0)

        before_prom = (
            REGISTRY.get_sample_value(
                "robothor_inference_spillovers_total",
                {"reason": "thermal_pacing", "target_locality": "self_hosted_cloud"},
            )
            or 0.0
        )

        ordered = ep_mod.select_spillover_candidates(
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            ["endpoint/cloud-qwen4/Qwen4-35B-A3B"],
            lane="normal",
        )
        assert ordered[0] == "endpoint/cloud-qwen4/Qwen4-35B-A3B"

        snap = ep_mod.inference_status_snapshot()
        assert snap["profile"] == "hybrid"
        assert snap["explicit_profile"] == "hybrid"
        assert snap["spillover_enabled"] is True
        assert snap["endpoints_total"] == 3
        assert snap["endpoints_by_locality"] == {
            "local": 1,
            "self_hosted_cloud": 1,
            "commercial": 1,
        }
        assert snap["endpoints_by_protocol"]["openai"] == 2
        assert snap["endpoints_by_protocol"]["anthropic"] == 1
        assert snap["spillover_total"] >= 1
        assert snap["spillover_by_reason"]["thermal_pacing"] >= 1
        assert snap["thermal_latched"] is True
        assert snap["critical_latched"] is False
        # Must never leak secrets or raw URLs in health snapshot
        serialized = json.dumps(snap)
        assert "tokens.example.com" not in serialized
        assert "CLOUD_GPU_KEY" not in serialized

        after_prom = (
            REGISTRY.get_sample_value(
                "robothor_inference_spillovers_total",
                {"reason": "thermal_pacing", "target_locality": "self_hosted_cloud"},
            )
            or 0.0
        )
        assert after_prom == before_prom + 1.0

    def test_health_endpoint_includes_inference_block(self, monkeypatch):
        from fastapi.testclient import TestClient

        from robothor.engine.config import EngineConfig
        from robothor.engine.health import create_health_app

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "cloud")
        ep_mod.reset_endpoints_cache()

        cfg = EngineConfig()
        runner = SimpleNamespace(config=cfg)
        app = create_health_app(cfg, runner)
        monkeypatch.setattr("robothor.engine.tracking.list_schedules", lambda **_kw: [])

        client = TestClient(app)
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert "inference" in body
        assert body["inference"]["profile"] == "cloud"
        assert body["inference"]["spillover_enabled"] is False


class TestSelfHostedTokenKitArtifacts:
    @pytest.mark.parametrize(
        "rel_path",
        [
            "infra/inference/docker-compose.vllm.yml",
            "infra/inference/docker-compose.sglang.yml",
            "infra/inference/docker-compose.aux-rag.yml",
            "infra/inference/endpoints.hybrid.example.yaml",
        ],
    )
    def test_inference_kit_yaml_parses_cleanly(self, rel_path: str):
        path = REPO_ROOT / rel_path
        assert path.exists(), f"Missing {rel_path}"
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict)
        if rel_path.endswith(".yml"):
            assert "services" in parsed and parsed["services"]
            for svc_name, svc in parsed["services"].items():
                assert "image" in svc, f"{rel_path}:{svc_name} missing image"
                assert "healthcheck" in svc, f"{rel_path}:{svc_name} missing healthcheck"
        else:
            assert "endpoints" in parsed and len(parsed["endpoints"]) >= 2

    def test_hybrid_example_endpoints_file_loads_via_registry(self, monkeypatch):
        path = REPO_ROOT / "infra/inference/endpoints.hybrid.example.yaml"
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", str(path))
        ep_mod.reset_endpoints_cache()
        eps = ep_mod.get_endpoints()
        localities = {spec.locality for spec in eps.values()}
        assert ep_mod.Locality.LOCAL in localities
        assert ep_mod.Locality.SELF_HOSTED_CLOUD in localities


class TestExtendedBenchInferenceModes:
    def test_dry_run_supports_long_context_embed_and_rerank(self):
        script = REPO_ROOT / "scripts" / "bench_inference.py"
        proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "--dry-run",
                "--json",
                "--long-context-tokens",
                "32768",
                "--embed-url",
                "http://127.0.0.1:8001/v1",
                "--embed-model",
                "qwen3-embedding:0.6b",
                "--rerank-url",
                "http://127.0.0.1:8002/v1",
                "--rerank-model",
                "Qwen3-Reranker-0.6B:F16",
                "--rerank-protocol",
                "llama_rerank",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        assert data["dry_run"] is True
        assert data["long_context_prefix_cache"]["target_tokens"] == 32768
        assert data["long_context_prefix_cache"]["speedup_ratio"] > 1.0
        assert data["embeddings"]["batch_size"] == 16
        assert data["embeddings"]["dims"] == 1024
        assert data["rerank"]["candidates"] == 16
        assert data["rerank"]["protocol"] == "llama_rerank"
