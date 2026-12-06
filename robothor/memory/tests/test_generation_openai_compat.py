"""Tests for OpenAI-compatible local and self-hosted memory generation endpoints.

Covers ``ROBOTHOR_MEMORY_GENERATION_PROVIDER=openai_compat`` (and implicit
activation when ``ROBOTHOR_MEMORY_GENERATION_BASE_URL`` is set), optional
Bearer auth via ``KeyPool`` (``ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV``),
JSON schema array wrap/unwrap parity, ``<think>`` stripping, truncation
refusal, retry/backoff/fallback/alert parity, settings declarations, and
backward compatibility for ``ollama`` and ``openrouter``.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from robothor.memory import generation


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate provider env vars, KeyPool caches, and module state per test."""
    for name in (
        generation.PROVIDER_ENV,
        generation.REMOTE_MODEL_ENV,
        "ROBOTHOR_MEMORY_GENERATION_BASE_URL",
        "ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV",
        "ROBOTHOR_GENERATION_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_API_KEY_2",
        "OPENROUTER_API_KEY",
        "OPENROUTER_API_KEY_2",
        "CUSTOM_GATEWAY_API_KEY",
        "CUSTOM_GATEWAY_API_KEY_2",
        "MY_GATEWAY_KEY",
        "MY_GATEWAY_KEY_2",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(generation.MIN_INTERVAL_ENV, "0")
    generation._reset_key_pool()
    generation.remote_fallback_count = 0
    generation._consecutive_fallbacks = 0
    generation._alert_latched_at = {}
    generation._missing_key_logged = False
    generation._last_remote_call_at = 0.0
    generation._pacing_lock = None


class _FakeResponse:
    def __init__(
        self,
        payload: dict[str, Any],
        *,
        status_code: int = 200,
        text: str = "",
        headers: dict[str, str] | None = None,
        url: str = "http://127.0.0.1:8000/v1/chat/completions",
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self._url = url

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            req = httpx.Request("POST", self._url)
            resp = httpx.Response(
                self.status_code,
                headers=self.headers,
                text=self.text,
                request=req,
            )
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req, response=resp)

    def json(self) -> dict[str, Any]:
        return self._payload


class _RecordingAsyncClient:
    """Fake httpx.AsyncClient that records every POST and serves queued responses."""

    responses: list[_FakeResponse | Exception] = []
    posts: list[dict[str, Any]] = []
    init_kwargs: list[dict[str, Any]] = []

    def __init__(self, **kwargs: Any) -> None:
        type(self).init_kwargs.append(kwargs)

    async def __aenter__(self) -> _RecordingAsyncClient:
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False

    async def post(
        self, url: str, json: dict[str, Any] | None = None, headers: dict[str, str] | None = None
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
    _RecordingAsyncClient.init_kwargs = []
    monkeypatch.setattr(generation.httpx, "AsyncClient", _RecordingAsyncClient)
    return _RecordingAsyncClient


def _fake_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(generation.asyncio, "sleep", fake_sleep)
    return sleeps


def _ok(content: str, *, finish_reason: str = "stop") -> _FakeResponse:
    return _FakeResponse(
        {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}]}
    )


# ─── Settings declarations ──────────────────────────────────────────────


def test_settings_registry_declares_openai_compat_fields() -> None:
    from robothor.settings.registry import field_index

    index = field_index()
    assert "ROBOTHOR_MEMORY_GENERATION_BASE_URL" in index
    assert "ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV" in index
    assert "ROBOTHOR_MEMORY_GENERATION_PROVIDER" in index

    base_url_info = index["ROBOTHOR_MEMORY_GENERATION_BASE_URL"]
    assert base_url_info["default"] == ""
    assert base_url_info["secret"] is False

    key_env_info = index["ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV"]
    assert key_env_info["default"] == ""
    assert key_env_info["secret"] is False
    assert "dedicated" in key_env_info["description"].lower()

    provider_desc = index["ROBOTHOR_MEMORY_GENERATION_PROVIDER"]["description"].lower()
    assert "openai_compat" in provider_desc
    assert "ollama" in provider_desc
    assert "openrouter" in provider_desc


