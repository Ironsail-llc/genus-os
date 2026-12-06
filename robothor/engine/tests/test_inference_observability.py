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

    def test_metrics_endpoint_populates_inference_profile_without_health_call(self, monkeypatch):
        from fastapi.testclient import TestClient

        from robothor.engine.config import EngineConfig
        from robothor.engine.health import create_health_app

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        ep_mod.reset_endpoints_cache()

        cfg = EngineConfig()
        app = create_health_app(cfg, SimpleNamespace(config=cfg))
        client = TestClient(app)

        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert 'robothor_inference_profile{profile="hybrid"} 1.0' in resp.text
        assert 'robothor_inference_profile{profile="cloud"} 0.0' in resp.text
        assert 'robothor_inference_profile{profile="local"} 0.0' in resp.text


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

        # Pin served-model-name consistency between Compose templates and example endpoints
        cloud_models = set(eps["cloud-qwen4"].models)
        assert "Qwen4-35B-A3B" in cloud_models
        for compose_rel in (
            "infra/inference/docker-compose.vllm.yml",
            "infra/inference/docker-compose.sglang.yml",
        ):
            parsed = yaml.safe_load((REPO_ROOT / compose_rel).read_text(encoding="utf-8"))
            svc = next(iter(parsed["services"].values()))
            cmd = [str(item) for item in svc.get("command", [])]
            assert "--served-model-name" in cmd, f"{compose_rel} missing --served-model-name"
            idx = cmd.index("--served-model-name")
            assert "Qwen4-35B-A3B" in cmd[idx + 1]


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

    def test_real_http_bench_modes_never_leak_chat_key_to_aux_origins(self, monkeypatch):
        import os
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        seen_chat_auth: list[str | None] = []
        seen_embed_auth: list[str | None] = []
        seen_rerank_auth: list[str | None] = []

        class ChatHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                seen_chat_auth.append(self.headers.get("Authorization"))
                if body.get("tools"):
                    resp = {
                        "id": "chat-1",
                        "model": body["model"],
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "call_1",
                                            "type": "function",
                                            "function": {
                                                "name": "lookup_status",
                                                "arguments": json.dumps({"service": "engine"}),
                                            },
                                        }
                                    ],
                                },
                                "finish_reason": "tool_calls",
                            }
                        ],
                        "usage": {"prompt_tokens": 20, "completion_tokens": 12},
                    }
                else:
                    resp = {
                        "id": "chat-2",
                        "model": body["model"],
                        "choices": [
                            {
                                "message": {"role": "assistant", "content": "OK"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 20, "completion_tokens": 16},
                    }
                payload = json.dumps(resp).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        class AuxHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                if self.path.endswith("/embeddings"):
                    seen_embed_auth.append(self.headers.get("Authorization"))
                    inp = body["input"]
                    items = [inp] if isinstance(inp, str) else inp
                    resp = {
                        "data": [{"index": i, "embedding": [0.1] * 1024} for i in range(len(items))]
                    }
                else:
                    seen_rerank_auth.append(self.headers.get("Authorization"))
                    docs = body["documents"]
                    resp = {
                        "results": [
                            {"index": i, "relevance_score": 0.9 - i * 0.01}
                            for i in range(len(docs))
                        ]
                    }
                payload = json.dumps(resp).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        chat_srv = ThreadingHTTPServer(("127.0.0.1", 0), ChatHandler)
        aux_srv = ThreadingHTTPServer(("127.0.0.1", 0), AuxHandler)
        t1 = threading.Thread(target=chat_srv.serve_forever, daemon=True)
        t2 = threading.Thread(target=aux_srv.serve_forever, daemon=True)
        t1.start()
        t2.start()
        try:
            env = dict(os.environ)
            env["BENCH_CHAT_SECRET"] = "chat-secret-must-not-leak"
            env["BENCH_EMBED_SECRET"] = "embed-own-secret"
            script = REPO_ROOT / "scripts" / "bench_inference.py"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--base-url",
                    f"http://127.0.0.1:{chat_srv.server_port}/v1",
                    "--api-key-env",
                    "BENCH_CHAT_SECRET",
                    "--model",
                    "Qwen4-35B-A3B",
                    "--concurrency",
                    "2",
                    "--long-context-tokens",
                    "1024",
                    "--embed-url",
                    f"http://127.0.0.1:{aux_srv.server_port}/v1",
                    "--embed-api-key-env",
                    "BENCH_EMBED_SECRET",
                    "--rerank-url",
                    f"http://127.0.0.1:{aux_srv.server_port}/v1",
                    "--thermal-root",
                    "/nonexistent-thermal-root",
                ],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
        finally:
            chat_srv.shutdown()
            aux_srv.shutdown()
            chat_srv.server_close()
            aux_srv.server_close()

        assert "long_context:" in proc.stdout
        assert "embeddings:" in proc.stdout
        assert "rerank:" in proc.stdout
        assert seen_chat_auth and all(
            a == "Bearer chat-secret-must-not-leak" for a in seen_chat_auth
        )
        assert seen_embed_auth == ["Bearer embed-own-secret", "Bearer embed-own-secret"]
        assert seen_rerank_auth == [None]


class TestSimulatedTier2SpilloverE2E:
    async def test_real_http_hybrid_spillover_updates_health_and_metrics(self, monkeypatch):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from fastapi.testclient import TestClient

        from robothor.engine import key_pool
        from robothor.engine.config import EngineConfig
        from robothor.engine.health import create_health_app
        from robothor.engine.llm_client import LLMClient

        tier1_hits = {"n": 0}
        tier2_hits: list[tuple[str | None, str]] = []

        class Tier1Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                tier1_hits["n"] += 1
                self.send_response(500)
                self.end_headers()

        class Tier2Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                tier2_hits.append((self.headers.get("Authorization"), body.get("model", "")))
                payload = json.dumps(
                    {
                        "id": "t2-1",
                        "object": "chat.completion",
                        "model": body["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": "Served by simulated Tier 2 self-hosted cloud.",
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 9, "total_tokens": 21},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        t1_srv = ThreadingHTTPServer(("127.0.0.1", 0), Tier1Handler)
        t2_srv = ThreadingHTTPServer(("127.0.0.1", 0), Tier2Handler)
        threading.Thread(target=t1_srv.serve_forever, daemon=True).start()
        threading.Thread(target=t2_srv.serve_forever, daemon=True).start()

        try:
            endpoints_cfg = [
                {
                    "id": "local-qwen4",
                    "base_url": f"http://127.0.0.1:{t1_srv.server_port}/v1",
                    "locality": "local",
                    "models": ["Qwen4-35B-A3B"],
                },
                {
                    "id": "cloud-qwen4",
                    "base_url": f"http://127.0.0.1:{t2_srv.server_port}/v1",
                    "api_key_env": "SIM_TIER2_TOKEN",
                    "locality": "self_hosted_cloud",
                    "models": ["Qwen4-35B-A3B"],
                },
            ]
            monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
            monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
            monkeypatch.setenv("SIM_TIER2_TOKEN", "sim-tier2-bearer")
            ep_mod.reset_endpoints_cache()
            key_pool.reset_shared_pools()

            gate = lg.LocalInferenceGate(slots=1)
            monkeypatch.setattr(lg, "_GATE", gate)
            monkeypatch.setattr(lg, "_read_temperature_c", lambda: 86.0)

            client = LLMClient()
            resp = await client._call_llm(
                [{"role": "user", "content": "Hello Tier 2"}],
                [
                    "endpoint/local-qwen4/Qwen4-35B-A3B",
                    "endpoint/cloud-qwen4/Qwen4-35B-A3B",
                ],
                [],
                broken_models=set(),
            )
            assert resp is not None
            assert getattr(resp, "model", "") == "endpoint/cloud-qwen4/Qwen4-35B-A3B"
            assert tier1_hits["n"] == 0
            assert tier2_hits == [("Bearer sim-tier2-bearer", "Qwen4-35B-A3B")]

            cfg = EngineConfig()
            app = create_health_app(cfg, SimpleNamespace(config=cfg))
            monkeypatch.setattr("robothor.engine.tracking.list_schedules", lambda **_kw: [])
            tc = TestClient(app)
            health_body = tc.get("/health").json()
            assert health_body["inference"]["spillover_total"] >= 1
            assert health_body["inference"]["thermal_latched"] is True
            metrics_text = tc.get("/metrics").text
            assert 'robothor_inference_profile{profile="hybrid"} 1.0' in metrics_text
            assert (
                'robothor_inference_spillovers_total{reason="thermal_pacing",target_locality="self_hosted_cloud"}'
                in metrics_text
            )
        finally:
            key_pool.reset_shared_pools()
            t1_srv.shutdown()
            t2_srv.shutdown()
            t1_srv.server_close()
            t2_srv.server_close()
