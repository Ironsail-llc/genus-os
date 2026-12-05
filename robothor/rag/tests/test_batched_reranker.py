"""Tests for batched /v1/rerank, logit sigmoid calibration, and protocol=none passthrough."""

from __future__ import annotations

import json
import logging
import math

import httpx
import pytest

from robothor.llm import local_gate
from robothor.rag import reranker
from robothor.settings import get_settings, reset_settings
from robothor.settings.registry import field_index


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for env_name in (
        "ROBOTHOR_RERANKER_URL",
        "ROBOTHOR_RERANKER_API_KEY",
        "ROBOTHOR_RERANKER_PROTOCOL",
    ):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setenv("ROBOTHOR_RERANKER_MODEL", "Qwen3-Reranker-0.6B:F16")
    reranker.reset_rerank_stats()
    reranker._availability_cache_clear()
    reset_settings()
    yield
    if hasattr(reranker, "_transport"):
        reranker._transport = None
    reranker.reset_rerank_stats()
    reranker._availability_cache_clear()
    reset_settings()


def _rows(n: int = 4) -> list[dict]:
    return [{"id": i, "content": f"memory doc {i}"} for i in range(n)]


def _forbid_local_gate(monkeypatch) -> None:
    def _boom():
        raise AssertionError("Batched /v1/rerank must NOT acquire local_gate")

    monkeypatch.setattr(local_gate, "gate", _boom)