# ─── Custom base_url dispatch without OPENROUTER_API_KEY ────────────────


async def test_openai_compat_dispatches_to_local_loopback_without_any_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "http://127.0.0.1:8000/v1")
    monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "Qwen/Qwen3-32B")
    local = AsyncMock(return_value="local fallback")
    monkeypatch.setattr(generation.ollama, "generate", local)
    client = _install_client(monkeypatch, _ok('{"ok": true}'))

    result = await generation.generate(
        prompt="Extract facts",
        system="Return JSON.",
        temperature=0.2,
        max_tokens=256,
        think=False,
    )

    assert result == '{"ok": true}'
    local.assert_not_awaited()
    assert len(client.posts) == 1
    post = client.posts[0]
    assert post["url"] == "http://127.0.0.1:8000/v1/chat/completions"
    assert "Authorization" not in post["headers"]
    assert post["json"]["model"] == "Qwen/Qwen3-32B"
    assert post["json"]["messages"] == [
        {"role": "system", "content": "Return JSON."},
        {"role": "user", "content": "Extract facts"},
    ]
    assert post["json"]["temperature"] == 0.2
    assert post["json"]["max_tokens"] == 256 + generation.REMOTE_NOTHINK_MARGIN
    assert post["json"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "reasoning" not in post["json"]
    assert generation.remote_fallback_count == 0


async def test_setting_base_url_alone_activates_openai_compat_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "http://127.0.0.1:8000/v1")
    monkeypatch.setenv("ROBOTHOR_GENERATION_MODEL", "qwen3:32b")
    local = AsyncMock(return_value="local fallback")
    monkeypatch.setattr(generation.ollama, "chat", local)
    client = _install_client(monkeypatch, _ok("hello from vllm"))

    result = await generation.chat([{"role": "user", "content": "hi"}], max_tokens=64, think=True)

    assert result == "hello from vllm"
    local.assert_not_awaited()
    assert client.posts[0]["url"] == "http://127.0.0.1:8000/v1/chat/completions"
    assert client.posts[0]["json"]["model"] == "qwen3:32b"
    assert client.posts[0]["json"]["max_tokens"] == 64 + generation.REMOTE_THINKING_OVERHEAD
    assert "chat_template_kwargs" not in client.posts[0]["json"]


@pytest.mark.parametrize(
    ("raw_base_url", "expected_url"),
    [
        ("http://127.0.0.1:8000/v1", "http://127.0.0.1:8000/v1/chat/completions"),
        ("http://127.0.0.1:8000/v1/", "http://127.0.0.1:8000/v1/chat/completions"),
        (
            "http://127.0.0.1:8000/v1/chat/completions",
            "http://127.0.0.1:8000/v1/chat/completions",
        ),
        (
            "http://127.0.0.1:8000/v1/chat/completions/",
            "http://127.0.0.1:8000/v1/chat/completions",
        ),
        ("https://tokens.example.com/v1", "https://tokens.example.com/v1/chat/completions"),
        (
            "https://tokens.example.com/v1/chat/completions",
            "https://tokens.example.com/v1/chat/completions",
        ),
    ],
)
async def test_base_url_normalization(
    monkeypatch: pytest.MonkeyPatch, raw_base_url: str, expected_url: str
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", raw_base_url)
    client = _install_client(monkeypatch, _ok("ok"))

    await generation.chat([{"role": "user", "content": "ping"}], max_tokens=32, think=False)

    assert client.posts[0]["url"] == expected_url


async def test_openai_compat_without_base_url_logs_misconfigured_once_and_uses_local(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    local = AsyncMock(return_value="local fallback")
    monkeypatch.setattr(generation.ollama, "generate", local)
    client = _install_client(monkeypatch)

    with caplog.at_level(logging.ERROR, logger="robothor.memory.generation"):
        first = await generation.generate(prompt="a")
        second = await generation.generate(prompt="b")

    assert first == "local fallback"
    assert second == "local fallback"
    assert client.posts == []
    errors = [
        r
        for r in caplog.records
        if r.levelno == logging.ERROR and generation.MISSING_KEY_MARKER in r.getMessage()
    ]
    assert len(errors) == 1


# ─── Bearer auth via KeyPool ────────────────────────────────────────────


async def test_openai_compat_sends_bearer_token_from_key_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "https://tokens.example.com/v1")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV", "CUSTOM_GATEWAY_API_KEY")
    monkeypatch.setenv("CUSTOM_GATEWAY_API_KEY", "sk-gateway-primary")
    monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "qwen3-32b")
    generation._reset_key_pool()
    client = _install_client(monkeypatch, _ok("authed answer"))

    result = await generation.generate(prompt="hello", max_tokens=64, think=False)

    assert result == "authed answer"
    assert client.posts[0]["url"] == "https://tokens.example.com/v1/chat/completions"
    assert client.posts[0]["headers"]["Authorization"] == "Bearer sk-gateway-primary"


