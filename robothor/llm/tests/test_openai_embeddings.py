"""Tests for OpenAI-compatible /v1/embeddings and vector_space_id failover safety."""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from robothor.llm import local_gate, ollama
from robothor.settings import get_settings, reset_settings
from robothor.settings.registry import field_index

WIDTH = 1024
VEC_A = [0.1] * WIDTH
VEC_B = [0.2] * WIDTH
VEC_C = [0.3] * WIDTH
MODEL = "qwen3-embedding:0.6b"


@pytest.fixture(autouse=True)
def _seams(monkeypatch):
    """Isolate embedding settings, disable real sleeping, and reset transport seam."""
    for env_name in (
        "ROBOTHOR_EMBEDDING_URL",
        "ROBOTHOR_EMBEDDING_API_KEY",
        "ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID",
        "ROBOTHOR_EMBEDDING_FALLBACK_URL",
        "ROBOTHOR_EMBEDDING_FALLBACK_API_KEY",
        "ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID",
    ):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setenv("ROBOTHOR_EMBEDDING_MODEL", MODEL)
    monkeypatch.setenv("ROBOTHOR_OLLAMA_URL", "http://ollama-unused.example.com:11434")
    reset_settings()

    async def no_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(ollama.asyncio, "sleep", no_sleep)
    yield
    ollama._transport = None
    reset_settings()


def _forbid_local_gate(monkeypatch) -> None:
    """Fail immediately if the OpenAI embedding path tries to touch local_gate."""

    def _boom():
        raise AssertionError("OpenAI-compatible embeddings must NOT acquire local_gate")

    monkeypatch.setattr(local_gate, "gate", _boom)


def _openai_payload(*vectors: list[float], indices: list[int] | None = None) -> dict:
    idxs = indices if indices is not None else list(range(len(vectors)))
    return {
        "object": "list",
        "model": MODEL,
        "data": [
            {"object": "embedding", "index": idx, "embedding": vec}
            for idx, vec in zip(idxs, vectors, strict=True)
        ],
    }


class TestEmbeddingSettingsDeclared:
    def test_new_embedding_settings_are_declared_in_registry(self):
        idx = field_index()
        for env_name in (
            "ROBOTHOR_EMBEDDING_URL",
            "ROBOTHOR_EMBEDDING_API_KEY",
            "ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID",
            "ROBOTHOR_EMBEDDING_FALLBACK_URL",
            "ROBOTHOR_EMBEDDING_FALLBACK_API_KEY",
            "ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID",
        ):
            assert env_name in idx, f"{env_name} must be declared in robothor/settings/model.py"

        assert idx["ROBOTHOR_EMBEDDING_API_KEY"]["secret"] is True
        assert idx["ROBOTHOR_EMBEDDING_API_KEY"]["default"] == ""
        assert idx["ROBOTHOR_EMBEDDING_FALLBACK_API_KEY"]["secret"] is True
        assert idx["ROBOTHOR_EMBEDDING_FALLBACK_API_KEY"]["default"] == ""

    def test_settings_load_from_env(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "https://embeddings.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_URL", "http://127.0.0.1:8001/v1")
        monkeypatch.setenv(
            "ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024"
        )
        reset_settings()

        cfg = get_settings().ollama
        assert cfg.embedding_url == "https://embeddings.example.com/v1"
        assert cfg.embedding_vector_space_id == "qwen3-embedding-0.6b:1024"
        assert cfg.embedding_fallback_url == "http://127.0.0.1:8001/v1"
        assert cfg.embedding_fallback_vector_space_id == "qwen3-embedding-0.6b:1024"


