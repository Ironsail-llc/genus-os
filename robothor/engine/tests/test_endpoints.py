"""Tests for declarative EndpointSpec registry, dialect hygiene, and dispatch."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from robothor.engine.endpoints import (
    EndpointSpec,
    InferenceProfile,
    Locality,
    ReasoningDialect,
    apply_endpoint_kwargs,
    get_endpoints,
    inference_profile,
    is_endpoint_model,
    is_local_endpoint_model,
    reset_endpoints_cache,
    resolve_endpoint,
)


@pytest.fixture(autouse=True)
def _clean_endpoints(monkeypatch):
    monkeypatch.delenv("ROBOTHOR_INFERENCE_ENDPOINTS", raising=False)
    monkeypatch.delenv("ROBOTHOR_INFERENCE_PROFILE", raising=False)
    reset_endpoints_cache()
    yield
    reset_endpoints_cache()


def _sample_endpoints_payload() -> list[dict]:
    return [
        {
            "id": "local-qwen4",
            "base_url": "http://127.0.0.1:8000/v1/",
            "locality": "local",
            "max_concurrent": 2,
            "models": ["Qwen4-35B-A3B", "Qwen/Qwen4-35B-A3B"],
            "reasoning_dialect": "qwen_template",
            "supports_developer_role": False,
            "supports_images": True,
            "max_input_tokens": 262_144,
            "max_output_tokens": 32_768,
            "default_output_tokens": 8_192,
            "ttft_hint_ms": 1800,
        },
        {
            "id": "cloud-gpu",
            "base_url": "https://gpu.example.com/v1",
            "api_key_env": "CLOUD_GPU_API_KEY",
            "locality": "self_hosted_cloud",
            "max_concurrent": 16,
            "models": ["Qwen4-35B-A3B"],
            "reasoning_dialect": "openai",
            "supports_developer_role": True,
            "supports_images": True,
            "supports_thinking": True,
            "max_input_tokens": 262_144,
            "max_output_tokens": 32_768,
            "default_output_tokens": 8_192,
            "ttft_hint_ms": 1200,
        },
        {
            "id": "plain-local",
            "base_url": "http://localhost:8080/v1",
            "locality": "local",
            "models": ["llama-3.3-8b"],
            "reasoning_dialect": "none",
        },
    ]


class TestEndpointRegistryLoading:
    def test_load_from_json_env_list(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(_sample_endpoints_payload()))
        eps = get_endpoints()
        assert set(eps) == {"local-qwen4", "cloud-gpu", "plain-local"}
        spec = eps["local-qwen4"]
        assert isinstance(spec, EndpointSpec)
        assert spec.base_url == "http://127.0.0.1:8000/v1"
        assert spec.locality is Locality.LOCAL
        assert spec.reasoning_dialect is ReasoningDialect.QWEN_TEMPLATE
        assert spec.supports_developer_role is False
        assert spec.supports_images is True
        assert spec.max_input_tokens == 262_144

    def test_load_from_yaml_file_path(self, tmp_path, monkeypatch):
        cfg = tmp_path / "endpoints.yaml"
        cfg.write_text(
            "endpoints:\n"
            "  - id: file-vllm\n"
            "    base_url: http://127.0.0.1:8001/v1\n"
            "    locality: local\n"
            "    models: [Qwen4-35B-A3B]\n"
            "    reasoning_dialect: qwen_template\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", str(cfg))
        eps = get_endpoints()
        assert "file-vllm" in eps
        assert eps["file-vllm"].base_url == "http://127.0.0.1:8001/v1"
        assert eps["file-vllm"].models == ("Qwen4-35B-A3B",)

    def test_model_prefix_resolution_preserves_slashes_and_colons(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(_sample_endpoints_payload()))
        assert is_endpoint_model("endpoint/local-qwen4/Qwen/Qwen4-35B-A3B")
        assert not is_endpoint_model("ollama_chat/qwen4:35b-a3b")
        assert not is_endpoint_model("endpoint/only-id")

        resolved = resolve_endpoint("endpoint/local-qwen4/Qwen/Qwen4-35B-A3B")
        assert resolved is not None
        spec, upstream = resolved
        assert spec.id == "local-qwen4"
        assert upstream == "Qwen/Qwen4-35B-A3B"

        resolved_tag = resolve_endpoint("endpoint/local-qwen4/qwen4:35b-a3b")
        assert resolved_tag is not None
        assert resolved_tag[1] == "qwen4:35b-a3b"

        assert is_local_endpoint_model("endpoint/local-qwen4/Qwen4-35B-A3B") is True
        assert is_local_endpoint_model("endpoint/cloud-gpu/Qwen4-35B-A3B") is False
        assert resolve_endpoint("endpoint/unknown/foo") is None

    def test_inference_profile_parsing(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "cloud")
        assert inference_profile() is InferenceProfile.CLOUD
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        assert inference_profile() is InferenceProfile.LOCAL
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        assert inference_profile() is InferenceProfile.HYBRID


class TestModelRegistryAndManifestIntegration:
    def test_endpoint_models_exposed_in_model_registry(self, monkeypatch):
        from robothor.engine.model_registry import (
            get_model_limits,
            image_capability,
            list_models,
            list_registered_models,
            supports_cache_control,
        )

        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(_sample_endpoints_payload()))
        model_id = "endpoint/local-qwen4/Qwen4-35B-A3B"
        limits = get_model_limits(model_id)
        assert limits.max_input_tokens == 262_144
        assert limits.max_output_tokens == 32_768
        assert limits.supports_thinking is True
        assert limits.accepts_images is True
        assert limits.input_cost_per_token == 0.0

        registered = list_registered_models()
        assert model_id in registered
        listed_ids = {row.model_id for row in list_models()}
        assert model_id in listed_ids
        assert image_capability(model_id) == "accepts"
        assert supports_cache_control(model_id) is False

    def test_manifest_schema_accepts_configured_endpoint_without_warnings(self, monkeypatch):
        from robothor.engine.manifest_schema import validate

        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(_sample_endpoints_payload()))
        manifest = {
            "id": "example-agent",
            "name": "Example Agent",
            "model": {
                "primary": "endpoint/local-qwen4/Qwen4-35B-A3B",
                "fallbacks": ["endpoint/cloud-gpu/Qwen4-35B-A3B"],
            },
        }
        issues = validate(manifest)
        model_warnings = [i for i in issues if i.code == "model_not_registered"]
        assert model_warnings == []

    def test_admin_providers_known_models_includes_endpoints(self, monkeypatch):
        from robothor.engine.admin_providers import known_models

        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(_sample_endpoints_payload()))
        ids = {row["id"]: row for row in known_models()}
        assert "endpoint/local-qwen4/Qwen4-35B-A3B" in ids
        assert ids["endpoint/local-qwen4/Qwen4-35B-A3B"]["source"] == "endpoint"

    def test_llm_budgets_local_vs_ollama_timeout(self, monkeypatch):
        from robothor.engine.llm_budgets import is_local_model, uses_ollama_timeout

        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(_sample_endpoints_payload()))
        assert is_local_model("endpoint/local-qwen4/Qwen4-35B-A3B") is True
        assert is_local_model("endpoint/cloud-gpu/Qwen4-35B-A3B") is False
        assert uses_ollama_timeout("endpoint/local-qwen4/Qwen4-35B-A3B") is False
        assert uses_ollama_timeout("ollama_chat/qwen3.8:27b") is True


class TestLLMClientDialectAndHygiene:
    def test_openai_v1_hygiene_qwen_template_and_developer_role(self, monkeypatch):
        from robothor.engine.llm_client import LLMClient

        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(_sample_endpoints_payload()))
        messages = [
            {"role": "system", "content": "You are helpful.\n\n---\n\nCurrent time: 2026-01-01"},
            {"role": "developer", "content": "Follow the plan."},
            {"role": "user", "content": "Hello"},
        ]
        kwargs = LLMClient._build_llm_kwargs(
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            messages,
            [],
            100,
            0.3,
        )
        assert kwargs["model"] == "openai/Qwen4-35B-A3B"
        assert kwargs["api_base"] == "http://127.0.0.1:8000/v1"
        assert kwargs["api_key"] == "not-needed"
        # Strict OpenAI /v1 hygiene: never Ollama kwargs, never Anthropic cache_control
        assert "num_ctx" not in kwargs
        assert "keep_alive" not in kwargs
        assert "thinking" not in kwargs
        assert kwargs["extra_body"]["chat_template_kwargs"]["enable_thinking"] is True
        # Byte-stable system prompt (Current time moved out) and string content (no cache_control)
        assert isinstance(kwargs["messages"][0]["content"], str)
        assert "Current time:" not in kwargs["messages"][0]["content"]
        # supports_developer_role=False rewrites developer turns to [engine] user turns
        assert not any(m["role"] == "developer" for m in kwargs["messages"])
        assert any(
            m["role"] == "user" and str(m["content"]).startswith("[engine] ")
            for m in kwargs["messages"]
        )

        # thinking_reduced=True disables thinking on QWEN_TEMPLATE
        reduced = LLMClient._build_llm_kwargs(
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            messages,
            [],
            100,
            0.3,
            thinking_reduced=True,
        )
        assert reduced["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False

    def test_openai_dialect_and_key_pool_auth(self, monkeypatch):
        from robothor.engine import key_pool
        from robothor.engine.llm_client import LLMClient

        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(_sample_endpoints_payload()))
        monkeypatch.setenv("CLOUD_GPU_API_KEY", "sk-cloud-gpu-secret")
        key_pool.reset_shared_pools()
        try:
            assert (
                key_pool.env_var_for_model("endpoint/cloud-gpu/Qwen4-35B-A3B")
                == "CLOUD_GPU_API_KEY"
            )
            assert (
                key_pool.api_key_for_model("endpoint/cloud-gpu/Qwen4-35B-A3B")
                == "sk-cloud-gpu-secret"
            )

            messages = [
                {"role": "developer", "content": "Plan step 1"},
                {"role": "user", "content": "Go"},
            ]
            kwargs = LLMClient._build_llm_kwargs(
                "endpoint/cloud-gpu/Qwen4-35B-A3B", messages, [], 100, 0.3
            )
            assert kwargs["model"] == "openai/Qwen4-35B-A3B"
            assert kwargs["api_base"] == "https://gpu.example.com/v1"
            assert kwargs["reasoning_effort"] == "medium"
            assert "thinking" not in kwargs
            assert "num_ctx" not in kwargs
            assert "keep_alive" not in kwargs
            # supports_developer_role=True keeps developer role
            assert any(m["role"] == "developer" for m in kwargs["messages"])
        finally:
            key_pool.reset_shared_pools()

    def test_none_dialect_strips_thinking_params(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(_sample_endpoints_payload()))
        kwargs = {
            "model": "endpoint/plain-local/llama-3.3-8b",
            "thinking": {"type": "enabled", "budget_tokens": 2048},
            "reasoning_effort": "high",
            "num_ctx": 65536,
            "keep_alive": "30m",
        }
        apply_endpoint_kwargs("endpoint/plain-local/llama-3.3-8b", kwargs, max_tokens=4096)
        assert kwargs["model"] == "openai/llama-3.3-8b"
        assert "thinking" not in kwargs
        assert "reasoning_effort" not in kwargs
        assert "num_ctx" not in kwargs
        assert "keep_alive" not in kwargs


class TestPooledCompletionAndReasoningReplay:
    async def test_pooled_completion_translates_endpoint_and_acquires_local_gate(self, monkeypatch):
        from robothor.engine.pooled_completion import acompletion
        from robothor.llm import local_gate as lg

        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(_sample_endpoints_payload()))
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 50.0)

        observed: dict = {}

        async def fake_acompletion(**kwargs):
            observed["kwargs"] = kwargs
            observed["active_in_call"] = gate.snapshot()["active"]
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

        with patch("litellm.acompletion", side_effect=fake_acompletion):
            resp = await acompletion(
                model="endpoint/local-qwen4/Qwen4-35B-A3B",
                messages=[{"role": "user", "content": "hi"}],
            )

        assert resp.choices[0].message.content == "ok"
        assert observed["active_in_call"] == 1
        assert gate.snapshot()["active"] == 0
        assert observed["kwargs"]["model"] == "openai/Qwen4-35B-A3B"
        assert observed["kwargs"]["api_base"] == "http://127.0.0.1:8000/v1"
        assert observed["kwargs"]["api_key"] == "not-needed"

    async def test_pooled_completion_preserves_caller_reduced_thinking_kwargs(self, monkeypatch):
        """Caller-supplied reduced=True thinking kwargs survive apply_endpoint_kwargs."""
        from robothor.engine import key_pool
        from robothor.engine.llm_client import thinking_kwargs_for_call
        from robothor.engine.pooled_completion import acompletion
        from robothor.llm import local_gate as lg

        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(_sample_endpoints_payload()))
        monkeypatch.setenv("CLOUD_GPU_API_KEY", "sk-cloud-reduced-test")
        key_pool.reset_shared_pools()
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 50.0)

        captured: list[dict] = []

        async def fake_acompletion(**kwargs):
            captured.append(dict(kwargs))
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

        try:
            with patch("litellm.acompletion", side_effect=fake_acompletion):
                qwen_model = "endpoint/local-qwen4/Qwen4-35B-A3B"
                await acompletion(
                    model=qwen_model,
                    messages=[{"role": "user", "content": "summarize"}],
                    **thinking_kwargs_for_call(qwen_model, 4096, reduced=True),
                )
                openai_model = "endpoint/cloud-gpu/Qwen4-35B-A3B"
                await acompletion(
                    model=openai_model,
                    messages=[{"role": "user", "content": "summarize"}],
                    **thinking_kwargs_for_call(openai_model, 4096, reduced=True),
                )
        finally:
            key_pool.reset_shared_pools()

        assert len(captured) == 2
        assert captured[0]["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False
        assert captured[1]["reasoning_effort"] == "low"

    def test_reasoning_replay_preserves_across_local_and_cloud_same_model(self):
        from robothor.engine.reasoning_replay import same_model, strip_reasoning_for_model

        assert same_model(
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            "endpoint/cloud-gpu/Qwen4-35B-A3B",
        )
        assert not same_model(
            "endpoint/local-qwen4/qwen4:35b-a3b",
            "endpoint/local-qwen4/qwen4:8b",
        )
        history = [
            {
                "role": "assistant",
                "content": "Checking.",
                "reasoning_content": "step 1 thought",
                "_model": "endpoint/local-qwen4/Qwen4-35B-A3B",
            }
        ]
        replayed = strip_reasoning_for_model(history, "endpoint/cloud-gpu/Qwen4-35B-A3B")
        assert replayed[0]["reasoning_content"] == "step 1 thought"
        assert "_model" not in replayed[0]

        # Different model still strips reasoning_content
        different = strip_reasoning_for_model(history, "openrouter/anthropic/claude-sonnet-4.6")
        assert "reasoning_content" not in different[0]


class TestEndpointCredentialIsolation:
    """Major #1: OPENAI_API_KEY must NEVER leak to an endpoint/ base_url."""

    @staticmethod
    def _gateway_endpoints() -> list[dict]:
        return [
            {
                "id": "open-cloud-gw",
                "base_url": "https://gw.example.com/v1",
                "locality": "self_hosted_cloud",
                "models": ["qwen4"],
                "reasoning_dialect": "none",
            },
            {
                "id": "open-commercial-gw",
                "base_url": "https://commercial.example.com/v1",
                "locality": "commercial",
                "models": ["qwen4"],
                "reasoning_dialect": "none",
            },
            {
                "id": "auth-gw",
                "base_url": "https://auth-gw.example.com/v1",
                "api_key_env": "MY_GW_KEY",
                "locality": "self_hosted_cloud",
                "models": ["qwen4"],
                "reasoning_dialect": "none",
            },
        ]

    async def test_no_api_key_env_sets_not_needed_for_all_localities_never_leaks_openai_key(
        self, monkeypatch
    ):
        from robothor.engine import key_pool
        from robothor.engine.llm_client import LLMClient, llm_call
        from robothor.engine.pooled_completion import acompletion

        secret = "sk-live-secret-should-never-leak"
        monkeypatch.setenv("OPENAI_API_KEY", secret)
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(self._gateway_endpoints()))
        key_pool.reset_shared_pools()

        try:
            for ep_id in ("open-cloud-gw", "open-commercial-gw"):
                model_id = f"endpoint/{ep_id}/qwen4"
                kw = {"model": model_id, "messages": [{"role": "user", "content": "hi"}]}
                apply_endpoint_kwargs(model_id, kw)
                assert kw["api_key"] == "not-needed"
                assert kw["api_key"] != secret

            observed: list[dict] = []

            async def fake_acompletion(**kwargs):
                from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices

                observed.append(dict(kwargs))
                if kwargs.get("stream"):

                    async def _stream():
                        yield ModelResponseStream(
                            choices=[
                                StreamingChoices(
                                    delta=Delta(content="streamed"),
                                    finish_reason="stop",
                                )
                            ]
                        )

                    return _stream()
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
                    usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
                )

            target = "endpoint/open-cloud-gw/qwen4"
            with patch("litellm.acompletion", side_effect=fake_acompletion):
                resp_c = await LLMClient()._call_llm(
                    [{"role": "user", "content": "hi"}], [target], [], broken_models=set()
                )
                resp_s = await LLMClient()._call_llm_streaming(
                    [{"role": "user", "content": "hi"}], [target], [], broken_models=set()
                )
                resp_l = await llm_call([{"role": "user", "content": "hi"}], model=target)
                resp_p = await acompletion(
                    model=target, messages=[{"role": "user", "content": "hi"}]
                )

            assert resp_c is not None
            assert resp_s is not None
            assert resp_l is not None
            assert resp_p is not None

            assert len(observed) == 4
            for call_kw in observed:
                assert call_kw["api_key"] == "not-needed"
                assert call_kw["api_key"] != secret
                assert call_kw["api_base"] == "https://gw.example.com/v1"
        finally:
            key_pool.reset_shared_pools()

    async def test_unset_api_key_env_is_refused_or_skipped_never_leaks_openai_key(
        self, monkeypatch
    ):
        from robothor.engine import key_pool
        from robothor.engine.endpoints import EndpointCredentialError
        from robothor.engine.llm_client import LLMClient, llm_call
        from robothor.engine.pooled_completion import acompletion

        secret = "sk-live-secret-should-never-leak"
        monkeypatch.setenv("OPENAI_API_KEY", secret)
        monkeypatch.delenv("MY_GW_KEY", raising=False)
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(self._gateway_endpoints()))
        key_pool.reset_shared_pools()

        target = "endpoint/auth-gw/qwen4"
        fallback = "endpoint/open-cloud-gw/qwen4"
        observed: list[dict] = []

        async def fake_acompletion(**kwargs):
            from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices

            observed.append(dict(kwargs))
            if kwargs.get("stream"):

                async def _stream():
                    yield ModelResponseStream(
                        choices=[
                            StreamingChoices(
                                delta=Delta(content="fallback-ok"),
                                finish_reason="stop",
                            )
                        ]
                    )

                return _stream()
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="fallback-ok"))],
                usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
            )

        try:
            # 1. apply_endpoint_kwargs refuses immediately
            with pytest.raises(EndpointCredentialError):
                apply_endpoint_kwargs(target, {"model": target})

            with patch("litellm.acompletion", side_effect=fake_acompletion):
                # 2. pooled_completion refuses without touching litellm
                with pytest.raises(EndpointCredentialError):
                    await acompletion(model=target, messages=[{"role": "user", "content": "hi"}])
                assert observed == []

                # 3. llm_call with single unconfigured endpoint raises without touching litellm
                with pytest.raises(EndpointCredentialError):
                    await llm_call([{"role": "user", "content": "hi"}], model=target)
                assert observed == []

                # 4. llm_call with chain skips auth-gw and reaches fallback
                resp = await llm_call([{"role": "user", "content": "hi"}], model=[target, fallback])
                assert resp.choices[0].message.content == "fallback-ok"

                # 5. LLMClient._call_llm skips auth-gw and reaches fallback
                resp_c = await LLMClient()._call_llm(
                    [{"role": "user", "content": "hi"}],
                    [target, fallback],
                    [],
                    broken_models=set(),
                )
                assert resp_c is not None

                # 6. LLMClient._call_llm_streaming skips auth-gw and reaches fallback
                resp_s = await LLMClient()._call_llm_streaming(
                    [{"role": "user", "content": "hi"}],
                    [target, fallback],
                    [],
                    broken_models=set(),
                )
                assert resp_s is not None

            assert len(observed) == 3
            for call_kw in observed:
                assert call_kw["api_base"] == "https://gw.example.com/v1"
                assert call_kw["api_key"] != secret
                assert call_kw.get("api_base") != "https://auth-gw.example.com/v1"
        finally:
            key_pool.reset_shared_pools()

    async def test_exhausted_endpoint_pool_refuses_never_leaks_openai_key(self, monkeypatch):
        from robothor.engine import key_pool
        from robothor.engine.endpoints import EndpointCredentialError
        from robothor.engine.pooled_completion import acompletion

        secret = "sk-live-secret-should-never-leak"
        monkeypatch.setenv("OPENAI_API_KEY", secret)
        monkeypatch.setenv("MY_GW_KEY", "sk-bad-gw-key")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(self._gateway_endpoints()))
        key_pool.reset_shared_pools()

        try:
            pool = key_pool.shared_pool("MY_GW_KEY")
            assert pool is not None
            pool.retire("sk-bad-gw-key", key_pool.Retirement.AUTH_FAILED)

            target = "endpoint/auth-gw/qwen4"
            with pytest.raises(EndpointCredentialError):
                apply_endpoint_kwargs(target, {"model": target})

            called = False

            async def fail_if_called(**_kwargs):
                nonlocal called
                called = True

            with (
                patch("litellm.acompletion", side_effect=fail_if_called),
                pytest.raises(EndpointCredentialError),
            ):
                await acompletion(model=target, messages=[{"role": "user", "content": "hi"}])
            assert called is False
        finally:
            key_pool.reset_shared_pools()