async def test_openai_compat_rotates_spare_key_via_shared_pool_on_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "https://tokens.example.com/v1")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV", "CUSTOM_GATEWAY_API_KEY")
    monkeypatch.setenv("CUSTOM_GATEWAY_API_KEY", "sk-primary")
    monkeypatch.setenv("CUSTOM_GATEWAY_API_KEY_2", "sk-spare")
    generation._reset_key_pool()

    local = AsyncMock(return_value="local fallback")
    monkeypatch.setattr(generation.ollama, "generate", local)
    client = _install_client(
        monkeypatch,
        _FakeResponse(
            {},
            status_code=401,
            text="invalid token",
            url="https://tokens.example.com/v1/chat/completions",
        ),
        _ok("second call via spare"),
    )

    first = await generation.generate(prompt="first", max_tokens=64, think=False)
    second = await generation.generate(prompt="second", max_tokens=64, think=False)

    assert first == "local fallback"
    assert second == "second call via spare"
    assert client.posts[0]["headers"]["Authorization"] == "Bearer sk-primary"
    assert client.posts[1]["headers"]["Authorization"] == "Bearer sk-spare"


async def test_openai_compat_missing_configured_api_key_logs_misconfigured_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "https://tokens.example.com/v1")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV", "CUSTOM_GATEWAY_API_KEY")
    generation._reset_key_pool()

    local = AsyncMock(return_value="local fallback")
    monkeypatch.setattr(generation.ollama, "generate", local)
    client = _install_client(monkeypatch)

    with caplog.at_level(logging.ERROR, logger="robothor.memory.generation"):
        first = await generation.generate(prompt="x")
        second = await generation.generate(prompt="y")

    assert first == "local fallback"
    assert second == "local fallback"
    assert client.posts == []
    errors = [
        r
        for r in caplog.records
        if r.levelno == logging.ERROR and generation.MISSING_KEY_MARKER in r.getMessage()
    ]
    assert len(errors) == 1
    assert "CUSTOM_GATEWAY_API_KEY" not in errors[0].getMessage()


@pytest.mark.parametrize("status_code", [401, 403])
async def test_openai_compat_does_not_retire_engine_shared_key_on_gateway_auth_error(
    monkeypatch: pytest.MonkeyPatch, status_code: int
) -> None:
    from robothor.engine.key_pool import shared_pool

    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "https://tokens.example.com/v1")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV", "OPENAI_API_KEY")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-primary")
    monkeypatch.setenv("OPENAI_API_KEY_2", "sk-openai-spare")
    generation._reset_key_pool()

    local = AsyncMock(return_value="local fallback")
    monkeypatch.setattr(generation.ollama, "generate", local)
    _install_client(
        monkeypatch,
        _FakeResponse(
            {},
            status_code=status_code,
            text="gateway rejected credential",
            url="https://tokens.example.com/v1/chat/completions",
        ),
    )

    out = await generation.generate(prompt="hello", max_tokens=64, think=False)

    assert out == "local fallback"
    pool = shared_pool("OPENAI_API_KEY")
    assert pool is not None
    assert pool.current() == "sk-openai-primary"
    assert all(slot.available for slot in pool.status())


