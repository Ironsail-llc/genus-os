"""
LLM Client for local models via Ollama.

Provides async generation capabilities using local inference.
100% local — no cloud APIs.

For structured output tasks (JSON extraction, classification), use the
`format` parameter to pass a JSON schema. Ollama constrains generation
to match the schema, producing reliable structured output.

Usage:
    from robothor.llm.ollama import generate, get_embedding_async

    # Text generation
    result = await generate("What is 2+2?")

    # Structured output
    result = await generate("Extract facts...", format={"type": "array", ...})

    # Embeddings
    embedding = await get_embedding_async("Some text")
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import random
import threading
import time
from collections import OrderedDict
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from robothor.http_clients import shared_async_client

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator

    from robothor.llm.local_gate import Lane

logger = logging.getLogger(__name__)

# Test seam: set to an httpx.MockTransport to intercept requests without
# touching the network. Left None (the httpx default) in production.
_transport: httpx.AsyncBaseTransport | None = None

# chat() retry budget — Ollama is on localhost; transient failures (a model
# reload, a brief 5xx/429 blip) are short-lived, so two attempts is enough.
CHAT_MAX_ATTEMPTS = 2
CHAT_RETRY_DELAY_SECONDS = 3.0
#: Spread applied to the retry above. A fixed delay makes every caller that hit a
#: busy server retry in lockstep, which is how backpressure becomes a thundering
#: herd against a device serving one inference slot.
CHAT_RETRY_JITTER_FRACTION = 0.5


def _chat_retry_delay() -> float:
    spread = CHAT_RETRY_DELAY_SECONDS * CHAT_RETRY_JITTER_FRACTION
    return max(0.0, CHAT_RETRY_DELAY_SECONDS + random.uniform(-spread, spread))


# Embedding retry budget — sized to survive a multi-minute 5xx/timeout storm
# (e.g. the model being evicted and reloaded) without burning the caller's
# whole request budget. 5 attempts of base=2s * factor=3 (capped at 45s,
# +/-25% jitter) sum to ~71s uncapped / ~89s worst-case jittered — comfortably
# under the ~2 minute target.
EMBED_MAX_ATTEMPTS = 5
EMBED_BACKOFF_BASE_SECONDS = 2.0
EMBED_BACKOFF_FACTOR = 3.0
EMBED_BACKOFF_CAP_SECONDS = 45.0
EMBED_BACKOFF_JITTER_FRACTION = 0.25

#: The width of every ``embedding`` column (``vector(1024)`` in the migrations).
#: A vector of any other width, empty included, can never be stored or searched.
EMBEDDING_DIMENSIONS = 1024
#: Calls made before an empty or mis-sized vector becomes an error: one retry.
EMBED_SHAPE_ATTEMPTS = 2


class InvalidEmbeddingError(httpx.HTTPError):
    """The embedding server answered, but not with a usable vector.

    An ``httpx.HTTPError`` on purpose: every caller that already treats an
    unreachable embedding service as degraded (keyword-only search, no
    insights, a structured tool error) treats this the same way, instead of
    passing the vector on to fail in SQL as a pgvector dimension mismatch.
    """

    def __init__(self, model: str, got: int, expected: int = EMBEDDING_DIMENSIONS) -> None:
        self.model = model
        self.got = got
        self.expected = expected
        super().__init__(
            f"embedding model {model!r} returned a {got}-dimension vector, expected {expected}"
        )


class VectorSpaceMismatchError(httpx.HTTPError):
    """Fallback embedding endpoint uses a different vector space than the primary.

    Subclasses ``httpx.HTTPError`` so callers that degrade cleanly to keyword-only
    search on an unreachable embedding service degrade the same way here rather
    than mixing incompatible vectors into pgvector.
    """

    def __init__(self, primary_space: str, fallback_space: str) -> None:
        self.primary_space = primary_space
        self.fallback_space = fallback_space
        if not primary_space or not fallback_space:
            msg = (
                f"embedding failover requires both ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID "
                f"({primary_space!r}) and ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID "
                f"({fallback_space!r}) to be set and equal; refusing failover"
            )
        else:
            msg = (
                f"embedding fallback vector_space_id {fallback_space!r} does not match "
                f"primary vector_space_id {primary_space!r}; refusing failover"
            )
        super().__init__(msg)


class AirGapEmbeddingError(httpx.HTTPError):
    """Refused non-local embedding call under ``ROBOTHOR_INFERENCE_PROFILE=local``."""

    def __init__(self, model: str) -> None:
        self.model = model
        super().__init__(
            f"refusing non-local embedding model {model!r} under ROBOTHOR_INFERENCE_PROFILE=local"
        )


def _vector_width_problem(vector: Any) -> int | None:
    """The width of an unusable vector, or ``None`` when it is usable."""
    if not isinstance(vector, list):
        return 0
    if len(vector) != EMBEDDING_DIMENSIONS:
        return len(vector)
    return None


class _TimedClient:
    """The shared pooled client, with this call's timeout on every request.

    The pool is shared by every Ollama call on the loop; the timeout is not, so
    it travels with each request instead of living on the client.
    """

    def __init__(self, client: httpx.AsyncClient, timeout: float) -> None:
        self._client = client
        self._timeout = timeout

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        kwargs.setdefault("timeout", self._timeout)
        return await self._client.get(url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        kwargs.setdefault("timeout", self._timeout)
        return await self._client.post(url, **kwargs)

    def stream(
        self, method: str, url: str, **kwargs: Any
    ) -> AbstractAsyncContextManager[httpx.Response]:
        kwargs.setdefault("timeout", self._timeout)
        return self._client.stream(method, url, **kwargs)


def _shared(timeout: float) -> _TimedClient:
    return _TimedClient(shared_async_client("ollama", transport=_transport), timeout)


def _embedding_client(timeout: float) -> _TimedClient:
    """Ungated shared client for dedicated OpenAI-compatible embedding endpoints."""
    return _TimedClient(shared_async_client("embeddings", transport=_transport), timeout)


_VALID_EMBEDDING_PROTOCOLS = frozenset({"auto", "ollama", "openai", "litellm"})


def _embedding_protocol(primary_url: str) -> str:
    """Resolve effective embedding wire protocol: ``ollama``, ``openai``, or ``litellm``."""
    raw = "auto"
    try:
        from robothor.settings import get_settings

        raw = str(get_settings().ollama.embedding_protocol or "auto").strip().lower()
    except Exception:
        raw = "auto"
    if raw not in _VALID_EMBEDDING_PROTOCOLS:
        logger.warning("Unknown ROBOTHOR_EMBEDDING_PROTOCOL=%r; falling back to auto", raw)
        raw = "auto"
    if raw == "auto":
        return "openai" if primary_url else "ollama"
    return raw


def _enforce_embedding_airgap(model_name: str, api_base: str) -> None:
    """Refuse non-local embedding egress when ``ROBOTHOR_INFERENCE_PROFILE=local``."""
    try:
        from robothor.engine.endpoints import (
            InferenceProfile,
            inference_profile,
            local_profile_allows_url,
        )

        if inference_profile() is not InferenceProfile.LOCAL:
            return
    except Exception:
        return
    if not api_base and model_name.startswith(("ollama/", "ollama_chat/")):
        return
    if api_base and local_profile_allows_url(api_base):
        return
    raise AirGapEmbeddingError(model_name)


def _is_retryable_litellm_embed_error(exc: Exception) -> bool:
    if isinstance(exc, _RETRYABLE_TRANSPORT_ERRORS):
        return True
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status == 429 or status >= 500
    name = type(exc).__name__
    return name in {
        "RateLimitError",
        "ServiceUnavailableError",
        "Timeout",
        "APITimeoutError",
        "APIConnectionError",
        "InternalServerError",
    }


def _extract_litellm_embeddings(resp: Any) -> list[list[float]]:
    data = getattr(resp, "data", None)
    if data is None and isinstance(resp, dict):
        data = resp.get("data")
    if not isinstance(data, list):
        return []
    return _parse_openai_embeddings({"data": data})


async def _call_litellm_embeddings(
    model_name: str,
    inputs: str | list[str],
    *,
    api_base: str,
    api_key: str,
    timeout: float,
    max_retries: int,
) -> list[list[float]]:
    """Invoke ``litellm.aembedding`` for any supported provider (Bedrock, Vertex, Cohere, etc.)."""
    import litellm

    _enforce_embedding_airgap(model_name, api_base)
    kwargs: dict[str, Any] = {
        "model": model_name,
        "input": inputs,
        "timeout": timeout,
    }
    if api_base:
        kwargs["api_base"] = api_base
    if api_key:
        kwargs["api_key"] = api_key

    last_error: Exception | None = None
    for attempt in range(max_retries):
        try:
            resp = await litellm.aembedding(**kwargs)
            return _extract_litellm_embeddings(resp)
        except Exception as exc:
            if not _is_retryable_litellm_embed_error(exc):
                raise
            last_error = exc
            if attempt == max_retries - 1:
                logger.warning(
                    "LiteLLM embedding attempt %d/%d for %s failed (giving up): %s",
                    attempt + 1,
                    max_retries,
                    model_name,
                    exc,
                )
            else:
                wait = _embed_backoff_seconds(attempt)
                logger.warning(
                    "LiteLLM embedding attempt %d/%d for %s failed: %s (retrying in %.1fs)",
                    attempt + 1,
                    max_retries,
                    model_name,
                    exc,
                    wait,
                )
                await asyncio.sleep(wait)
    raise last_error  # type: ignore[misc]


async def _call_litellm_with_failover(
    primary_url: str,
    primary_space: str,
    fallback_url: str,
    fallback_space: str,
    model_name: str,
    inputs: str | list[str],
    *,
    timeout: float,
    max_retries: int,
) -> list[list[float]]:
    """Call primary LiteLLM embedding provider, failing over only on retryable errors and matching vector space."""
    try:
        return await _call_litellm_embeddings(
            model_name,
            inputs,
            api_base=primary_url,
            api_key=_embedding_api_key(),
            timeout=timeout,
            max_retries=max_retries,
        )
    except AirGapEmbeddingError:
        raise
    except Exception as primary_err:
        if not fallback_url or not _is_retryable_litellm_embed_error(primary_err):
            raise
        _assert_fallback_vector_space_compatible(primary_space, fallback_space, cause=primary_err)
        logger.warning(
            "Primary LiteLLM embedding %s failed (%s); failing over to %s",
            model_name,
            primary_err,
            fallback_url,
        )
        return await _call_litellm_embeddings(
            model_name,
            inputs,
            api_base=fallback_url,
            api_key=_embedding_fallback_api_key(),
            timeout=timeout,
            max_retries=max_retries,
        )


def _embedding_settings() -> tuple[str, str, str, str]:
    """Return ``(primary_url, primary_space, fallback_url, fallback_space)``."""
    try:
        from robothor.settings import get_settings

        cfg = get_settings().ollama
        return (
            str(cfg.embedding_url or "").strip(),
            str(cfg.embedding_vector_space_id or "").strip(),
            str(cfg.embedding_fallback_url or "").strip(),
            str(cfg.embedding_fallback_vector_space_id or "").strip(),
        )
    except Exception:
        return ("", "", "", "")


def _embedding_api_key() -> str:
    """Resolve the primary embedding endpoint Bearer token (vault-first, then settings)."""
    try:
        from robothor.secrets import get_secret

        token = get_secret("ROBOTHOR_EMBEDDING_API_KEY")
        if token:
            return token
    except Exception as exc:
        logger.debug("ROBOTHOR_EMBEDDING_API_KEY secret lookup failed (%s)", type(exc).__name__)
    try:
        from robothor.settings import get_settings

        return str(get_settings().ollama.embedding_api_key or "").strip()
    except Exception:
        return ""


def _embedding_fallback_api_key() -> str:
    """Resolve the fallback embedding endpoint Bearer token (vault-first, then settings)."""
    try:
        from robothor.secrets import get_secret

        token = get_secret("ROBOTHOR_EMBEDDING_FALLBACK_API_KEY")
        if token:
            return token
    except Exception as exc:
        logger.debug(
            "ROBOTHOR_EMBEDDING_FALLBACK_API_KEY secret lookup failed (%s)", type(exc).__name__
        )
    try:
        from robothor.settings import get_settings

        return str(get_settings().ollama.embedding_fallback_api_key or "").strip()
    except Exception:
        return ""


def _embedding_auth_headers(*, fallback: bool = False) -> dict[str, str]:
    api_key = _embedding_fallback_api_key() if fallback else _embedding_api_key()
    if api_key:
        return {"Authorization": f"Bearer {api_key}"}
    return {}


def _normalize_embeddings_endpoint(base_url: str) -> str:
    """Normalize a base URL to an OpenAI-compatible ``.../embeddings`` endpoint."""
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/embeddings"):
        return cleaned
    if not urlsplit(cleaned).path:
        return f"{cleaned}/v1/embeddings"
    return f"{cleaned}/embeddings"


def _assert_fallback_vector_space_compatible(
    primary_space: str,
    fallback_space: str,
    *,
    cause: Exception | None = None,
) -> None:
    """Refuse failover unless both endpoints declare the exact same non-empty vector space."""
    if not primary_space or not fallback_space or primary_space != fallback_space:
        logger.warning(
            "Refusing embedding failover: primary vector_space_id=%r and "
            "fallback vector_space_id=%r must both be non-empty and identical",
            primary_space,
            fallback_space,
        )
        err = VectorSpaceMismatchError(primary_space, fallback_space)
        if cause is not None:
            raise err from cause
        raise err


def _parse_openai_embeddings(body: dict[str, Any]) -> list[list[float]]:
    """Extract embedding vectors ordered by ``index`` from an OpenAI response."""
    items = body.get("data")
    if not isinstance(items, list):
        return []
    indexed = sorted(
        enumerate(items),
        key=lambda pair: pair[1].get("index", pair[0]) if isinstance(pair[1], dict) else pair[0],
    )
    vectors: list[list[float]] = []
    for _, entry in indexed:
        if isinstance(entry, dict) and isinstance(entry.get("embedding"), list):
            vectors.append(entry["embedding"])
        else:
            vectors.append([])
    return vectors


async def _post_openai_embeddings(
    endpoint: str,
    model_name: str,
    inputs: str | list[str],
    *,
    headers: dict[str, str],
    timeout: float,
    max_retries: int,
) -> list[list[float]]:
    """POST to an OpenAI-compatible ``/v1/embeddings`` endpoint without ``local_gate``."""
    _enforce_embedding_airgap(model_name, endpoint)
    payload: dict[str, Any] = {"model": model_name, "input": inputs}
    client = _embedding_client(timeout)
    last_error: Exception | None = None
    for attempt in range(max_retries):
        try:
            resp = await client.post(endpoint, json=payload, headers=headers)
            resp.raise_for_status()
            return _parse_openai_embeddings(resp.json())
        except (httpx.HTTPStatusError, *_RETRYABLE_TRANSPORT_ERRORS) as e:
            if not _is_retryable_embed_error(e):
                raise
            last_error = e
            is_last = attempt == max_retries - 1
            if is_last:
                logger.warning(
                    "OpenAI embedding attempt %d/%d to %s failed (giving up): %s",
                    attempt + 1,
                    max_retries,
                    endpoint,
                    e,
                )
            else:
                wait = _embed_backoff_seconds(attempt, e)
                logger.warning(
                    "OpenAI embedding attempt %d/%d to %s failed: %s (retrying in %.1fs)",
                    attempt + 1,
                    max_retries,
                    endpoint,
                    e,
                    wait,
                )
                await asyncio.sleep(wait)
    raise last_error  # type: ignore[misc]


async def _post_openai_with_failover(
    primary_url: str,
    primary_space: str,
    fallback_url: str,
    fallback_space: str,
    model_name: str,
    inputs: str | list[str],
    *,
    timeout: float,
    max_retries: int,
) -> list[list[float]]:
    """POST to the primary OpenAI embedding endpoint, failing over only on retryable errors and matching vector space."""
    primary_endpoint = _normalize_embeddings_endpoint(primary_url)
    try:
        return await _post_openai_embeddings(
            primary_endpoint,
            model_name,
            inputs,
            headers=_embedding_auth_headers(fallback=False),
            timeout=timeout,
            max_retries=max_retries,
        )
    except (httpx.HTTPStatusError, *_RETRYABLE_TRANSPORT_ERRORS) as primary_err:
        if not fallback_url or not _is_retryable_embed_error(primary_err):
            raise
        _assert_fallback_vector_space_compatible(primary_space, fallback_space, cause=primary_err)
        fallback_endpoint = _normalize_embeddings_endpoint(fallback_url)
        logger.warning(
            "Primary embedding endpoint %s failed (%s); failing over to %s",
            primary_endpoint,
            primary_err,
            fallback_endpoint,
        )
        return await _post_openai_embeddings(
            fallback_endpoint,
            model_name,
            inputs,
            headers=_embedding_auth_headers(fallback=True),
            timeout=timeout,
            max_retries=max_retries,
        )


@asynccontextmanager
async def _probe_client(timeout: float) -> AsyncIterator[_TimedClient]:
    """An UNGATED client, for cheap metadata calls only (``/api/tags``).

    Availability probes must never queue behind inference: a probe that waits for a
    busy GPU reports the model as missing, and callers degrade as though it were.
    """
    yield _shared(timeout)


@asynccontextmanager
async def _client(timeout: float, lane: Lane | None = None) -> AsyncIterator[_TimedClient]:
    """One inference slot, then a client. Every request-bearing call goes through here.

    This is the single funnel for local inference in this module, so gating it covers
    the memory pipeline, chat history embedding, RAG generation and the self-model in
    one place. See ``robothor/llm/local_gate.py`` for why heat, not money, is the
    scarce resource being rationed.
    """
    from robothor.llm.local_gate import Lane as _Lane
    from robothor.llm.local_gate import gate

    async with gate().slot(lane=lane or _Lane.NORMAL):
        yield _shared(timeout)


# Transport-level failures worth retrying: timeouts, connect/read/write resets
# (NetworkError covers ConnectError/ReadError/WriteError/CloseError), and the
# server hanging up mid-response (RemoteProtocolError — exactly what an Ollama
# restart mid-request produces). LocalProtocolError/UnsupportedProtocol are
# client-side bugs and stay non-retryable.
_RETRYABLE_TRANSPORT_ERRORS = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)


def _is_retryable_embed_error(e: Exception) -> bool:
    """5xx, 429, and transport-level failures are retryable; other 4xx are not."""
    if isinstance(e, _RETRYABLE_TRANSPORT_ERRORS):
        return True
    if isinstance(e, httpx.HTTPStatusError):
        status = e.response.status_code
        return status == 429 or status >= 500
    return False


def _embed_backoff_seconds(attempt: int, error: Exception | None = None) -> float:
    """Jittered exponential backoff for embed retry `attempt` (0-indexed).

    Honors a Retry-After header on an HTTPStatusError when present, clamped
    to the same cap so a misbehaving server can't blow the retry budget.
    """
    if isinstance(error, httpx.HTTPStatusError):
        retry_after = error.response.headers.get("Retry-After")
        if retry_after is not None:
            try:
                seconds = float(retry_after)
            except ValueError:
                seconds = None
            # Guard non-finite values ("nan"/"inf"): nan slips through
            # min/max clamps and would reach asyncio.sleep(nan).
            if seconds is not None and math.isfinite(seconds):
                return min(max(seconds, 0.0), EMBED_BACKOFF_CAP_SECONDS)

    base = EMBED_BACKOFF_BASE_SECONDS * (EMBED_BACKOFF_FACTOR**attempt)
    capped = min(base, EMBED_BACKOFF_CAP_SECONDS)
    jitter = capped * EMBED_BACKOFF_JITTER_FRACTION
    return capped + random.uniform(-jitter, jitter)


def _keep_alive_for(model_class: str) -> str:
    """Get the keep_alive duration for a model class (generation/embedding/vision)."""
    try:
        from robothor.config import get_config

        cfg = get_config().ollama
        return getattr(cfg, f"keep_alive_{model_class}", "5m")
    except Exception:
        return "5m"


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


def _num_ctx_option() -> int | None:
    """Optional per-request context-window clamp (ROBOTHOR_OLLAMA_NUM_CTX).

    The Ollama *server's* context-length default can over-ask a model — the
    2026-08-20 journal showed num_ctx=262144 requested against a model with
    n_ctx_train=40960 ("requested context size too large for model"), wasting
    VRAM. No repo code sends num_ctx, so the server default applies unless the
    operator sets this env to the model's training context; a per-request
    ``options.num_ctx`` overrides the server default. Unset (the default)
    keeps current behavior.
    """
    raw = os.environ.get("ROBOTHOR_OLLAMA_NUM_CTX", "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        logger.warning("ROBOTHOR_OLLAMA_NUM_CTX=%r is not an integer — ignoring", raw)
        return None
    if value <= 0:
        logger.warning("ROBOTHOR_OLLAMA_NUM_CTX=%d is not positive — ignoring", value)
        return None
    return value


def _apply_num_ctx(options: dict[str, Any]) -> dict[str, Any]:
    """Add the num_ctx clamp to a generation options dict when configured."""
    num_ctx = _num_ctx_option()
    if num_ctx is not None:
        options["num_ctx"] = num_ctx
    return options


def _embedding_model() -> str:
    """Get embedding model name."""
    model = os.environ.get("ROBOTHOR_EMBEDDING_MODEL")
    if model:
        return model
    try:
        from robothor.config import get_config

        return get_config().ollama.embedding_model
    except Exception:
        return "qwen3-embedding:0.6b"


# Default generation model — updated by detect_generation_model()
# Default must agree with robothor/config.py and infra/robothor.env.example.
GENERATION_MODEL = os.environ.get("ROBOTHOR_GENERATION_MODEL", "qwen3:8b")

# Model preferences for auto-detection (in order)
GENERATION_MODEL_PREFERENCES = [
    "qwen3:32b",
    "llama3.2-vision:11b",
    "llama3.2",
    "llama3.2:3b",
]


async def generate(
    prompt: str,
    system: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = 4096,
    stream: bool = False,
    model: str | None = None,
    think: bool = True,
    format: Any | None = None,  # noqa: A002
    *,
    require_complete: bool = False,
) -> str:
    """Generate a response from local LLM via Ollama.

    Args:
        prompt: The user prompt.
        system: Optional system prompt.
        temperature: Sampling temperature (0.0-1.0).
        max_tokens: Maximum tokens to generate.
        stream: If True, returns an async generator of chunks.
        model: Override the default model.
        think: If True (default), model reasons in a separate field.
        format: JSON schema dict for structured output.
        require_complete: Return empty text if the model reports a length stop.

    Returns:
        The generated text response.
    """
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    return await chat(
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        model=model,
        think=think,
        format=format,
        require_complete=require_complete,
    )


async def generate_stream(
    prompt: str,
    system: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = 4096,
    model: str | None = None,
    think: bool = True,
) -> AsyncGenerator[str, None]:
    """Stream a response from local LLM via Ollama."""
    effective_temp = max(temperature, 0.6) if think else temperature
    payload = {
        "model": model or GENERATION_MODEL,
        "prompt": prompt,
        "stream": True,
        "keep_alive": _keep_alive_for("generation"),
        "options": _apply_num_ctx(
            {
                "temperature": effective_temp,
                "num_predict": max_tokens,
                "top_p": 0.95,
                "top_k": 20,
                "repeat_penalty": 1.0,
                "num_gpu": 999,
            }
        ),
    }
    if system:
        payload["system"] = system

    url = _ollama_url()
    async with _client(60.0) as client:
        async with client.stream("POST", f"{url}/api/generate", json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if line.strip():
                    data = json.loads(line)
                    if data.get("response"):
                        yield data["response"]
                    if data.get("done"):
                        break


async def chat(
    messages: list[dict[str, str]],
    temperature: float = 0.7,
    max_tokens: int = 4096,
    model: str | None = None,
    think: bool = True,
    format: Any | None = None,  # noqa: A002
    *,
    require_complete: bool = False,
) -> str:
    """Chat completion via Ollama /api/chat endpoint.

    Args:
        messages: List of {"role": "user"|"assistant"|"system", "content": "..."}.
        temperature: Sampling temperature.
        max_tokens: Maximum tokens to generate.
        model: Override the default model.
        think: If True (default), model reasons in a separate 'thinking' field.
        format: JSON schema dict for structured output.
        require_complete: Return empty text if the model reports a length stop.

    Returns:
        The assistant's reply (content field only, thinking is separated).
    """
    if think:
        thinking_overhead = 8192
        effective_tokens = max_tokens + thinking_overhead
        effective_temp = max(temperature, 0.6)
    else:
        effective_tokens = max_tokens
        effective_temp = temperature

    effective_model = model or GENERATION_MODEL

    payload: dict[str, Any] = {
        "model": effective_model,
        "messages": messages,
        "stream": False,
        "keep_alive": _keep_alive_for("generation"),
        "options": _apply_num_ctx(
            {
                "temperature": effective_temp,
                "num_predict": effective_tokens,
                "top_p": 0.95,
                "top_k": 20,
                "repeat_penalty": 1.0,
                "num_gpu": 999,
            }
        ),
    }

    # Only add think parameter for Qwen models (others don't support it)
    if "qwen" in effective_model.lower():
        payload["think"] = think

    if format is not None:
        payload["format"] = format

    url = _ollama_url()
    last_error: Exception | None = None
    for attempt in range(CHAT_MAX_ATTEMPTS):
        is_last = attempt == CHAT_MAX_ATTEMPTS - 1
        try:
            async with _client(180.0) as client:
                resp = await client.post(f"{url}/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()
                content: str = data["message"]["content"]
                done_reason = data.get("done_reason", "unknown")
                eval_count = data.get("eval_count", 0)
                thinking = data["message"].get("thinking", "")
                logger.info(
                    "chat: %d thinking chars, %d content chars, %d eval tokens, done=%s",
                    len(thinking) if thinking else 0,
                    len(content),
                    int(eval_count),
                    str(done_reason).replace("\n", "\\n"),
                )
                if done_reason == "length" and not content.strip():
                    logger.warning(
                        "Thinking exhausted token budget (eval=%d, num_predict=%d)",
                        int(eval_count),
                        int(payload["options"]["num_predict"]),
                    )
                if require_complete and done_reason == "length":
                    # The service answered. No transport retry or outage alert.
                    logger.warning("Discarding a response cut short at %d tokens", int(eval_count))
                    return ""
                return content
        except _RETRYABLE_TRANSPORT_ERRORS as e:
            last_error = e
            if is_last:
                logger.warning(
                    "Chat attempt %d/%d failed (transient, giving up): %s",
                    attempt + 1,
                    CHAT_MAX_ATTEMPTS,
                    e,
                )
            else:
                logger.warning(
                    "Chat attempt %d/%d failed (transient): %s (retrying in %ds)",
                    attempt + 1,
                    CHAT_MAX_ATTEMPTS,
                    e,
                    CHAT_RETRY_DELAY_SECONDS,
                )
                await asyncio.sleep(_chat_retry_delay())
        except httpx.HTTPStatusError as e:
            status = e.response.status_code
            if status >= 500 or status == 429:
                last_error = e
                if is_last:
                    logger.warning(
                        "Chat attempt %d/%d failed (%d, giving up): %s",
                        attempt + 1,
                        CHAT_MAX_ATTEMPTS,
                        status,
                        e,
                    )
                else:
                    logger.warning(
                        "Chat attempt %d/%d failed (%d): %s (retrying in %ds)",
                        attempt + 1,
                        CHAT_MAX_ATTEMPTS,
                        status,
                        e,
                        CHAT_RETRY_DELAY_SECONDS,
                    )
                    await asyncio.sleep(_chat_retry_delay())
            else:
                raise  # non-retryable 4xx
    raise last_error  # type: ignore[misc]


async def chat_stream(
    messages: list[dict[str, str]],
    temperature: float = 0.7,
    max_tokens: int = 4096,
    model: str | None = None,
    think: bool = True,
) -> AsyncGenerator[str, None]:
    """Stream a chat completion via Ollama."""
    effective_temp = max(temperature, 0.6) if think else temperature
    payload = {
        "model": model or GENERATION_MODEL,
        "messages": messages,
        "stream": True,
        "think": think,
        "keep_alive": _keep_alive_for("generation"),
        "options": _apply_num_ctx(
            {
                "temperature": effective_temp,
                "num_predict": max_tokens,
                "top_p": 0.95,
                "top_k": 20,
                "repeat_penalty": 1.0,
                "num_gpu": 999,
            }
        ),
    }

    url = _ollama_url()
    async with _client(60.0) as client:
        async with client.stream("POST", f"{url}/api/chat", json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if line.strip():
                    data = json.loads(line)
                    content = data.get("message", {}).get("content", "")
                    if content:
                        yield content
                    if data.get("done"):
                        break


async def analyze_image(
    image_base64: str,
    prompt: str = "Describe what you see in this image.",
    system: str | None = None,
    temperature: float = 0.3,
    max_tokens: int = 1024,
) -> str:
    """Analyze an image using the vision-capable LLM via Ollama.

    Args:
        image_base64: Base64-encoded image data (JPEG or PNG).
        prompt: What to analyze in the image.
        system: Optional system prompt for context.
        temperature: Sampling temperature (lower = more deterministic).
        max_tokens: Maximum tokens to generate.

    Returns:
        The model's description/analysis of the image.
    """
    messages: list[dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append(
        {
            "role": "user",
            "content": prompt,
            "images": [image_base64],
        }
    )

    payload = {
        "model": "llama3.2-vision:11b",
        "messages": messages,
        "stream": False,
        "keep_alive": _keep_alive_for("vision"),
        "options": {
            "temperature": temperature,
            "num_predict": max_tokens,
            "num_gpu": 999,
        },
    }

    url = _ollama_url()
    async with _client(60.0) as client:
        resp = await client.post(f"{url}/api/chat", json=payload)
        resp.raise_for_status()
        data = resp.json()
        content: str = data["message"]["content"]
        eval_count = data.get("eval_count", 0)
        logger.info("analyze_image: %d content chars, %d eval tokens", len(content), eval_count)
        return content


#: Bounded in-process cache for validated embeddings. Keys store only SHA-256
#: digests (never raw text/PII), entries expire after ``EMBED_CACHE_TTL_SECONDS``,
#: and concurrent callers for an identical request coalesce onto one backend call.
EMBED_CACHE_MAX_ENTRIES = 512
EMBED_CACHE_TTL_SECONDS = 300.0
_EmbedCacheKey = tuple[str, str, str, str, str, str, str, bytes]


class _InflightEmbed:
    """Singleflight task plus active waiter count on one event loop."""

    __slots__ = ("task", "waiters")

    def __init__(self, task: asyncio.Task[tuple[float, ...]]) -> None:
        self.task = task
        self.waiters = 0


_embed_cache: OrderedDict[_EmbedCacheKey, tuple[float, tuple[float, ...]]] = OrderedDict()
_embed_cache_lock = threading.Lock()
_embed_inflight: dict[tuple[int, _EmbedCacheKey], _InflightEmbed] = {}
_embed_cache_transport: object = None


def reset_embedding_cache() -> None:
    """Clear the in-process embedding cache (for tests and isolated runs)."""
    global _embed_cache_transport
    with _embed_cache_lock:
        _embed_cache.clear()
        _embed_cache_transport = _transport


def _sync_embed_cache_transport() -> None:
    global _embed_cache_transport
    with _embed_cache_lock:
        if _transport is not _embed_cache_transport:
            _embed_cache.clear()
            _embed_cache_transport = _transport


def _embed_cache_key(text: str, model_name: str) -> _EmbedCacheKey:
    primary_url, primary_space, fallback_url, fallback_space = _embedding_settings()
    protocol = _embedding_protocol(primary_url)
    endpoint = primary_url if protocol in ("litellm", "openai") and primary_url else _ollama_url()
    profile = ""
    try:
        from robothor.engine.endpoints import inference_profile

        profile = inference_profile().value
    except Exception:
        profile = ""
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return (
        protocol,
        profile,
        endpoint,
        primary_space,
        fallback_url,
        fallback_space,
        model_name,
        digest,
    )


def _embed_cache_get(key: _EmbedCacheKey) -> tuple[float, ...] | None:
    with _embed_cache_lock:
        entry = _embed_cache.get(key)
        if entry is None:
            return None
        expires_at, vector = entry
        if time.monotonic() >= expires_at:
            _embed_cache.pop(key, None)
            return None
        _embed_cache.move_to_end(key)
        return vector


def _embed_cache_put(key: _EmbedCacheKey, vector: tuple[float, ...]) -> None:
    if EMBED_CACHE_MAX_ENTRIES <= 0 or EMBED_CACHE_TTL_SECONDS <= 0:
        return
    with _embed_cache_lock:
        _embed_cache[key] = (time.monotonic() + EMBED_CACHE_TTL_SECONDS, vector)
        _embed_cache.move_to_end(key)
        while len(_embed_cache) > EMBED_CACHE_MAX_ENTRIES:
            _embed_cache.popitem(last=False)


async def _fetch_validated_embedding(
    text: str,
    model_name: str,
    max_retries: int,
    cache_key: _EmbedCacheKey,
    transport: object,
) -> tuple[float, ...]:
    got = 0
    for shape_attempt in range(EMBED_SHAPE_ATTEMPTS):
        vector = await _embed_single_call(text, model_name, max_retries)
        problem = _vector_width_problem(vector)
        if problem is None:
            frozen = tuple(vector)
            if _transport is transport:
                _embed_cache_put(cache_key, frozen)
            return frozen
        got = problem
        if shape_attempt < EMBED_SHAPE_ATTEMPTS - 1:
            logger.warning(
                "Embedding model %s returned a %d-dimension vector, expected %d (retrying)",
                model_name,
                got,
                EMBEDDING_DIMENSIONS,
            )
            await asyncio.sleep(_embed_backoff_seconds(0))
    raise InvalidEmbeddingError(model_name, got)


async def get_embedding_async(
    text: str, model: str | None = None, max_retries: int = EMBED_MAX_ATTEMPTS
) -> list[float]:
    """Get embedding vector via Ollama (async version) with retry.

    Transport failures are retried with backoff up to ``max_retries``. A reply
    whose vector is empty or not ``EMBEDDING_DIMENSIONS`` wide is retried once,
    then raises :class:`InvalidEmbeddingError`. Validated vectors are cached
    in a bounded digest-keyed LRU+TTL cache and identical concurrent requests
    coalesce onto a single in-flight call.
    """
    _sync_embed_cache_transport()
    model_name = model or _embedding_model()
    cache_key = _embed_cache_key(text, model_name)
    cached = _embed_cache_get(cache_key)
    if cached is not None:
        return list(cached)

    loop = asyncio.get_running_loop()
    inflight_key = (id(loop), cache_key)
    entry = _embed_inflight.get(inflight_key)
    if entry is None or entry.task.done() or entry.waiters <= 0:
        current_transport = _transport
        task = loop.create_task(
            _fetch_validated_embedding(text, model_name, max_retries, cache_key, current_transport)
        )
        entry = _InflightEmbed(task)
        _embed_inflight[inflight_key] = entry

        def _cleanup(
            done_task: asyncio.Task[tuple[float, ...]],
            _entry: _InflightEmbed = entry,
        ) -> None:
            if _embed_inflight.get(inflight_key) is _entry:
                _embed_inflight.pop(inflight_key, None)
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_cleanup)

    entry.waiters += 1
    try:
        return list(await asyncio.shield(entry.task))
    except asyncio.CancelledError:
        if entry.waiters <= 1 and not entry.task.done():
            entry.task.cancel()
        raise
    finally:
        entry.waiters -= 1


async def _embed_single_call(text: str, model_name: str, max_retries: int) -> list[float]:
    """One embed request, retried across transport failures; the vector unchecked."""
    primary_url, primary_space, fallback_url, fallback_space = _embedding_settings()
    protocol = _embedding_protocol(primary_url)
    if protocol == "litellm":
        vectors = await _call_litellm_with_failover(
            primary_url,
            primary_space,
            fallback_url,
            fallback_space,
            model_name,
            text,
            timeout=30.0,
            max_retries=max_retries,
        )
        return vectors[0] if vectors else []
    if protocol == "openai" and primary_url:
        vectors = await _post_openai_with_failover(
            primary_url,
            primary_space,
            fallback_url,
            fallback_space,
            model_name,
            text,
            timeout=30.0,
            max_retries=max_retries,
        )
        return vectors[0] if vectors else []

    payload = {
        "model": model_name,
        "input": text,
        "keep_alive": _keep_alive_for("embedding"),
    }
    url = _ollama_url()
    last_error: Exception | None = None
    for attempt in range(max_retries):
        try:
            async with _client(30.0) as client:
                resp = await client.post(f"{url}/api/embed", json=payload)
                resp.raise_for_status()
                vectors = resp.json().get("embeddings") or []
                embedding: list[float] = vectors[0] if vectors else []
                return embedding
        except (httpx.HTTPStatusError, *_RETRYABLE_TRANSPORT_ERRORS) as e:
            if not _is_retryable_embed_error(e):
                raise
            last_error = e
            is_last = attempt == max_retries - 1
            if is_last:
                logger.warning(
                    "Embedding attempt %d/%d failed (giving up): %s",
                    attempt + 1,
                    max_retries,
                    e,
                )
            else:
                wait = _embed_backoff_seconds(attempt, e)
                logger.warning(
                    "Embedding attempt %d/%d failed: %s (retrying in %.1fs)",
                    attempt + 1,
                    max_retries,
                    e,
                    wait,
                )
                await asyncio.sleep(wait)
    raise last_error  # type: ignore[misc]


# Query-side instruction for retrieval embeddings. The Qwen3-Embedding model
# card (huggingface.co/Qwen/Qwen3-Embedding-0.6B) formats every QUERY as
# ``Instruct: {task}\nQuery:{query}`` and embeds documents with no instruction,
# noting that omitting it costs ~1-5% retrieval quality. Documents stay bare
# here, so vectors already stored never need re-embedding. Models not listed
# get the query as-is.
MEMORY_QUERY_TASK = (
    "Given a question or topic, retrieve stored memories (facts, notes and "
    "conversation excerpts) that answer or inform it"
)
_QUERY_FORMATS: tuple[tuple[str, str], ...] = (
    ("qwen3-embedding", "Instruct: {task}\nQuery:{query}"),
)


def format_embedding_query(query: str, model: str | None = None) -> str:
    """The text to embed for a retrieval QUERY with ``model`` (default: configured)."""
    name = (model or _embedding_model()).lower()
    for family, template in _QUERY_FORMATS:
        if family in name:
            return template.format(task=MEMORY_QUERY_TASK, query=query)
    return query


async def get_query_embedding_async(
    query: str, model: str | None = None, max_retries: int = EMBED_MAX_ATTEMPTS
) -> list[float]:
    """Embed a retrieval query, with the model's query instruction (documents: use
    ``get_embedding_async``)."""
    # Defaults are not forwarded, so a test double with a one-argument
    # signature standing in for get_embedding_async keeps working.
    kwargs: dict[str, Any] = {}
    if model is not None:
        kwargs["model"] = model
    if max_retries != EMBED_MAX_ATTEMPTS:
        kwargs["max_retries"] = max_retries
    return await get_embedding_async(format_embedding_query(query, model), **kwargs)


async def get_embeddings_batch_async(
    texts: list[str],
    model: str | None = None,
) -> list[list[float]]:
    """Get embedding vectors for multiple texts in one Ollama call.

    Ollama's /api/embed supports batch input via ``"input": [text1, text2, ...]``.
    Falls back to sequential single-text calls if the batch request fails.

    Args:
        texts: List of texts to embed.
        model: Override the default embedding model.

    Returns:
        List of embedding vectors (one per input text).

    Raises:
        InvalidEmbeddingError: a text's vector stayed empty or not
            ``EMBEDDING_DIMENSIONS`` wide after the batch was retried once and
            the text was then asked for alone.
    """
    if not texts:
        return []
    if len(texts) == 1:
        emb = await get_embedding_async(texts[0], model=model)
        return [emb]

    model_name = model or _embedding_model()
    for shape_attempt in range(EMBED_SHAPE_ATTEMPTS):
        embeddings = await _embed_batch_call(texts, model_name)
        if embeddings is None:
            break  # The batch call failed or miscounted — fall through to sequential
        problems = [p for p in map(_vector_width_problem, embeddings) if p is not None]
        if not problems:
            logger.info("batch embed: %d texts in one call", len(texts))
            return embeddings
        last = shape_attempt == EMBED_SHAPE_ATTEMPTS - 1
        logger.warning(
            "Batch embed: model %s returned %d unusable vector(s) (a %d-dimension one, "
            "expected %d) — %s",
            model_name,
            len(problems),
            problems[0],
            EMBEDDING_DIMENSIONS,
            "asking for each text alone" if last else "retrying",
        )
        if not last:
            await asyncio.sleep(_embed_backoff_seconds(0))

    # A batch that stays bad must not cost the good vectors in it: each text is
    # asked alone, so only a text whose own vector stays unusable raises.
    # Fallback: sequential single-text calls, each validated the same way
    results = []
    for text in texts:
        emb = await get_embedding_async(text, model=model_name)
        results.append(emb)
    return results


async def _embed_batch_call(texts: list[str], model_name: str) -> list[list[float]] | None:
    """One batch embed request, retried across transport failures.

    Returns the vectors unchecked, or ``None`` when the caller should fall back
    to one call per text (a wrong count, or a failure that outlasted retries).
    """
    primary_url, primary_space, fallback_url, fallback_space = _embedding_settings()
    protocol = _embedding_protocol(primary_url)
    if protocol == "litellm":
        try:
            litellm_vectors = await _call_litellm_with_failover(
                primary_url,
                primary_space,
                fallback_url,
                fallback_space,
                model_name,
                texts,
                timeout=180.0,
                max_retries=EMBED_MAX_ATTEMPTS,
            )
        except (VectorSpaceMismatchError, AirGapEmbeddingError):
            raise
        except Exception as e:
            if not _is_retryable_litellm_embed_error(e):
                raise
            logger.warning("LiteLLM batch embed failed (%s), falling back to sequential", e)
            return None
        if len(litellm_vectors) == len(texts):
            return litellm_vectors
        logger.warning(
            "LiteLLM batch embed returned %d embeddings for %d texts, falling back",
            len(litellm_vectors),
            len(texts),
        )
        return None

    if protocol == "openai" and primary_url:
        try:
            openai_vectors = await _post_openai_with_failover(
                primary_url,
                primary_space,
                fallback_url,
                fallback_space,
                model_name,
                texts,
                timeout=180.0,
                max_retries=EMBED_MAX_ATTEMPTS,
            )
        except (VectorSpaceMismatchError, AirGapEmbeddingError):
            raise
        except (httpx.HTTPStatusError, *_RETRYABLE_TRANSPORT_ERRORS) as e:
            if not _is_retryable_embed_error(e):
                raise
            logger.warning("OpenAI batch embed failed (%s), falling back to sequential", e)
            return None
        except Exception as e:
            logger.warning("OpenAI batch embed failed (%s), falling back to sequential", e)
            return None
        if len(openai_vectors) == len(texts):
            return openai_vectors
        logger.warning(
            "OpenAI batch embed returned %d embeddings for %d texts, falling back",
            len(openai_vectors),
            len(texts),
        )
        return None

    payload = {
        "model": model_name,
        "input": texts,
        "keep_alive": _keep_alive_for("embedding"),
    }
    url = _ollama_url()
    last_error: Exception | None = None
    for attempt in range(EMBED_MAX_ATTEMPTS):
        try:
            async with _client(180.0) as client:
                resp = await client.post(f"{url}/api/embed", json=payload)
                resp.raise_for_status()
                embeddings: list[list[float]] = resp.json()["embeddings"]
                if len(embeddings) == len(texts):
                    return embeddings
                logger.warning(
                    "batch embed returned %d embeddings for %d texts, falling back",
                    len(embeddings),
                    len(texts),
                )
                break  # Wrong count — fall through to sequential
        except (httpx.HTTPStatusError, *_RETRYABLE_TRANSPORT_ERRORS) as e:
            if not _is_retryable_embed_error(e):
                raise
            last_error = e
            is_last = attempt == EMBED_MAX_ATTEMPTS - 1
            if is_last:
                logger.warning(
                    "Batch embed attempt %d/%d failed (giving up): %s",
                    attempt + 1,
                    EMBED_MAX_ATTEMPTS,
                    e,
                )
            else:
                wait = _embed_backoff_seconds(attempt, e)
                logger.warning(
                    "Batch embed attempt %d/%d failed: %s (retrying in %.1fs)",
                    attempt + 1,
                    EMBED_MAX_ATTEMPTS,
                    e,
                    wait,
                )
                await asyncio.sleep(wait)
        except Exception as e:
            logger.warning("batch embed failed (%s), falling back to sequential", e)
            break
    else:
        logger.warning(
            "batch embed failed after %d attempts (%s), falling back to sequential",
            EMBED_MAX_ATTEMPTS,
            last_error,
        )
    return None


#: Substrings that mark a model as an embedder or a reranker rather than
#: something that can hold a conversation. The same exclusion
#: :func:`detect_generation_model` applies.
NON_GENERATION_MARKERS = ("embed", "rerank")


def _is_generation_model(name: str) -> bool:
    return not any(marker in name.lower() for marker in NON_GENERATION_MARKERS)


def _names_the_same_model(target: str, candidate: str) -> bool:
    """Is ``candidate`` the model ``target`` asks for, at any tag?

    A tag is a size, not a different model, so ``qwen3:32b`` answers a request
    for ``qwen3:8b``. A PREFIX is neither: the old test was
    ``candidate.startswith(target.split(":")[0])``, under which
    ``qwen3-embedding:0.6b`` satisfied ``qwen3:8b`` -- and the embedder is
    exactly what ``genus init`` pulls. An instance with no chat model at all
    reported the generation model present, the orchestrator answered /ready
    200, and every agent run failed.
    """
    return target == candidate or candidate.startswith(target.split(":")[0] + ":")


async def check_model_available(model: str | None = None) -> bool:
    """Whether Ollama is serving a GENERATION model matching ``model``.

    The orchestrator's readiness rests on this, so it is exact: an embedding
    or reranking model present is not a generation model present.
    """
    try:
        url = _ollama_url()
        async with _probe_client(5.0) as client:
            resp = await client.get(f"{url}/api/tags")
            resp.raise_for_status()
            models = [m["name"] for m in resp.json().get("models", [])]
            target = model or GENERATION_MODEL
            return any(
                _names_the_same_model(target, candidate)
                for candidate in models
                if _is_generation_model(candidate)
            )
    except Exception:
        return False


async def detect_generation_model() -> str | None:
    """Auto-detect the best available generation model from Ollama."""
    global GENERATION_MODEL
    try:
        url = _ollama_url()
        async with _probe_client(5.0) as client:
            resp = await client.get(f"{url}/api/tags")
            resp.raise_for_status()
            models = [m["name"] for m in resp.json().get("models", [])]

            for pref in GENERATION_MODEL_PREFERENCES:
                for m in models:
                    if pref in m or m.startswith(pref.split(":")[0] + ":"):
                        GENERATION_MODEL = m
                        found: str = m
                        return found

            for m in models:
                if "qwen3" in m.lower() and "embed" not in m.lower() and "rerank" not in m.lower():
                    GENERATION_MODEL = m
                    fallback: str = m
                    return fallback

            return None
    except Exception:
        return None


# Synchronous wrappers for CLI usage
def generate_sync(prompt: str, **kwargs: Any) -> str:
    """Synchronous wrapper around generate()."""
    return asyncio.run(generate(prompt, **kwargs))


def chat_sync(messages: list[dict[str, str]], **kwargs: Any) -> str:
    """Synchronous wrapper around chat()."""
    return asyncio.run(chat(messages, **kwargs))