class TestCommercialEndpointCostAccounting:
    """Commercial endpoints carry token pricing so spend caps and cost breakers fire."""

    def test_commercial_endpoint_pricing_flows_to_llm_client_cost(self, monkeypatch):
        from types import SimpleNamespace

        from robothor.engine.llm_client import LLMClient
        from robothor.engine.model_registry import get_model_limits

        endpoints_cfg = [
            {
                "id": "paid-gw",
                "base_url": "https://paid.example.com/v1",
                "api_key_env": "PAID_GW_KEY",
                "locality": "commercial",
                "models": ["qwen4-pro"],
                "input_cost_per_token": 0.0000015,
                "output_cost_per_token": 0.000006,
            }
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))

        model_id = "endpoint/paid-gw/qwen4-pro"
        limits = get_model_limits(model_id)
        assert limits.input_cost_per_token == pytest.approx(0.0000015)
        assert limits.output_cost_per_token == pytest.approx(0.000006)

        resp = SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=10_000, completion_tokens=2_000),
        )
        cost = LLMClient()._response_cost(
            response=resp,
            model_used=model_id,
            models=[model_id],
            input_tokens=10_000,
            output_tokens=2_000,
            cache_creation_tokens=0,
            cache_read_tokens=0,
        )
        # 10,000 * 0.0000015 + 2,000 * 0.000006 = 0.015 + 0.012 = 0.027
        assert cost == pytest.approx(0.027)
        assert cost > 0.0

    async def test_commercial_endpoint_dispatch_tags_response_model_for_cost_accounting(
        self, monkeypatch
    ):
        """Production agent path: response.model is tagged back to endpoint/<id>/<model>."""
        from types import SimpleNamespace

        from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices

        from robothor.engine import key_pool
        from robothor.engine.llm_client import LLMClient, llm_call
        from robothor.engine.pooled_completion import acompletion

        endpoints_cfg = [
            {
                "id": "paid-gw",
                "base_url": "https://paid.example.com/v1",
                "api_key_env": "PAID_GW_KEY",
                "locality": "commercial",
                "models": ["qwen4-pro"],
                "input_cost_per_token": 0.0000015,
                "output_cost_per_token": 0.000006,
            }
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
        monkeypatch.setenv("PAID_GW_KEY", "sk-paid-gw-test")
        key_pool.reset_shared_pools()

        model_id = "endpoint/paid-gw/qwen4-pro"

        async def fake_acompletion(**kwargs):
            # Simulate LiteLLM returning the upstream model name, NOT endpoint/<id>/<model>
            if kwargs.get("stream"):

                async def _stream():
                    yield ModelResponseStream(
                        model="qwen4-pro",
                        choices=[
                            StreamingChoices(
                                delta=Delta(content="streamed paid"),
                                finish_reason="stop",
                            )
                        ],
                        usage={"prompt_tokens": 10_000, "completion_tokens": 2_000},
                    )

                return _stream()
            return SimpleNamespace(
                model="qwen4-pro",
                choices=[SimpleNamespace(message=SimpleNamespace(content="paid reply"))],
                usage=SimpleNamespace(prompt_tokens=10_000, completion_tokens=2_000),
            )

        try:
            client = LLMClient()
            with patch("litellm.acompletion", side_effect=fake_acompletion):
                resp = await client._call_llm(
                    [{"role": "user", "content": "hi"}],
                    [model_id],
                    [],
                    broken_models=set(),
                )
                assert resp is not None
                # Exactly what run_llm_calls.py:217 computes:
                model_used = getattr(resp, "model", "") or model_id
                assert model_used == model_id
                cost = client._response_cost(
                    response=resp,
                    model_used=model_used,
                    models=[model_id],
                    input_tokens=10_000,
                    output_tokens=2_000,
                    cache_creation_tokens=0,
                    cache_read_tokens=0,
                )
                assert cost == pytest.approx(0.027)

                stream_resp = await client._call_llm_streaming(
                    [{"role": "user", "content": "hi"}],
                    [model_id],
                    [],
                    broken_models=set(),
                )
                assert stream_resp is not None
                assert getattr(stream_resp, "model", "") == model_id

                aux_resp = await llm_call(
                    messages=[{"role": "user", "content": "hi"}],
                    model=model_id,
                    max_retries=1,
                )
                assert getattr(aux_resp, "model", "") == model_id

                pooled_resp = await acompletion(
                    model=model_id,
                    messages=[{"role": "user", "content": "hi"}],
                )
                assert getattr(pooled_resp, "model", "") == model_id
        finally:
            key_pool.reset_shared_pools()

    def test_commercial_endpoint_with_zero_cost_logs_warning(self, monkeypatch, caplog):
        import logging

        endpoints_cfg = [
            {
                "id": "unpriced-commercial",
                "base_url": "https://unpriced.example.com/v1",
                "locality": "commercial",
                "models": ["some-model"],
            }
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
        with caplog.at_level(logging.WARNING, logger="robothor.engine.endpoints"):
            eps = get_endpoints()
        assert "unpriced-commercial" in eps
        assert any(
            "unpriced-commercial" in rec.message and "cost" in rec.message.lower()
            for rec in caplog.records
        )


class TestUniversalEndpointProtocols:
    """EndpointSpec.protocol supports openai, anthropic, ollama, gemini, and litellm."""

    def test_parse_and_dispatch_all_five_protocols(self, monkeypatch):
        from robothor.engine import key_pool
        from robothor.engine.endpoints import (
            EndpointProtocol,
            endpoint_probe_path,
            endpoint_to_model_limits,
        )

        endpoints_cfg = [
            {
                "id": "claude-gw",
                "protocol": "anthropic",
                "base_url": "https://anthropic-proxy.example.com",
                "api_key_env": "CLAUDE_GW_KEY",
                "locality": "self_hosted_cloud",
                "supports_thinking": True,
                "models": ["claude-sonnet-4-6"],
            },
            {
                "id": "ollama-native",
                "protocol": "ollama",
                "base_url": "http://127.0.0.1:11434",
                "locality": "local",
                "supports_thinking": True,
                "max_input_tokens": 131_072,
                "models": ["qwen4:35b-a3b"],
            },
            {
                "id": "gemini-direct",
                "protocol": "gemini",
                "api_key_env": "MY_GEMINI_KEY",
                "locality": "commercial",
                "input_cost_per_token": 0.000001,
                "output_cost_per_token": 0.000004,
                "models": ["gemini-2.5-pro"],
            },
            {
                "id": "bedrock-cloud",
                "protocol": "litellm",
                "locality": "commercial",
                "input_cost_per_token": 0.000003,
                "output_cost_per_token": 0.000015,
                "models": ["bedrock/anthropic.claude-sonnet-4-6-v1:0"],
            },
            {
                "id": "anthropic-open-gw",
                "protocol": "anthropic",
                "base_url": "https://unauthed-anthropic.example.com",
                "locality": "self_hosted_cloud",
                "models": ["claude-sonnet-4-6"],
            },
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
        monkeypatch.setenv("CLAUDE_GW_KEY", "sk-ant-gw-secret")
        monkeypatch.setenv("MY_GEMINI_KEY", "gem-secret")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "host-ant-must-not-leak")
        key_pool.reset_shared_pools()

        try:
            eps = get_endpoints()
            assert eps["claude-gw"].protocol is EndpointProtocol.ANTHROPIC
            assert eps["ollama-native"].protocol is EndpointProtocol.OLLAMA
            assert eps["gemini-direct"].protocol is EndpointProtocol.GEMINI
            assert eps["bedrock-cloud"].protocol is EndpointProtocol.LITELLM

            # Anthropic protocol enables prompt cache_control and uses anthropic/ prefix + temperature=1.0
            assert endpoint_to_model_limits(eps["claude-gw"]).supports_cache_control is True
            assert endpoint_to_model_limits(eps["ollama-native"]).supports_cache_control is False
            ant_kwargs = apply_endpoint_kwargs(
                "endpoint/claude-gw/claude-sonnet-4-6",
                {"model": "endpoint/claude-gw/claude-sonnet-4-6", "num_ctx": 4096},
                max_tokens=16_384,
            )
            assert ant_kwargs["model"] == "anthropic/claude-sonnet-4-6"
            assert ant_kwargs["api_base"] == "https://anthropic-proxy.example.com"
            assert ant_kwargs["api_key"] == "sk-ant-gw-secret"
            assert "num_ctx" not in ant_kwargs
            assert ant_kwargs["thinking"]["type"] == "enabled"
            assert ant_kwargs["temperature"] == 1.0

            # Custom anthropic base_url without api_key_env never leaks host ANTHROPIC_API_KEY
            ant_open_kwargs = apply_endpoint_kwargs(
                "endpoint/anthropic-open-gw/claude-sonnet-4-6",
                {"model": "endpoint/anthropic-open-gw/claude-sonnet-4-6"},
            )
            assert ant_open_kwargs["api_key"] == "not-needed"

            # Native Ollama protocol preserves num_ctx/keep_alive and routes to ollama_chat/
            ol_kwargs = apply_endpoint_kwargs(
                "endpoint/ollama-native/qwen4:35b-a3b",
                {"model": "endpoint/ollama-native/qwen4:35b-a3b", "keep_alive": "15m"},
            )
            assert ol_kwargs["model"] == "ollama_chat/qwen4:35b-a3b"
            assert ol_kwargs["api_base"] == "http://127.0.0.1:11434"
            assert ol_kwargs["num_ctx"] == 131_072
            assert ol_kwargs["keep_alive"] == "15m"
            assert "api_key" not in ol_kwargs
            assert ol_kwargs["reasoning_effort"] == "medium"

            # Gemini direct (empty base_url allowed)
            gem_kwargs = apply_endpoint_kwargs(
                "endpoint/gemini-direct/gemini-2.5-pro",
                {"model": "endpoint/gemini-direct/gemini-2.5-pro"},
            )
            assert gem_kwargs["model"] == "gemini/gemini-2.5-pro"
            assert "api_base" not in gem_kwargs
            assert gem_kwargs["api_key"] == "gem-secret"

            # LiteLLM passthrough (Bedrock IAM: empty base_url & empty api_key_env allowed)
            bed_kwargs = apply_endpoint_kwargs(
                "endpoint/bedrock-cloud/bedrock/anthropic.claude-sonnet-4-6-v1:0",
                {"model": "endpoint/bedrock-cloud/bedrock/anthropic.claude-sonnet-4-6-v1:0"},
            )
            assert bed_kwargs["model"] == "bedrock/anthropic.claude-sonnet-4-6-v1:0"
            assert "api_base" not in bed_kwargs
            assert "api_key" not in bed_kwargs

            # Health/readiness probe paths match protocol
            assert endpoint_probe_path(eps["ollama-native"]) == "http://127.0.0.1:11434/api/tags"
            assert endpoint_probe_path(eps["claude-gw"]) is None
            assert endpoint_probe_path(eps["bedrock-cloud"]) is None
        finally:
            key_pool.reset_shared_pools()

    def test_vision_endpoint_config_skips_non_openai_protocols(self, monkeypatch):
        from robothor.engine.endpoints import vision_endpoint_config

        endpoints_cfg = [
            {
                "id": "claude-vision",
                "protocol": "anthropic",
                "base_url": "https://anthropic-proxy.example.com",
                "locality": "local",
                "supports_images": True,
                "models": ["claude-sonnet-4-6"],
            }
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        reset_endpoints_cache()

        assert vision_endpoint_config("endpoint/claude-vision/claude-sonnet-4-6") is None
        assert vision_endpoint_config("llama3.2-vision:11b") is None

    def test_omitted_locality_inferred_safely_never_defaults_cloud_to_local(self, monkeypatch):
        from robothor.engine.endpoints import (
            Locality,
            is_local_candidate,
            select_spillover_candidates,
        )

        endpoints_cfg = [
            {
                "id": "claude-no-loc",
                "protocol": "anthropic",
                "models": ["claude-sonnet-4-6"],
            },
            {
                "id": "bedrock-no-loc",
                "protocol": "litellm",
                "models": ["bedrock/anthropic.claude-sonnet-4-6-v1:0"],
            },
            {
                "id": "remote-vllm-no-loc",
                "base_url": "https://gpu.example.com/v1",
                "models": ["qwen4"],
            },
            {
                "id": "lan-vllm-no-loc",
                "base_url": "http://192.168.1.50:8000/v1",
                "models": ["qwen4"],
            },
            {
                "id": "loopback-vllm-no-loc",
                "base_url": "http://127.0.0.1:8000/v1",
                "models": ["qwen4"],
            },
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        reset_endpoints_cache()

        eps = get_endpoints()
        assert eps["claude-no-loc"].locality is Locality.COMMERCIAL
        assert eps["bedrock-no-loc"].locality is Locality.COMMERCIAL
        assert eps["remote-vllm-no-loc"].locality is Locality.SELF_HOSTED_CLOUD
        assert eps["lan-vllm-no-loc"].locality is Locality.LOCAL
        assert eps["loopback-vllm-no-loc"].locality is Locality.LOCAL

        assert not is_local_candidate("endpoint/claude-no-loc/claude-sonnet-4-6")
        assert not is_local_candidate(
            "endpoint/bedrock-no-loc/bedrock/anthropic.claude-sonnet-4-6-v1:0"
        )
        assert not is_local_candidate("endpoint/remote-vllm-no-loc/qwen4")
        assert is_local_candidate("endpoint/lan-vllm-no-loc/qwen4")
        assert is_local_candidate("endpoint/loopback-vllm-no-loc/qwen4")

        # Under local profile, cloud specs with omitted locality are filtered out
        filtered = select_spillover_candidates(
            "endpoint/loopback-vllm-no-loc/qwen4",
            [
                "endpoint/claude-no-loc/claude-sonnet-4-6",
                "endpoint/remote-vllm-no-loc/qwen4",
                "endpoint/lan-vllm-no-loc/qwen4",
            ],
        )
        assert filtered == [
            "endpoint/loopback-vllm-no-loc/qwen4",
            "endpoint/lan-vllm-no-loc/qwen4",
        ]

    def test_litellm_custom_base_url_prevents_keyed_provider_leak(self, monkeypatch):
        endpoints_cfg = [
            {
                "id": "litellm-custom-keyed",
                "protocol": "litellm",
                "base_url": "https://gw.example.com/v1",
                "locality": "self_hosted_cloud",
                "models": ["openai/foo", "openrouter/bar"],
            },
            {
                "id": "litellm-custom-bedrock",
                "protocol": "litellm",
                "base_url": "https://bedrock-vpc.example.com",
                "locality": "self_hosted_cloud",
                "models": ["bedrock/anthropic.claude-sonnet-4-6-v1:0"],
            },
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
        monkeypatch.setenv("OPENAI_API_KEY", "sk-must-never-leak")
        reset_endpoints_cache()

        keyed_kwargs = apply_endpoint_kwargs(
            "endpoint/litellm-custom-keyed/openai/foo",
            {"model": "endpoint/litellm-custom-keyed/openai/foo"},
        )
        assert keyed_kwargs["api_key"] == "not-needed"

        iam_kwargs = apply_endpoint_kwargs(
            "endpoint/litellm-custom-bedrock/bedrock/anthropic.claude-sonnet-4-6-v1:0",
            {"model": "endpoint/litellm-custom-bedrock/bedrock/anthropic.claude-sonnet-4-6-v1:0"},
        )
        assert "api_key" not in iam_kwargs

    def test_malformed_numeric_field_warns_without_discarding_registry(self, monkeypatch):
        endpoints_cfg = [
            {
                "id": "typo-ep",
                "base_url": "http://127.0.0.1:8000/v1",
                "max_input_tokens": "16k",
                "ttft_hint_ms": "fast",
                "models": ["qwen4"],
            },
            {
                "id": "healthy-ep",
                "base_url": "http://127.0.0.1:8001/v1",
                "models": ["qwen4"],
            },
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
        reset_endpoints_cache()

        eps = get_endpoints()
        assert "typo-ep" in eps
        assert "healthy-ep" in eps
        assert eps["typo-ep"].max_input_tokens == 131_072
        assert eps["typo-ep"].ttft_hint_ms == 2000

    def test_vision_url_airgap_enforced_and_lan_allowed(self, monkeypatch):
        from robothor.engine.endpoints import vision_endpoint_config

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_VISION_URL", "https://vision.example.com/v1")
        reset_endpoints_cache()
        assert vision_endpoint_config("qwen4") is None

        monkeypatch.setenv("ROBOTHOR_VISION_URL", "http://192.168.1.50:8000/v1")
        reset_endpoints_cache()
        cfg = vision_endpoint_config("qwen4")
        assert cfg is not None
        assert cfg[0] == "http://192.168.1.50:8000/v1"

    def test_spillover_stickiness_returns_to_local_when_cool_and_idle(self, monkeypatch):
        from robothor.engine.endpoints import select_spillover_candidates
        from robothor.llm import local_gate as lg

        endpoints_cfg = [
            {
                "id": "local-qwen4",
                "base_url": "http://127.0.0.1:8000/v1",
                "locality": "local",
                "models": ["Qwen4-35B-A3B"],
            },
            {
                "id": "cloud-qwen4",
                "base_url": "https://tokens.example.com/v1",
                "locality": "self_hosted_cloud",
                "models": ["Qwen4-35B-A3B"],
            },
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
        reset_endpoints_cache()

        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: 60.0)

        # Cool and idle: even if an earlier turn fell back to commercial/cloud,
        # the next turn returns to local instead of staying permanently locked to cloud.
        chain = select_spillover_candidates(
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            ["endpoint/cloud-qwen4/Qwen4-35B-A3B", "openrouter/anthropic/claude-sonnet-4.6"],
            lane="normal",
            active_turn=True,
            last_model="openrouter/anthropic/claude-sonnet-4.6",
        )
        assert chain[0] == "endpoint/local-qwen4/Qwen4-35B-A3B"

        # Interactive lane below critical heat also returns to local even when queue is busy
        gate.acquire_sync(lane=lg.Lane.NORMAL)
        try:
            interactive_chain = select_spillover_candidates(
                "endpoint/local-qwen4/Qwen4-35B-A3B",
                ["endpoint/cloud-qwen4/Qwen4-35B-A3B"],
                lane="interactive",
                active_turn=True,
                last_model="endpoint/cloud-qwen4/Qwen4-35B-A3B",
            )
            assert interactive_chain[0] == "endpoint/local-qwen4/Qwen4-35B-A3B"
        finally:
            gate.release()

    def test_anthropic_and_bedrock_endpoints_attach_cache_control_breakpoints(self, monkeypatch):
        from robothor.engine.llm_client import LLMClient
        from robothor.engine.model_registry import supports_cache_control

        endpoints_cfg = [
            {
                "id": "claude-gw",
                "protocol": "anthropic",
                "base_url": "https://anthropic-proxy.example.com",
                "locality": "self_hosted_cloud",
                "models": ["claude-sonnet-4-6"],
            },
            {
                "id": "bedrock-claude",
                "protocol": "litellm",
                "locality": "commercial",
                "input_cost_per_token": 0.000003,
                "output_cost_per_token": 0.000015,
                "models": ["bedrock/anthropic.claude-sonnet-4-6-v1:0"],
            },
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
        reset_endpoints_cache()

        messages = [
            {"role": "system", "content": "You are an assistant."},
            {"role": "user", "content": "Turn 1"},
            {"role": "assistant", "content": "Reply 1"},
            {"role": "user", "content": "Turn 2"},
        ]
        tools = [
            {
                "type": "function",
                "function": {"name": "ping", "description": "Ping", "parameters": {}},
            }
        ]

        for model_id in (
            "endpoint/claude-gw/claude-sonnet-4-6",
            "endpoint/bedrock-claude/bedrock/anthropic.claude-sonnet-4-6-v1:0",
        ):
            assert supports_cache_control(model_id) is True
            kwargs = LLMClient._build_llm_kwargs(model_id, messages, tools, 500, 0.3)
            sys_content = kwargs["messages"][0]["content"]
            assert isinstance(sys_content, list)
            assert "cache_control" in sys_content[0]
            assert "cache_control" in kwargs["tools"][-1]

    def test_gemini_and_custom_anthropic_endpoints_rewrite_developer_to_user(self, monkeypatch):
        from robothor.engine.llm_client import LLMClient

        endpoints_cfg = [
            {
                "id": "gemini-direct",
                "protocol": "gemini",
                "locality": "commercial",
                "input_cost_per_token": 0.000001,
                "output_cost_per_token": 0.000004,
                "models": ["gemini-2.5-pro"],
            },
            {
                "id": "ant-alias",
                "protocol": "anthropic",
                "base_url": "https://ant-gw.example.com",
                "locality": "self_hosted_cloud",
                "models": ["my-custom-alias"],
            },
            {
                "id": "vertex-gem",
                "protocol": "litellm",
                "locality": "commercial",
                "input_cost_per_token": 0.000001,
                "output_cost_per_token": 0.000004,
                "models": ["vertex_ai/gemini-2.5-pro"],
            },
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
        reset_endpoints_cache()

        messages = [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Working"},
            {"role": "developer", "content": "Verification note"},
        ]

        for model_id in (
            "endpoint/gemini-direct/gemini-2.5-pro",
            "endpoint/ant-alias/my-custom-alias",
            "endpoint/vertex-gem/vertex_ai/gemini-2.5-pro",
        ):
            kwargs = LLMClient._build_llm_kwargs(model_id, messages, [], 200, 0.3)
            roles = [m["role"] for m in kwargs["messages"]]
            assert "developer" not in roles
            assert roles[-1] == "user"

    def test_hybrid_spillover_engages_critical_heat_latch_without_slot_entry(self, monkeypatch):
        from robothor.engine.endpoints import select_spillover_candidates
        from robothor.llm import local_gate as lg

        endpoints_cfg = [
            {
                "id": "local-qwen4",
                "base_url": "http://127.0.0.1:8000/v1",
                "locality": "local",
                "models": ["Qwen4-35B-A3B"],
            },
            {
                "id": "cloud-qwen4",
                "base_url": "https://tokens.example.com/v1",
                "locality": "self_hosted_cloud",
                "models": ["Qwen4-35B-A3B"],
            },
        ]
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "hybrid")
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps(endpoints_cfg))
        reset_endpoints_cache()

        temp = {"c": 91.0}
        gate = lg.LocalInferenceGate(slots=1)
        monkeypatch.setattr(lg, "_GATE", gate)
        monkeypatch.setattr(lg, "_read_temperature_c", lambda: temp["c"])
        monkeypatch.setattr(lg, "_THERMAL_CACHE_TTL_S", 0.0)

        # Trip at 91C purely via select_spillover_candidates() (no gate.slot() entered)
        c91 = select_spillover_candidates(
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            ["endpoint/cloud-qwen4/Qwen4-35B-A3B"],
            lane="interactive",
        )
        assert c91[0] == "endpoint/cloud-qwen4/Qwen4-35B-A3B"

        # Brief drop to 89C stays latched on cloud instead of oscillating
        temp["c"] = 89.0
        c89 = select_spillover_candidates(
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            ["endpoint/cloud-qwen4/Qwen4-35B-A3B"],
            lane="interactive",
        )
        assert c89[0] == "endpoint/cloud-qwen4/Qwen4-35B-A3B"

        # Cooling to 85C releases the critical latch and returns interactive to local
        temp["c"] = 85.0
        c85 = select_spillover_candidates(
            "endpoint/local-qwen4/Qwen4-35B-A3B",
            ["endpoint/cloud-qwen4/Qwen4-35B-A3B"],
            lane="interactive",
        )
        assert c85[0] == "endpoint/local-qwen4/Qwen4-35B-A3B"


def test_model_input_windows_follow_the_selected_model(monkeypatch):
    from robothor.engine.context_fit import fit_for
    from robothor.engine.endpoints import endpoint_model_limits
    from robothor.engine.model_registry import get_model_limits

    spec = {
        "id": "shared",
        "protocol": "ollama",
        "base_url": "http://localhost:11434",
        "max_input_tokens": 32_768,
        "models": ["team/long", "fallback"],
        "model_max_input_tokens": {"team/long": 524_288, "unlisted": 65_536},
    }
    monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps([spec]))
    declared = endpoint_model_limits()
    for name, window in (("team/long", 524_288), ("fallback", 32_768), ("unlisted", 65_536)):
        model = "endpoint/shared/" + name
        assert get_model_limits(model).max_input_tokens == window
        assert fit_for(model).window == window
        if name in spec["models"]:
            assert declared[model].max_input_tokens == window
        kwargs = {}
        apply_endpoint_kwargs(model, kwargs)
        assert kwargs["num_ctx"] == window
    assert get_endpoints()["shared"].max_input_tokens == 32_768


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "many", None, []])
def test_invalid_model_input_window_keeps_endpoint_default(monkeypatch, bad):
    from robothor.engine.model_registry import get_model_limits

    spec = _sample_endpoints_payload()[0]
    spec["model_max_input_tokens"] = {"bad": bad, "good": 12_000}
    monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps([spec]))
    assert get_model_limits("endpoint/local-qwen4/bad").max_input_tokens == 262_144
    assert get_model_limits("endpoint/local-qwen4/good").max_input_tokens == 12_000


def test_openai_endpoint_reserves_output_for_each_model_on_retry(monkeypatch):
    from robothor.engine.llm_client import LLMClient

    spec = {
        "id": "shared",
        "protocol": "openai",
        "base_url": "http://localhost:8080/v1",
        "max_input_tokens": 32_768,
        "default_output_tokens": 4_096,
        "model_max_input_tokens": {"primary": 131_072},
    }
    monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps([spec]))
    messages = [{"role": "user", "content": "Hello"}]
    # Only the fallback is near its limit. Neither call should change the next one.
    for name, budget in (("primary", 4_096), ("primary-backup", 768), ("primary", 4_096)):
        kwargs = LLMClient._build_llm_kwargs(
            "endpoint/shared/" + name, messages, [], 32_000, 0.3, stream=True
        )
        assert kwargs["model"] == "openai/" + name
        assert kwargs["max_tokens"] == budget
        assert "num_ctx" not in kwargs
