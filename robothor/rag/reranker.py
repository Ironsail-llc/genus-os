"""
Cross-encoder reranker using Qwen3-Reranker via Ollama.

The model answers "yes" or "no". The score is the probability it gives "yes"
against "no" at that position, read from the logprobs Ollama returns: a graded
relevance in 0..1. Candidates are ordered by that score alone.

Usage:
    from robothor.rag.reranker import rerank_with_fallback

    results = await rerank_with_fallback(query, search_results, top_k=10)
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from robothor.http_clients import shared_async_client

logger = logging.getLogger(__name__)

# Test seam: set to an httpx.MockTransport to intercept batched /v1/rerank
# requests without touching the network. Left None in production.
_transport: httpx.AsyncBaseTransport | None = None

#: Reranker outcomes since the process started (or the last reset): a pass
#: that scored, one that fell back to the fused order because a pair failed,
#: and one that ran with the reranker unavailable (rows come back unscored).
#: The last two look normal to the caller, so they are counted and logged.
_STATS: dict[str, int] = {"scored": 0, "fell_back": 0, "unavailable": 0}
_warned_unavailable = False
_warned_out_of_bounds_scores = False


def rerank_stats() -> dict[str, int]:
    """A copy of the reranker outcome counters."""
    return dict(_STATS)


def reset_rerank_stats() -> None:
    global _warned_unavailable, _warned_out_of_bounds_scores  # noqa: PLW0603
    for k in _STATS:
        _STATS[k] = 0
    _warned_unavailable = False
    _warned_out_of_bounds_scores = False


RERANKER_MODEL = os.environ.get("ROBOTHOR_RERANKER_MODEL", "dengcao/Qwen3-Reranker-0.6B:F16")


def _keep_alive_reranker() -> str:
    """Get the keep_alive duration for the reranker model."""
    try:
        from robothor.config import get_config

        return get_config().ollama.keep_alive_reranker
    except Exception:
        return "15m"


def _ollama_url() -> str:
    """Get Ollama URL from config or env."""
    url = os.environ.get("ROBOTHOR_OLLAMA_URL") or os.environ.get("OLLAMA_URL")
    if url:
        return url
    try:
        from robothor.config import get_config

        return get_config().ollama.base_url
    except Exception:
        return "http://localhost:11434"


# Availability cache. An /api/tags probe ran on EVERY search — pure tax, since
# the reranker's availability does not change between searches milliseconds
# apart. A short TTL keeps the degrade-on-outage behaviour: an Ollama restart
# is noticed within a minute, and a failed probe is cached only briefly so
# recovery is just as fast.
_AVAILABILITY_TTL_SECONDS = 60.0
_availability_cache: dict[str, object] = {}


def _availability_cache_clear() -> None:
    _availability_cache.clear()


def _availability_cache_age_for_tests(seconds: float) -> None:
    if "at" in _availability_cache:
        _availability_cache["at"] = float(_availability_cache["at"]) - seconds  # type: ignore[arg-type]


_BATCHED_PROTOCOLS = frozenset({"cohere_v1", "llama_rerank"})
_VALID_PROTOCOLS = frozenset({"cohere_v1", "llama_rerank", "litellm", "ollama_logprob", "none"})


def _reranker_url() -> str:
    """Configured dedicated batched reranker base URL, or empty for Ollama."""
    try:
        from robothor.settings import get_settings

        return str(get_settings().ollama.reranker_url or "").strip()
    except Exception:
        return ""


def _reranker_protocol() -> str:
    """Effective reranker wire protocol.

    Empty (auto): ``cohere_v1`` when ``ROBOTHOR_RERANKER_URL`` is set, else
    ``ollama_logprob``. Explicit ``none`` skips reranking with zero HTTP calls.
    """
    raw = ""
    try:
        from robothor.settings import get_settings

        raw = str(get_settings().ollama.reranker_protocol or "").strip().lower()
    except Exception:
        raw = ""
    if raw in _VALID_PROTOCOLS:
        return raw
    if raw:
        logger.warning("Unknown ROBOTHOR_RERANKER_PROTOCOL=%r; falling back to auto", raw)
    return "cohere_v1" if _reranker_url() else "ollama_logprob"


def _reranker_model() -> str:
    """Configured reranker model name."""
    try:
        from robothor.settings import get_settings

        configured = str(get_settings().ollama.reranker_model or "").strip()
        if configured:
            return configured
    except Exception as exc:
        logger.debug("reranker_model settings lookup failed (%s)", type(exc).__name__)
    return RERANKER_MODEL


def _reranker_api_key() -> str:
    """Resolve the reranker Bearer token (vault-first, then settings)."""
    try:
        from robothor.secrets import get_secret

        token = get_secret("ROBOTHOR_RERANKER_API_KEY")
        if token:
            return token
    except Exception as exc:
        logger.debug("ROBOTHOR_RERANKER_API_KEY secret lookup failed (%s)", type(exc).__name__)
    try:
        from robothor.settings import get_settings

        return str(get_settings().ollama.reranker_api_key or "").strip()
    except Exception:
        return ""


def _reranker_auth_headers() -> dict[str, str]:
    api_key = _reranker_api_key()
    if api_key:
        return {"Authorization": f"Bearer {api_key}"}
    return {}


def _normalize_rerank_endpoint(base_url: str) -> str:
    """Normalize base URL to ``.../rerank`` (preserving explicit ``/rerank`` or ``/v1/rerank``)."""
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/rerank"):
        return cleaned
    if not urlsplit(cleaned).path:
        return f"{cleaned}/v1/rerank"
    return f"{cleaned}/rerank"


def _sigmoid(x: float) -> float:
    """Numerically stable logistic sigmoid mapping raw logits into ``[0.0, 1.0]``."""
    if x >= 0.0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def _calibrate_scores(raw_scores: list[float], protocol: str) -> list[float]:
    """Deterministically calibrate reranker scores into ``[0.0, 1.0]`` by protocol.

    - ``llama_rerank``: always applies logistic sigmoid to every score, even when
      all logits happen to fall inside ``[0.0, 1.0]``, keeping calibration consistent
      across queries.
    - ``cohere_v1``: treats scores as probabilities in ``[0.0, 1.0]``; clamps out-of-bounds
      values with a one-time warning rather than flipping dynamically to sigmoid per query.
    """
    global _warned_out_of_bounds_scores  # noqa: PLW0603
    for score in raw_scores:
        if not math.isfinite(score):
            raise ValueError(f"reranker returned non-finite score: {score!r}")
    if protocol == "llama_rerank":
        return [_sigmoid(score) for score in raw_scores]
    if any(score < 0.0 or score > 1.0 for score in raw_scores):
        if not _warned_out_of_bounds_scores:
            _warned_out_of_bounds_scores = True
            logger.warning(
                "reranker protocol %r returned score(s) outside [0.0, 1.0]; clamping to "
                "[0.0, 1.0] (set ROBOTHOR_RERANKER_PROTOCOL=llama_rerank if the backend "
                "emits raw logits)",
                protocol,
            )
        return [min(1.0, max(0.0, score)) for score in raw_scores]
    return raw_scores


def _is_loopback_host(url: str) -> bool:
    import ipaddress

    host = (urlsplit(url).hostname or "").strip().lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _litellm_rerank_allowed_by_profile() -> bool:
    """False when ``ROBOTHOR_INFERENCE_PROFILE=local`` blocks non-local LiteLLM rerank."""
    try:
        from robothor.engine.endpoints import InferenceProfile, inference_profile

        if inference_profile() is not InferenceProfile.LOCAL:
            return True
    except Exception:
        return True
    url = _reranker_url()
    return bool(url and _is_loopback_host(url))


def _score_batched_entries(
    results: list[dict[str, Any]],
    entries: list[Any],
    *,
    top_k: int,
    protocol: str,
) -> list[dict[str, Any]]:
    indices: list[int] = []
    raw_scores: list[float] = []
    seen_indices: set[int] = set()
    for entry in entries:
        if isinstance(entry, dict):
            idx = entry.get("index")
            raw_val = entry.get("relevance_score")
            if raw_val is None:
                raw_val = entry.get("score")
        else:
            idx = getattr(entry, "index", None)
            raw_val = getattr(entry, "relevance_score", None)
            if raw_val is None:
                raw_val = getattr(entry, "score", None)
        if isinstance(idx, bool) or not isinstance(idx, int) or not (0 <= idx < len(results)):
            raise ValueError(f"batched reranker returned invalid index: {idx!r}")
        if idx in seen_indices:
            raise ValueError(f"batched reranker returned duplicate index: {idx}")
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            raise ValueError(f"batched reranker returned non-numeric score: {raw_val!r}")
        seen_indices.add(idx)
        indices.append(idx)
        raw_scores.append(float(raw_val))

    calibrated = _calibrate_scores(raw_scores, protocol=protocol)
    score_by_index = dict(zip(indices, calibrated, strict=True))

    # Build in original fused index order so Python's stable sort preserves
    # fused order when scores tie.
    scored: list[dict[str, Any]] = []
    for idx, row in enumerate(results):
        if idx not in score_by_index:
            continue
        score = score_by_index[idx]
        r_copy = dict(row)
        r_copy["rerank_score"] = float(score)
        r_copy["rerank_relevant"] = "yes" if score >= RELEVANT_SCORE else "no"
        scored.append(r_copy)

    return sorted(scored, key=lambda x: x["rerank_score"], reverse=True)[:top_k]


async def _rerank_batched(
    query: str,
    results: list[dict[str, Any]],
    top_k: int,
    *,
    protocol: str = "cohere_v1",
) -> list[dict[str, Any]]:
    """Score all head candidates in one batched POST to ``/v1/rerank`` (ungated)."""
    endpoint = _normalize_rerank_endpoint(_reranker_url())
    documents = [str(r.get("content", ""))[:3000] for r in results]
    payload: dict[str, Any] = {
        "model": _reranker_model(),
        "query": query,
        "documents": documents,
        "top_n": len(documents),
    }
    headers = _reranker_auth_headers()
    client = shared_async_client("reranker", transport=_transport)
    resp = await client.post(endpoint, json=payload, headers=headers, timeout=30.0)
    resp.raise_for_status()
    body = resp.json()

    entries = body.get("results") if isinstance(body, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("batched reranker returned no results")
    return _score_batched_entries(results, entries, top_k=top_k, protocol=protocol)


async def _rerank_litellm(
    query: str,
    results: list[dict[str, Any]],
    top_k: int,
) -> list[dict[str, Any]]:
    """Score all head candidates in one call via ``litellm.arerank`` (Bedrock, Cohere, Jina, etc.)."""
    import litellm

    if not _litellm_rerank_allowed_by_profile():
        raise RuntimeError(
            "refusing non-local litellm reranker under ROBOTHOR_INFERENCE_PROFILE=local"
        )
    documents = [str(r.get("content", ""))[:3000] for r in results]
    kwargs: dict[str, Any] = {
        "model": _reranker_model(),
        "query": query,
        "documents": documents,
        "top_n": len(documents),
    }
    url = _reranker_url()
    if url:
        kwargs["api_base"] = url
    api_key = _reranker_api_key()
    if api_key:
        kwargs["api_key"] = api_key
    resp = await litellm.arerank(**kwargs)
    entries = getattr(resp, "results", None)
    if entries is None and isinstance(resp, dict):
        entries = resp.get("results")
    if not isinstance(entries, list) or not entries:
        raise ValueError("litellm reranker returned no results")
    return _score_batched_entries(results, entries, top_k=top_k, protocol="cohere_v1")


async def check_reranker_available() -> bool:
    """Check if a reranker is available (dedicated URL, litellm, passthrough none, or Ollama cached)."""
    protocol = _reranker_protocol()
    if protocol == "none":
        return False
    if protocol == "litellm":
        return bool(_reranker_model()) and _litellm_rerank_allowed_by_profile()
    if protocol in _BATCHED_PROTOCOLS:
        return bool(_reranker_url())

    cached_at = _availability_cache.get("at")
    if cached_at is not None and (time.time() - float(cached_at)) < _AVAILABILITY_TTL_SECONDS:  # type: ignore[arg-type]
        return bool(_availability_cache.get("value"))
    result = await _check_reranker_available_uncached()
    _availability_cache["at"] = time.time()
    _availability_cache["value"] = result
    return result


async def _check_reranker_available_uncached() -> bool:
    global RERANKER_MODEL  # noqa: PLW0603
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{_ollama_url()}/api/tags")
            resp.raise_for_status()
            models = [m["name"] for m in resp.json().get("models", [])]
            # Look for F16 variant first (Q8_0 outputs garbage)
            for m in models:
                if "reranker" in m.lower() and "f16" in m.lower():
                    RERANKER_MODEL = m
                    return True
            # Fallback: any reranker model
            for m in models:
                if "reranker" in m.lower():
                    RERANKER_MODEL = m
                    return True
            return False
    except Exception:
        return False


# The reranker's task line. Qwen3-Reranker takes a free-text instruction; the
# model card's default is about web search, which is not what memory recall
# asks. This one says what a "relevant" memory is for an agent's question.
MEMORY_RECALL_INSTRUCTION = (
    "Given a question or topic, judge whether this stored memory (a fact, note or "
    "conversation excerpt) helps answer it or is directly about it"
)

# Candidates scored per search: the front of the pool, which arrives in fused
# (RRF) order. A row past the cap is never scored, however well its own leg
# ranked it: a row one leg found fuses below every row two legs found, so
# search_facts has the best conversation segment judged as one more pair when
# this head holds none (facts._segment_to_judge). Each pair is one ~37 ms local generate
# call, serialised to the device's slot count. Scoring all 30-60 fused
# candidates was 97% of search latency (measured 2026-08-24).
# Env MEMORY_RERANK_MAX_CANDIDATES overrides; 0 disables the cap.
RERANK_MAX_CANDIDATES = 16

# Alternatives requested at the single generated position: Ollama's maximum.
# Case variants ("Yes", "YES") crowd the list, so on the local 0.6B model both
# "yes" and "no" appear in only 20 of 40 pairs at 5 and 25 of 40 at 20; the
# rest are bounded in _graded_score. Asking for 20 cost no measurable latency.
_TOP_LOGPROBS = 20


def _max_candidates() -> int:
    try:
        return int(os.environ.get("MEMORY_RERANK_MAX_CANDIDATES", str(RERANK_MAX_CANDIDATES)))
    except ValueError:
        return RERANK_MAX_CANDIDATES


#: The score at which a pair is judged relevant ("yes" in ``rerank_relevant``).
RELEVANT_SCORE = 0.5


def scored_head_size() -> int:
    """How many candidates from the front of the input one rerank scores (0: all)."""
    return _max_candidates()


def build_reranker_prompt(
    query: str,
    document: str,
    instruction: str = MEMORY_RECALL_INSTRUCTION,
) -> str:
    """Build the ChatML prompt for the Qwen3-Reranker cross-encoder.

    Uses pre-filled <think> tags to skip reasoning and get a direct yes/no.
    """
    system = (
        "Judge whether the Document meets the requirements based on the Query and the Instruct provided. "
        'Note that the answer can only be "yes" or "no".'
    )
    user = f"<Instruct>: {instruction}\n<Query>: {query}\n<Document>: {document[:3000]}"
    return (
        f"<|im_start|>system\n{system}<|im_end|>\n"
        f"<|im_start|>user\n{user}<|im_end|>\n"
        f"<|im_start|>assistant\n<think>\n\n</think>\n\n"
    )


async def rerank_pair(
    client: httpx.AsyncClient,
    query: str,
    document: str,
) -> float:
    """Score one query-document pair: graded relevance in 0..1.

    Takes one inference slot for the duration of the call. This is the leaf request,
    never the batch: holding a slot around the surrounding ``gather`` would deadlock
    the moment the batch needed the last slot.

    Any failure — a gate refusal, a transport error, a bad response — raises.
    Scoring a document 0 on error would silently corrupt the ranking it was asked
    to improve; raising reaches ``rerank_with_fallback``, which returns the fused
    order instead.
    """
    from robothor.llm.local_gate import Lane, gate

    prompt = build_reranker_prompt(query, document)
    async with gate().slot(lane=Lane.BACKGROUND):
        resp = await client.post(
            f"{_ollama_url()}/api/generate",
            json={
                "model": RERANKER_MODEL,
                "prompt": prompt,
                "raw": True,
                "stream": False,
                "keep_alive": _keep_alive_reranker(),
                "logprobs": True,
                "top_logprobs": _TOP_LOGPROBS,
                # One token is the answer; its alternatives carry the grade.
                "options": {"temperature": 0.0, "num_predict": 1},
            },
        )
        resp.raise_for_status()
        return _graded_score(resp.json())


def _graded_score(body: dict[str, Any]) -> float:
    """P(yes) / (P(yes) + P(no)) at the answer position, in 0..1.

    This is how the Qwen3-Reranker model card scores a pair (softmax over the
    "yes" and "no" logits). Ollama returns ``logprobs`` when asked (0.12.11 and
    later); an older server answers with text only, which degrades to 1.0 / 0.0
    — still an order, with ties kept in fused order.
    """
    positions = body.get("logprobs") or []
    if positions:
        best: dict[str, float] = {}
        listed: list[float] = []
        for alt in positions[0].get("top_logprobs") or []:
            lp = float(alt.get("logprob", float("-inf")))
            listed.append(lp)
            token = str(alt.get("token", "")).strip().lower()
            if token in ("yes", "no"):
                best[token] = max(lp, best.get(token, float("-inf")))
        if best:
            # A confident answer often pushes the other token out of the top
            # list (15 of 40 measured pairs, even at 20). Its logprob is then
            # at most the lowest one listed: use that bound, which keeps the
            # score graded instead of a flat 1.0 / 0.0.
            floor = min(listed)
            p_yes = math.exp(best.get("yes", floor))
            p_no = math.exp(best.get("no", floor))
            if p_yes + p_no > 0:
                return p_yes / (p_yes + p_no)
    text = str(body.get("response", "")).strip().lower()
    return 1.0 if text.startswith("yes") else 0.0


async def rerank(
    query: str,
    results: list[dict[str, Any]],
    top_k: int = 10,
    batch_size: int | None = None,
    max_candidates: int | None = None,
) -> list[dict[str, Any]]:
    """Rerank candidates by the cross-encoder's graded score.

    Scores the first ``RERANK_MAX_CANDIDATES`` (fused order; ``max_candidates``
    overrides it for one call) and returns the
    best ``top_k`` of them ordered by ``rerank_score`` alone — never re-sorted
    by cosine, so a candidate without a ``similarity`` (keyword-only, graph,
    episode) is ranked like any other. Equal scores keep the input order.

    Args:
        query: The search query.
        results: Candidates in fused order, each with a 'content' key.
        top_k: Number of results to return.
        batch_size: Concurrent reranking requests per batch.

    Returns:
        Up to top_k scored rows, each with ``rerank_score`` (0..1) and, for
        older readers, ``rerank_relevant`` ("yes" when the score is >= 0.5).
        Raises if any pair fails; ``rerank_with_fallback`` turns that into the
        fused order.
    """
    if not results:
        return []

    protocol = _reranker_protocol()
    if protocol == "none":
        for r in results[:top_k]:
            r["rerank_relevant"] = "skipped"
        return results[:top_k]

    global _warned_unavailable  # noqa: PLW0603
    available = await check_reranker_available()
    if not available:
        _STATS["unavailable"] += 1
        if not _warned_unavailable:
            # Once until it is back: every search would otherwise repeat it.
            _warned_unavailable = True
            logger.warning(
                "reranker %s unavailable; results are returned unscored in fused order "
                "(counted in rerank_stats)",
                RERANKER_MODEL,
            )
        for r in results[:top_k]:
            r["rerank_relevant"] = "skipped"
        return results[:top_k]
    _warned_unavailable = False

    if max_candidates is None:
        max_candidates = _max_candidates()
    if max_candidates > 0:
        results = results[:max_candidates]

    t0 = time.time()
    if protocol == "litellm":
        final = await _rerank_litellm(query, results, top_k=top_k)
    elif protocol in _BATCHED_PROTOCOLS:
        final = await _rerank_batched(query, results, top_k=top_k, protocol=protocol)
    else:
        # Queueing ten deep behind a two-slot server just moves the wait; size the
        # batch to what the device actually serves.
        if batch_size is None:
            from robothor.llm.local_gate import gate as _gate

            batch_size = max(1, _gate().slots)

        scored: list[dict[str, Any]] = []

        async with httpx.AsyncClient(timeout=120.0) as client:
            for i in range(0, len(results), batch_size):
                batch = results[i : i + batch_size]
                tasks = [rerank_pair(client, query, r.get("content", "")) for r in batch]
                scores = await asyncio.gather(*tasks)
                for r, score in zip(batch, scores, strict=True):
                    r_copy = dict(r)
                    r_copy["rerank_score"] = float(score)
                    r_copy["rerank_relevant"] = "yes" if score >= RELEVANT_SCORE else "no"
                    scored.append(r_copy)

        # sorted() is stable: equal scores keep the fused order.
        final = sorted(scored, key=lambda x: x["rerank_score"], reverse=True)[:top_k]

    elapsed_ms = round((time.time() - t0) * 1000)
    for r in final:
        r["rerank_time_ms"] = elapsed_ms

    _STATS["scored"] += 1
    return final


async def rerank_with_fallback(
    query: str,
    results: list[dict[str, Any]],
    top_k: int = 10,
    max_candidates: int | None = None,
) -> list[dict[str, Any]]:
    """Rerank; on any reranker error return the input (fused) order, cut to top_k.

    The fallback is counted (``rerank_stats()["fell_back"]``) and logged at
    WARNING: its rows look like a normal result, so a silent fallback would
    make a degraded search indistinguishable from a scored one.
    """
    try:
        return await rerank(query, results, top_k=top_k, max_candidates=max_candidates)
    except Exception as exc:  # noqa: BLE001 - recall must survive the reranker
        _STATS["fell_back"] += 1
        logger.warning(
            "reranker failed (%s: %s); returning %d rows in fused order unscored "
            "(fell back %d times since start)",
            type(exc).__name__,
            exc,
            min(top_k, len(results)),
            _STATS["fell_back"],
        )
        return results[:top_k]


def rerank_sync(query: str, results: list[dict[str, Any]], top_k: int = 10) -> list[dict[str, Any]]:
    """Synchronous wrapper for rerank()."""
    return asyncio.run(rerank_with_fallback(query, results, top_k=top_k))