@pytest.mark.parametrize("status_code", [401, 403])
async def test_openai_compat_retires_and_rotates_dedicated_gateway_key(
    monkeypatch: pytest.MonkeyPatch, status_code: int
) -> None:
    from robothor.engine.key_pool import shared_pool

    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "https://tokens.example.com/v1")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV", "MY_GATEWAY_KEY")
    monkeypatch.setenv("MY_GATEWAY_KEY", "sk-gw-primary")
    monkeypatch.setenv("MY_GATEWAY_KEY_2", "sk-gw-spare")
    generation._reset_key_pool()

    local = AsyncMock(return_value="local fallback")
    monkeypatch.setattr(generation.ollama, "generate", local)
    client = _install_client(
        monkeypatch,
        _FakeResponse(
            {},
            status_code=status_code,
            text="gateway rejected credential",
            url="https://tokens.example.com/v1/chat/completions",
        ),
        _ok("served by spare"),
    )

    first = await generation.generate(prompt="first", max_tokens=64, think=False)
    second = await generation.generate(prompt="second", max_tokens=64, think=False)

    assert first == "local fallback"
    assert second == "served by spare"
    pool = shared_pool("MY_GATEWAY_KEY")
    assert pool is not None
    assert pool.current() == "sk-gw-spare"
    assert client.posts[0]["headers"]["Authorization"] == "Bearer sk-gw-primary"
    assert client.posts[1]["headers"]["Authorization"] == "Bearer sk-gw-spare"


async def test_openai_compat_honors_config_yaml_without_env_vars(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.settings import reset_settings

    # Remove MIN_INTERVAL_ENV set by _reset_state so config.yaml is the sole source.
    monkeypatch.delenv(generation.MIN_INTERVAL_ENV, raising=False)
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("MY_GATEWAY_KEY", "sk-from-yaml-ref")
    cfg_dir = tmp_path / ".robothor"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.yaml").write_text(
        "settings:\n"
        "  ollama:\n"
        "    generation_model: qwen3-from-yaml\n"
        "  providers:\n"
        "    memory_generation_base_url: http://127.0.0.1:9000/v1\n"
        "    memory_generation_api_key_env: MY_GATEWAY_KEY\n"
        "    memory_generation_min_interval_s: 0.0\n",
        encoding="utf-8",
    )
    reset_settings()
    generation._reset_key_pool()

    local = AsyncMock(return_value="local fallback")
    monkeypatch.setattr(generation.ollama, "generate", local)
    client = _install_client(monkeypatch, _ok("yaml answer"))

    result = await generation.generate(prompt="hello", max_tokens=64, think=False)

    assert result == "yaml answer"
    local.assert_not_awaited()
    assert len(client.posts) == 1
    assert client.posts[0]["url"] == "http://127.0.0.1:9000/v1/chat/completions"
    assert client.posts[0]["json"]["model"] == "qwen3-from-yaml"
    assert client.posts[0]["headers"]["Authorization"] == "Bearer sk-from-yaml-ref"
    assert generation._min_interval_s() == 0.0


