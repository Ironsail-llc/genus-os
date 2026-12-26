"""Unit tests for reasoning_effort and served-model diagnostics in memory generation.

Covers:
- Explicit ``reasoning_effort`` on ``generate()`` / ``chat()`` / ``_openai_compat_chat()``.
- ``ROBOTHOR_MEMORY_GENERATION_REASONING_EFFORT`` settings declaration & env resolution.
- Suppressing ``chat_template_kwargs.enable_thinking=False`` and budgeting
  ``max_tokens + REMOTE_THINKING_OVERHEAD`` whenever ``reasoning_effort`` is active.
- Preserving existing ``think=False`` behavior when ``reasoning_effort`` is unset.
- Tracking actual served model from ``data.get("model")`` vs local Ollama fallback.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from robothor.memory import generation
from robothor.settings import reset_settings


@pytest.fixture(autouse=True)
def _reset_generation_state(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        generation.PROVIDER_ENV,
        generation.REMOTE_MODEL_ENV,
        generation.BASE_URL_ENV,
        generation.API_KEY_ENV,
        "ROBOTHOR_MEMORY_GENERATION_REASONING_EFFORT",
        "ROBOTHOR_GENERATION_MODEL",
        "OPENROUTER_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(generation.MIN_INTERVAL_ENV, "0")
    reset_settings()
    generation._reset_key_pool()
    generation.remote_fallback_count = 0
    generation._consecutive_fallbacks = 0
    generation._alert_latched_at = {}
    generation._missing_key_logged = False
    generation._last_remote_call_at = 0.0
    generation._pacing_lock = None
    if hasattr(generation, "reset_generation_diagnostics"):
        generation.reset_generation_diagnostics()
    yield
    reset_settings()


class _FakeResponse:
    def __init__(
        self,
        payload: dict[str, Any],
        *,
        status_code: int = 200,
        url: str = "http://127.0.0.1:8000/v1/chat/completions",
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self._url = url
        self.headers: dict[str, str] = {}
        self.text = ""

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            req = httpx.Request("POST", self._url)
            resp = httpx.Response(self.status_code, request=req)
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req, response=resp)

    def json(self) -> dict[str, Any]:
        return self._payload


class _RecordingAsyncClient:
    responses: list[_FakeResponse | Exception] = []
    posts: list[dict[str, Any]] = []

    def __init__(self, **_kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> _RecordingAsyncClient:
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False

    async def post(
        self,
        url: str,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> _FakeResponse:
        type(self).posts.append({"url": url, "json": json, "headers": headers})
        item = type(self).responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _install_client(
    monkeypatch: pytest.MonkeyPatch, *responses: _FakeResponse | Exception
) -> type[_RecordingAsyncClient]:
    _RecordingAsyncClient.responses = list(responses)
    _RecordingAsyncClient.posts = []
    monkeypatch.setattr(generation.httpx, "AsyncClient", _RecordingAsyncClient)
    return _RecordingAsyncClient


def test_settings_registry_declares_reasoning_effort_setting() -> None:
    from robothor.settings.registry import field_index

    index = field_index()
    assert "ROBOTHOR_MEMORY_GENERATION_REASONING_EFFORT" in index
    info = index["ROBOTHOR_MEMORY_GENERATION_REASONING_EFFORT"]
    assert info["default"] == ""
    assert info["secret"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("effort", ["none", "minimal", "low", "medium", "high"])
async def test_explicit_reasoning_effort_payload_and_thinking_budget(
    monkeypatch: pytest.MonkeyPatch, effort: str
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv(generation.BASE_URL_ENV, "http://127.0.0.1:8000/v1")
    monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "example-reasoning-alias")
    reset_settings()

    local = AsyncMock(return_value="local fallback")
    monkeypatch.setattr(generation.ollama, "generate", local)
    client = _install_client(
        monkeypatch,
        _FakeResponse(
            {
                "model": "example-served-reasoning-v1",
                "choices": [{"message": {"content": '{"facts": []}'}, "finish_reason": "stop"}],
            }
        ),
    )

    result = await generation.generate(
        prompt="Extract structured facts.",
        system="Return strict JSON.",
        max_tokens=512,
        think=False,
        reasoning_effort=effort,
    )

    assert result == '{"facts": []}'
    local.assert_not_awaited()
    payload = client.posts[0]["json"]
    assert payload["reasoning_effort"] == effort
    assert "chat_template_kwargs" not in payload
    assert payload["max_tokens"] == 512 + generation.REMOTE_THINKING_OVERHEAD
    assert generation.get_last_served_model() == "example-served-reasoning-v1"
    assert generation.get_served_model_counts()["example-served-reasoning-v1"] == 1


@pytest.mark.asyncio
async def test_env_reasoning_effort_applies_when_call_omits_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv(generation.BASE_URL_ENV, "http://127.0.0.1:8000/v1")
    monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "example-alias")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_REASONING_EFFORT", "LOW")
    reset_settings()

    client = _install_client(
        monkeypatch,
        _FakeResponse(
            {
                "model": "example-served-model-a",
                "choices": [{"message": {"content": '{"score": 0.9}'}, "finish_reason": "stop"}],
            }
        ),
    )

    result = await generation.chat(
        [{"role": "user", "content": "Rate importance"}],
        max_tokens=64,
        think=False,
    )

    assert result == '{"score": 0.9}'
    payload = client.posts[0]["json"]
    assert payload["reasoning_effort"] == "low"
    assert "chat_template_kwargs" not in payload
    assert payload["max_tokens"] == 64 + generation.REMOTE_THINKING_OVERHEAD
    assert generation.get_last_served_model() == "example-served-model-a"


@pytest.mark.asyncio
async def test_unset_reasoning_effort_preserves_nothink_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv(generation.BASE_URL_ENV, "http://127.0.0.1:8000/v1")
    monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "example-nonthinking")
    reset_settings()

    client = _install_client(
        monkeypatch,
        _FakeResponse(
            {
                "model": "example-nonthinking-served",
                "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
            }
        ),
    )

    await generation.generate(prompt="Extract", max_tokens=256, think=False)

    payload = client.posts[0]["json"]
    assert "reasoning_effort" not in payload
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert payload["max_tokens"] == 256 + generation.REMOTE_NOTHINK_MARGIN
    assert generation.get_last_served_model() == "example-nonthinking-served"


@pytest.mark.asyncio
async def test_served_model_tracks_local_fallback_distinctly_from_remote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv(generation.BASE_URL_ENV, "http://127.0.0.1:8000/v1")
    monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "example-remote")
    reset_settings()

    _install_client(
        monkeypatch,
        _FakeResponse({}, status_code=400),
    )
    local = AsyncMock(return_value='{"fallback": true}')
    monkeypatch.setattr(generation.ollama, "generate", local)

    out = await generation.generate(
        prompt="Extract",
        max_tokens=128,
        model="local-qwen-test",
        reasoning_effort="low",
    )

    assert out == '{"fallback": true}'
    assert generation.remote_fallback_count == 1
    assert generation.get_last_served_model() == "ollama:local-qwen-test"
    assert generation.get_served_model_counts()["ollama:local-qwen-test"] == 1


@pytest.mark.asyncio
async def test_invalid_reasoning_effort_warns_once_and_is_ignored(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv(generation.BASE_URL_ENV, "http://127.0.0.1:8000/v1")
    monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "example-alias")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_REASONING_EFFORT", "hgih")
    reset_settings()

    client = _install_client(
        monkeypatch,
        _FakeResponse(
            {
                "model": "example-served",
                "choices": [{"message": {"content": '{"ok": 1}'}, "finish_reason": "stop"}],
            }
        ),
        _FakeResponse(
            {
                "model": "example-served",
                "choices": [{"message": {"content": '{"ok": 2}'}, "finish_reason": "stop"}],
            }
        ),
    )

    with caplog.at_level("WARNING", logger=generation.logger.name):
        await generation.generate(prompt="First", max_tokens=64, think=False)
        await generation.generate(prompt="Second", max_tokens=64, think=False)

    assert len(client.posts) == 2
    for post in client.posts:
        assert "reasoning_effort" not in post["json"]
        assert post["json"]["chat_template_kwargs"] == {"enable_thinking": False}
    warnings = [r for r in caplog.records if "hgih" in r.getMessage()]
    assert len(warnings) == 1