def _forbid_http(monkeypatch) -> dict[str, int]:
    calls = {"n": 0}

    async def _boom(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise AssertionError(f"Expected ZERO HTTP calls, got {request.method} {request.url}")

    reranker._transport = httpx.MockTransport(_boom)

    class _NoClient:
        def __init__(self, *args, **kwargs):
            calls["n"] += 1
            raise AssertionError("Expected ZERO HTTP client creation")

    monkeypatch.setattr(reranker.httpx, "AsyncClient", _NoClient)
    return calls


class TestRerankerSettingsDeclared:
    def test_new_reranker_settings_are_declared_in_registry(self):
        idx = field_index()
        for env_name in (
            "ROBOTHOR_RERANKER_URL",
            "ROBOTHOR_RERANKER_API_KEY",
            "ROBOTHOR_RERANKER_PROTOCOL",
        ):
            assert env_name in idx, f"{env_name} must be declared in robothor/settings/model.py"

        assert idx["ROBOTHOR_RERANKER_API_KEY"]["secret"] is True
        assert idx["ROBOTHOR_RERANKER_API_KEY"]["default"] == ""

    def test_settings_load_from_env(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "https://rerank.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "cohere_v1")
        reset_settings()

        cfg = get_settings().ollama
        assert cfg.reranker_url == "https://rerank.example.com/v1"
        assert cfg.reranker_protocol == "cohere_v1"


class TestProtocolNonePassthrough:
    async def test_protocol_none_returns_unavailable_with_zero_http_calls(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "none")
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://127.0.0.1:8002/v1")
        reset_settings()
        http_calls = _forbid_http(monkeypatch)

        assert await reranker.check_reranker_available() is False
        assert http_calls["n"] == 0

    async def test_protocol_none_rerank_with_fallback_returns_fused_order_quietly(
        self, monkeypatch, caplog
    ):
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "none")
        reset_settings()
        http_calls = _forbid_http(monkeypatch)
        _forbid_local_gate(monkeypatch)

        rows = _rows(5)
        with caplog.at_level(logging.WARNING, logger=reranker.logger.name):
            out = await reranker.rerank_with_fallback("query", rows, top_k=3)

        assert [r["id"] for r in out] == [0, 1, 2]
        assert http_calls["n"] == 0
        assert reranker.rerank_stats()["fell_back"] == 0
        assert reranker.rerank_stats()["scored"] == 0
        assert not [r for r in caplog.records if r.levelno == logging.WARNING]


class TestBatchedRerank:
    async def test_check_available_returns_true_without_probing_ollama(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://127.0.0.1:8002/v1")
        reset_settings()
        http_calls = _forbid_http(monkeypatch)

        assert await reranker.check_reranker_available() is True
        assert http_calls["n"] == 0

    @pytest.mark.parametrize(
        ("configured_url", "expected_url"),
        [
            ("http://127.0.0.1:8002/v1", "http://127.0.0.1:8002/v1/rerank"),
            ("http://127.0.0.1:8002/v1/", "http://127.0.0.1:8002/v1/rerank"),
            ("http://127.0.0.1:8002/v1/rerank", "http://127.0.0.1:8002/v1/rerank"),
            ("http://127.0.0.1:8002/rerank", "http://127.0.0.1:8002/rerank"),
            ("http://127.0.0.1:8002", "http://127.0.0.1:8002/v1/rerank"),
            ("https://rerank.example.com/v1", "https://rerank.example.com/v1/rerank"),
        ],
    )
    async def test_single_batched_post_orders_candidates_and_skips_local_gate(
        self, monkeypatch, configured_url: str, expected_url: str
    ):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", configured_url)
        reset_settings()

        seen: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 2, "relevance_score": 0.91},
                        {"index": 0, "relevance_score": 0.30},
                        {"index": 3, "relevance_score": 0.72},
                        {"index": 1, "relevance_score": 0.15},
                    ]
                },
            )

        reranker._transport = httpx.MockTransport(handler)

        out = await reranker.rerank_with_fallback("who likes tea?", _rows(4), top_k=3)

        assert len(seen) == 1
        req = seen[0]
        assert str(req.url) == expected_url
        body = json.loads(req.content)
        assert body["query"] == "who likes tea?"
        assert body["documents"] == [f"memory doc {i}" for i in range(4)]
        assert body["model"] == "Qwen3-Reranker-0.6B:F16"
        assert "authorization" not in {k.lower() for k in req.headers}

        assert [r["id"] for r in out] == [2, 3, 0]
        assert [r["rerank_score"] for r in out] == [0.91, 0.72, 0.30]
        assert [r["rerank_relevant"] for r in out] == ["yes", "yes", "no"]
        assert all("rerank_time_ms" in r for r in out)
        assert reranker.rerank_stats() == {"scored": 1, "fell_back": 0, "unavailable": 0}

    async def test_bearer_auth_header_sent_when_api_key_configured(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "https://rerank.example.com/v1")
        monkeypatch.setenv("ROBOTHOR_RERANKER_API_KEY", "test-rerank-token-123")
        reset_settings()

        seen_auth: list[str | None] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_auth.append(request.headers.get("Authorization"))
            return httpx.Response(
                200,
                json={"results": [{"index": 0, "relevance_score": 0.8}]},
            )

        reranker._transport = httpx.MockTransport(handler)

        out = await reranker.rerank("q", _rows(1), top_k=1)
        assert len(out) == 1
        assert seen_auth == ["Bearer test-rerank-token-123"]

    async def test_head_candidate_cap_is_enforced_in_batched_payload(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://127.0.0.1:8002/v1")
        monkeypatch.setenv("MEMORY_RERANK_MAX_CANDIDATES", "4")
        reset_settings()

        sent_docs: list[list[str]] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            docs = json.loads(request.content)["documents"]
            sent_docs.append(docs)
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": i, "relevance_score": 0.1 * (i + 1)} for i in range(len(docs))
                    ]
                },
            )

        reranker._transport = httpx.MockTransport(handler)

        out = await reranker.rerank("q", _rows(12), top_k=2)

        assert len(sent_docs) == 1
        assert len(sent_docs[0]) == 4
        assert sent_docs[0] == [f"memory doc {i}" for i in range(4)]
        assert [r["id"] for r in out] == [3, 2]

    async def test_llama_rerank_protocol_accepts_score_key(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://127.0.0.1:8002/rerank")
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "llama_rerank")
        reset_settings()

        async def handler(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "http://127.0.0.1:8002/rerank"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 1, "score": 0.85},
                        {"index": 0, "score": 0.20},
                    ]
                },
            )

        reranker._transport = httpx.MockTransport(handler)

        out = await reranker.rerank("q", _rows(2), top_k=2)
        assert [r["id"] for r in out] == [1, 0]
        assert out[0]["rerank_score"] == pytest.approx(1.0 / (1.0 + math.exp(-0.85)))
        assert out[1]["rerank_score"] == pytest.approx(1.0 / (1.0 + math.exp(-0.20)))

    async def test_equal_scores_preserve_fused_order(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://127.0.0.1:8002/v1")
        reset_settings()

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 2, "relevance_score": 0.6},
                        {"index": 0, "relevance_score": 0.6},
                        {"index": 1, "relevance_score": 0.6},
                    ]
                },
            )

        reranker._transport = httpx.MockTransport(handler)

        out = await reranker.rerank("q", _rows(3), top_k=3)
        assert [r["id"] for r in out] == [0, 1, 2]