def test_config_yaml_provider_remote_model_and_explicit_ollama(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robothor.settings import reset_settings

    monkeypatch.delenv(generation.MIN_INTERVAL_ENV, raising=False)
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    cfg_dir = tmp_path / ".robothor"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg = cfg_dir / "config.yaml"

    cfg.write_text(
        "settings:\n"
        "  providers:\n"
        "    memory_generation_provider: openai_compat\n"
        "    memory_generation_base_url: https://tokens.example.com/v1\n"
        "    memory_generation_remote_model: Qwen/Qwen3-32B\n"
        "    memory_generation_min_interval_s: 2.5\n",
        encoding="utf-8",
    )
    reset_settings()
    assert generation._provider() == "openai_compat"
    assert generation._base_url() == "https://tokens.example.com/v1"
    assert generation._openai_compat_model() == "Qwen/Qwen3-32B"
    assert generation._min_interval_s() == 2.5

    # Explicit ollama in config.yaml overrides base_url just like env var does.
    cfg.write_text(
        "settings:\n"
        "  providers:\n"
        "    memory_generation_provider: ollama\n"
        "    memory_generation_base_url: http://127.0.0.1:8000/v1\n",
        encoding="utf-8",
    )
    reset_settings()
    assert generation._provider() == "ollama"


# ─── Parity guarantees ──────────────────────────────────────────────────


async def test_array_root_json_schema_is_wrapped_and_unwrapped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "http://127.0.0.1:8000/v1")

    array_schema = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {"fact_text": {"type": "string"}},
            "required": ["fact_text"],
        },
    }
    wrapped_reply = '<think>extracting</think>{"items": [{"fact_text": "Alice prefers tea"}]}'
    client = _install_client(monkeypatch, _ok(wrapped_reply))

    out = await generation.generate(
        prompt="Alice prefers tea.",
        max_tokens=512,
        format=array_schema,
        think=False,
    )

    assert json.loads(out) == [{"fact_text": "Alice prefers tea"}]
    rf = client.posts[0]["json"]["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["strict"] is False
    assert rf["json_schema"]["schema"] == {
        "type": "object",
        "properties": {"items": array_schema},
        "required": ["items"],
    }


async def test_object_root_json_schema_is_not_wrapped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "http://127.0.0.1:8000/v1")

    obj_schema = {"type": "object", "properties": {"summary": {"type": "string"}}}
    client = _install_client(monkeypatch, _ok('{"summary": "All good"}'))

    out = await generation.generate(
        prompt="Summarize.", max_tokens=256, format=obj_schema, think=False
    )

    assert out == '{"summary": "All good"}'
    assert client.posts[0]["json"]["response_format"]["json_schema"]["schema"] == obj_schema


async def test_think_blocks_are_stripped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "http://127.0.0.1:8000/v1")
    _install_client(monkeypatch, _ok("<think>step 1\nstep 2</think>\n0.8"))

    out = await generation.generate(prompt="Score", max_tokens=64, think=False)

    assert out == "0.8"


async def test_finish_reason_length_is_refused_and_falls_back(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "http://127.0.0.1:8000/v1")
    local = AsyncMock(return_value="local complete result")
    monkeypatch.setattr(generation.ollama, "generate", local)
    _install_client(monkeypatch, _ok('{"facts": [{"fact": "cut off', finish_reason="length"))

    with caplog.at_level(logging.WARNING, logger="robothor.memory.generation"):
        out = await generation.generate(prompt="Extract", max_tokens=256, think=False)

    assert out == "local complete result"
    local.assert_awaited_once()
    assert generation.remote_fallback_count == 1
    assert any(generation.FALLBACK_MARKER in r.getMessage() for r in caplog.records)


async def test_429_with_retry_after_retries_and_succeeds_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "https://tokens.example.com/v1")
    sleeps = _fake_sleep(monkeypatch)
    local = AsyncMock(return_value="local fallback")
    monkeypatch.setattr(generation.ollama, "generate", local)
    client = _install_client(
        monkeypatch,
        _FakeResponse(
            {},
            status_code=429,
            headers={"Retry-After": "4"},
            url="https://tokens.example.com/v1/chat/completions",
        ),
        _ok("recovered reply"),
    )

    out = await generation.generate(prompt="hello", max_tokens=64, think=False)

    assert out == "recovered reply"
    local.assert_not_awaited()
    assert len(client.posts) == 2
    assert sleeps == [4.0]
    assert generation.remote_fallback_count == 0


