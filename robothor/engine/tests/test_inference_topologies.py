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

    def test_hybrid_active_turn_stays_sticky_on_queue_busy_and_spills_on_thermal_pacing(
        self, monkeypatch
    ):
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        chain = [
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
        ]

        # Cool (60C) with local slot busy (queue_busy): active multi-turn stays sticky
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 60.0)
        gate.acquire_sync(lane=lg.Lane.NORMAL)
        try:
            assert (
                select_spillover_candidates(chain[0], chain[1:], lane="normal", active_turn=True)
                == chain
            )
            assert select_spillover_candidates(
                chain[0], chain[1:], lane="normal", active_turn=False
            ) == [
                "endpoint/cloud-qwen4/Qwen4-35B-A3B",
                "endpoint/local-qwen4/Qwen4-35B-A3B",
            ]
        finally:
            gate.release()

        # Thermally paced (86C): active_turn spills because _local_slot would pace normal lane
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 86.0)
        assert select_spillover_candidates(
            chain[0], chain[1:], lane="normal", active_turn=True
        ) == [
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
            "endpoint/local-qwen4/Qwen4-35B-A3B",
        ]

        # Critical heat (>= 90C): spills even during active turn
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 90.0)
        assert select_spillover_candidates(
            chain[0], chain[1:], lane="normal", active_turn=True
        ) == [
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
            "endpoint/local-qwen4/Qwen4-35B-A3B",
        ]

    async def test_llm_client_multiturn_spillover_stays_sticky_on_cloud_at_86c(self, monkeypatch):
        """Turn 0 spills to Tier 2 cloud at 86C; turn 1 with _model stays on cloud without stalling."""
        from robothor.engine import key_pool
        from robothor.engine.llm_client import LLMClient

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        monkeypatch.setenv("CLOUD_GPU_API_KEY", "sk-spillover-multiturn")
        key_pool.reset_shared_pools()
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 86.0)
        # Tiny gate timeout: bouncing back to hot local would immediately raise 503/stall
        monkeypatch.setattr(lg, "DEFAULT_WAIT_SECONDS", 0.02)

        chain = [
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            "endpoint/cloud-qwen4/Qwen4-35B-A3B",
        ]
        dialled: list[dict] = []

        async def fake_acompletion(**kwargs):
            dialled.append(dict(kwargs))
            return SimpleNamespace(
                model="Qwen4-35B-A3B",
                choices=[SimpleNamespace(message=SimpleNamespace(content="Cloud reply"))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
            )

        try:
            client = LLMClient()
            with patch("litellm.acompletion", side_effect=fake_acompletion):
                # Turn 0: spills to Tier 2 cloud
                r0 = await client._call_llm(
                    [{"role": "user", "content": "Turn 0"}],
                    chain,
                    [],
                    broken_models=set(),
                )
                assert r0 is not None
                assert getattr(r0, "model", "") == "endpoint/cloud-qwen4/Qwen4-35B-A3B"

                # Turn 1 at 86C with assistant turn carrying _model: stays on Tier 2 cloud
                messages_t1 = [
                    {"role": "user", "content": "Turn 0"},
                    {
                        "role": "assistant",
                        "content": "Cloud reply",
                        "_model": "endpoint/cloud-qwen4/Qwen4-35B-A3B",
                    },
                    {"role": "user", "content": "Turn 1"},
                ]
                r1 = await client._call_llm(messages_t1, chain, [], broken_models=set())
                assert r1 is not None

                # Turn 2 after local cools to 60C and is idle: returns cleanly to local
                # instead of locking the conversation onto cloud/commercial indefinitely.
                monkeypatch.setattr(lg, "_read_temperature_c", lambda: 60.0)
                r2 = await client._call_llm(messages_t1, chain, [], broken_models=set())
                assert r2 is not None
        finally:
            key_pool.reset_shared_pools()

        assert len(dialled) == 3
        assert dialled[0]["api_base"] == "https://gpu.example.com/v1"
        assert dialled[1]["api_base"] == "https://gpu.example.com/v1"
        assert dialled[2]["api_base"] == "http://127.0.0.1:8000/v1"

    def test_auto_profile_and_spillover_agree_for_ollama_vs_cloud_only_fleet(self, monkeypatch):
        """Auto mode: Ollama + self_hosted_cloud -> HYBRID+spillover; cloud-only -> CLOUD+no spillover."""
        from robothor.engine.endpoints import InferenceProfile, inference_profile, spillover_enabled

        cloud_only_eps = json.dumps(
            [
                {
                    "id": "cloud-qwen4",
                    "base_url": "https://gpu.example.com/v1",
                    "api_key_env": "CLOUD_GPU_API_KEY",
                    "locality": "self_hosted_cloud",
                    "models": ["Qwen4-35B-A3B"],
                }
            ]
        )
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", cloud_only_eps)
        monkeypatch.delenv("ROBOTHOR_INFERENCE_PROFILE", raising=False)
        reset_endpoints_cache()

        # (a) Ollama fleet + self_hosted_cloud endpoint -> HYBRID & spillover enabled
        monkeypatch.setattr("robothor.engine.config.fleet_uses_ollama", lambda: True)
        assert inference_profile() is InferenceProfile.HYBRID
        assert spillover_enabled() is True

        # (b) Cloud-only fleet (no Ollama, no local endpoint) + self_hosted_cloud -> CLOUD & no spillover
        monkeypatch.setattr("robothor.engine.config.fleet_uses_ollama", lambda: False)
        assert inference_profile() is InferenceProfile.CLOUD
        assert spillover_enabled() is False

    async def test_local_profile_blocks_non_local_in_pooled_completion_and_llm_call(
        self, monkeypatch
    ):
        """ROBOTHOR_INFERENCE_PROFILE=local enforces zero cloud egress in pooled_completion and llm_call."""
        from robothor.engine.llm_client import llm_call
        from robothor.engine.pooled_completion import acompletion

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        reset_endpoints_cache()
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 50.0)

        dialled: list[dict] = []

        async def fake_acompletion(**kwargs):
            dialled.append(dict(kwargs))
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="local-only"))],
                usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
            )

        with patch("litellm.acompletion", side_effect=fake_acompletion):
            with pytest.raises(RuntimeError, match="local"):
                await acompletion(
                    model="openrouter/anthropic/claude-sonnet-4.6",
                    messages=[{"role": "user", "content": "hi"}],
                )
            with pytest.raises(RuntimeError, match="local"):
                await acompletion(
                    model="endpoint/cloud-qwen4/Qwen4-35B-A3B",
                    messages=[{"role": "user", "content": "hi"}],
                )
            with pytest.raises(RuntimeError, match="local"):
                await llm_call(
                    [{"role": "user", "content": "hi"}],
                    model="openrouter/anthropic/claude-sonnet-4.6",
                )
            with pytest.raises(RuntimeError, match="local"):
                await llm_call(
                    [{"role": "user", "content": "hi"}],
                    model=["endpoint/cloud-qwen4/Qwen4-35B-A3B"],
                )
            assert dialled == []

            # Mixed chain filters out cloud and dispatches local only
            resp = await llm_call(
                [{"role": "user", "content": "hi"}],
                model=[
                    "endpoint/cloud-qwen4/Qwen4-35B-A3B",
                    "endpoint/local-qwen4/Qwen4-35B-A3B",
                ],
            )
            assert resp.choices[0].message.content == "local-only"
            assert len(dialled) == 1
            assert dialled[0]["api_base"] == "http://127.0.0.1:8000/v1"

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

    def test_cloud_profile_skips_sysfs_thermal_reads_and_never_derates_capacity_governor(
        self, tmp_path, monkeypatch
    ):
        """Cloud profile never globs /sys/class/thermal and never derates FleetPool concurrency."""
        from robothor.engine import capacity_governor as cg
        from robothor.engine import thermal_pressure as tp

        zone = tmp_path / "thermal_zone0"
        zone.mkdir()
        (zone / "temp").write_text("96000\n", encoding="utf-8")  # 96C critical if read!
        monkeypatch.setattr(tp, "_THERMAL_ROOT", str(tmp_path))
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "cloud")

        orig_glob = Path.glob

        def fail_on_thermal_glob(self, pattern):
            if str(self) == str(tmp_path):
                raise AssertionError("thermal_pressure must not glob /sys/class/thermal in cloud")
            return orig_glob(self, pattern)

        monkeypatch.setattr(Path, "glob", fail_on_thermal_glob)

        assert tp.read_max_temperature_c() is None
        assert tp.ThermalGovernor().concurrency_for(8) == 8

        fake_pool = MagicMock()
        monkeypatch.setattr(cg, "_pool", lambda: fake_pool)
        monkeypatch.setattr(cg, "_current_mode", lambda: "cloud")
        monkeypatch.setattr(
            "robothor.engine.mode_policy.policy_for",
            lambda _mode, cloud_max_concurrent=3: SimpleNamespace(
                max_concurrent_runs=cloud_max_concurrent,
                reserved_interactive_slots=1,
            ),
        )
        gov = cg.CapacityGovernor(cloud_max_concurrent=6)
        state = gov.apply_once()
        assert state is not None
        assert state["max_concurrent_runs"] == 6
        assert state["thermal"] == {"available": False, "engaged": False}
        fake_pool.set_limits.assert_called_once_with(max_concurrent=6, reserved_slots=1)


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

    def test_local_image_endpoint_selection_respects_explicit_vs_default_vision_model(
        self, monkeypatch
    ):
        from robothor.engine.endpoints import vision_endpoint_config
        from robothor.settings import reset_settings

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        monkeypatch.delenv("ROBOTHOR_VISION_MODEL", raising=False)
        monkeypatch.delenv("ROBOTHOR_VISION_URL", raising=False)
        reset_endpoints_cache()
        reset_settings()
        try:
            # (a) Local supports_images=True endpoint IS selected when ROBOTHOR_VISION_MODEL is default
            selected = vision_endpoint_config("llama3.2-vision:11b")
            assert selected == ("http://127.0.0.1:8000/v1", "Qwen4-35B-A3B", "not-needed")

            # (b) Explicit ROBOTHOR_VISION_MODEL=llama3.2-vision:11b is NOT hijacked by local endpoint
            monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "llama3.2-vision:11b")
            reset_settings()
            assert vision_endpoint_config("llama3.2-vision:11b") is None

            # (d) ROBOTHOR_VISION_URL matching a configured endpoint resolves its declared model when default
            monkeypatch.delenv("ROBOTHOR_VISION_MODEL", raising=False)
            monkeypatch.setenv("ROBOTHOR_VISION_URL", "http://127.0.0.1:8000/v1")
            reset_settings()
            by_url = vision_endpoint_config("llama3.2-vision:11b")
            assert by_url == ("http://127.0.0.1:8000/v1", "Qwen4-35B-A3B", "not-needed")
        finally:
            reset_settings()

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

    async def test_doctor_local_fallback_ready_sends_bearer_auth_for_endpoint(self, monkeypatch):
        """Doctor /v1/models probe sends Authorization: Bearer from KeyPool for auth-gated local endpoints."""
        from robothor.doctor.checks import models as doctor_models
        from robothor.doctor.context import DoctorContext, HttpResponse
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
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", auth_local)
        monkeypatch.setenv("LOCAL_VLLM_API_KEY", "sk-doctor-local-secret")
        key_pool.reset_shared_pools()
        reset_endpoints_cache()
        monkeypatch.setattr(
            doctor_models,
            "_fleet_models",
            lambda: ["endpoint/auth-local/Qwen4-35B-A3B"],
        )

        captured: list[tuple[str, dict | None]] = []

        def fake_http_fetch(url: str, _timeout: float, headers: dict | None = None) -> HttpResponse:
            captured.append((url, headers))
            return HttpResponse(
                status=200,
                body=json.dumps({"data": [{"id": "Qwen4-35B-A3B"}]}),
            )

        ctx = DoctorContext(timeout_s=2.0, http_fetch=fake_http_fetch)
        try:
            res = await doctor_models._local_fallback_ready(ctx)
        finally:
            key_pool.reset_shared_pools()

        assert res.status == "pass", res.detail
        assert captured == [
            (
                "http://127.0.0.1:8010/v1/models",
                {"Authorization": "Bearer sk-doctor-local-secret"},
            )
        ]

    async def test_doctor_provider_keys_and_completion_for_custom_endpoints(self, monkeypatch):
        """provider.keys and provider.completion support custom ROBOTHOR_INFERENCE_ENDPOINTS."""
        from robothor.doctor.checks import models as doctor_models
        from robothor.doctor.context import DoctorContext
        from robothor.engine import key_pool
        from robothor.secrets.fingerprint import FINGERPRINT_PREFIX

        monkeypatch.setattr(key_pool, "provider_slots", lambda _pid: [])
        monkeypatch.setattr(key_pool, "resolve_keys", lambda _pid: [])
        monkeypatch.setattr(doctor_models, "_spent_pools", lambda: [])

        # 1. Local profile with local endpoint passes provider.keys
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        reset_endpoints_cache()
        res_local = await doctor_models._keys(DoctorContext(timeout_s=2.0))
        assert res_local.status == "pass", res_local.detail
        assert "local-qwen4" in res_local.detail

        # 2. Cloud profile with custom endpoint credential passes with fingerprint only (never raw key)
        cloud_only_eps = json.dumps(
            [
                {
                    "id": "cloud-qwen4",
                    "base_url": "https://gpu.example.com/v1",
                    "api_key_env": "CLOUD_GPU_API_KEY",
                    "locality": "self_hosted_cloud",
                    "models": ["Qwen4-35B-A3B"],
                }
            ]
        )
        secret = "sk-custom-cloud-endpoint-secret"
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "cloud")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", cloud_only_eps)
        monkeypatch.setenv("CLOUD_GPU_API_KEY", secret)
        key_pool.reset_shared_pools()
        reset_endpoints_cache()

        try:
            res_cloud = await doctor_models._keys(DoctorContext(timeout_s=2.0))
            assert res_cloud.status == "pass", res_cloud.detail
            assert "cloud-qwen4" in res_cloud.detail
            assert FINGERPRINT_PREFIX in res_cloud.detail
            assert secret not in res_cloud.detail

            # provider.completion can also dial the custom endpoint model
            monkeypatch.setattr(
                "robothor.engine.config._load_defaults",
                lambda _manifest_dir: {},
            )
            dialled_models: list[str] = []

            async def fake_llm_call(_messages, **kwargs):
                dialled_models.append(str(kwargs.get("model")))
                return object()

            monkeypatch.setattr("robothor.engine.llm_client.llm_call", fake_llm_call)
            res_comp = await doctor_models._completion(DoctorContext(timeout_s=2.0))
            assert res_comp.status == "pass", res_comp.detail
            assert dialled_models == ["endpoint/cloud-qwen4/Qwen4-35B-A3B"]

            # 3. Missing required api_key_env fails provider.keys
            monkeypatch.delenv("CLOUD_GPU_API_KEY", raising=False)
            key_pool.reset_shared_pools()
            res_missing = await doctor_models._keys(DoctorContext(timeout_s=2.0))
            assert res_missing.status == "fail"
        finally:
            key_pool.reset_shared_pools()

    async def test_last_resort_local_openai_endpoint_with_bearer_and_cloud_skip(self, monkeypatch):
        """last_resort probes local OpenAI /v1/models with Bearer auth and skips in cloud profile."""
        from robothor.engine import key_pool, last_resort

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
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", auth_local)
        monkeypatch.setenv("LOCAL_VLLM_API_KEY", "sk-last-resort-secret")
        key_pool.reset_shared_pools()
        reset_endpoints_cache()

        captured: list[tuple[str, dict]] = []

        class FakeResp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"data": [{"id": "Qwen4-35B-A3B"}]}

        async def fake_get(self, url, **kwargs):
            captured.append((url, dict(kwargs.get("headers") or {})))
            return FakeResp()

        async def fail_ollama(_url):
            raise AssertionError("must not probe Ollama /api/tags for OpenAI local endpoint")

        try:
            monkeypatch.setattr(last_resort, "list_local_models", fail_ollama)
            with patch.object(httpx.AsyncClient, "get", fake_get):
                found = await last_resort.reachable_local_model(
                    ["openrouter/x/y", "endpoint/auth-local/Qwen4-35B-A3B"]
                )
            assert found == "endpoint/auth-local/Qwen4-35B-A3B"
            assert captured == [
                (
                    "http://127.0.0.1:8010/v1/models",
                    {"Authorization": "Bearer sk-last-resort-secret"},
                )
            ]

            # Cloud profile skips last_resort_attempt completely without hitting localhost
            monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "cloud")

            async def fail_any_get(self, url, **_kwargs):
                raise AssertionError(f"cloud profile must not probe {url}")

            with patch.object(httpx.AsyncClient, "get", fail_any_get):
                assert (
                    await last_resort.reachable_local_model(
                        ["endpoint/auth-local/Qwen4-35B-A3B", "ollama_chat/qwen3.8:27b"]
                    )
                    is None
                )
                result = await last_resort.last_resort_attempt(
                    SimpleNamespace(),
                    SimpleNamespace(messages=[]),
                    ["endpoint/auth-local/Qwen4-35B-A3B", "ollama_chat/qwen3.8:27b"],
                )
                assert result is None
                assert last_resort.local_state() == "absent"
        finally:
            key_pool.reset_shared_pools()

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