class TestLogitSigmoidCalibration:
    async def test_llama_rerank_always_applies_sigmoid_even_when_logits_in_unit_interval(
        self, monkeypatch
    ):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://127.0.0.1:8002/v1")
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "llama_rerank")
        reset_settings()

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 0, "relevance_score": 0.2},
                        {"index": 1, "relevance_score": 0.8},
                    ]
                },
            )

        reranker._transport = httpx.MockTransport(handler)

        out = await reranker.rerank("q", _rows(2), top_k=2)
        assert [r["id"] for r in out] == [1, 0]
        assert out[0]["rerank_score"] == pytest.approx(1.0 / (1.0 + math.exp(-0.8)))
        assert out[1]["rerank_score"] == pytest.approx(1.0 / (1.0 + math.exp(-0.2)))

    async def test_cohere_v1_passes_unit_scores_through_unchanged(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://127.0.0.1:8002/v1")
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "cohere_v1")
        reset_settings()

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 0, "relevance_score": 0.2},
                        {"index": 1, "relevance_score": 0.8},
                    ]
                },
            )

        reranker._transport = httpx.MockTransport(handler)

        out = await reranker.rerank("q", _rows(2), top_k=2)
        assert [r["id"] for r in out] == [1, 0]
        assert out[0]["rerank_score"] == 0.8
        assert out[1]["rerank_score"] == 0.2

    async def test_cohere_v1_clamps_out_of_bounds_scores_and_warns_once(self, monkeypatch, caplog):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://127.0.0.1:8002/v1")
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "cohere_v1")
        reset_settings()

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 0, "relevance_score": -3.0},
                        {"index": 1, "relevance_score": 0.4},
                        {"index": 2, "relevance_score": 4.5},
                    ]
                },
            )

        reranker._transport = httpx.MockTransport(handler)

        with caplog.at_level(logging.WARNING, logger=reranker.logger.name):
            out1 = await reranker.rerank("q", _rows(3), top_k=3)
            out2 = await reranker.rerank("q", _rows(3), top_k=3)

        assert [r["id"] for r in out1] == [2, 1, 0]
        assert [r["rerank_score"] for r in out1] == [1.0, 0.4, 0.0]
        assert [r["rerank_score"] for r in out2] == [1.0, 0.4, 0.0]
        assert [r["rerank_relevant"] for r in out1] == ["yes", "no", "no"]

        warn_logs = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warn_logs) == 1

    async def test_llama_rerank_raw_logits_are_calibrated_via_sigmoid(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://127.0.0.1:8002/v1")
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "llama_rerank")
        reset_settings()

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 0, "relevance_score": -3.0},
                        {"index": 1, "relevance_score": 0.2},
                        {"index": 2, "relevance_score": 4.5},
                    ]
                },
            )

        reranker._transport = httpx.MockTransport(handler)

        out = await reranker.rerank("q", _rows(3), top_k=3)

        assert [r["id"] for r in out] == [2, 1, 0]
        expected_2 = 1.0 / (1.0 + math.exp(-4.5))
        expected_1 = 1.0 / (1.0 + math.exp(-0.2))
        expected_0 = 1.0 / (1.0 + math.exp(3.0))
        assert out[0]["rerank_score"] == pytest.approx(expected_2)
        assert out[1]["rerank_score"] == pytest.approx(expected_1)
        assert out[2]["rerank_score"] == pytest.approx(expected_0)
        assert [r["rerank_relevant"] for r in out] == ["yes", "yes", "no"]

    async def test_extreme_logits_do_not_overflow(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://127.0.0.1:8002/v1")
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "llama_rerank")
        reset_settings()

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 0, "relevance_score": -1000.0},
                        {"index": 1, "relevance_score": 1000.0},
                    ]
                },
            )

        reranker._transport = httpx.MockTransport(handler)

        out = await reranker.rerank("q", _rows(2), top_k=2)
        assert [r["id"] for r in out] == [1, 0]
        assert out[0]["rerank_score"] == 1.0
        assert out[1]["rerank_score"] == 0.0


