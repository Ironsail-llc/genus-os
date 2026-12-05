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

    def test_unconfigured_install_does_not_spill_ollama_primary_to_commercial_when_busy(
        self, monkeypatch
    ):
        """Major #2: unconfigured installs must preserve wait-on-local-slot behavior."""
        from robothor.engine.endpoints import spillover_enabled

        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 60.0)
        assert spillover_enabled() is False

        chain = [
            "ollama_chat/qwen3.8:27b",
            "openrouter/anthropic/claude-sonnet-4.6",
        ]
        gate.acquire_sync(lane=lg.Lane.NORMAL)
        try:
            result = select_spillover_candidates(
                chain[0], chain[1:], lane="normal", active_turn=False
            )
            assert result == chain
        finally:
            gate.release()

    def test_spillover_enabled_when_self_hosted_cloud_configured_without_explicit_profile(
        self, monkeypatch
    ):
        from robothor.engine.endpoints import spillover_enabled

        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 60.0)
        assert spillover_enabled() is True

        chain = [
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
        ]
        gate.acquire_sync(lane=lg.Lane.NORMAL)
        try:
            result = select_spillover_candidates(
                chain[0], chain[1:], lane="normal", active_turn=False
            )
            assert result == [
                "endpoint/cloud-qwen4/Qwen4-35B-A3B",
                "endpoint/local-qwen4/Qwen4-35B-A3B",
            ]
        finally:
            gate.release()

    def test_spillover_enabled_when_hybrid_profile_explicitly_set(self, monkeypatch):
        from robothor.engine.endpoints import spillover_enabled

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 60.0)
        assert spillover_enabled() is True

        chain = [
            "ollama_chat/qwen3.8:27b",
            "openrouter/anthropic/claude-sonnet-4.6",
        ]
        gate.acquire_sync(lane=lg.Lane.NORMAL)
        try:
            result = select_spillover_candidates(
                chain[0], chain[1:], lane="normal", active_turn=False
            )
            assert result == [
                "openrouter/anthropic/claude-sonnet-4.6",
                "ollama_chat/qwen3.8:27b",
            ]
        finally:
            gate.release()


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

    def test_local_profile_vision_never_returns_cloud_image_endpoint(self, monkeypatch):
        """Major #3: air-gapped local profile must guarantee zero cloud image egress."""
        from robothor.engine.endpoints import vision_endpoint_config

        cloud_only = json.dumps(
            [
                {
                    "id": "cloud-vlm",
                    "base_url": "https://gpu.example.com/v1",
                    "api_key_env": "CLOUD_GPU_API_KEY",
                    "locality": "self_hosted_cloud",
                    "models": ["Qwen4-35B-A3B"],
                    "supports_images": True,
                },
                {
                    "id": "commercial-vlm",
                    "base_url": "https://api.commercial.example.com/v1",
                    "api_key_env": "COMMERCIAL_VLM_KEY",
                    "locality": "commercial",
                    "models": ["vision-pro"],
                    "supports_images": True,
                },
            ]
        )
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", cloud_only)
        monkeypatch.setenv("CLOUD_GPU_API_KEY", "sk-cloud")
        monkeypatch.delenv("ROBOTHOR_VISION_MODEL", raising=False)
        reset_endpoints_cache()

        assert vision_endpoint_config() is None
        assert vision_endpoint_config("") is None
        assert vision_endpoint_config("llama3.2-vision:11b") is None
        assert vision_endpoint_config("endpoint/cloud-vlm/Qwen4-35B-A3B") is None
        assert vision_endpoint_config("endpoint/commercial-vlm/vision-pro") is None

    def test_cloud_image_endpoint_does_not_hijack_local_ollama_vlm(self, monkeypatch):
        """Major #3: declaring a cloud image endpoint must not hijack Ollama VLM."""
        from robothor.engine.endpoints import vision_endpoint_config

        cloud_img = json.dumps(
            [
                {
                    "id": "cloud-vlm",
                    "base_url": "https://gpu.example.com/v1",
                    "api_key_env": "CLOUD_GPU_API_KEY",
                    "locality": "self_hosted_cloud",
                    "models": ["Qwen4-35B-A3B"],
                    "supports_images": True,
                }
            ]
        )
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", cloud_img)
        monkeypatch.setenv("CLOUD_GPU_API_KEY", "sk-cloud")
        reset_endpoints_cache()

        # When an Ollama vision model is configured (default llama3.2-vision:11b),
        # generic endpoint fallback must not hijack it.
        assert vision_endpoint_config("llama3.2-vision:11b") is None

        # Explicit endpoint/ ref still works in hybrid profile.
        explicit = vision_endpoint_config("endpoint/cloud-vlm/Qwen4-35B-A3B")
        assert explicit is not None
        assert explicit[0] == "https://gpu.example.com/v1"
        assert explicit[1] == "Qwen4-35B-A3B"

    async def test_local_profile_blocks_explicit_cloud_vision_endpoint_in_callers(
        self, monkeypatch
    ):
        from robothor.engine.tools.handlers.images import describe_image_bytes
        from robothor.settings import reset_settings
        from robothor.vision.service import VisionService

        cloud_img = json.dumps(
            [
                {
                    "id": "cloud-vlm",
                    "base_url": "https://gpu.example.com/v1",
                    "api_key_env": "CLOUD_GPU_API_KEY",
                    "locality": "self_hosted_cloud",
                    "models": ["Qwen4-35B-A3B"],
                    "supports_images": True,
                }
            ]
        )
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", cloud_img)
        monkeypatch.setenv("CLOUD_GPU_API_KEY", "sk-cloud")
        monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "endpoint/cloud-vlm/Qwen4-35B-A3B")
        reset_endpoints_cache()
        reset_settings()

        async def fail_post(self, url, **_kwargs):
            raise AssertionError(f"must not dial {url} in local profile")

        fake_cv2 = MagicMock()
        fake_cv2.imencode.return_value = (True, MagicMock(tobytes=lambda: b"jpegbytes"))

        try:
            with (
                patch.object(httpx.AsyncClient, "post", fail_post),
                pytest.raises(RuntimeError, match="local"),
            ):
                await describe_image_bytes(b"fakepng", "Describe")

            with (
                patch("robothor.vision.service.ObjectDetector"),
                patch("robothor.vision.service.FaceRecognizer"),
                patch("robothor.vision.service._get_cv2", return_value=fake_cv2),
                patch.object(httpx.AsyncClient, "post", fail_post),
                pytest.raises(RuntimeError, match="local"),
            ):
                svc = VisionService()
                await svc.analyze_vlm(MagicMock(), "Describe")
        finally:
            reset_settings()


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

    async def test_orchestrator_ready_ignores_unused_local_endpoints(self, monkeypatch):
        """Minor #1: unused local endpoints in endpoints.yaml must not fail /ready."""
        from robothor.api import orchestrator

        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        reset_endpoints_cache()
        monkeypatch.setattr(orchestrator, "_check_database", AsyncMock(return_value="ok"))
        monkeypatch.setattr(orchestrator, "fleet_uses_ollama", lambda: False)
        monkeypatch.setattr(
            "robothor.engine.config.fleet_model_chain",
            lambda: ["openrouter/anthropic/claude-sonnet-4.6"],
        )

        async def fail_get(self, url, **_kwargs):
            raise AssertionError(f"unused local endpoint must not be probed: {url}")

        with patch.object(httpx.AsyncClient, "get", fail_get):
            resp = await orchestrator.readiness()

        assert resp.status_code == 200
        body = json.loads(resp.body)
        assert "local_endpoints" not in body["checks"]

    async def test_orchestrator_ready_sends_bearer_token_from_key_pool(self, monkeypatch):
        """Minor #1: auth-protected local /v1/models probe sends Bearer key from KeyPool."""
        from robothor.api import orchestrator
        from robothor.engine import key_pool

        auth_local = json.dumps(
            [
                {
                    "id": "auth-local",
                    "base_url": "http://127.0.0.1:8010/v1",
                    "api_key_env": "LOCAL_VLLM_API_KEY",
                    "locality": "local",
                    "models": ["Qwen4-35B-A3B"],
                }
            ]
        )
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", auth_local)
        monkeypatch.setenv("LOCAL_VLLM_API_KEY", "sk-local-vllm-secret")
        key_pool.reset_shared_pools()
        reset_endpoints_cache()
        monkeypatch.setattr(orchestrator, "_check_database", AsyncMock(return_value="ok"))
        monkeypatch.setattr(orchestrator, "fleet_uses_ollama", lambda: False)
        monkeypatch.setattr(
            "robothor.engine.config.fleet_model_chain",
            lambda: ["endpoint/auth-local/Qwen4-35B-A3B"],
        )

        captured: list[tuple[str, dict]] = []

        async def fake_get(self, url, **kwargs):
            captured.append((url, dict(kwargs.get("headers") or {})))
            return SimpleNamespace(status_code=200)

        try:
            with patch.object(httpx.AsyncClient, "get", fake_get):
                resp = await orchestrator.readiness()
        finally:
            key_pool.reset_shared_pools()

        assert resp.status_code == 200
        assert captured == [
            (
                "http://127.0.0.1:8010/v1/models",
                {"Authorization": "Bearer sk-local-vllm-secret"},
            )
        ]

    async def test_orchestrator_ready_checks_both_ollama_and_local_endpoint(self, monkeypatch):
        """Minor #1: mixed fleet checks BOTH Ollama and local OpenAI endpoints."""
        from robothor.api import orchestrator

        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        reset_endpoints_cache()
        monkeypatch.setattr(orchestrator, "_check_database", AsyncMock(return_value="ok"))
        monkeypatch.setattr(orchestrator, "fleet_uses_ollama", lambda: True)
        monkeypatch.setattr(
            "robothor.engine.config.fleet_model_chain",
            lambda: ["endpoint/local-qwen4/Qwen4-35B-A3B", "ollama_chat/qwen3.8:27b"],
        )

        probed_urls: list[str] = []

        async def fake_get(self, url, **_kwargs):
            probed_urls.append(url)
            return SimpleNamespace(status_code=200)

        # Case 1: local endpoint healthy, Ollama DOWN -> 503
        monkeypatch.setattr(
            "robothor.llm.ollama.check_model_available", AsyncMock(return_value=False)
        )
        with patch.object(httpx.AsyncClient, "get", fake_get):
            resp_degraded = await orchestrator.readiness()
        assert resp_degraded.status_code == 503
        body_degraded = json.loads(resp_degraded.body)
        assert body_degraded["checks"]["local_endpoints"] == "ok"
        assert body_degraded["checks"]["generation_model"].startswith("error:")
        assert probed_urls == ["http://127.0.0.1:8000/v1/models"]

        # Case 2: BOTH healthy -> 200
        monkeypatch.setattr(
            "robothor.llm.ollama.check_model_available", AsyncMock(return_value=True)
        )
        with patch.object(httpx.AsyncClient, "get", fake_get):
            resp_ok = await orchestrator.readiness()
        assert resp_ok.status_code == 200
        body_ok = json.loads(resp_ok.body)
        assert body_ok["checks"]["local_endpoints"] == "ok"
        assert body_ok["checks"]["generation_model"] == "ok"