class TestAutoCloudSafetyAndSpilloverTagging:
    async def test_auto_detected_cloud_still_reads_thermal_and_paces_local_gate(
        self, monkeypatch, tmp_path
    ):
        """Auto-detected CLOUD must NOT disable thermal pacing on physical hosts."""
        from robothor.engine import endpoints as ep_mod
        from robothor.engine import thermal_pressure as tp

        zone = tmp_path / "thermal_zone0"
        zone.mkdir()
        (zone / "temp").write_text("86000\n", encoding="utf-8")  # 86.0C

        cloud_only_eps = json.dumps(
            [
                {
                    "id": "cloud-gpu",
                    "base_url": "https://tokens.example.com/v1",
                    "api_key_env": "CLOUD_GPU_API_KEY",
                    "locality": "self_hosted_cloud",
                    "supports_images": True,
                    "models": ["Qwen4-35B-A3B"],
                }
            ]
        )
        monkeypatch.delenv("ROBOTHOR_INFERENCE_PROFILE", raising=False)
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", cloud_only_eps)
        monkeypatch.setenv("ROBOTHOR_VISION_MODEL", "llama3.2-vision:11b")
        monkeypatch.setattr(ep_mod, "_fleet_has_ollama", lambda: False)
        monkeypatch.setattr(tp, "_THERMAL_ROOT", str(tmp_path))
        reset_endpoints_cache()

        assert ep_mod.inference_profile() is ep_mod.InferenceProfile.CLOUD
        # Sensors MUST still be read unless ROBOTHOR_INFERENCE_PROFILE=cloud is explicit
        assert tp.read_max_temperature_c() == pytest.approx(86.0)

        gate = lg.LocalInferenceGate(slots=1)
        with pytest.raises(lg.LocalCapacityBusyError):
            async with gate.slot(lane=lg.Lane.NORMAL, timeout=0.1):
                pass

        # Auto-detected CLOUD must also not hijack explicit Ollama vision to a cloud endpoint
        assert ep_mod.vision_endpoint_config("llama3.2-vision:11b") is None

    async def test_non_reasoning_spilled_turn_tags_producer_model_for_queue_stickiness(
        self, monkeypatch
    ):
        """_llm_call_and_record tags _model when a turn spills without reasoning, preventing ping-pong."""
        from robothor.engine.config import EngineConfig
        from robothor.engine.models import TriggerType
        from robothor.engine.reasoning_replay import PRODUCER_MODEL_KEY
        from robothor.engine.runner import AgentRunner
        from robothor.engine.session import AgentSession

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        monkeypatch.setenv("CLOUD_GPU_API_KEY", "sk-cloud-sticky-test")
        reset_endpoints_cache()

        local_id = "endpoint/local-qwen4/Qwen4-35B-A3B"
        cloud_id = "endpoint/cloud-qwen4/Qwen4-35B-A3B"
        models = [local_id, cloud_id]

        # Simulate a non-reasoning response produced by the spilled Tier 2 cloud endpoint
        spilled_resp = SimpleNamespace(
            model=cloud_id,
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="Step 1 done.",
                        tool_calls=None,
                        reasoning_content=None,
                        reasoning=None,
                        reasoning_details=None,
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        )

        runner = AgentRunner(EngineConfig())
        session = AgentSession("test-agent", trigger_type=TriggerType.CRON)
        session.messages = [{"role": "user", "content": "Run multi-step job"}]

        async def fake_do_llm_call(*_args, **_kwargs):
            return spilled_resp

        monkeypatch.setattr(runner, "_do_llm_call", fake_do_llm_call)
        monkeypatch.setattr(session, "record_llm_call", lambda **_kw: None)

        _resp, model_used, _ms, msg_dict = await runner._llm_call_and_record(
            session=session,
            models=models,
            tool_schemas=[],
            on_content=None,
            broken_models=set(),
            temperature=0.3,
        )
        assert model_used == cloud_id
        assert msg_dict.get(PRODUCER_MODEL_KEY) == cloud_id
        session.messages.append(msg_dict)

        # On turn 1 under pure queue_busy contention (cool box), _resolve_models_for_dispatch
        # stays sticky on cloud_id instead of bouncing back to the busy local slot.
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 60.0)
        gate.acquire_sync(lane=lg.Lane.NORMAL)
        try:
            from robothor.engine.llm_client import _resolve_models_for_dispatch

            next_chain = _resolve_models_for_dispatch(models, session.messages)
            assert next_chain[0] == cloud_id
        finally:
            gate.release()

    def test_normalized_commercial_spillover_sticky_and_unprefixed_ollama_stays_local(
        self, monkeypatch
    ):
        """Normalized commercial response.model stays sticky; unprefixed local model does not."""
        from robothor.engine.endpoints import select_spillover_candidates

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _hybrid_endpoints())
        reset_endpoints_cache()

        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 60.0)
        gate.acquire_sync(lane=lg.Lane.NORMAL)
        try:
            # 1) Commercial openrouter/ spillover where response.model stripped openrouter/
            #    and appended a date stamp stays sticky on openrouter/anthropic/claude-sonnet-4.6.
            commercial_chain = select_spillover_candidates(
                "endpoint/local-qwen4/Qwen4-35B-A3B",
                ["openrouter/anthropic/claude-sonnet-4.6"],
                lane="normal",
                active_turn=True,
                last_model="anthropic/claude-sonnet-4-6-20260301",
            )
            assert commercial_chain[0] == "openrouter/anthropic/claude-sonnet-4.6"

            # 2) Local Ollama turn whose response.model omitted the ollama/ prefix MUST NOT
            #    falsely match a same-weight cloud endpoint as spilled.
            local_chain = select_spillover_candidates(
                "ollama/Qwen4-35B-A3B",
                ["endpoint/cloud-qwen4/Qwen4-35B-A3B"],
                lane="normal",
                active_turn=True,
                last_model="Qwen4-35B-A3B",
            )
            assert local_chain[0] == "ollama/Qwen4-35B-A3B"
        finally:
            gate.release()