class TestBatchedRerankFallback:
    async def test_http_500_falls_back_to_fused_order_and_increments_stats(
        self, monkeypatch, caplog
    ):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://127.0.0.1:8002/v1")
        reset_settings()

        calls = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(500, text="reranker overloaded")

        reranker._transport = httpx.MockTransport(handler)

        with caplog.at_level(logging.WARNING, logger=reranker.logger.name):
            out = await reranker.rerank_with_fallback("q", _rows(4), top_k=2)

        assert calls["n"] == 1
        assert [r["id"] for r in out] == [0, 1]
        assert all("rerank_score" not in r for r in out)
        assert reranker.rerank_stats() == {"scored": 0, "fell_back": 1, "unavailable": 0}
        assert any(r.levelno == logging.WARNING for r in caplog.records)

    async def test_batched_protocol_without_url_reports_unavailable_without_http(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "cohere_v1")
        reset_settings()
        http_calls = _forbid_http(monkeypatch)

        assert await reranker.check_reranker_available() is False
        assert http_calls["n"] == 0


class TestLitellmUniversalReranker:
    """ROBOTHOR_RERANKER_PROTOCOL=litellm supports Bedrock, Cohere, Jina, Together, Voyage."""

    async def test_litellm_arerank_scores_in_single_call(self, monkeypatch):
        from types import SimpleNamespace
        from unittest.mock import patch

        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "litellm")
        monkeypatch.setenv("ROBOTHOR_RERANKER_MODEL", "bedrock/cohere.rerank-v3-5:0")
        monkeypatch.delenv("ROBOTHOR_RERANKER_URL", raising=False)
        reset_settings()

        calls: list[dict] = []

        async def fake_arerank(**kwargs):
            calls.append(dict(kwargs))
            return SimpleNamespace(
                results=[
                    {"index": 2, "relevance_score": 0.94},
                    {"index": 0, "relevance_score": 0.61},
                    {"index": 1, "relevance_score": 0.12},
                ]
            )

        with patch("litellm.arerank", side_effect=fake_arerank):
            assert await reranker.check_reranker_available() is True
            out = await reranker.rerank("q", _rows(3), top_k=2)

        assert len(calls) == 1
        assert calls[0]["model"] == "bedrock/cohere.rerank-v3-5:0"
        assert [r["id"] for r in out] == [2, 0]
        assert out[0]["rerank_score"] == pytest.approx(0.94)
        assert out[0]["rerank_relevant"] == "yes"

    async def test_litellm_reranker_refused_in_local_airgap_profile(self, monkeypatch):
        from unittest.mock import patch

        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "litellm")
        monkeypatch.setenv("ROBOTHOR_RERANKER_MODEL", "cohere/rerank-v3.5")
        monkeypatch.delenv("ROBOTHOR_RERANKER_URL", raising=False)
        reset_settings()

        called = {"n": 0}

        async def forbid_arerank(**kwargs):
            called["n"] += 1
            raise AssertionError("must not call cloud litellm.arerank in local profile")

        with patch("litellm.arerank", side_effect=forbid_arerank):
            assert await reranker.check_reranker_available() is False
            out = await reranker.rerank_with_fallback("q", _rows(3), top_k=2)

        assert called["n"] == 0
        assert [r["id"] for r in out] == [0, 1]

    async def test_batched_rerank_cohere_airgap_enforced_and_lan_allowed(self, monkeypatch):
        _forbid_local_gate(monkeypatch)
        monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", "local")
        monkeypatch.setenv("ROBOTHOR_RERANKER_PROTOCOL", "cohere_v1")
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "https://rerank.example.com/v1")
        reset_settings()

        seen_hosts: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_hosts.append(request.url.host)
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 1, "relevance_score": 0.9},
                        {"index": 0, "relevance_score": 0.2},
                    ]
                },
            )

        reranker._transport = httpx.MockTransport(handler)

        assert await reranker.check_reranker_available() is False
        out = await reranker.rerank_with_fallback("q", _rows(2), top_k=2)
        assert seen_hosts == []
        assert [r["id"] for r in out] == [0, 1]

        # Private LAN reranker host allowed under local profile
        monkeypatch.setenv("ROBOTHOR_RERANKER_URL", "http://10.0.0.25:8002/v1")
        reset_settings()
        assert await reranker.check_reranker_available() is True
        out_lan = await reranker.rerank("q", _rows(2), top_k=2)
        assert seen_hosts == ["10.0.0.25"]
        assert [r["id"] for r in out_lan] == [1, 0]
