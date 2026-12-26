"""Tests for robothor.llm.ollama — config, constants, and retry behavior."""

from __future__ import annotations

import httpx
import pytest

from robothor.llm import ollama
from robothor.llm.ollama import (
    GENERATION_MODEL,
    GENERATION_MODEL_PREFERENCES,
    chat,
    get_embedding_async,
)


class TestModelConfig:
    def test_default_generation_model(self):
        assert GENERATION_MODEL is not None
        assert isinstance(GENERATION_MODEL, str)

    def test_model_preferences_ordered(self):
        assert len(GENERATION_MODEL_PREFERENCES) >= 2
        # First preference should be a known local generation model
        first = GENERATION_MODEL_PREFERENCES[0]
        assert isinstance(first, str) and len(first) > 0

    def test_all_preferences_are_strings(self):
        for pref in GENERATION_MODEL_PREFERENCES:
            assert isinstance(pref, str)


@pytest.fixture(autouse=True)
def _reset_transport():
    """Ensure the test transport seam is always reset, even on failure."""
    yield
    ollama._transport = None


def _install_transport(handler):
    ollama._transport = httpx.MockTransport(handler)


def _chat_response(content: str = "hi") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "message": {"content": content, "thinking": ""},
            "done_reason": "stop",
            "eval_count": 3,
        },
    )


#: A vector as wide as the ``vector(1024)`` columns; the client rejects any other width.
_VECTOR = [0.1] * 1024


def _embed_response(vector: list[float] | None = None) -> httpx.Response:
    return httpx.Response(200, json={"embeddings": [vector or _VECTOR]})


class TestChatRetry:
    async def test_chat_actually_retries_twice(self):
        """A 503 on the first attempt must be retried — and attempt 2 must succeed."""
        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(503, text="server busy")
            return _chat_response("recovered")

        _install_transport(handler)

        result = await chat(messages=[{"role": "user", "content": "hi"}])

        assert result == "recovered"
        assert calls["n"] == 2

    async def test_chat_does_not_retry_400(self):
        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(400, text="bad request")

        _install_transport(handler)

        with pytest.raises(httpx.HTTPStatusError):
            await chat(messages=[{"role": "user", "content": "hi"}])

        assert calls["n"] == 1

    async def test_no_sleep_after_final_attempt(self, monkeypatch):
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        monkeypatch.setattr(ollama.asyncio, "sleep", fake_sleep)

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="always busy")

        _install_transport(handler)

        with pytest.raises(httpx.HTTPStatusError):
            await chat(messages=[{"role": "user", "content": "hi"}])

        # CHAT_MAX_ATTEMPTS attempts means (CHAT_MAX_ATTEMPTS - 1) sleeps —
        # never a sleep after the last, doomed attempt.
        assert len(sleeps) == ollama.CHAT_MAX_ATTEMPTS - 1