async def test_429_exhaustion_falls_back_loudly_and_alerts_on_streak(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "https://tokens.example.com/v1")
    monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "qwen3-32b")
    _fake_sleep(monkeypatch)
    local = AsyncMock(return_value="local fallback")
    monkeypatch.setattr(generation.ollama, "generate", local)

    alerts: list[dict[str, Any]] = []

    async def fake_alert(
        level: str,
        title: str,
        body: str,
        *,
        channel: str = "telegram",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        alerts.append({"level": level, "title": title, "body": body, "metadata": metadata})
        return True

    monkeypatch.setattr("robothor.engine.alerts.alert", fake_alert)

    total_calls = generation.FALLBACK_STREAK_THRESHOLD
    responses = [
        _FakeResponse(
            {},
            status_code=429,
            url="https://tokens.example.com/v1/chat/completions",
        )
        for _ in range(total_calls * generation.REMOTE_RATE_LIMIT_MAX_ATTEMPTS)
    ]
    _install_client(monkeypatch, *responses)

    with caplog.at_level(logging.WARNING, logger="robothor.memory.generation"):
        for _ in range(total_calls):
            assert await generation.generate(prompt="x", max_tokens=64, think=False) == (
                "local fallback"
            )

    assert generation.remote_fallback_count == total_calls
    assert any(generation.FALLBACK_MARKER in r.getMessage() for r in caplog.records)
    assert len(alerts) == 1
    assert alerts[0]["level"] == "warning"
    assert "qwen3-32b" in alerts[0]["body"]
    assert "openai_compat" in alerts[0]["body"]


async def test_both_legs_failing_fires_critical_alert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "http://127.0.0.1:8000/v1")
    monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "qwen3-32b")
    _fake_sleep(monkeypatch)

    alerts: list[dict[str, Any]] = []

    async def fake_alert(
        level: str,
        title: str,
        body: str,
        *,
        channel: str = "telegram",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        alerts.append({"level": level, "title": title, "body": body, "metadata": metadata})
        return True

    monkeypatch.setattr("robothor.engine.alerts.alert", fake_alert)
    monkeypatch.setattr(
        generation.ollama,
        "generate",
        AsyncMock(side_effect=httpx.ConnectError("ollama down")),
    )
    _install_client(
        monkeypatch,
        httpx.ReadTimeout("timeout 1"),
        httpx.ReadTimeout("timeout 2"),
    )

    with pytest.raises(httpx.ConnectError):
        await generation.generate(prompt="x", max_tokens=64, think=False)

    assert [a["level"] for a in alerts] == ["critical"]
    assert "qwen3-32b" in alerts[0]["body"]


# ─── Backward compatibility: ollama and openrouter ──────────────────────


async def test_explicit_ollama_provider_ignores_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "ollama")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "http://127.0.0.1:8000/v1")
    local = AsyncMock(return_value="local result")
    monkeypatch.setattr(generation.ollama, "generate", local)
    client = _install_client(monkeypatch)

    out = await generation.generate(prompt="hello")

    assert out == "local result"
    local.assert_awaited_once()
    assert client.posts == []


async def test_openrouter_provider_stays_backward_compatible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(generation.PROVIDER_ENV, "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-openrouter")
    generation._reset_key_pool()
    client = _install_client(monkeypatch, _ok("from openrouter"))

    out = await generation.generate(prompt="hello", max_tokens=64, think=False)

    assert out == "from openrouter"
    assert client.posts[0]["url"] == generation.OPENROUTER_API_URL
    assert client.posts[0]["headers"]["Authorization"] == "Bearer sk-openrouter"
    assert client.posts[0]["json"]["reasoning"] == {"enabled": False}


async def test_local_profile_blocks_remote_openai_compat_and_openrouter_but_allows_lan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robothor.settings import reset_settings

    monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "https://tokens.example.com/v1")
    reset_settings()
    local = AsyncMock(return_value="local ollama fallback")
    monkeypatch.setattr(generation.ollama, "chat", local)
    client = _install_client(monkeypatch, _ok("must not be called"))

    out = await generation.chat(messages=[{"role": "user", "content": "secret"}], max_tokens=64)
    assert out == "local ollama fallback"
    assert client.posts == []

    # OpenRouter also blocked under local profile
    monkeypatch.setenv(generation.PROVIDER_ENV, "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-openrouter")
    reset_settings()
    generation._reset_key_pool()
    out_or = await generation.chat(messages=[{"role": "user", "content": "secret"}], max_tokens=64)
    assert out_or == "local ollama fallback"
    assert client.posts == []

    # Private RFC1918 LAN server allowed under local profile
    monkeypatch.setenv(generation.PROVIDER_ENV, "openai_compat")
    monkeypatch.setenv("ROBOTHOR_MEMORY_GENERATION_BASE_URL", "http://10.0.0.25:8000/v1")
    reset_settings()
    out_lan = await generation.chat(messages=[{"role": "user", "content": "lan ok"}], max_tokens=64)
    assert out_lan == "must not be called"
    assert len(client.posts) == 1
    assert client.posts[0]["url"] == "http://10.0.0.25:8000/v1/chat/completions"
