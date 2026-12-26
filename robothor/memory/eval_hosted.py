"""Model calls for the benchmark runner: local Ollama, or a hosted model.

A model named ``openai/<id>`` is hosted and goes through litellm, the engine's
own client (``robothor.engine.llm_client`` uses the same call and its helpers
decide what a reasoning model accepts). Everything else is a local Ollama
model. Nothing falls back: a hosted call that fails raises, so a run is never
labelled with one model and answered by another.

The key comes from the shared credential pool
(``robothor.engine.key_pool.api_key_for_model``: ``OPENAI_API_KEY``, then
``OPENAI_API_KEY_2`` …), as every other provider call takes it; a key the
provider rejects (out of credit, or a 401, by the engine's rules) is retired
there, so the next call rotates.
With no pooled key litellm resolves the environment itself. The endpoint
comes from ``OPENAI_API_BASE`` (or ``OPENAI_BASE_URL``) when set, since a key
can be bound to a regional endpoint. Neither appears in a log, a report or a
cache.

Prices are the provider's list prices in US dollars per million tokens, as
stated on 2026-11-26; check them before a run. A dry run multiplies them by
the estimated tokens; a real run multiplies them by the token counts the
provider reports for each call.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

HOSTED_PREFIX = "openai/"
#: Hosted calls in flight at once, whatever the run's concurrency.
MAX_IN_FLIGHT = 4
_MAX_ATTEMPTS = 8
_BACKOFF_BASE_S = 2.0
_BACKOFF_CAP_S = 60.0
#: Room a reasoning model needs beyond its answer: reasoning tokens count
#: against the completion ceiling, which is billed only for what is used.
REASONING_HEADROOM = 8192

#: USD per 1M tokens (input, output), by model id without the provider prefix.
PRICES_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "gpt-4o-2024-08-06": (2.50, 10.00),
    "gpt-4o": (2.50, 10.00),
    "gpt-5-mini": (0.25, 2.00),
}

_gate: asyncio.Semaphore | None = None
_gate_loop: asyncio.AbstractEventLoop | None = None


def is_hosted(model: str) -> bool:
    return model.startswith(HOSTED_PREFIX)


def bare(model: str) -> str:
    return model.removeprefix(HOSTED_PREFIX)


def price(model: str) -> tuple[float, float]:
    try:
        return PRICES_USD_PER_MTOK[bare(model)]
    except KeyError:
        raise ValueError(
            f"no price for {model!r}; known: {', '.join(sorted(PRICES_USD_PER_MTOK))}"
        ) from None


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = price(model)
    return input_tokens * pin / 1e6 + output_tokens * pout / 1e6


def is_reasoning(model: str) -> bool:
    """A hosted model that reasons (GPT-5 family, o-series), as the engine decides it."""
    if not is_hosted(model):
        return False
    try:
        from robothor.engine.llm_client import is_openai_reasoning_model

        return bool(is_openai_reasoning_model(model))
    except Exception:  # noqa: BLE001 - the engine's catalog may be unavailable
        name = bare(model)
        return name.startswith(("gpt-5", "o1", "o3", "o4"))


def _gate_for_loop() -> asyncio.Semaphore:
    global _gate, _gate_loop
    loop = asyncio.get_running_loop()
    if _gate is None or _gate_loop is not loop:
        _gate, _gate_loop = asyncio.Semaphore(MAX_IN_FLIGHT), loop
    return _gate


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _is_rate_limit(exc: Exception) -> bool:
    import litellm

    if isinstance(exc, litellm.exceptions.RateLimitError):
        return True
    status = getattr(exc, "status_code", None)
    return status in (429, 500, 502, 503, 504)


def _out_of_credit(exc: Exception) -> bool:
    from robothor.engine.llm_client import is_credit_exhausted

    return bool(is_credit_exhausted(exc))


def _retire_if_credential_failure(model: str, key: str, exc: Exception) -> bool:
    """Retire ``key`` when the provider rejected the credential; True if it did.

    The engine's own rules (``llm_client``): out of credit (a 402, or the
    provider's credit wording, which OpenAI sends as a 429) or an auth
    failure (401 only). A 403 is model-specific ("this key may not use this
    model") and keeps the key.
    """
    from robothor.engine.key_pool import Retirement, retire_for_model
    from robothor.engine.llm_client import (
        is_auth_failure,
        is_credit_exhausted,
        is_periodic_quota_exhausted,
    )

    if is_credit_exhausted(exc):
        reason = (
            Retirement.QUOTA_EXHAUSTED_PERIODIC
            if is_periodic_quota_exhausted(exc)
            else Retirement.CREDIT_EXHAUSTED
        )
    elif is_auth_failure(exc):
        reason = Retirement.AUTH_FAILED
    else:
        return False
    retire_for_model(model, key, reason)
    return True


@dataclass(frozen=True)
class EndpointConfig:
    """Reproducible OpenAI-compatible endpoint, pinned model, and sampling config.

    Credentials are referenced by environment variable name only (``api_key_env``)
    and never serialized into fingerprints, logs, caches, or reports.
    """

    model: str
    api_base: str | None = None
    api_key_env: str | None = None
    temperature: float | None = 0.0
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None
    presence_penalty: float | None = None
    repetition_penalty: float | None = None
    seed: int | None = None
    reasoning_effort: str | None = None
    max_tokens: int | None = None
    extra_body: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.api_base is None:
            return
        parsed = urlsplit(self.api_base)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("api_base must be an endpoint URL without embedded credentials")

    def to_fingerprint(self) -> dict[str, Any]:
        """Credential-free dict safe for cache keys, progress headers, and reports."""
        fp: dict[str, Any] = {
            # Earlier runs could route the judge elsewhere and override sampling.
            "transport_version": 2,
            "model": self.model,
            "temperature": None if is_reasoning(self.model) else self.temperature,
            "top_p": self.top_p,
            "top_k": self.top_k,
            "min_p": self.min_p,
            "presence_penalty": self.presence_penalty,
            "repetition_penalty": self.repetition_penalty,
            "seed": self.seed,
            "reasoning_effort": self.reasoning_effort,
            "max_tokens": self.max_tokens,
        }
        if self.api_base is not None:
            fp["api_base_sha256"] = hashlib.sha256(self.api_base.encode()).hexdigest()
        if self.extra_body:
            canonical = json.dumps(
                self.extra_body, sort_keys=True, separators=(",", ":"), default=str
            )
            fp["extra_body_sha256"] = hashlib.sha256(canonical.encode()).hexdigest()
        return {k: v for k, v in fp.items() if v is not None}


async def hosted_chat(
    messages: list[dict[str, str]],
    *,
    model: str,
    temperature: float | None = 0.0,
    max_tokens: int = 512,
    think: bool = False,
    api_base: str | None = None,
    api_key_env: str | None = None,
    top_p: float | None = None,
    top_k: int | None = None,
    min_p: float | None = None,
    presence_penalty: float | None = None,
    repetition_penalty: float | None = None,
    seed: int | None = None,
    reasoning_effort: str | None = None,
    extra_body: dict[str, Any] | None = None,
    **_ignored: Any,
) -> Any:
    """One hosted or OpenAI-compatible chat completion; returns ``eval_bench.ChatResult``.

    A reasoning model takes no sampling temperature and gets
    ``REASONING_HEADROOM`` on top of ``max_tokens`` (``think`` is a local
    switch and is ignored: a hosted model reasons as its provider runs it).
    Sampling parameters and ``reasoning_effort`` are forwarded cleanly for
    reproducible evaluation runs without ever logging credentials.
    """
    import litellm

    from robothor.memory.eval_bench import ChatResult

    kwargs: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if is_reasoning(model):
        kwargs["max_tokens"] = max_tokens + REASONING_HEADROOM
    elif temperature is not None:
        kwargs["temperature"] = temperature
    if top_p is not None:
        kwargs["top_p"] = top_p
    if presence_penalty is not None:
        kwargs["presence_penalty"] = presence_penalty
    if seed is not None:
        kwargs["seed"] = seed
    if reasoning_effort is not None:
        kwargs["reasoning_effort"] = reasoning_effort

    merged_extra: dict[str, Any] = dict(extra_body or {})
    if top_k is not None:
        merged_extra["top_k"] = top_k
    if min_p is not None:
        merged_extra["min_p"] = min_p
    if repetition_penalty is not None:
        merged_extra["repetition_penalty"] = repetition_penalty
    if merged_extra:
        kwargs["extra_body"] = merged_extra

    from robothor.engine.key_pool import api_key_for_model
    from robothor.settings.env import process_env_get

    base = (
        api_base
        or process_env_get("OPENAI_API_BASE", None)
        or process_env_get("OPENAI_BASE_URL", None)
    )
    if base:
        kwargs["api_base"] = base
    key: str | None
    if api_key_env is not None:
        key = process_env_get(api_key_env, None) if api_key_env.strip() else None
        if not key or not key.strip():
            raise ValueError("Configured benchmark credential is unavailable")
    elif api_base is not None:
        # An explicitly supplied base has no authority to receive a provider
        # pool key or a credential resolved from the ambient SDK environment.
        key = "anonymous"
    else:
        key = api_key_for_model(model)
    if key is not None:
        kwargs["api_key"] = key
    gate = _gate_for_loop()
    attempt = 0
    while True:
        try:
            async with gate:
                response = await litellm.acompletion(**kwargs)
            break
        except Exception as exc:
            attempt += 1
            # A spent or rejected key is retired and raised at once: waiting
            # does not refill an account, and the next call rotates. With no
            # pooled key left (litellm read the environment), a spent account
            # still raises at once.
            if (
                key is not None
                and api_key_env is None
                and api_base is None
                and _retire_if_credential_failure(model, key, exc)
            ):
                raise
            if _out_of_credit(exc):
                raise
            if attempt >= _MAX_ATTEMPTS or not _is_rate_limit(exc):
                raise
            await _sleep(min(_BACKOFF_CAP_S, _BACKOFF_BASE_S * 2 ** (attempt - 1)))
    choice = response.choices[0]
    text = str(getattr(choice.message, "content", "") or "")
    usage = getattr(response, "usage", None)
    tin = int(getattr(usage, "prompt_tokens", 0) or 0)
    tout = int(getattr(usage, "completion_tokens", 0) or 0)
    try:
        spend: float | None = cost_usd(model, tin, tout)
    except ValueError:
        spend = None
    return ChatResult(text, tin, tout, spend, str(getattr(response, "model", "") or ""))


def make_endpoint_chat(config: EndpointConfig) -> Callable[..., Awaitable[Any]]:
    """Build a chat callable pinned to an :class:`EndpointConfig`."""

    async def _call(
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int = 512,
        think: bool = False,
        **extra: Any,
    ) -> Any:
        if model is not None and model != config.model:
            raise ValueError("benchmark model differs from the pinned endpoint")
        return await hosted_chat(
            messages,
            model=config.model,
            temperature=config.temperature,
            max_tokens=config.max_tokens if config.max_tokens is not None else max_tokens,
            think=think,
            api_base=config.api_base,
            api_key_env=config.api_key_env,
            top_p=config.top_p,
            top_k=config.top_k,
            min_p=config.min_p,
            presence_penalty=config.presence_penalty,
            repetition_penalty=config.repetition_penalty,
            seed=config.seed,
            reasoning_effort=config.reasoning_effort,
            extra_body=config.extra_body or None,
            **extra,
        )

    return _call


def chat_for(model: str) -> Callable[..., Awaitable[Any]]:
    """The call for ``model``: hosted for ``openai/…``, local Ollama otherwise."""
    if is_hosted(model):
        return hosted_chat
    from robothor.llm import ollama

    return ollama.chat