class TestEmbedRetry:
    async def test_embed_retries_503_within_budget(self, monkeypatch):
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        monkeypatch.setattr(ollama.asyncio, "sleep", fake_sleep)

        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] < 3:
                return httpx.Response(503, text="server busy")
            return _embed_response()

        _install_transport(handler)

        result = await get_embedding_async("some text")

        assert result == _VECTOR
        assert calls["n"] == 3
        assert len(sleeps) == 2
        # Total sleep time must stay comfortably within the ~2 minute budget.
        assert sum(sleeps) < 120

    async def test_embed_does_not_retry_404(self):
        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(404, text="model not found")

        _install_transport(handler)

        with pytest.raises(httpx.HTTPStatusError):
            await get_embedding_async("some text")

        assert calls["n"] == 1

    async def test_embed_no_sleep_after_final_attempt(self, monkeypatch):
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        monkeypatch.setattr(ollama.asyncio, "sleep", fake_sleep)

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="always busy")

        _install_transport(handler)

        with pytest.raises(httpx.HTTPStatusError):
            await get_embedding_async("some text")

        assert len(sleeps) == ollama.EMBED_MAX_ATTEMPTS - 1

    async def test_embed_honors_retry_after_header(self, monkeypatch):
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        monkeypatch.setattr(ollama.asyncio, "sleep", fake_sleep)

        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "7"}, text="slow down")
            return _embed_response()

        _install_transport(handler)

        await get_embedding_async("some text")

        assert sleeps == [7.0]

    async def test_embed_retries_mid_stream_read_error(self, monkeypatch):
        """A connection reset mid-response (Ollama restarting) must be retried."""

        async def fake_sleep(seconds: float) -> None:
            pass

        monkeypatch.setattr(ollama.asyncio, "sleep", fake_sleep)

        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                raise httpx.ReadError("connection reset by peer", request=request)
            return _embed_response()

        _install_transport(handler)

        result = await get_embedding_async("some text")

        assert result == _VECTOR
        assert calls["n"] == 2

    async def test_chat_retries_remote_protocol_error(self, monkeypatch):
        """Server disconnect mid-response (RemoteProtocolError) must be retried."""

        async def fake_sleep(seconds: float) -> None:
            pass

        monkeypatch.setattr(ollama.asyncio, "sleep", fake_sleep)

        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                raise httpx.RemoteProtocolError("server disconnected", request=request)
            return _chat_response("recovered")

        _install_transport(handler)

        result = await chat(messages=[{"role": "user", "content": "hi"}])

        assert result == "recovered"
        assert calls["n"] == 2

    async def test_embed_malformed_retry_after_does_not_crash(self, monkeypatch):
        """A date-format or garbage Retry-After falls back to normal backoff."""
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        monkeypatch.setattr(ollama.asyncio, "sleep", fake_sleep)

        calls = {"n": 0}
        headers = ["Wed, 21 Oct 2026 07:28:00 GMT", "nan"]

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] <= len(headers):
                return httpx.Response(
                    429,
                    headers={"Retry-After": headers[calls["n"] - 1]},
                    text="slow down",
                )
            return _embed_response()

        _install_transport(handler)

        result = await get_embedding_async("some text")

        assert result == _VECTOR
        assert len(sleeps) == 2
        for s in sleeps:
            # Backoff fallback: finite, positive, within the per-sleep cap
            # (+jitter). Never nan, never derived from the malformed header.
            assert s == s  # not nan
            assert 0 < s <= ollama.EMBED_BACKOFF_CAP_SECONDS * 1.25


class TestEmbedKeepAlive:
    def test_embed_keep_alive_is_pinned(self):
        from robothor.config import get_config

        # Must be a negative *duration with a unit*: Ollama parses string
        # keep_alive via Go time.ParseDuration, and a bare "-1" is a 400.
        assert get_config().ollama.keep_alive_embedding == "-1m"

    def test_all_keep_alive_values_are_valid_go_durations(self):
        """Ollama parses string keep_alive with Go time.ParseDuration.

        Every unit-less value except "0" (e.g. "-1", "15") is rejected with
        HTTP 400 "missing unit in duration" — which the retry classifier
        correctly treats as non-retryable, turning a config typo into a hard
        outage of the whole embed path. Enforce the grammar here.
        """
        import re

        from robothor.config import get_config

        go_duration = re.compile(r"^-?(\d+(\.\d+)?(ns|us|µs|ms|s|m|h))+$|^0$")
        cfg = get_config().ollama
        for field in (
            "keep_alive_embedding",
            "keep_alive_reranker",
            "keep_alive_generation",
            "keep_alive_vision",
        ):
            value = getattr(cfg, field)
            assert go_duration.match(value), (
                f"{field}={value!r} is not a valid Go duration; "
                'Ollama would reject it with HTTP 400 (use e.g. "-1m", "15m")'
            )

    async def test_embed_payload_sends_pinned_keep_alive(self):
        seen_payloads: list[dict] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            import json as _json

            seen_payloads.append(_json.loads(request.content))
            return _embed_response()

        _install_transport(handler)

        await get_embedding_async("some text")

        assert seen_payloads[0]["keep_alive"] == "-1m"


