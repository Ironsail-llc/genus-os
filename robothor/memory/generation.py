"""Memory generation dispatch — local Ollama by default, optional remote provider.

Every LLM *generation* call the memory system makes (fact extraction, episode
summaries, insight discovery, conflict classification, intent inference,
preference distillation, consolidation) goes through this seam. Embeddings and
reranking stay on local Ollama — they are cheap and fast; generation is the
expensive part that saturates the local GPU (~60s per memory write) and can be
offloaded to a remote provider.

Configuration (read at call time, not import time):

- ``ROBOTHOR_MEMORY_GENERATION_PROVIDER``: ``ollama`` (default — behavior
  unchanged), ``openrouter``, ``litellm``, or ``openai_compat``.
- ``ROBOTHOR_MEMORY_GENERATION_BASE_URL``: custom OpenAI-compatible base URL
  (e.g. ``http://127.0.0.1:8000/v1`` for local vLLM/SGLang/llama-server or
  ``https://tokens.example.com/v1`` for a self-hosted cloud GPU gateway).
  When set with ``ROBOTHOR_MEMORY_GENERATION_PROVIDER`` unset or
  ``openai_compat``, requests dispatch to ``{base_url}/chat/completions``.
- ``ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV``: optional environment variable
  name holding the Bearer credential for the custom OpenAI-compatible
  endpoint, resolved through the shared ``KeyPool`` (empty means an
  unauthenticated local loopback server).
- ``ROBOTHOR_MEMORY_GENERATION_REMOTE_MODEL``: remote model id, default
  ``openrouter/xiaomi/mimo-v2.5`` for ``openrouter`` (the litellm-style
  ``openrouter/`` prefix is accepted and stripped for the raw API call) or
  ``ROBOTHOR_GENERATION_MODEL`` for ``openai_compat``.
- ``OPENROUTER_API_KEY``: required when the provider is ``openrouter``.

- ``ROBOTHOR_MEMORY_GENERATION_MIN_INTERVAL_S``: minimum interval between
  remote calls (default 1.5s, ``0`` disables) — smooths nightly batches
  under provider rate limits.

Failure policy (audit lesson: silent fallbacks hide primary-model death):

- 429/500/502/503/504 → retry up to ``REMOTE_RATE_LIMIT_MAX_ATTEMPTS`` attempts with
  jittered exponential backoff, honoring a finite ``Retry-After`` (each
  sleep capped at 20s, total sleep budget 45s — memory writes tolerate
  latency; incident 2026-08-19: a nightly batch abandoned remote in 20s
  because every 429 fell back after a single attempt).
- Timeouts / network errors → one retry, then fallback.
- Any other error (4xx, or a 5xx outside the retryable set) → fail fast.
- Remote abandoned → fall back to local Ollama, log a WARNING containing
  ``MEMORY_GENERATION_REMOTE_FALLBACK`` and increment
  ``remote_fallback_count``. Never silent, and never before retries are
  exhausted.
- Provider is ``openrouter`` but ``OPENROUTER_API_KEY`` is unset → log an
  ERROR containing ``MEMORY_GENERATION_REMOTE_MISCONFIGURED`` once per
  process and use local.
- An answer longer than the caller's own budget (the ``think=False`` margin
  spent on content rather than reasoning) → log a WARNING containing
  ``MEMORY_GENERATION_ANSWER_OVER_BUDGET`` and hand the answer on whole. It
  is never sliced: a body cut mid-answer is not an answer, which is the same
  reason ``finish_reason=length`` is refused rather than parsed.

Alerting (incident 2026-08-21: fact extraction failed continuously for days
behind ~729 HTTP-429 + ~93 HTTP-503 events, and every signal was a log line
nobody read):

- Fallback streak past ``FALLBACK_STREAK_THRESHOLD`` → one **warning**
  alert (digest, not a page): remote is down, the load is back on the GPU.
- Local leg fails too → one **critical** alert: no generation path is left,
  so memory writes are being dropped. Callers swallow this exception
  (``extract_facts`` logs "failed after N attempts" and returns ``[]``), so
  this seam is the last place that can still tell the operator.

Both alerts are latched (``ALERT_RELATCH_SECONDS``) and released by a
success on the corresponding leg, so a storm produces one alert, not
thousands.

Parity notes: memory prompts were written for local qwen3 via Ollama, which
returns reasoning in a separate ``thinking`` field and enforces JSON schemas
via the ``format`` parameter. The remote path maps ``format`` to an
OpenAI-style ``response_format`` json_schema and strips any inline
``<think>…</think>`` blocks, so callers see identical behavior.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import math
import random
import re
import time
from typing import TYPE_CHECKING, Any

import httpx

from robothor.llm import ollama

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

# ── Credential pool (shared with the engine) ────────────────────────
#
# 2026-08-27: this module read os.environ['OPENROUTER_API_KEY'] directly, so
# it could not see a spare key even once one existed, and it kept dialling a
# credential the engine's pool had already retired. It was the single
# highest-volume consumer of the dead key (more remote fallbacks than any
# other caller).
# Sharing KeyPool means it rotates, and it inherits the engine's retirement
# classification -- notably that a weekly cap is not retried every 15 min.

_REMOTE_KEY_VAR = "OPENROUTER_API_KEY"


def _reset_key_pool() -> None:
    """Drop the cached pool. For tests and for a secrets reload."""
    from robothor.engine.key_pool import reset_shared_pools

    reset_shared_pools()


def _key_pool(var: str = _REMOTE_KEY_VAR) -> Any:
    """The process-wide pool for ``var``, or None if unconfigured.

    Deliberately the SAME object the engine dispatches through. A private
    pool here meant a key the engine had retired was still live to memory
    generation, which was the highest-volume consumer of the dead credential
    on 2026-08-27.
    """
    from robothor.engine.key_pool import shared_pool

    return shared_pool(var)


def _remote_api_key(var: str = _REMOTE_KEY_VAR) -> str | None:
    """The highest-priority credential still in rotation for ``var``."""
    pool = _key_pool(var)
    if pool is None:
        return None
    key = pool.current()
    return str(key) if key is not None else None


def _retire_remote_key(
    key: str,
    *,
    status: int | None = None,
    detail: str = "",
    var: str = _REMOTE_KEY_VAR,
) -> None:
    """Take a credential out of rotation, classified the way the engine does."""
    from robothor.engine.key_pool import Retirement

    pool = _key_pool(var)
    if pool is None:
        return
    lowered = (detail or "").lower()
    if any(m in lowered for m in ("weekly limit", "daily limit", "monthly limit")):
        reason = Retirement.QUOTA_EXHAUSTED_PERIODIC
    elif status == 401:
        reason = Retirement.AUTH_FAILED
    else:
        reason = Retirement.CREDIT_EXHAUSTED
    pool.retire(key, reason)


PROVIDER_ENV = "ROBOTHOR_MEMORY_GENERATION_PROVIDER"
REMOTE_MODEL_ENV = "ROBOTHOR_MEMORY_GENERATION_REMOTE_MODEL"
BASE_URL_ENV = "ROBOTHOR_MEMORY_GENERATION_BASE_URL"
API_KEY_ENV = "ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV"
MIN_INTERVAL_ENV = "ROBOTHOR_MEMORY_GENERATION_MIN_INTERVAL_S"
REASONING_EFFORT_ENV = "ROBOTHOR_MEMORY_GENERATION_REASONING_EFFORT"
DEFAULT_REMOTE_MODEL = "openrouter/xiaomi/mimo-v2.5"
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"
REMOTE_TIMEOUT_S = 60.0

# Retry budget for provider back-pressure (429) and brief unavailability
# (503). Memory writes tolerate latency, so waiting beats abandoning remote:
# 3 attempts of base=2s * factor=3 (+/-25% jitter) sleep ~8s typical; a
# Retry-After header may push each sleep to the 20s cap, bounded overall by
# the 45s total budget. Other 4xx are deterministic → fail fast; timeouts
# and network errors get exactly one retry.
REMOTE_RATE_LIMIT_MAX_ATTEMPTS = 3
REMOTE_TRANSPORT_MAX_ATTEMPTS = 2
REMOTE_BACKOFF_BASE_SECONDS = 2.0
REMOTE_BACKOFF_FACTOR = 3.0
REMOTE_BACKOFF_CAP_SECONDS = 20.0
REMOTE_BACKOFF_BUDGET_SECONDS = 45.0
REMOTE_BACKOFF_JITTER_FRACTION = 0.25

# Minimum interval between remote calls (seconds). Nightly memory batches
# fire dozens of back-to-back generations; pacing them keeps the batch under
# provider rate limits instead of triggering a 429 storm.
DEFAULT_MIN_INTERVAL_S = 1.5

_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

# Same transport-failure taxonomy as robothor.llm.ollama: timeouts,
# connect/read/write resets, and the server hanging up mid-response.
# LocalProtocolError/UnsupportedProtocol are client-side bugs — not retried.
_RETRYABLE_TRANSPORT_ERRORS = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)

# Remote reasoning tokens count against max_tokens (unlike local Ollama, which
# budgets the separate ``thinking`` channel on top of num_predict — see
# ollama.chat's thinking_overhead). Mirror that allowance, or small-budget
# callers (judge_importance passes max_tokens=64) get their entire completion
# budget consumed by reasoning and an empty content back (live-confirmed on
# xiaomi/mimo-v2.5: finish_reason=length, content="").
REMOTE_THINKING_OVERHEAD = 8192

# ``think=False`` asks the provider to turn reasoning off
# (``reasoning: {enabled: false}``) — but that is a request, not a guarantee,
# and a reasoning model that does not fully honour it still charges its
# reasoning to max_tokens. A think=False caller used to get zero margin, so
# judge_importance (64), preferences (150) and consolidation (256) landed
# their answers with nothing to spare: 27 of the 30 remote truncations over
# 2026-09-06..13 came back with 0-389 content chars and finish_reason=length
# at those ceilings. 512 tokens covers every observed case and costs nothing
# at this volume.
#
# The margin is bought on the WIRE, and it is not enforced on the answer: a
# model that emits no inline ``<think>`` block can spend it on content, so a
# reply may run up to max_tokens + REMOTE_NOTHINK_MARGIN. Slicing it back
# would contradict this module's own rule — a body cut mid-answer is not an
# answer, which is exactly why finish_reason=length is refused instead of
# parsed — so an over-budget reply is logged (ANSWER_OVER_BUDGET_MARKER) and
# handed to the caller whole. Live exposure is one caller:
# lifecycle._consolidate_group (256, free text, stored verbatim); the others
# parse a float or a json schema, or truncate on their own.
REMOTE_NOTHINK_MARGIN = 512

# Chars per token, for the over-budget check only. Deliberately coarse: this
# decides whether to log a line, never whether to keep an answer.
CHARS_PER_TOKEN = 4

# Distinctive log markers — grep targets for alerting.
FALLBACK_MARKER = "MEMORY_GENERATION_REMOTE_FALLBACK"
MISSING_KEY_MARKER = "MEMORY_GENERATION_REMOTE_MISCONFIGURED"
ANSWER_OVER_BUDGET_MARKER = "MEMORY_GENERATION_ANSWER_OVER_BUDGET"

# Module counter: number of remote-generation calls that fell back to local.
remote_fallback_count: int = 0

# Lightweight served-model diagnostics: tracks actual ``data.get("model")``
# returned by remote endpoints (or ``ollama:<model>`` on local execution) so
# callers and benchmarks can distinguish served remote responses from fallback.
last_served_model: str | None = None
served_model_counts: dict[str, int] = {}


def _record_served_model(model_name: str | None) -> None:
    """Record the model identifier that actually served a completed call."""
    global last_served_model
    cleaned = str(model_name or "").strip()
    if not cleaned:
        return
    last_served_model = cleaned
    served_model_counts[cleaned] = served_model_counts.get(cleaned, 0) + 1


def get_last_served_model() -> str | None:
    """Return the most recently recorded served model identifier, if any."""
    return last_served_model


def get_served_model_counts() -> dict[str, int]:
    """Return a snapshot of per-served-model completion counts."""
    return dict(served_model_counts)


def reset_generation_diagnostics() -> None:
    """Clear served-model diagnostic counters (for tests and isolated runs)."""
    global last_served_model
    last_served_model = None
    served_model_counts.clear()
    _warned_invalid_reasoning_efforts.clear()


#: Accepted values for ``ROBOTHOR_MEMORY_GENERATION_REASONING_EFFORT``.
VALID_REASONING_EFFORTS: frozenset[str] = frozenset({"none", "minimal", "low", "medium", "high"})
_warned_invalid_reasoning_efforts: set[str] = set()


# Consecutive remote→local fallbacks (reset on any remote success). A
# sustained streak means the GPU offload the remote path exists for is
# defeated — escalate to ERROR with a grep-able marker so the operator
# looks at the remote provider instead of the symptom (GPU load).
FALLBACK_STREAK_THRESHOLD = 5
FALLBACK_STREAK_MARKER = "MEMORY_GENERATION_REMOTE_FALLBACK_STREAK"
_consecutive_fallbacks: int = 0

# ── Alert latches ───────────────────────────────────────────────────────
#
# A degraded provider produces hundreds of events an hour, so each alert
# condition fires at most once per ``ALERT_RELATCH_SECONDS`` and re-arms
# immediately on the matching recovery (remote success releases the streak
# latch; any successful generation releases the down latch). In-process
# state, like robothor.engine.detectors._dedup: a restart clears it, which
# is fine — an ongoing condition re-fires on the next call.
ALERT_RELATCH_SECONDS = 3600.0
FALLBACK_STREAK_ALERT_KEY = "memory_generation_fallback_streak"
GENERATION_DOWN_ALERT_KEY = "memory_generation_down"
_alert_latched_at: dict[str, float] = {}

# Alert bodies quote the provoking error; keep them readable in a page.
_ALERT_ERROR_CHARS = 200

# Log the missing-key ERROR once per process, not once per memory write.
_missing_key_logged: bool = False

# Inter-call pacing state. The engine runs a single event loop, so a
# monotonic timestamp guarded by one asyncio.Lock is sufficient. The lock is
# created lazily: asyncio primitives bind to the running loop on first use,
# and import time has no loop.
_pacing_lock: asyncio.Lock | None = None
_last_remote_call_at: float = 0.0

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def strip_think_blocks(text: str) -> str:
    """Remove reasoning ``<think>…</think>`` blocks from remote model output.

    Local Ollama returns reasoning in a separate ``thinking`` field, so
    memory callers never see it. Remote reasoning models (e.g. mimo) may emit
    it inline; strip it so callers get the same clean content either way.
    Also handles an unmatched leading close tag (some chat templates strip
    the opening ``<think>``).
    """
    if "</think>" in text and "<think>" not in text.split("</think>", 1)[0]:
        text = text.split("</think>", 1)[1]
    return _THINK_BLOCK_RE.sub("", text).strip()


def _settings() -> Any | None:
    """Resolve Genus settings, degrading to None if config.yaml is malformed.

    Memory generation reads declared settings through :func:`get_settings` so
    ``genus config set`` / ``config.yaml`` and environment variables both work
    with standard precedence (env > config.yaml > default). Returning None on
    validation failure lets memory generation degrade to safe defaults rather
    than dropping every write over an unrelated bad setting.
    """
    try:
        from robothor.settings import get_settings

        return get_settings()
    except Exception:  # noqa: BLE001 - memory generation degrades safely on bad config
        return None


def _base_url() -> str:
    settings = _settings()
    if settings is None:
        return ""
    return str(settings.providers.memory_generation_base_url or "").strip()


def _api_key_env() -> str:
    settings = _settings()
    if settings is None:
        return ""
    return str(settings.providers.memory_generation_api_key_env or "").strip()


def _validate_reasoning_effort(raw: str | None) -> str | None:
    """Normalize and validate ``reasoning_effort``, warning once on typos."""
    cleaned = str(raw or "").strip().lower()
    if not cleaned:
        return None
    if cleaned not in VALID_REASONING_EFFORTS:
        if cleaned not in _warned_invalid_reasoning_efforts:
            _warned_invalid_reasoning_efforts.add(cleaned)
            logger.warning(
                "Ignoring invalid reasoning_effort %r; allowed values: %s",
                cleaned,
                ", ".join(sorted(VALID_REASONING_EFFORTS)),
            )
        return None
    return cleaned


def _configured_reasoning_effort() -> str | None:
    settings = _settings()
    if settings is None:
        return None
    return _validate_reasoning_effort(settings.providers.memory_generation_reasoning_effort)


def _resolve_reasoning_effort(reasoning_effort: str | None) -> str | None:
    """Resolve effective reasoning_effort: explicit call override > setting."""
    if reasoning_effort is not None:
        return _validate_reasoning_effort(reasoning_effort)
    return _configured_reasoning_effort()


def _chat_completions_url(base_url: str) -> str:
    """Normalize an OpenAI-compatible base URL to its ``/chat/completions`` URL."""
    stripped = base_url.strip().rstrip("/")
    if stripped.endswith("/chat/completions"):
        return stripped
    return f"{stripped}/chat/completions"


def _provider() -> str:
    settings = _settings()
    if settings is None:
        return "ollama"
    providers = settings.providers
    if "memory_generation_provider" in providers.model_fields_set:
        raw = str(providers.memory_generation_provider or "").strip().lower()
        if raw:
            return raw
    if str(providers.memory_generation_base_url or "").strip():
        return "openai_compat"
    return str(providers.memory_generation_provider or "ollama").strip().lower() or "ollama"


def _raw_remote_model() -> str:
    settings = _settings()
    if settings is None:
        return ""
    return str(settings.providers.memory_generation_remote_model or "").strip()


def _remote_model() -> str:
    """Remote model id for the raw OpenRouter API (litellm prefix stripped)."""
    model = _raw_remote_model() or DEFAULT_REMOTE_MODEL
    return model.removeprefix("openrouter/")


def _openai_compat_model() -> str:
    """Model id for the OpenAI-compatible endpoint.

    Resolution order: ``ROBOTHOR_MEMORY_GENERATION_REMOTE_MODEL`` >
    ``ROBOTHOR_GENERATION_MODEL`` > ``ollama.GENERATION_MODEL``.
    """
    remote = _raw_remote_model()
    if remote:
        return remote
    settings = _settings()
    if settings is not None and "generation_model" in settings.ollama.model_fields_set:
        gen_model = str(settings.ollama.generation_model or "").strip()
        if gen_model:
            return gen_model
    return ollama.GENERATION_MODEL


def _litellm_enabled() -> bool:
    """True when LiteLLM pooled completion is selected as the memory provider."""
    return _provider() == "litellm"


def _litellm_model() -> str:
    """Resolve LiteLLM model id: REMOTE_MODEL_ENV > fleet fast tier > default."""
    explicit = _raw_remote_model()
    if explicit:
        return explicit
    from robothor.engine.model_tiers import resolve_tier_model

    return resolve_tier_model("fast", fallback=DEFAULT_REMOTE_MODEL)


def _active_remote_model() -> str:
    """Active remote model name for fallback warnings and alerts."""
    if _provider() == "openai_compat":
        return _openai_compat_model()
    return _litellm_model() if _litellm_enabled() else _remote_model()


def _openai_compat_enabled() -> bool:
    """True when the OpenAI-compatible endpoint is selected and configured."""
    global _missing_key_logged
    if _provider() != "openai_compat":
        return False
    if not _base_url():
        if not _missing_key_logged:
            logger.error(
                "%s: %s=openai_compat but %s is not set — "
                "memory generation will use local ollama (logged once)",
                MISSING_KEY_MARKER,
                PROVIDER_ENV,
                BASE_URL_ENV,
            )
            _missing_key_logged = True
        return False
    key_var = _api_key_env()
    if key_var and _key_pool(key_var) is None:
        if not _missing_key_logged:
            logger.error(
                "%s: %s=openai_compat has a configured credential variable that is not set — "
                "check ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV; "
                "memory generation will use local ollama (logged once)",
                MISSING_KEY_MARKER,
                PROVIDER_ENV,
            )
            _missing_key_logged = True
        return False
    return True


def _remote_enabled() -> bool:
    """True when the remote provider is selected and usable."""
    global _missing_key_logged
    if _provider() != "openrouter":
        return False
    # Through the accessor, so a key the operator handed the assistant (and
    # which therefore lives in the vault) counts as configured. Reading the
    # process environment here meant memory generation silently fell back to
    # local ollama on an instance whose only key was a vault row.
    from robothor.secrets import get_secret

    if not get_secret("OPENROUTER_API_KEY"):
        if not _missing_key_logged:
            logger.error(
                "%s: %s=openrouter but OPENROUTER_API_KEY is not set — "
                "memory generation will use local ollama (logged once)",
                MISSING_KEY_MARKER,
                PROVIDER_ENV,
            )
            _missing_key_logged = True
        return False
    return True


def _min_interval_s() -> float:
    """Minimum seconds between remote calls; 0 disables pacing.

    Garbage, non-finite, or negative values fall back to the default —
    a typo must never disable pacing or wedge the loop.
    """
    settings = _settings()
    if settings is None:
        return DEFAULT_MIN_INTERVAL_S
    try:
        value = float(settings.providers.memory_generation_min_interval_s)
    except (TypeError, ValueError):
        return DEFAULT_MIN_INTERVAL_S
    if not math.isfinite(value) or value < 0:
        return DEFAULT_MIN_INTERVAL_S
    return value


def _get_pacing_lock() -> asyncio.Lock:
    global _pacing_lock
    if _pacing_lock is None:
        _pacing_lock = asyncio.Lock()
    return _pacing_lock


async def _pace_remote_call() -> None:
    """Space remote calls at least ``_min_interval_s()`` apart.

    Each caller reserves the next available slot under the lock, then sleeps
    outside it — concurrent callers queue up at interval spacing instead of
    bursting into the provider's rate limit.
    """
    interval = _min_interval_s()
    if interval <= 0:
        return
    global _last_remote_call_at
    async with _get_pacing_lock():
        now = time.monotonic()
        scheduled = max(now, _last_remote_call_at + interval)
        _last_remote_call_at = scheduled
    wait = scheduled - now
    if wait > 0:
        await asyncio.sleep(wait)


def _remote_backoff_seconds(attempt: int, error: Exception | None = None) -> float:
    """Jittered exponential backoff for remote retry ``attempt`` (0-indexed).

    Honors a Retry-After header on an HTTPStatusError when present, clamped
    to the per-sleep cap so a misbehaving server can't blow the retry
    budget. Mirrors robothor.llm.ollama._embed_backoff_seconds.
    """
    if isinstance(error, httpx.HTTPStatusError):
        retry_after = error.response.headers.get("Retry-After")
        if retry_after is not None:
            try:
                seconds: float | None = float(retry_after)
            except ValueError:
                seconds = None
            # Guard non-finite values ("nan"/"inf"): nan slips through
            # min/max clamps and would reach asyncio.sleep(nan).
            if seconds is not None and math.isfinite(seconds):
                return min(max(seconds, 0.0), REMOTE_BACKOFF_CAP_SECONDS)

    base = REMOTE_BACKOFF_BASE_SECONDS * (REMOTE_BACKOFF_FACTOR**attempt)
    capped = min(base, REMOTE_BACKOFF_CAP_SECONDS)
    jitter = capped * REMOTE_BACKOFF_JITTER_FRACTION
    return capped + random.uniform(-jitter, jitter)


def _record_fallback(error: Exception) -> None:
    global remote_fallback_count, _consecutive_fallbacks
    remote_fallback_count += 1
    _consecutive_fallbacks += 1
    logger.warning(
        "%s #%d: remote memory generation via %s failed (%s: %s) — falling back to local ollama",
        FALLBACK_MARKER,
        remote_fallback_count,
        _active_remote_model(),
        type(error).__name__,
        error,
    )
    if _consecutive_fallbacks % FALLBACK_STREAK_THRESHOLD == 0:
        logger.error(
            "%s: %d consecutive remote fallbacks — remote memory generation is"
            " effectively down and the load is back on the local GPU",
            FALLBACK_STREAK_MARKER,
            _consecutive_fallbacks,
        )


def _record_remote_success() -> None:
    global _consecutive_fallbacks
    _consecutive_fallbacks = 0
    _release_latch(FALLBACK_STREAK_ALERT_KEY)
    _release_latch(GENERATION_DOWN_ALERT_KEY)


def _latch(key: str) -> bool:
    """True when ``key`` may fire now; marks it latched until it re-arms."""
    now = time.monotonic()
    last = _alert_latched_at.get(key)
    if last is not None and now - last < ALERT_RELATCH_SECONDS:
        return False
    _alert_latched_at[key] = now
    return True


def _release_latch(key: str) -> None:
    """Re-arm ``key`` after the condition it describes has recovered."""
    _alert_latched_at.pop(key, None)


def _describe(error: Exception) -> str:
    return f"{type(error).__name__}: {str(error)[:_ALERT_ERROR_CHARS]}"


async def _fire_alert(
    key: str,
    level: str,
    title: str,
    body: str,
    metadata: dict[str, Any],
) -> None:
    """Raise a latched alert through the engine's alert path.

    ``robothor.engine.alerts`` is imported lazily inside the function: the
    engine imports the memory package, so a module-level import here would
    point the dependency both ways and close an import cycle.

    Alerting is strictly best-effort — a broken alert channel must never
    turn a degraded memory write into a raised exception.
    """
    if not _latch(key):
        return
    try:
        from robothor.engine.alerts import alert

        delivered = await alert(level, title, body, metadata=metadata)
        if not delivered:
            logger.warning("memory generation alert not delivered (%s): %s", level, title)
    except Exception as e:
        logger.warning("memory generation alert dispatch failed (%s): %s", title, e)


async def _note_fallback(error: Exception) -> None:
    """Record a remote→local fallback and alert once a streak is established.

    One fallback is business as usual — local absorbs it. A streak means the
    remote provider is effectively down: warning level, so it lands in the
    digest the briefing reads instead of paging at 3am for something that
    still produces memories, just slowly.
    """
    _record_fallback(error)
    if _consecutive_fallbacks < FALLBACK_STREAK_THRESHOLD:
        return
    remote_model = _active_remote_model()
    await _fire_alert(
        FALLBACK_STREAK_ALERT_KEY,
        "warning",
        "Memory generation: remote provider down",
        (
            f"{_consecutive_fallbacks} consecutive remote→local fallbacks.\n"
            f"remote: {remote_model} (provider={_provider()}) — {_describe(error)}\n"
            f"local: ollama {ollama.GENERATION_MODEL} is absorbing every memory write.\n"
            f"Check the provider's rate limits/quota and {REMOTE_MODEL_ENV}; "
            f"grep the journal for {FALLBACK_MARKER}."
        ),
        {
            "consecutive_fallbacks": _consecutive_fallbacks,
            "remote_fallback_count": remote_fallback_count,
            "remote_model": remote_model,
            "local_model": ollama.GENERATION_MODEL,
            "error_type": type(error).__name__,
        },
    )


async def _local_leg(
    call: Awaitable[str],
    remote_error: Exception | None,
    *,
    local_model: str | None = None,
) -> str:
    """Await the local Ollama leg, paging when it fails too.

    A remote failure alone is survivable — local absorbs it. When local
    fails as well there is no generation path left and the memory write is
    dropped: every caller swallows this exception, so the alert raised here
    is the only thing that reaches the operator.
    """
    try:
        result: str = await call
    except Exception as local_error:
        active_remote = _active_remote_model()
        remote_line = (
            f"remote: {active_remote} — {_describe(remote_error)}"
            if remote_error is not None
            else f"remote: not attempted (provider={_provider()})"
        )
        await _fire_alert(
            GENERATION_DOWN_ALERT_KEY,
            "critical",
            "Memory generation is down",
            (
                "Both memory generation legs failed — fact extraction, episode "
                "summaries and insight discovery are being dropped on the floor.\n"
                f"{remote_line}\n"
                f"local: ollama {ollama.GENERATION_MODEL} — {_describe(local_error)}\n"
                "Check the Ollama service and the remote provider; until one "
                "recovers nothing is being written to memory."
            ),
            {
                "remote_model": active_remote,
                "local_model": ollama.GENERATION_MODEL,
                "remote_error_type": (
                    type(remote_error).__name__ if remote_error is not None else None
                ),
                "local_error_type": type(local_error).__name__,
            },
        )
        raise
    _release_latch(GENERATION_DOWN_ALERT_KEY)
    _record_served_model(f"ollama:{local_model or ollama.GENERATION_MODEL}")
    return result


_STRICT_SCALAR_TYPES = frozenset({"string", "number", "integer", "boolean", "null"})
_UNSUPPORTED_STRICT_KEYWORDS = frozenset(
    {"anyOf", "oneOf", "allOf", "$ref", "$defs", "definitions"}
)


def _is_strict_schema(schema: Any) -> bool:
    """Return True only when every node is provably OpenAI strict-schema compatible."""
    if not isinstance(schema, dict):
        return False
    if _UNSUPPORTED_STRICT_KEYWORDS.intersection(schema.keys()):
        return False
    kind = schema.get("type")
    if isinstance(kind, list):
        return bool(kind) and all(isinstance(t, str) and t in _STRICT_SCALAR_TYPES for t in kind)
    if kind == "object":
        if schema.get("additionalProperties") is not False:
            return False
        props = schema.get("properties")
        req = schema.get("required")
        if not isinstance(props, dict) or not isinstance(req, list):
            return False
        if set(props.keys()) != set(req):
            return False
        return all(_is_strict_schema(sub) for sub in props.values())
    if kind == "array":
        items = schema.get("items")
        return isinstance(items, dict) and _is_strict_schema(items)
    return isinstance(kind, str) and kind in _STRICT_SCALAR_TYPES


def _build_response_format(
    format: Any | None,  # noqa: A002 — parity with ollama.chat
    *,
    wrap_non_object: bool,
    strict: bool,
) -> tuple[dict[str, Any] | None, bool]:
    """Build an OpenAI ``response_format`` dict and flag wrapped non-object roots."""
    if isinstance(format, dict):
        wrapped = False
        if wrap_non_object and format.get("type") != "object":
            wire_schema: dict[str, Any] = {
                "type": "object",
                "properties": {"items": format},
                "required": ["items"],
            }
            wrapped = True
        else:
            wire_schema = format
        return (
            {
                "type": "json_schema",
                "json_schema": {
                    "name": "memory_generation",
                    "strict": strict,
                    "schema": wire_schema,
                },
            },
            wrapped,
        )
    if format == "json":
        return {"type": "json_object"}, False
    return None, False


def _unwrap_array_envelope(text: str) -> str:
    """Unwrap ``{"items": ...}`` returned for a wrapped non-object JSON schema."""
    from robothor.engine.json_utils import parse_llm_json

    try:
        unwrapped = parse_llm_json(text, expect=dict)
        if isinstance(unwrapped, dict) and "items" in unwrapped:
            return json.dumps(unwrapped["items"])
    except Exception as exc:  # noqa: BLE001 — fall through with original content
        logger.debug("array envelope unwrap skipped: %s", exc)
    return text


async def _openai_compat_chat(
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int,
    format: Any | None,  # noqa: A002 — parity with ollama.chat
    think: bool = True,
    reasoning_effort: str | None = None,
) -> str:
    """One OpenAI-compatible chat-completions call (local server or self-hosted gateway)."""
    from robothor.engine.endpoints import local_profile_allows_url, service_class_headers_for_url

    base_url = _base_url()
    if not local_profile_allows_url(base_url):
        raise RuntimeError(
            "Refusing non-local memory generation endpoint under ROBOTHOR_INFERENCE_PROFILE=local"
        )
    model = _openai_compat_model()
    effort = _resolve_reasoning_effort(reasoning_effort)
    use_thinking_budget = think or (effort is not None)
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens
        + (REMOTE_THINKING_OVERHEAD if use_thinking_budget else REMOTE_NOTHINK_MARGIN),
    }
    if effort is not None:
        payload["reasoning_effort"] = effort
    elif not think:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    strict_schema = (
        isinstance(format, dict) and format.get("type") == "object" and _is_strict_schema(format)
    )
    response_format, wrapped_array = _build_response_format(
        format, wrap_non_object=True, strict=strict_schema
    )
    if response_format is not None:
        payload["response_format"] = response_format

    headers: dict[str, str] = {"Content-Type": "application/json"}
    key_var = _api_key_env()
    api_key: str | None = None
    if key_var:
        api_key = _remote_api_key(key_var)
        if api_key is None:
            raise RuntimeError(
                f"no {key_var} credential is in rotation — every configured "
                f"key is retired or none is set"
            )
        headers["Authorization"] = f"Bearer {api_key}"

    url = _chat_completions_url(_base_url())
    headers.update(service_class_headers_for_url(url))
    async with httpx.AsyncClient(timeout=REMOTE_TIMEOUT_S) as client:
        resp = await client.post(url, json=payload, headers=headers)
        if api_key is not None and resp.status_code in (401, 402, 403):
            from robothor.engine.key_pool import provider_for_var

            # Never retire an engine-shared provider credential (e.g. OPENAI_API_KEY)
            # on a custom gateway auth failure — only dedicated gateway vars rotate here.
            if provider_for_var(key_var) is None:
                body = ""
                with contextlib.suppress(Exception):
                    body = resp.text[:500]
                _retire_remote_key(api_key, status=resp.status_code, detail=body, var=key_var)
        resp.raise_for_status()
        data = resp.json()

    text = content_from_response(data, model=model, max_tokens=max_tokens)
    _record_served_model(str(data.get("model") or model))
    if wrapped_array:
        return _unwrap_array_envelope(text)
    return text


async def _openrouter_chat(
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int,
    format: Any | None,  # noqa: A002 — parity with ollama.chat
    think: bool = True,
) -> str:
    """One OpenRouter chat-completions call, normalized to Ollama semantics.

    ``think`` parity: local Ollama gives thinking its own token budget and
    keeps it out of the caller's view. Remotely, reasoning tokens share
    ``max_tokens`` with the answer, so ``think=True`` adds the same overhead
    ollama.chat adds; ``think=False`` disables reasoning outright via
    OpenRouter's ``reasoning`` config (models without reasoning control
    ignore it; a hard 4xx falls back to local like any other remote error)
    and adds the smaller REMOTE_NOTHINK_MARGIN, because a model that ignores
    the flag must not be able to spend a small caller's entire budget on
    reasoning. Either way the caller's own ``max_tokens`` is what the answer
    is measured against — the margin is reasoning room, not a bigger answer.
    """
    from robothor.engine.endpoints import local_profile_allows_url

    if not local_profile_allows_url(OPENROUTER_API_URL):
        raise RuntimeError(
            "Refusing remote OpenRouter memory generation under ROBOTHOR_INFERENCE_PROFILE=local"
        )
    payload: dict[str, Any] = {
        "model": _remote_model(),
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens + (REMOTE_THINKING_OVERHEAD if think else REMOTE_NOTHINK_MARGIN),
    }
    if not think:
        payload["reasoning"] = {"enabled": False}
    if isinstance(format, dict):
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "memory_generation",
                "strict": True,
                "schema": format,
            },
        }
    elif format == "json":
        payload["response_format"] = {"type": "json_object"}

    api_key = _remote_api_key()
    if api_key is None:
        raise RuntimeError(
            f"no {_REMOTE_KEY_VAR} credential is in rotation — every configured "
            f"key is retired or none is set"
        )
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=REMOTE_TIMEOUT_S) as client:
        resp = await client.post(OPENROUTER_API_URL, json=payload, headers=headers)
        if resp.status_code in (401, 402, 403, 429):
            # Retire before raising, so the next call rotates instead of
            # dialling the same dead credential again.
            body = ""
            with contextlib.suppress(Exception):
                body = resp.text[:500]
            if resp.status_code != 429:
                _retire_remote_key(api_key, status=resp.status_code, detail=body)
        resp.raise_for_status()
        data = resp.json()

    # The caller's own budget, not the inflated one we asked the remote for:
    # that is the number whoever reads the truncation warning has to change.
    text = content_from_response(data, model=payload["model"], max_tokens=max_tokens)
    _record_served_model(str(data.get("model") or payload["model"]))
    return text


#: Token budget for one fact extraction. Was a bare 1024 at facts.py:268, which
#: truncated 59% of production extractions (72 of 122 over 7 days parsed zero
#: facts). The two populations barely overlap: zero-fact responses ran
#: 2654-3863 chars against a ~3.5-4k ceiling, while successful ones ran
#: 491-3394. The failures were not short conversations — they were cut off
#: mid-JSON. Same shape as the starved benchmark judge in #335.
EXTRACTION_MAX_TOKENS = 4096

#: Same failure at a smaller ceiling: insight discovery ran at 512 and its parse
#: errors cluster at char ~1480-1590 ("Unterminated string", "Expecting ','"),
#: which is a JSON object cut in half rather than a bad answer.
INSIGHT_MAX_TOKENS = 2048


def _memory_caller() -> str:
    """``module.function`` of the memory caller that asked for this generation.

    Every memory caller passes its own budget (judge_importance 64,
    preferences 150, consolidation 256, extraction 4096), so a truncation is
    only actionable if the reader knows which one ran out. Walked from the
    stack rather than threaded through ten call sites, and only off the happy
    path, so a successful generation pays nothing for it.

    The walk **stops** at the event loop rather than climbing through it.
    When the generation was re-tasked — ``asyncio.wait_for`` does exactly
    that on Python 3.11, and judge_importance is the caller that uses it —
    everything above that frame belongs to the loop, and naming whatever
    called ``asyncio.run`` would be a confident wrong answer. That is the
    failure mode this label exists to end, so it degrades to "a caller"
    instead.
    """
    frame = inspect.currentframe()
    try:
        while frame is not None:
            module = frame.f_globals.get("__name__", "")
            if module.startswith("asyncio"):
                break  # re-tasked: the chain above here is the event loop
            # A frame with no module name (exec'd/synthesised) would render
            # as a bare ".<func>"; skip it rather than name half of it.
            if module and module != __name__ and not module.startswith("contextlib"):
                return f"{module.rsplit('.', 1)[-1]}.{frame.f_code.co_name}"
            frame = frame.f_back
    finally:
        del frame
    return "a caller"


def content_from_response(data: dict[str, Any], *, model: str, max_tokens: int) -> str:
    """Text from a chat completion, refusing anything that was cut short.

    A ``finish_reason`` of ``length`` means the model ran out of budget partway
    through. The body that comes back is long and unparseable, and treating it
    as an answer is how "the conversation contained no facts" got recorded 72
    times in a week. Raise instead, so the retry path sees a failure.

    ``max_tokens`` is the *calling* generation's budget. It used to be reported
    as ``EXTRACTION_MAX_TOKENS`` whatever had failed, so a judge_importance
    call that died at its own 64-token ceiling told the operator to raise a
    4096 budget in facts.py — one wrong constant sending every investigation
    to the wrong file.
    """
    choice = (data.get("choices") or [{}])[0]
    content = strip_think_blocks((choice.get("message") or {}).get("content") or "")
    finish_reason = choice.get("finish_reason")

    if finish_reason == "length":
        raise RuntimeError(
            f"truncated response from remote model {model}: finish_reason=length "
            f"after {len(content)} chars — {_memory_caller()} asked for "
            f"max_tokens={max_tokens}; raise that caller's budget"
        )
    if not content:
        raise RuntimeError(f"empty content from remote model {model}")

    # The think=False margin is reasoning room bought on the wire; nothing
    # stops a model that emits no <think> block from spending it on the
    # answer instead. Cutting the answer back here would be this module's own
    # cardinal sin (a truncated body handed on as a result), so say it out
    # loud and pass the whole thing through. Silence would make the margin
    # look like an invariant it is not.
    if len(content) > max_tokens * CHARS_PER_TOKEN:
        logger.warning(
            "%s: %s asked for max_tokens=%d and %s returned %d content chars "
            "(~%d tokens) — the answer is passed through whole, not truncated",
            ANSWER_OVER_BUDGET_MARKER,
            _memory_caller(),
            max_tokens,
            model,
            len(content),
            len(content) // CHARS_PER_TOKEN,
        )

    logger.info("remote memory generation: %d content chars via %s", len(content), model)
    return content


async def _retry_http_chat(call: Callable[[], Awaitable[str]]) -> str:
    """Run an HTTP chat call with pacing and retry-on-back-pressure.

    Raises only when remote is truly abandoned, so the caller's loud
    fallback (FALLBACK_MARKER) fires exactly once per abandoned call —
    never on an interim retry.
    """
    slept_total = 0.0
    rate_limit_attempts = 0
    transport_attempts = 0
    while True:
        await _pace_remote_call()
        try:
            return await call()
        except httpx.HTTPStatusError as e:
            status = e.response.status_code
            if status not in _RETRYABLE_STATUS_CODES:
                raise  # not in the retryable set — fail fast to fallback
            rate_limit_attempts += 1
            if rate_limit_attempts >= REMOTE_RATE_LIMIT_MAX_ATTEMPTS:
                raise
            wait = _remote_backoff_seconds(rate_limit_attempts - 1, e)
            if slept_total + wait > REMOTE_BACKOFF_BUDGET_SECONDS:
                raise  # sleep budget exhausted — abandon remote
            attempt, max_attempts = rate_limit_attempts, REMOTE_RATE_LIMIT_MAX_ATTEMPTS
            label = f"HTTP {status}"
        except _RETRYABLE_TRANSPORT_ERRORS as e:
            transport_attempts += 1
            if transport_attempts >= REMOTE_TRANSPORT_MAX_ATTEMPTS:
                raise
            wait = _remote_backoff_seconds(transport_attempts - 1)
            if slept_total + wait > REMOTE_BACKOFF_BUDGET_SECONDS:
                raise  # sleep budget exhausted — abandon remote
            attempt, max_attempts = transport_attempts, REMOTE_TRANSPORT_MAX_ATTEMPTS
            label = type(e).__name__

        # Interim retry: WARNING but deliberately without FALLBACK_MARKER.
        logger.warning(
            "remote memory generation attempt %d/%d failed (%s) — retrying in %.1fs",
            attempt,
            max_attempts,
            label,
            wait,
        )
        await asyncio.sleep(wait)
        slept_total += wait


async def _openai_compat_chat_with_retry(
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int,
    format: Any | None,  # noqa: A002 — parity with ollama.chat
    think: bool = True,
    reasoning_effort: str | None = None,
) -> str:
    """_openai_compat_chat with pacing and retry-on-back-pressure."""
    return await _retry_http_chat(
        lambda: _openai_compat_chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            format=format,
            think=think,
            reasoning_effort=reasoning_effort,
        )
    )


async def _openrouter_chat_with_retry(
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int,
    format: Any | None,  # noqa: A002 — parity with ollama.chat
    think: bool = True,
) -> str:
    """_openrouter_chat with pacing and retry-on-back-pressure."""
    return await _retry_http_chat(
        lambda: _openrouter_chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            format=format,
            think=think,
        )
    )


async def _litellm_chat(
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int,
    format: Any | None,  # noqa: A002 — parity with ollama.chat
    think: bool,
) -> str:
    """Call any LiteLLM-routed cloud model via ``pooled_acompletion``."""
    await _pace_remote_call()
    from robothor.engine.pooled_completion import acompletion as pooled_acompletion

    model = _litellm_model()
    wire_max_tokens = (
        max_tokens + REMOTE_THINKING_OVERHEAD if think else max_tokens + REMOTE_NOTHINK_MARGIN
    )
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": wire_max_tokens,
        "timeout": REMOTE_TIMEOUT_S,
    }
    if not think and model.startswith("openrouter/"):
        kwargs["extra_body"] = {"reasoning": {"enabled": False}}

    response_format, wrapped_array = _build_response_format(
        format, wrap_non_object=True, strict=False
    )
    if response_format is not None:
        kwargs["response_format"] = response_format

    response = await asyncio.wait_for(pooled_acompletion(**kwargs), timeout=REMOTE_TIMEOUT_S)
    choices = getattr(response, "choices", None) or []
    first = choices[0] if choices else None
    msg = getattr(first, "message", None) if first is not None else None
    payload: dict[str, Any] = {
        "choices": [
            {
                "message": {
                    "content": getattr(msg, "content", None) if msg is not None else None,
                    "reasoning": getattr(msg, "reasoning", None) if msg is not None else None,
                },
                "finish_reason": getattr(first, "finish_reason", None)
                if first is not None
                else None,
            }
        ]
    }
    text = content_from_response(payload, model=model, max_tokens=max_tokens)
    _record_served_model(str(getattr(response, "model", None) or model))
    if wrapped_array:
        return _unwrap_array_envelope(text)
    return text


async def _litellm_chat_with_retry(
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int,
    format: Any | None,  # noqa: A002 — parity with ollama.chat
    think: bool,
) -> str:
    """Retry transient 429/5xx/transport/timeout errors before falling back to local Ollama."""
    rate_limit_attempts = 0
    transport_attempts = 0
    slept_total = 0.0

    while True:
        try:
            return await _litellm_chat(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                format=format,
                think=think,
            )
        except Exception as e:
            status_code = getattr(e, "status_code", None)
            if status_code in _RETRYABLE_STATUS_CODES:
                rate_limit_attempts += 1
                if rate_limit_attempts >= REMOTE_RATE_LIMIT_MAX_ATTEMPTS:
                    raise
                wait = _remote_backoff_seconds(rate_limit_attempts, e)
                if slept_total + wait > REMOTE_BACKOFF_BUDGET_SECONDS:
                    raise
                attempt, max_attempts = rate_limit_attempts, REMOTE_RATE_LIMIT_MAX_ATTEMPTS
                label = f"HTTP {status_code}"
            elif isinstance(e, (TimeoutError, *_RETRYABLE_TRANSPORT_ERRORS)):
                transport_attempts += 1
                if transport_attempts >= REMOTE_TRANSPORT_MAX_ATTEMPTS:
                    raise
                wait = _remote_backoff_seconds(transport_attempts, e)
                if slept_total + wait > REMOTE_BACKOFF_BUDGET_SECONDS:
                    raise
                attempt, max_attempts = transport_attempts, REMOTE_TRANSPORT_MAX_ATTEMPTS
                label = type(e).__name__
            else:
                raise

        logger.warning(
            "litellm memory generation attempt %d/%d failed (%s) — retrying in %.1fs",
            attempt,
            max_attempts,
            label,
            wait,
        )
        await asyncio.sleep(wait)
        slept_total += wait


def _select_remote_chat() -> Callable[..., Awaitable[str]] | None:
    """Return the active remote retry wrapper, or None to use local Ollama."""
    if _openai_compat_enabled():
        return _openai_compat_chat_with_retry
    if _litellm_enabled():
        return _litellm_chat_with_retry
    if _remote_enabled():
        return _openrouter_chat_with_retry
    return None


async def chat(
    messages: list[dict[str, str]],
    temperature: float = 0.7,
    max_tokens: int = 4096,
    model: str | None = None,
    think: bool = True,
    format: Any | None = None,  # noqa: A002 — parity with ollama.chat
    reasoning_effort: str | None = None,
) -> str:
    """Chat completion for memory generation. Same contract as ollama.chat.

    ``model`` overrides only apply to the local path (local model names are
    meaningless to the remote provider, whose model comes from
    ``ROBOTHOR_MEMORY_GENERATION_REMOTE_MODEL``, ``ROBOTHOR_GENERATION_MODEL``,
    or ``models.tiers.fast``).
    """
    remote_error: Exception | None = None
    remote_chat = _select_remote_chat()
    if remote_chat is not None:
        remote_kwargs: dict[str, Any] = {
            "temperature": temperature,
            "max_tokens": max_tokens,
            "format": format,
            "think": think,
        }
        if remote_chat is _openai_compat_chat_with_retry:
            remote_kwargs["reasoning_effort"] = reasoning_effort
        try:
            result = await remote_chat(messages, **remote_kwargs)
        except Exception as e:
            remote_error = e
            await _note_fallback(e)
        else:
            _record_remote_success()
            return result
    return await _local_leg(
        ollama.chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            model=model,
            think=think,
            format=format,
        ),
        remote_error,
        local_model=model,
    )


async def generate(
    prompt: str,
    system: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = 4096,
    model: str | None = None,
    think: bool = True,
    format: Any | None = None,  # noqa: A002 — parity with ollama.generate
    reasoning_effort: str | None = None,
    *,
    require_complete: bool = False,
) -> str:
    """Generate text for memory. Remote adapters already reject length stops.

    Set ``require_complete`` when even a plausible partial local answer is unusable.
    """
    remote_error: Exception | None = None
    remote_chat = _select_remote_chat()
    if remote_chat is not None:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        remote_kwargs: dict[str, Any] = {
            "temperature": temperature,
            "max_tokens": max_tokens,
            "format": format,
            "think": think,
        }
        if remote_chat is _openai_compat_chat_with_retry:
            remote_kwargs["reasoning_effort"] = reasoning_effort
        try:
            result = await remote_chat(messages, **remote_kwargs)
        except Exception as e:
            remote_error = e
            await _note_fallback(e)
        else:
            _record_remote_success()
            return result
    local_options: dict[str, Any] = {"require_complete": True} if require_complete else {}
    return await _local_leg(
        ollama.generate(
            prompt=prompt,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            model=model,
            think=think,
            format=format,
            **local_options,
        ),
        remote_error,
        local_model=model,
    )