class TestOpenAISingleEmbedding:
    @pytest.mark.parametrize(
        ("configured_url", "expected_url"),
        [
            ("http://127.0.0.1:8001/v1", "http://127.0.0.1:8001/v1/embeddings"),
            ("http://127.0.0.1:8001/v1/", "http://127.0.0.1:8001/v1/embeddings"),
            ("http://127.0.0.1:8001/v1/embeddings", "http://127.0.0.1:8001/v1/embeddings"),
            ("http://127.0.0.1:8001/v1/embeddings/", "http://127.0.0.1:8001/v1/embeddings"),
            ("http://127.0.0.1:8001", "http://127.0.0.1:8001/v1/embeddings"),
            ("https://embeddings.example.com/v1", "https://embeddings.example.com/v1/embeddings"),
        ],
    )
    async def test_url_normalization_and_openai_payload(
        self, monkeypatch, configured_url: str, expected_url: str
    ):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", configured_url)
        reset_settings()

        seen: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json=_openai_payload(VEC_A))

        ollama._transport = httpx.MockTransport(handler)

        result = await ollama.get_embedding_async("Alice prefers tea")

        assert result == VEC_A
        assert len(seen) == 1
        req = seen[0]
        assert str(req.url) == expected_url
        assert req.url.port != 11434
        body = json.loads(req.content)
        assert body == {"model": MODEL, "input": "Alice prefers tea"}
        assert "keep_alive" not in body
        assert "authorization" not in {k.lower() for k in req.headers}

    async def test_bearer_auth_header_sent_when_api_key_configured(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "https://embeddings.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_API_KEY", "test-embed-token-xyz")
        reset_settings()

        seen_auth: list[str | None] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_auth.append(request.headers.get("Authorization"))
            return httpx.Response(200, json=_openai_payload(VEC_A))

        ollama._transport = httpx.MockTransport(handler)

        result = await ollama.get_embedding_async("hello")
        assert result == VEC_A
        assert seen_auth == ["Bearer test-embed-token-xyz"]

    async def test_query_embedding_preserves_format_embedding_query(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://127.0.0.1:8001/v1")
        reset_settings()

        seen_inputs: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_inputs.append(json.loads(request.content)["input"])
            return httpx.Response(200, json=_openai_payload(VEC_A))

        ollama._transport = httpx.MockTransport(handler)

        await ollama.get_query_embedding_async("what tea does Alice prefer?")

        assert len(seen_inputs) == 1
        assert seen_inputs[0] == ollama.format_embedding_query("what tea does Alice prefer?")
        assert seen_inputs[0].startswith("Instruct: ")
        assert seen_inputs[0].endswith("\nQuery:what tea does Alice prefer?")

    async def test_dimension_validation_raises_invalid_embedding_error(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://127.0.0.1:8001/v1")
        reset_settings()

        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(200, json=_openai_payload([0.5] * 512))

        ollama._transport = httpx.MockTransport(handler)

        with pytest.raises(ollama.InvalidEmbeddingError) as caught:
            await ollama.get_embedding_async("bad width")

        assert isinstance(caught.value, httpx.HTTPError)
        assert "512" in str(caught.value)
        assert str(WIDTH) in str(caught.value)
        assert calls["n"] == ollama.EMBED_SHAPE_ATTEMPTS

    async def test_retries_transient_503_and_does_not_retry_400(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://127.0.0.1:8001/v1")
        reset_settings()

        calls = {"n": 0}

        async def flaky(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] < 3:
                return httpx.Response(503, text="reloading")
            return httpx.Response(200, json=_openai_payload(VEC_A))

        ollama._transport = httpx.MockTransport(flaky)
        assert await ollama.get_embedding_async("retry me") == VEC_A
        assert calls["n"] == 3

        calls["n"] = 0

        async def bad_request(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(400, text="bad input")

        ollama._transport = httpx.MockTransport(bad_request)
        with pytest.raises(httpx.HTTPStatusError):
            await ollama.get_embedding_async("bad")
        assert calls["n"] == 1


class TestOpenAIBatchEmbedding:
    async def test_batch_sends_single_post_and_sorts_by_index(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://127.0.0.1:8001/v1")
        reset_settings()

        seen_bodies: list[dict] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_bodies.append(json.loads(request.content))
            # Out-of-order indices from backend must be reordered to match input order
            return httpx.Response(
                200,
                json=_openai_payload(VEC_C, VEC_A, VEC_B, indices=[2, 0, 1]),
            )

        ollama._transport = httpx.MockTransport(handler)

        vectors = await ollama.get_embeddings_batch_async(["first", "second", "third"])

        assert len(seen_bodies) == 1
        assert seen_bodies[0] == {"model": MODEL, "input": ["first", "second", "third"]}
        assert vectors == [VEC_A, VEC_B, VEC_C]

    async def test_batch_validates_every_vector_width(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://127.0.0.1:8001/v1")
        reset_settings()

        async def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if isinstance(body["input"], list):
                return httpx.Response(200, json=_openai_payload(VEC_A, [0.5] * 768))
            return httpx.Response(200, json=_openai_payload([0.5] * 768))

        ollama._transport = httpx.MockTransport(handler)

        with pytest.raises(ollama.InvalidEmbeddingError, match="768"):
            await ollama.get_embeddings_batch_async(["ok", "bad"])


class TestVectorSpaceFailoverSafety:
    async def test_failover_succeeds_when_vector_space_ids_match(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://primary.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_URL", "http://fallback.example.com/v1")
        monkeypatch.setenv(
            "ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024"
        )
        reset_settings()

        urls_hit: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            urls_hit.append(str(request.url))
            if request.url.host == "primary.example.com":
                return httpx.Response(503, text="primary down")
            return httpx.Response(200, json=_openai_payload(VEC_B))

        ollama._transport = httpx.MockTransport(handler)

        result = await ollama.get_embedding_async("failover text", max_retries=2)

        assert result == VEC_B
        assert urls_hit == [
            "http://primary.example.com/v1/embeddings",
            "http://primary.example.com/v1/embeddings",
            "http://fallback.example.com/v1/embeddings",
        ]

    async def test_failover_refused_on_vector_space_mismatch(self, monkeypatch, caplog):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://primary.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_URL", "http://fallback.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID", "other-embedder:1024")
        reset_settings()

        hosts_hit: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            hosts_hit.append(request.url.host)
            if request.url.host == "primary.example.com":
                return httpx.Response(503, text="primary down")
            return httpx.Response(200, json=_openai_payload(VEC_B))

        ollama._transport = httpx.MockTransport(handler)

        with (
            caplog.at_level(logging.WARNING, logger=ollama.logger.name),
            pytest.raises(ollama.VectorSpaceMismatchError) as caught,
        ):
            await ollama.get_embedding_async("do not poison pgvector", max_retries=1)

        assert isinstance(caught.value, httpx.HTTPError)
        assert isinstance(caught.value.__cause__, httpx.HTTPStatusError)
        assert caught.value.__cause__.response.status_code == 503
        assert "qwen3-embedding-0.6b:1024" in str(caught.value)
        assert "other-embedder:1024" in str(caught.value)
        assert "fallback.example.com" not in hosts_hit
        assert any(r.levelno == logging.WARNING for r in caplog.records)

    async def test_failover_refused_when_primary_declares_space_and_fallback_omits_it(
        self, monkeypatch
    ):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://primary.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_URL", "http://fallback.example.com/v1")
        reset_settings()

        hosts_hit: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            hosts_hit.append(request.url.host)
            if request.url.host == "primary.example.com":
                return httpx.Response(503, text="primary down")
            return httpx.Response(200, json=_openai_payload(VEC_B))

        ollama._transport = httpx.MockTransport(handler)

        with pytest.raises(ollama.VectorSpaceMismatchError) as caught:
            await ollama.get_embedding_async("fail closed", max_retries=1)

        assert isinstance(caught.value.__cause__, httpx.HTTPStatusError)
        assert "fallback.example.com" not in hosts_hit

    async def test_failover_refused_when_both_vector_space_ids_empty(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://primary.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_URL", "http://fallback.example.com/v1")
        reset_settings()

        hosts_hit: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            hosts_hit.append(request.url.host)
            if request.url.host == "primary.example.com":
                return httpx.Response(503, text="primary down")
            return httpx.Response(200, json=_openai_payload(VEC_B))

        ollama._transport = httpx.MockTransport(handler)

        with pytest.raises(ollama.VectorSpaceMismatchError) as caught:
            await ollama.get_embedding_async("fail closed when both empty", max_retries=1)

        assert isinstance(caught.value.__cause__, httpx.HTTPStatusError)
        assert "fallback.example.com" not in hosts_hit

    async def test_failover_never_leaks_primary_api_key_and_uses_fallback_key(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://primary.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_API_KEY", "primary-secret-token")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_URL", "http://fallback.example.com/v1")
        monkeypatch.setenv(
            "ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024"
        )
        reset_settings()

        seen_auth_by_host: list[tuple[str, str | None]] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_auth_by_host.append((request.url.host, request.headers.get("Authorization")))
            if request.url.host == "primary.example.com":
                return httpx.Response(503, text="primary down")
            return httpx.Response(200, json=_openai_payload(VEC_B))

        ollama._transport = httpx.MockTransport(handler)

        # Without ROBOTHOR_EMBEDDING_FALLBACK_API_KEY, fallback must NOT receive primary key
        result = await ollama.get_embedding_async("no leak", max_retries=1)
        assert result == VEC_B
        assert seen_auth_by_host == [
            ("primary.example.com", "Bearer primary-secret-token"),
            ("fallback.example.com", None),
        ]

        # With ROBOTHOR_EMBEDDING_FALLBACK_API_KEY set, fallback receives ONLY its own key
        seen_auth_by_host.clear()
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_API_KEY", "fallback-secret-token")
        reset_settings()

        result2 = await ollama.get_embedding_async("own fallback key", max_retries=1)
        assert result2 == VEC_B
        assert seen_auth_by_host == [
            ("primary.example.com", "Bearer primary-secret-token"),
            ("fallback.example.com", "Bearer fallback-secret-token"),
        ]

    @pytest.mark.parametrize("status_code", [400, 401, 404])
    async def test_non_retryable_primary_4xx_raises_directly_without_failover(
        self, monkeypatch, status_code: int
    ):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://primary.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_URL", "http://fallback.example.com/v1")
        # Deliberately omit fallback vector space ID to prove failover is not even attempted
        reset_settings()

        hosts_hit: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            hosts_hit.append(request.url.host)
            if request.url.host == "primary.example.com":
                return httpx.Response(status_code, text="client error")
            return httpx.Response(200, json=_openai_payload(VEC_B))

        ollama._transport = httpx.MockTransport(handler)

        with pytest.raises(httpx.HTTPStatusError) as caught:
            await ollama.get_embedding_async("deterministic error", max_retries=2)

        assert caught.value.response.status_code == status_code
        assert not isinstance(caught.value, ollama.VectorSpaceMismatchError)
        assert hosts_hit == ["primary.example.com"]

        hosts_hit.clear()
        with pytest.raises(httpx.HTTPStatusError) as caught_batch:
            await ollama.get_embeddings_batch_async(["a", "b"])

        assert caught_batch.value.response.status_code == status_code
        assert not isinstance(caught_batch.value, ollama.VectorSpaceMismatchError)
        assert hosts_hit == ["primary.example.com"]

    async def test_batch_failover_refused_on_vector_space_mismatch(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://primary.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_URL", "http://fallback.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID", "incompatible-model:1024")
        reset_settings()

        hosts_hit: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            hosts_hit.append(request.url.host)
            return httpx.Response(503, text="primary down")

        ollama._transport = httpx.MockTransport(handler)

        with pytest.raises(ollama.VectorSpaceMismatchError) as caught:
            await ollama.get_embeddings_batch_async(["a", "b"])

        assert isinstance(caught.value.__cause__, httpx.HTTPStatusError)
        assert "fallback.example.com" not in hosts_hit

    async def test_batch_failover_succeeds_when_vector_space_matches(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://primary.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_URL", "http://fallback.example.com/v1")
        monkeypatch.setenv(
            "ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID", "qwen3-embedding-0.6b:1024"
        )
        reset_settings()

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "primary.example.com":
                return httpx.Response(503, text="primary down")
            return httpx.Response(200, json=_openai_payload(VEC_A, VEC_B))

        ollama._transport = httpx.MockTransport(handler)

        vectors = await ollama.get_embeddings_batch_async(["a", "b"])
        assert vectors == [VEC_A, VEC_B]


class TestOllamaDefaultUnchanged:
    async def test_unset_embedding_url_uses_ollama_api_embed(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_OLLAMA_URL", "http://ollama.example.com:11434")
        reset_settings()

        seen_urls: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_urls.append(str(request.url))
            return httpx.Response(200, json={"embeddings": [VEC_A]})

        ollama._transport = httpx.MockTransport(handler)

        result = await ollama.get_embedding_async("legacy ollama path")
        assert result == VEC_A
        assert seen_urls == ["http://ollama.example.com:11434/api/embed"]


class TestLitellmUniversalEmbeddings:
    """ROBOTHOR_EMBEDDING_PROTOCOL=litellm supports Bedrock, Vertex, Cohere, Voyage, etc."""

    async def test_single_and_batch_dispatch_via_litellm_aembedding(self, monkeypatch):
        from types import SimpleNamespace
        from unittest.mock import patch

        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_PROTOCOL", "litellm")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_MODEL", "bedrock/amazon.titan-embed-text-v2:0")
        monkeypatch.delenv("ROBOTHOR_EMBEDDING_URL", raising=False)
        monkeypatch.delenv("ROBOTHOR_EMBEDDING_API_KEY", raising=False)
        reset_settings()

        calls: list[dict] = []

        async def fake_aembedding(**kwargs):
            calls.append(dict(kwargs))
            inp = kwargs["input"]
            if isinstance(inp, list):
                return SimpleNamespace(
                    data=[{"index": 1, "embedding": VEC_B}, {"index": 0, "embedding": VEC_A}]
                )
            return SimpleNamespace(data=[{"index": 0, "embedding": VEC_A}])

        with patch("litellm.aembedding", side_effect=fake_aembedding):
            single = await ollama.get_embedding_async("hello world", max_retries=1)
            batch = await ollama.get_embeddings_batch_async(["first", "second"])

        assert single == VEC_A
        assert batch == [VEC_A, VEC_B]
        assert len(calls) == 2
        assert calls[0]["model"] == "bedrock/amazon.titan-embed-text-v2:0"
        assert "api_base" not in calls[0]
        assert "api_key" not in calls[0]
        assert calls[1]["input"] == ["first", "second"]

    async def test_litellm_embeddings_failover_enforces_vector_space_id(self, monkeypatch):
        from types import SimpleNamespace
        from unittest.mock import patch

        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_PROTOCOL", "litellm")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_MODEL", "cohere/embed-v4.0")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "https://primary.example.com")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_API_KEY", "primary-key")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID", "cohere-v4:1024")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_URL", "https://fallback.example.com")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_API_KEY", "fallback-key")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID", "wrong-space:1024")
        reset_settings()

        async def failing_aembedding(**kwargs):
            if kwargs.get("api_base") == "https://primary.example.com":
                raise httpx.ConnectError("primary down")
            return SimpleNamespace(data=[{"index": 0, "embedding": VEC_B}])

        with patch("litellm.aembedding", side_effect=failing_aembedding):
            with pytest.raises(ollama.VectorSpaceMismatchError):
                await ollama.get_embedding_async("mismatch", max_retries=1)

        # Matching vector space allows failover with separate fallback key
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID", "cohere-v4:1024")
        reset_settings()
        seen: list[tuple[str | None, str | None]] = []

        async def tracking_aembedding(**kwargs):
            seen.append((kwargs.get("api_base"), kwargs.get("api_key")))
            if kwargs.get("api_base") == "https://primary.example.com":
                raise httpx.ConnectError("primary down")
            return SimpleNamespace(data=[{"index": 0, "embedding": VEC_B}])

        with patch("litellm.aembedding", side_effect=tracking_aembedding):
            vec = await ollama.get_embedding_async("matching", max_retries=1)
        assert vec == VEC_B
        assert seen == [
            ("https://primary.example.com", "primary-key"),
            ("https://fallback.example.com", "fallback-key"),
        ]

    async def test_litellm_embeddings_blocked_in_local_airgap_profile(self, monkeypatch):
        from unittest.mock import patch

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_PROTOCOL", "litellm")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_MODEL", "cohere/embed-v4.0")
        monkeypatch.delenv("ROBOTHOR_EMBEDDING_URL", raising=False)
        reset_settings()

        called = {"n": 0}

        async def forbid_aembedding(**kwargs):
            called["n"] += 1
            raise AssertionError("must not call cloud litellm.aembedding in local profile")

        with patch("litellm.aembedding", side_effect=forbid_aembedding):
            with pytest.raises(ollama.AirGapEmbeddingError):
                await ollama.get_embedding_async("secret text", max_retries=1)
        assert called["n"] == 0

    async def test_openai_embeddings_airgap_enforced_and_lan_allowed(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "https://embeddings.example.com/v1")
        reset_settings()

        seen_hosts: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_hosts.append(request.url.host)
            return httpx.Response(200, json=_openai_payload(VEC_A))

        ollama._transport = httpx.MockTransport(handler)

        # External cloud URL refused with zero HTTP calls
        with pytest.raises(ollama.AirGapEmbeddingError):
            await ollama.get_embedding_async("secret single", max_retries=1)
        with pytest.raises(ollama.AirGapEmbeddingError):
            await ollama.get_embeddings_batch_async(["secret a", "secret b"])
        assert seen_hosts == []

        # Private RFC1918 LAN URL allowed in local air-gapped cluster
        monkeypatch.setenv("ROBOTHOR_EMBEDDING_URL", "http://10.0.0.25:8001/v1")
        reset_settings()
        vec = await ollama.get_embedding_async("lan ok", max_retries=1)
        assert vec == VEC_A
        assert seen_hosts == ["10.0.0.25"]