class TestNumCtxClamp:
    """ROBOTHOR_OLLAMA_NUM_CTX clamps the request context window.

    The Aug-20 journal showed Ollama warning 'requested context size too large
    for model' (num_ctx=262144 vs n_ctx_train=40960). The over-ask originates
    in the Ollama *server's* own context-length default — no repo code sends
    num_ctx — so the platform-side fix is an explicit per-request clamp the
    operator can set to the model's training context.
    """

    async def _chat_payload(self) -> dict:
        seen: list[dict] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            import json as _json

            seen.append(_json.loads(request.content))
            return _chat_response()

        _install_transport(handler)
        await chat(messages=[{"role": "user", "content": "hi"}])
        return seen[0]

    async def test_no_num_ctx_by_default(self, monkeypatch):
        monkeypatch.delenv("ROBOTHOR_OLLAMA_NUM_CTX", raising=False)
        payload = await self._chat_payload()
        assert "num_ctx" not in payload["options"]

    async def test_env_clamp_sets_num_ctx(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_OLLAMA_NUM_CTX", "40960")
        payload = await self._chat_payload()
        assert payload["options"]["num_ctx"] == 40960

    async def test_garbage_and_nonpositive_values_are_ignored(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_OLLAMA_NUM_CTX", "banana")
        payload = await self._chat_payload()
        assert "num_ctx" not in payload["options"]

        monkeypatch.setenv("ROBOTHOR_OLLAMA_NUM_CTX", "0")
        payload = await self._chat_payload()
        assert "num_ctx" not in payload["options"]


class TestQueryInstruction:
    """The Qwen3-Embedding family expects ``Instruct: <task>\\nQuery:<text>`` on
    QUERIES only; documents are embedded bare, so stored vectors stay valid."""

    async def _sent_inputs(self, call) -> list[str]:
        sent: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            import json

            sent.append(json.loads(request.content)["input"])
            return _embed_response()

        _install_transport(handler)
        await call()
        return sent

    async def test_query_embedding_carries_the_instruction(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_MODEL", "qwen3-embedding:0.6b")
        (sent,) = await self._sent_inputs(lambda: ollama.get_query_embedding_async("tea?"))
        assert sent.startswith("Instruct: ")
        assert sent.endswith("\nQuery:tea?")

    async def test_document_embedding_is_unchanged(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_MODEL", "qwen3-embedding:0.6b")
        (sent,) = await self._sent_inputs(lambda: get_embedding_async("Alice prefers tea"))
        assert sent == "Alice prefers tea"

    async def test_model_without_a_query_format_gets_the_bare_query(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_MODEL", "some-other-embedder:latest")
        (sent,) = await self._sent_inputs(lambda: ollama.get_query_embedding_async("tea?"))
        assert sent == "tea?"


class TestEmbedCacheAndCoalescing:
    """Repeated or concurrent identical embedding requests share one backend call."""

    async def test_repeated_embed_hits_cache_and_returns_fresh_copy(self):
        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return _embed_response()

        _install_transport(handler)

        first = await get_embedding_async("quarterly budget review")
        first[0] = 999.0
        second = await get_embedding_async("quarterly budget review")

        assert calls["n"] == 1
        assert second == _VECTOR
        assert second is not first

    async def test_embed_cache_stores_digest_not_plaintext(self):
        secret_phrase = "unique-sensitive-query-marker-918273"

        async def handler(request: httpx.Request) -> httpx.Response:
            return _embed_response()

        _install_transport(handler)
        await get_embedding_async(secret_phrase)

        assert len(ollama._embed_cache) == 1
        for key in ollama._embed_cache:
            assert secret_phrase not in repr(key)

    async def test_embed_cache_separates_models_and_urls(self, monkeypatch):
        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return _embed_response()

        _install_transport(handler)

        await get_embedding_async("same query", model="embed-model-a")
        await get_embedding_async("same query", model="embed-model-b")
        monkeypatch.setenv("ROBOTHOR_OLLAMA_URL", "http://127.0.0.1:22434")
        await get_embedding_async("same query", model="embed-model-a")

        assert calls["n"] == 3

    async def test_embed_cache_expires_after_ttl(self, monkeypatch):
        now = {"t": 1000.0}
        monkeypatch.setattr(ollama.time, "monotonic", lambda: now["t"])
        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return _embed_response()

        _install_transport(handler)

        await get_embedding_async("ttl check query")
        now["t"] += ollama.EMBED_CACHE_TTL_SECONDS - 1.0
        await get_embedding_async("ttl check query")
        assert calls["n"] == 1

        now["t"] += 2.0
        await get_embedding_async("ttl check query")
        assert calls["n"] == 2

    async def test_embed_cache_evicts_lru_beyond_max_entries(self, monkeypatch):
        monkeypatch.setattr(ollama, "EMBED_CACHE_MAX_ENTRIES", 2)
        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return _embed_response()

        _install_transport(handler)

        await get_embedding_async("item-a")
        await get_embedding_async("item-b")
        await get_embedding_async("item-a")  # refreshes item-a as MRU
        await get_embedding_async("item-c")  # evicts item-b
        assert calls["n"] == 3

        await get_embedding_async("item-a")  # still cached
        assert calls["n"] == 3
        await get_embedding_async("item-b")  # evicted -> refetched
        assert calls["n"] == 4

    async def test_embed_errors_are_never_cached(self):
        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(404, text="not found")
            return _embed_response()

        _install_transport(handler)

        with pytest.raises(httpx.HTTPStatusError):
            await get_embedding_async("transient failure")
        res = await get_embedding_async("transient failure")

        assert res == _VECTOR
        assert calls["n"] == 2

    async def test_concurrent_identical_embeds_coalesce_singleflight(self):
        import asyncio

        started = asyncio.Event()
        release = asyncio.Event()
        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            started.set()
            await release.wait()
            return _embed_response()

        _install_transport(handler)

        tasks = [
            asyncio.create_task(get_embedding_async("shared concurrent query")) for _ in range(5)
        ]
        await started.wait()
        release.set()
        results = await asyncio.gather(*tasks)

        assert calls["n"] == 1
        assert all(r == _VECTOR for r in results)
        assert len({id(r) for r in results}) == 5

    async def test_cancelling_one_coalesced_waiter_does_not_cancel_others(self):
        import asyncio

        started = asyncio.Event()
        release = asyncio.Event()
        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            started.set()
            await release.wait()
            return _embed_response()

        _install_transport(handler)

        waiter1 = asyncio.create_task(get_embedding_async("cancel safe query"))
        waiter2 = asyncio.create_task(get_embedding_async("cancel safe query"))
        await started.wait()
        waiter1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter1

        release.set()
        res2 = await waiter2

        assert calls["n"] == 1
        assert res2 == _VECTOR

    async def test_cancelling_all_coalesced_waiters_cancels_backend_task(self):
        import asyncio

        started = asyncio.Event()
        backend_cancelled = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                backend_cancelled.set()
                raise
            return _embed_response()

        _install_transport(handler)

        waiter1 = asyncio.create_task(get_embedding_async("cancel all query"))
        waiter2 = asyncio.create_task(get_embedding_async("cancel all query"))
        await started.wait()

        waiter1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter1
        assert not backend_cancelled.is_set()

        waiter2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter2

        await asyncio.wait_for(backend_cancelled.wait(), timeout=2.0)

    def test_embed_cache_concurrent_threads_are_safe(self, monkeypatch):
        import threading

        monkeypatch.setattr(ollama, "EMBED_CACHE_MAX_ENTRIES", 4)
        errors: list[BaseException] = []
        vec = tuple(_VECTOR)

        def worker(tid: int) -> None:
            try:
                for i in range(200):
                    key = ollama._embed_cache_key(f"k-{i % 10}", "m")
                    ollama._embed_cache_put(key, vec)
                    ollama._embed_cache_get(key)
                    if i % 50 == 0 and tid == 0:
                        ollama.reset_embedding_cache()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []

    async def test_airgap_profile_never_serves_cached_cloud_embedding(self, monkeypatch):
        from robothor.settings import reset_settings

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "cloud")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "https://embeddings.example.com/v1")
        reset_settings()

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": _VECTOR}]})

        _install_transport(handler)
        try:
            assert await get_embedding_async("policy check") == _VECTOR

            monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
            reset_settings()
            with pytest.raises(ollama.AirGapEmbeddingError):
                await get_embedding_async("policy check")
        finally:
            monkeypatch.delenv("ROBOTHOR_INFERENCE_PROFILE", raising=False)
            monkeypatch.delenv("ROBOTHOR_EMBEDDING_URL", raising=False)
            reset_settings()
