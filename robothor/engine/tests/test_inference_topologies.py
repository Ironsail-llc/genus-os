"""Tests for 3-topology profiles, event-driven local_gate, spillover, vision, and probes."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from robothor.engine.endpoints import (
    reset_endpoints_cache,
    select_spillover_candidates,
)
from robothor.llm import local_gate as lg


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    monkeypatch.delenv("ROBOTHOR_INFERENCE_ENDPOINTS", raising=False)
    monkeypatch.delenv("ROBOTHOR_INFERENCE_PROFILE", raising=False)
    monkeypatch.delenv("ROBOTHOR_THERMAL_CACHE_TTL_S", raising=False)
    monkeypatch.delenv("ROBOTHOR_VISION_URL", raising=False)
    monkeypatch.delenv("ROBOTHOR_VISION_API_KEY", raising=False)
    monkeypatch.setattr(lg, "_GATE", None)
    reset_endpoints_cache()
    yield
    monkeypatch.setattr(lg, "_GATE", None)
    reset_endpoints_cache()


def _hybrid_endpoints() -> str:
    return json.dumps(
        [
            {
                "id": "local-qwen4",
                "base_url": "http://127.0.0.1:8000/v1",
                "locality": "local",
                "models": ["Qwen4-35B-A3B"],
                "reasoning_dialect": "qwen_template",
                "supports_images": True,
            },
            {
                "id": "cloud-qwen4",
                "base_url": "https://gpu.example.com/v1",
                "api_key_env": "CLOUD_GPU_API_KEY",
                "locality": "self_hosted_cloud",
                "models": ["Qwen4-35B-A3B"],
                "reasoning_dialect": "openai",
            },
            {
                "id": "cloud-other",
                "base_url": "https://gpu2.example.com/v1",
                "api_key_env": "CLOUD_GPU_API_KEY",
                "locality": "self_hosted_cloud",
                "models": ["Llama-4-70B"],
                "reasoning_dialect": "none",
            },
        ]
    )


class TestSpilloverByTopology:
    def test_cloud_profile_never_spills_on_local_heat(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "cloud")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 95.0)

        chain = [
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
            "openrouter/anthropic/claude-sonnet-4.6",
        ]
        result = select_spillover_candidates(chain[0], chain[1:], lane="normal", active_turn=False)
        assert result == chain

    def test_local_profile_never_spills_to_cloud_endpoints(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 92.0)

        chain = [
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
            "openrouter/anthropic/claude-sonnet-4.6",
            "ollama_chat/qwen3.8:27b",
        ]
        result = select_spillover_candidates(chain[0], chain[1:], lane="normal", active_turn=False)
        assert result == [
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            "ollama_chat/qwen3.8:27b",
        ]

    def test_hybrid_profile_spills_to_same_model_self_hosted_first_when_hot(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        gate = lg.LocalInferenceGate(slots=2)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 86.0)

        chain = [
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            "openrouter/anthropic/claude-sonnet-4.6",
            "endpoint/cloud-other/Llama-4-70B",
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
        ]
        reordered = select_spillover_candidates(
            chain[0], chain[1:], lane="normal", active_turn=False
        )
        assert reordered == [
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
            "endpoint/cloud-other/Llama-4-70B",
            "openrouter/anthropic/claude-sonnet-4.6",
            "endpoint/local-qwen4/Qwen4-35B-A3B",
        ]

    def test_hybrid_active_turn_stays_sticky_below_critical_and_spills_at_90c(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        chain = [
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
        ]

        # Moderately hot (86C): active multi-turn stays sticky to preserve prefix cache
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 86.0)
        assert (
            select_spillover_candidates(chain[0], chain[1:], lane="normal", active_turn=True)
            == chain
        )

        # Critical heat (>= 90C): spills even during active turn
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 90.0)
        assert select_spillover_candidates(
            chain[0], chain[1:], lane="normal", active_turn=True
        ) == [
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
            "endpoint/local-qwen4/Qwen4-35B-A3B",
        ]

    def test_hybrid_interactive_retains_local_priority_unless_critical_heat(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        gate = lg.LocalInferenceGate(slots=2)
        monkeypatch.setattr(lg, "_GATE", gate)
        chain = [
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
        ]

        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 87.0)
        assert (
            select_spillover_candidates(chain[0], chain[1:], lane="interactive", active_turn=False)
            == chain
        )

        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 91.0)
        assert select_spillover_candidates(
            chain[0], chain[1:], lane="interactive", active_turn=False
        ) == [
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
            "endpoint/local-qwen4/Qwen4-35B-A3B",
        ]

    async def test_llm_client_dispatches_hybrid_spillover_to_cloud_when_local_hot(
        self, monkeypatch
    ):
        from robothor.engine import key_pool
        from robothor.engine.llm_client import LLMClient

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        monkeypatch.setenv("CLOUD_GPU_API_KEY", "sk-spillover-test")
        key_pool.reset_shared_pools()
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 87.0)

        dialled: list[dict] = []

        async def fake_acompletion(**kwargs):
            dialled.append(dict(kwargs))
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="Spilled answer."))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
            )

        try:
            with patch("litellm.acompletion", side_effect=fake_acompletion):
                resp = await LLMClient()._call_llm(
                    [{"role": "user", "content": "Hello"}],
                    [
                        "endpoint/local-qwen4/Qwen4-35B-A3B",
                        "endpoint/cloud-qwen4/Qwen4-35B-A3B",
                    ],
                    [],
                    broken_models=set(),
                )
        finally:
            key_pool.reset_shared_pools()

        assert resp is not None
        assert len(dialled) == 1
        assert dialled[0]["api_base"] == "https://gpu.example.com/v1"
        assert dialled[0]["model"] == "openai/Qwen4-35B-A3B"
        assert dialled[0]["api_key"] == "sk-spillover-test"


class TestEventDrivenLocalGateAndThermalCache:
    def test_thermal_reading_is_cached_within_ttl(self, monkeypatch):
        calls = 0

        def reader():
            nonlocal calls
            calls += 1
            return 60.0

        monkeypatch.setattr(lg, "_read_temperature_c", reader)
        gate = lg.LocalInferenceGate(slots=2)
        assert gate.is_hot_or_busy(lg.Lane.NORMAL) == (False, None)
        assert gate.is_hot_or_busy(lg.Lane.BACKGROUND) == (False, None)
        assert gate.is_critical_heat() is False
        assert calls == 1

    def test_thermal_cache_bypassed_when_ttl_zero(self, monkeypatch):
        calls = 0

        def reader():
            nonlocal calls
            calls += 1
            return 60.0

        monkeypatch.setenv("ROBOTHOR_THERMAL_CACHE_TTL_S", "0")
        monkeypatch.setattr(lg, "_read_temperature_c", reader)
        gate = lg.LocalInferenceGate(slots=2)
        gate.is_critical_heat()
        gate.is_critical_heat()
        assert calls == 2

    def test_is_hot_or_busy_reports_queue_busy_and_critical_heat(self, monkeypatch):
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 50.0)
        gate = lg.LocalInferenceGate(slots=1)
        gate.acquire_sync(lane=lg.Lane.NORMAL)
        try:
            busy, reason = gate.is_hot_or_busy(lg.Lane.NORMAL)
            assert busy is True
            assert reason is not None
        finally:
            gate.release()

        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 91.0)
        assert gate.is_critical_heat() is True
        hot, reason = gate.is_hot_or_busy(lg.Lane.INTERACTIVE)
        assert hot is True
        assert reason == "critical_heat"

    async def test_event_driven_release_wakes_waiter_promptly(self, monkeypatch):
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 50.0)
        gate = lg.LocalInferenceGate(slots=1)
        await gate._acquire_async(lg.Lane.NORMAL, 1.0)

        acquired_at: list[float] = []

        async def waiter():
            async with gate.slot(lane=lg.Lane.NORMAL, timeout=2.0):
                acquired_at.append(time.monotonic())

        task = asyncio.create_task(waiter())
        await asyncio.sleep(0.01)
        released_at = time.monotonic()
        gate.release()
        await task
        # Event-driven wakeup should be much faster than a 25ms busy poll worst-case
        assert (acquired_at[0] - released_at) < 0.02


class TestHostProfileCloudTopology:
    def test_cloud_profile_skips_systemctl_and_thermal_probes(self, monkeypatch):
        import robothor.engine.host_profile as hp

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "cloud")

        def fail_if_called(*_a, **_kw):
            raise AssertionError("should not be probed in cloud profile")

        monkeypatch.setattr(hp, "_systemctl_ollama_environment", fail_if_called)
        monkeypatch.setattr(hp, "thermal_sensors_available", fail_if_called)

        profile = hp.detect_host_profile()
        assert profile.inference_slots == hp.Reading(None, hp.DEFAULT)
        assert profile.thermal_sensors == hp.Reading(False, hp.DEFAULT)


class TestVisionOpenAICompatAndEnvPrecedence:
    def test_vision_service_honors_robothor_ollama_url_before_ollama_url(self, monkeypatch):
        from robothor.vision.service import VisionService

        monkeypatch.setenv("ROBOTHOR_OLLAMA_URL", "http://preferred.local:11434")
        monkeypatch.setenv("OLLAMA_URL", "http://legacy.local:11434")
        with (
            patch("robothor.vision.service.ObjectDetector"),
            patch("robothor.vision.service.FaceRecognizer"),
        ):
            svc = VisionService()
        assert svc.ollama_url == "http://preferred.local:11434"

    async def test_vision_service_analyze_vlm_uses_openai_v1_when_vision_url_set(self, monkeypatch):
        from robothor.vision.service import VisionService

        monkeypatch.setenv("ROBOTHOR_VISION_URL", "http://127.0.0.1:8000/v1")
        monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "Qwen4-35B-A3B")
        captured: dict = {}

        class FakeResp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"content": "A person near a desk."}}]}

        async def fake_post(self, url, **kwargs):
            captured["url"] = url
            captured["json"] = kwargs.get("json")
            return FakeResp()

        fake_cv2 = MagicMock()
        fake_cv2.imencode.return_value = (True, MagicMock(tobytes=lambda: b"jpegbytes"))

        with (
            patch("robothor.vision.service.ObjectDetector"),
            patch("robothor.vision.service.FaceRecognizer"),
            patch("robothor.vision.service._get_cv2", return_value=fake_cv2),
            patch.object(httpx.AsyncClient, "post", fake_post),
        ):
            svc = VisionService()
            text = await svc.analyze_vlm(MagicMock(), "What is visible?")

        assert text == "A person near a desk."
        assert captured["url"] == "http://127.0.0.1:8000/v1/chat/completions"
        user_content = captured["json"]["messages"][1]["content"]
        assert any(part.get("type") == "image_url" for part in user_content)

    async def test_describe_image_bytes_uses_openai_v1_when_vision_url_set(self, monkeypatch):
        from robothor.engine.tools.handlers.images import describe_image_bytes
        from robothor.settings import reset_settings

        monkeypatch.setenv("ROBOTHOR_VISION_URL", "http://127.0.0.1:8000/v1")
        monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "Qwen4-35B-A3B")
        reset_settings()
        captured: dict = {}

        class FakeResp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"content": "Receipt total $42.00"}}]}

        async def fake_post(self, url, **kwargs):
            captured["url"] = url
            captured["json"] = kwargs.get("json")
            return FakeResp()

        try:
            with patch.object(httpx.AsyncClient, "post", fake_post):
                out = await describe_image_bytes(b"fakepng", "Read total")
        finally:
            reset_settings()

        assert out == "Receipt total $42.00"
        assert captured["url"] == "http://127.0.0.1:8000/v1/chat/completions"
        user_content = captured["json"]["messages"][1]["content"]
        assert any(part.get("type") == "image_url" for part in user_content)


class TestDoctorAndOrchestratorTopologyProbes:
    async def test_orchestrator_ready_skips_ollama_in_cloud_profile(self, monkeypatch):
        from robothor.api import orchestrator

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "cloud")
        monkeypatch.setattr(orchestrator, "_check_database", AsyncMock(return_value="ok"))
        monkeypatch.setattr(
            orchestrator,
            "fleet_uses_ollama",
            lambda: (_ for _ in ()).throw(AssertionError("should not require ollama in cloud")),
        )
        resp = await orchestrator.readiness()
        assert resp.status_code == 200
        body = json.loads(resp.body)
        assert "generation_model" not in body.get("checks", {})

    async def test_doctor_skips_ollama_in_cloud_profile_and_probes_openai_models_for_endpoints(
        self, monkeypatch
    ):
        from robothor.doctor.checks import models as doctor_models

        fetched_urls: list[str] = []

        def fake_fetch(url: str):
            fetched_urls.append(url)
            return SimpleNamespace(
                ok=True,
                status=200,
                body=json.dumps({"data": [{"id": "Qwen4-35B-A3B"}]}),
                error=None,
            )

        ctx = SimpleNamespace(
            settings=SimpleNamespace(ollama=SimpleNamespace(base_url="http://127.0.0.1:11434")),
            fetch=fake_fetch,
            run_blocking=lambda fn, *a, **k: asyncio.to_thread(fn, *a, **k),
        )

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "cloud")
        res_cloud = await doctor_models._ollama(ctx)
        assert res_cloud.status == "skip"
        assert fetched_urls == []

        # With local OpenAI endpoint configured in hybrid profile, probes /v1/models
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        reset_endpoints_cache()
        monkeypatch.setattr(
            doctor_models,
            "_fleet_models",
            lambda: ["endpoint/local-qwen4/Qwen4-35B-A3B"],
        )
        res_ep = await doctor_models._local_fallback_ready(ctx)
        assert res_ep.status == "pass"
        assert "http://127.0.0.1:8000/v1/models" in fetched_urls


class TestBenchInferenceScript:
    def test_dry_run_emits_structured_report(self):
        repo_root = Path(__file__).resolve().parents[3]
        script = repo_root / "scripts" / "bench_inference.py"
        assert script.is_file(), "scripts/bench_inference.py must exist"
        proc = subprocess.run(
            [sys.executable, str(script), "--dry-run", "--json"],
            capture_output=True,
            text=True,
            check=True,
            cwd=repo_root,
        )
        data = json.loads(proc.stdout)
        assert data["dry_run"] is True
        assert "single_stream" in data
        assert "prefix_cache" in data
        assert "concurrent" in data
        assert "tool_call" in data
        assert data["tool_call"]["valid"] is True

    def test_aborts_immediately_when_thermal_limit_reached(self, tmp_path):
        repo_root = Path(__file__).resolve().parents[3]
        script = repo_root / "scripts" / "bench_inference.py"
        zone = tmp_path / "thermal_zone0"
        zone.mkdir()
        (zone / "temp").write_text("86000\n", encoding="utf-8")  # 86.0C >= 84.0C
        proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "--dry-run",
                "--json",
                "--max-temp-c",
                "84",
                "--thermal-root",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            check=False,
            cwd=repo_root,
        )
        assert proc.returncode != 0
        data = json.loads(proc.stdout)
        assert data["aborted_thermal"] is True