class TestLlmCallTimeoutBoundsLocalSlot:
    async def test_llm_call_bounds_local_slot_wait_within_timeout(self, monkeypatch):
        """Minor #2: llm_call(..., timeout=0.05) raises TimeoutError promptly when slot is full."""
        from robothor.engine.llm_client import llm_call

        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 50.0)
        monkeypatch.setattr(lg, "DEFAULT_WAIT_SECONDS", 1.0)
        gate.acquire_sync(lane=lg.Lane.NORMAL)
        try:
            t0 = time.monotonic()
            with pytest.raises(TimeoutError):
                await llm_call(
                    [{"role": "user", "content": "hi"}],
                    model="ollama_chat/qwen3.8:27b",
                    timeout=0.05,
                    max_retries=1,
                )
            elapsed = time.monotonic() - t0
            assert elapsed < 0.25, f"llm_call blocked {elapsed:.2f}s past 0.05s timeout"
            assert gate.snapshot()["active"] == 1
        finally:
            gate.release()

    async def test_interactive_lane_bypasses_normal_thermal_pacing_on_local_slot(self, monkeypatch):
        """QA catch: _local_slot and _gated_acompletion must honor current_lane()."""
        from robothor.engine.lanes import Lane as ExecLane
        from robothor.engine.lanes import in_lane
        from robothor.engine.llm_client import LLMClient

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        reset_endpoints_cache()
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 86.0)
        # Keep gate wait tiny so a pacing regression fails immediately rather than stalling 120s
        monkeypatch.setattr(lg, "DEFAULT_WAIT_SECONDS", 0.05)

        dialled: list[dict] = []

        async def fake_acompletion(**kwargs):
            from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices

            dialled.append(dict(kwargs))
            if kwargs.get("stream"):

                async def _stream():
                    yield ModelResponseStream(
                        choices=[
                            StreamingChoices(
                                delta=Delta(content="interactive-stream"),
                                finish_reason="stop",
                            )
                        ]
                    )

                return _stream()
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="interactive-ok"))],
                usage=SimpleNamespace(prompt_tokens=8, completion_tokens=3),
            )

        with (
            patch("litellm.acompletion", side_effect=fake_acompletion),
            in_lane(ExecLane.INTERACTIVE),
        ):
            resp = await LLMClient()._call_llm(
                [{"role": "user", "content": "Hello"}],
                ["endpoint/local-qwen4/Qwen4-35B-A3B"],
                [],
                broken_models=set(),
            )
            resp_stream = await LLMClient()._call_llm_streaming(
                [{"role": "user", "content": "Hello"}],
                ["endpoint/local-qwen4/Qwen4-35B-A3B"],
                [],
                broken_models=set(),
            )

        assert resp is not None
        assert resp_stream is not None
        assert len(dialled) == 2
        assert all(d["api_base"] == "http://127.0.0.1:8000/v1" for d in dialled)

    async def test_interactive_lane_is_paced_at_critical_heat_in_local_profile(self, monkeypatch):
        """At 91C (>= CRITICAL_HEAT_C), interactive local turns are held back to protect hardware."""
        from robothor.engine.lanes import Lane as ExecLane
        from robothor.engine.lanes import in_lane
        from robothor.engine.llm_client import LLMClient

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        reset_endpoints_cache()
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 91.0)
        monkeypatch.setattr(lg, "DEFAULT_WAIT_SECONDS", 0.02)

        called = False

        async def fail_if_called(**_kwargs):
            nonlocal called
            called = True
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="x"))])

        with (
            patch("litellm.acompletion", side_effect=fail_if_called),
            patch("robothor.engine.llm_client._local_capacity_delay", return_value=0.0),
            in_lane(ExecLane.INTERACTIVE),
        ):
            resp = await LLMClient()._call_llm(
                [{"role": "user", "content": "hi"}],
                ["endpoint/local-qwen4/Qwen4-35B-A3B"],
                [],
                broken_models=set(),
            )
        assert resp is None
        assert called is False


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
