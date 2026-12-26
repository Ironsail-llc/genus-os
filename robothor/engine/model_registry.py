"""Model Registry — accurate context windows and pricing for all engine models.

Provides model-aware output token limits and pre-flight context checks
so the engine adapts to each model's capabilities instead of hardcoding.
"""

from __future__ import annotations

import contextlib
import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache, wraps
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator, Sequence

    from robothor.engine.models import AgentConfig

from robothor.engine.sanitize import sanitize_log

logger = logging.getLogger(__name__)

# Default thinking budget for models that support extended thinking
THINKING_BUDGET_TOKENS = 10_000

#: The ttft_hint_ms every manifest budget was implicitly calibrated against.
#: Equal to ModelLimits.ttft_hint_ms's own default, so a model nobody has
#: measured is treated as "normal speed" rather than penalised.
_TTFT_BASELINE_MS = 3000


@dataclass(frozen=True)
class ModelLimits:
    """Token limits and pricing for a single model."""

    max_input_tokens: int
    max_output_tokens: int
    default_output_tokens: int  # what we request by default
    input_cost_per_token: float
    output_cost_per_token: float
    cache_write_cost_per_token: float = 0.0  # prompt caching: write (Anthropic: 1.25x input)
    cache_read_cost_per_token: float = 0.0  # prompt caching: read (Anthropic: 0.1x input)
    supports_thinking: bool = False
    ttft_hint_ms: int = 3000  # estimated p50 time-to-first-token (ms) for interactive routing
    # Curated override for the cache_control capability (PR 4). None means
    # "no override — derive it" (see supports_cache_control()); True/False
    # forces the answer regardless of the OpenRouter blanket-exclusion or
    # litellm's catalog, for cases we've specifically verified either way.
    supports_cache_control: bool | None = None
    # Can this model be shown a picture?
    #
    # DECLARED, never probed: a probe costs a real call to a real provider and
    # there is no offline way to ask. The default is False because that is the
    # honest answer for a model nobody has stated anything about, and because
    # the failure it prevents is the expensive one — `view_image` handing the
    # agent content blocks that `llm_client.strip_image_blocks` then deletes,
    # leaving an agent that believes it looked and saw nothing.
    #
    # Only a model whose multimodality is a defining, documented property of
    # its family is marked True here (Anthropic Claude 4.x, Google Gemini,
    # OpenAI GPT-5.x, z-ai GLM-5 — the last measured on this instance on
    # 2026-08-25, see `tools/handlers/images.py`). Everything else stays False
    # until somebody can say otherwise from evidence.
    #
    # `note_image_rejection` may revoke this at runtime; nothing grants it.
    accepts_images: bool = False
    # Whether we still recommend this model.
    #
    #   current    — the pick. Offered first everywhere models are listed.
    #   legacy     — still valid and still served; no longer the pick. Offered,
    #                but after the current ones and labelled.
    #   deprecated — do not choose this. Still RESOLVABLE on purpose: deleting
    #                the entry would fall through to the 128K conservative
    #                fallback and silently mis-size and mis-price every run a
    #                stale manifest still makes. Never listed for a human.
    #
    # An entry marked deprecated must name `replaced_by`; a warning that only
    # says "deprecated" leaves the operator with nowhere to go.
    status: str = "current"
    replaced_by: str = ""
    # What the provider's priority lane costs, as a multiple of the prices
    # above. A row that sets it prices its own lane: a call served on the
    # priority lane is priced at the standard rate (litellm is handed the
    # response as standard-lane, the fallback reads the row) and multiplied by
    # this. A row that leaves it at 1.0 leaves the lane to litellm's own rates.
    priority_cost_multiplier: float = 1.0
    # Whether the model takes sampling parameters (``temperature``). A model
    # that ignores them is sent none, so a provider that starts refusing them
    # cannot fail the call. OpenAI reasoning models are recognised without it.
    accepts_sampling: bool = True


# ─── Registry ────────────────────────────────────────────────────────

_MODEL_REGISTRY: dict[str, ModelLimits] = {
    # Codex via local ChatGPT/Codex subscription auth. Costs are intentionally
    # zero in API-token accounting because usage is governed by Codex plan quota.
    "codex/gpt-5.5": ModelLimits(
        max_input_tokens=1_050_000,
        max_output_tokens=128_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.0,
        output_cost_per_token=0.0,
        supports_thinking=True,
        ttft_hint_ms=2500,
    ),
    "codex/gpt-5.4": ModelLimits(
        max_input_tokens=1_050_000,
        max_output_tokens=128_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.0,
        output_cost_per_token=0.0,
        supports_thinking=True,
        ttft_hint_ms=2500,
        status="legacy",
        replaced_by="codex/gpt-5.5",
    ),
    "codex/gpt-5.3-codex": ModelLimits(
        max_input_tokens=1_050_000,
        max_output_tokens=128_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.0,
        output_cost_per_token=0.0,
        supports_thinking=True,
        ttft_hint_ms=2500,
        # Superseded by gpt-5.5 on the same subscription; the codex/* auth
        # path itself has been dead since 2026-07-07 (account blocked).
        status="deprecated",
        replaced_by="codex/gpt-5.5",
    ),
    # Claude Sonnet 4.6 via OpenRouter
    "openrouter/anthropic/claude-sonnet-4.6": ModelLimits(
        max_input_tokens=1_000_000,
        max_output_tokens=128_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_003,  # $3/M
        output_cost_per_token=0.000_015,  # $15/M
        cache_write_cost_per_token=0.000_003_75,  # $3.75/M (1.25x input)
        cache_read_cost_per_token=0.000_000_3,  # $0.30/M (0.1x input)
        supports_thinking=True,
        ttft_hint_ms=1500,  # Anthropic via OpenRouter — fast
        accepts_images=True,
    ),
    # Ox Alpha - stealth model on OpenRouter. Specs read from the live
    # OpenRouter catalog on 2026-08-21, not estimated: context 1,048,576,
    # max_completion 131,072, pricing prompt/completion both "0" while in
    # stealth. Costs are therefore genuinely zero rather than unknown --
    # revisit when it exits stealth and starts billing, because an
    # unregistered or stale-priced model silently accounts at $0 and hides
    # real spend.
    "openrouter/stealth/ox-alpha": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=131_072,
        default_output_tokens=16_384,
        # $0 is CORRECT, not a gap: verified against OpenRouter's live models
        # API on 2026-08-24 (pricing.prompt=0, pricing.completion=0 — cloaked
        # stealth preview). Re-verify when the model de-cloaks; a stealth
        # model gaining a price while this reads 0 is the 07-07 dated-slug
        # cost bug all over again.
        input_cost_per_token=0.0,
        output_cost_per_token=0.0,
        supports_thinking=False,
        ttft_hint_ms=1500,
        # GONE from OpenRouter's catalog — verified 2026-09-11. The stealth
        # preview ended. This is the "$0 hides real spend" hazard the comment
        # above warned about, arriving as a disappearance instead of a price:
        # every chain that still names it dead-ends here.
        status="deprecated",
        replaced_by="openrouter/deepseek/deepseek-v4.1-flash",
    ),
    # Local offline tier — Qwen 3.8 27B on the system Ollama (>= 0.32, upgraded
    # in place 2026-08-24; 0.17.7 could not read this model's manifest).
    # Last-resort fallback when OpenRouter is down. Dense 27.3B, 262k ctx,
    # native tool use (verified through litellm on 2026-08-24: correct
    # create_task call, 1.9s warm / ~34s cold-load). Costs zero API dollars.
    #
    # DELIBERATELY on the default port (11434): ollama_chat/* in litellm routes
    # to http://localhost:11434 unless api_base is passed, and nothing in the
    # engine passes one. An earlier design ran a second server on :11435 and
    # silently sent every request to a model that did not exist on :11434 —
    # keep the tier where the client actually looks.
    "ollama_chat/qwen3.8:27b": ModelLimits(
        # 65_536, not the model's full 262_144. The engine sends num_ctx from
        # THIS number, so the two must agree or the server truncates in silence.
        #
        # MEASURED AFTER THE CHANGE, because the first justification for it was
        # wrong: resident VRAM went 18.9GB -> 17.95GB, about 1GB. The weights
        # dominate a 17.7GB model and the KV cache at q8_0 is small, so this is
        # NOT a memory-reclamation lever and shrinking it further would buy
        # almost nothing while risking truncation.
        #
        # The reason it earns its place is correctness: proactive compaction
        # fires at min(0.5 x max_input_tokens, 80_000), so a registry number
        # larger than the window the server actually allocated means the engine
        # fills context past the end of it. Must stay above
        # proactive_compaction_threshold + max output; test_local_tier_residency
        # pins that invariant.
        max_input_tokens=65_536,
        max_output_tokens=32_768,
        default_output_tokens=8_192,
        input_cost_per_token=0.0,
        output_cost_per_token=0.0,
        supports_thinking=False,
        ttft_hint_ms=9000,  # dense 27B on GB10 — slow, by design for disaster tier
    ),
    # Local Qwen4 35B-A3B MoE on Ollama — 262K native context, multimodal,
    # native thinking via reasoning_effort.
    "ollama_chat/qwen4:35b-a3b": ModelLimits(
        max_input_tokens=262_144,
        max_output_tokens=32_768,
        default_output_tokens=8_192,
        input_cost_per_token=0.0,
        output_cost_per_token=0.0,
        supports_thinking=True,
        ttft_hint_ms=2000,
        accepts_images=True,
    ),
    # Local Qwen3 8B — was pf-watchdog's configured primary; that agent was
    # retired 2026-08-27 and no live manifest requests this model. Pulled 2026-08-24;
    # before that the manifest named a model no local server carried.
    "ollama_chat/qwen3:8b": ModelLimits(
        max_input_tokens=40_960,
        max_output_tokens=16_384,
        default_output_tokens=4_096,
        input_cost_per_token=0.0,
        output_cost_per_token=0.0,
        supports_thinking=False,
        ttft_hint_ms=4000,
        # LEGACY: no live manifest names it; kept so an instance that pulled
        # it is still sized correctly.
        status="legacy",
        replaced_by="ollama_chat/qwen3.8:27b",
    ),
    # GLM-5 via OpenRouter
    "openrouter/z-ai/glm-5": ModelLimits(
        # 202,752 (198 x 1024) is what litellm's shipped catalog reports.
        # CORRECTED 2026-10-22 from 204,800, which carried no source comment —
        # unlike glm-5.2 below, which cites the OpenRouter endpoint it came
        # from. With nothing backing the larger figure, the catalog wins, and
        # the smaller window is the conservative direction for a limit anyway.
        max_input_tokens=202_752,
        max_output_tokens=65_536,
        default_output_tokens=8_192,
        input_cost_per_token=0.000_000_8,  # $0.80/M
        output_cost_per_token=0.000_002_56,  # $2.56/M
        ttft_hint_ms=4000,  # Variable via OpenRouter
        accepts_images=True,
        # Superseded by GLM 5.3 Flash: 5x the context, cheaper output, native
        # thinking. Kept resolvable for manifests that still name it.
        status="deprecated",
        replaced_by="openrouter/z-ai/glm-5.3-flash",
    ),
    # MiMo-V2-Pro via OpenRouter (superseded by V2.5 — kept for fallback reference)
    "openrouter/xiaomi/mimo-v2-pro": ModelLimits(
        max_input_tokens=1_000_000,
        max_output_tokens=65_536,
        default_output_tokens=8_192,
        input_cost_per_token=0.000_001,  # $1/M
        output_cost_per_token=0.000_003,  # $3/M
        ttft_hint_ms=3000,
        # GONE from OpenRouter's catalog — verified against the live model
        # list on 2026-09-11. A manifest naming it cannot be served at all,
        # so the entry exists only to keep sizing and pricing honest while
        # the warning points at the replacement.
        status="deprecated",
        replaced_by="openrouter/xiaomi/mimo-v2.5-pro",
    ),
    # MiMo-V2.5 via OpenRouter — fleet-wide primary (2026-07-07)
    "openrouter/xiaomi/mimo-v2.5": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=65_536,
        default_output_tokens=8_192,
        # $0.140/M — CORRECTED 2026-09-11 from $0.105/M, which was 25% under
        # the rate OpenRouter actually bills. This is the fleet primary, so
        # every cost number this instance computed about itself — per-run
        # spend, the benchmark's cost-per-success, the model-tier ceilings —
        # was understated by that much. Read from the live catalog, not
        # estimated.
        input_cost_per_token=0.000_000_14,
        output_cost_per_token=0.000_000_28,  # $0.28/M
        ttft_hint_ms=3000,
        # RETIRED 2026-11-24: the whole v2.5 family 404s on OpenRouter.
        # Kept RESOLVABLE on purpose (deleting it would fall through to the
        # 128K fallback and mis-size every stale manifest still naming it).
        status="deprecated",
        replaced_by="openrouter/xiaomi/mimo-v2.6-flash",
    ),
    # DeepSeek V4.1 Flash via OpenRouter — registered 2026-09-11.
    # Limits and pricing read from OpenRouter's live model metadata that day
    # (context 1,048,576; top_provider.max_completion_tokens 384,000;
    # $0.150/$0.600 per 1M; input_cache_read $0.003/1M), not estimated.
    # ttft_hint_ms is MEASURED: three single-turn calls through llm_call at
    # max_tokens=256 returned in 3785 / 2724 / 1420 ms, median 2724.
    "openrouter/deepseek/deepseek-v4.1-flash": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=384_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_000_15,  # $0.150/M
        output_cost_per_token=0.000_000_6,  # $0.600/M
        cache_read_cost_per_token=0.000_000_003,  # $0.003/M
        supports_thinking=True,
        ttft_hint_ms=2700,
    ),
    # GLM 5.2 via OpenRouter — registered 2026-09-16. It is the model the
    # WildClaw sweeps run on, and it was NOT here: the run log carried
    # "Unknown model … using conservative 128K fallback" 655 times in one
    # sweep, which means every context decision that sweep made was sized for
    # a model with an eighth of this one's window.
    # Context 1,048,576; top provider (DeepInfra) max_completion_tokens
    # 163,840; $0.4875/M input, $1.56/M output at that provider — other routes
    # run to $1.40/$4.40, so cost here is a floor, not a ceiling. Text in,
    # text out: no image support.
    # Source: https://openrouter.ai/z-ai/glm-5.2 (endpoints:
    # https://openrouter.ai/api/v1/models/z-ai/glm-5.2/endpoints), 2026-09-16.
    # ttft_hint_ms carried over from glm-5, not measured on this instance.
    "openrouter/z-ai/glm-5.2": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=163_840,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_000_487_5,  # $0.4875/M
        output_cost_per_token=0.000_001_56,  # $1.560/M
        supports_thinking=True,
        ttft_hint_ms=4000,
    ),
    # GLM 5.3 Flash via OpenRouter — registered 2026-09-11.
    # max_input_tokens is the TOP PROVIDER's 1,048,576, not the catalog's
    # advertised 1,310,720: the engine sizes context from this number and the
    # route that actually serves the request is the one that truncates.
    # max_completion_tokens 131,072; $0.150/$0.500 per 1M; cache read $0.03/1M.
    # ttft_hint_ms MEASURED: 874 / 937 / 921 ms, median 921 — the fastest
    # model on this instance's chain by a wide margin.
    "openrouter/z-ai/glm-5.3-flash": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=131_072,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_000_15,  # $0.150/M
        output_cost_per_token=0.000_000_5,  # $0.500/M
        cache_read_cost_per_token=0.000_000_03,  # $0.03/M
        supports_thinking=True,
        ttft_hint_ms=900,
        accepts_images=True,
    ),
    # DeepSeek V4 Flash "latest" floating alias via OpenRouter. The leading
    # "~" is part of the id, not a typo — OpenRouter's convention for an alias
    # that follows the newest release of a line. Registered only because it
    # was verified end to end through the engine on 2026-09-11: litellm
    # accepts the tilde in the model id, a two-round tool loop converged, and
    # JSON mode parsed. Cheapest tool-capable route on the account
    # ($0.050/$0.160), which is what makes it the budget-worker candidate.
    #
    # A floating alias is a deliberate risk: what it resolves to can change
    # under us without a config edit. Do not make it a PRIMARY for an
    # interactive agent; it is here for high-volume, low-stakes workers.
    "openrouter/~deepseek/deepseek-v4-flash-latest": ModelLimits(
        # top_provider context, not the catalog's 1,310,720 — same reason as
        # GLM above.
        max_input_tokens=1_048_576,
        max_output_tokens=393_216,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_000_05,  # $0.050/M
        output_cost_per_token=0.000_000_16,  # $0.160/M
        cache_read_cost_per_token=0.000_000_013,  # $0.013/M
        supports_thinking=True,
        ttft_hint_ms=1400,  # measured 940 / 2445 / 1377 ms, median 1377
    ),
    # MiMo-V2.5-Pro via OpenRouter — fleet fallback (escalation from v2.5)
    "openrouter/xiaomi/mimo-v2.5-pro": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=65_536,
        default_output_tokens=8_192,
        input_cost_per_token=0.000_000_435,  # $0.435/M
        output_cost_per_token=0.000_000_87,  # $0.87/M
        cache_read_cost_per_token=0.000_000_2,  # $0.20/M
        ttft_hint_ms=3000,
        # RETIRED 2026-11-24 with the rest of the v2.5 family.
        status="deprecated",
        replaced_by="openrouter/xiaomi/mimo-v2.6-pro",
    ),
    # MiMo-V2.6-Flash via OpenRouter — registered 2026-11-24. The v2.5 family
    # was RETIRED by OpenRouter (every slug 404s); this is the like-for-like
    # successor the fleet manifests were repointed to. Limits/pricing read
    # from the live catalog: 1M ctx, $0.14/$0.28 per M — identical to v2.5.
    "openrouter/xiaomi/mimo-v2.6-flash": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=65_536,
        default_output_tokens=8_192,
        input_cost_per_token=0.000_000_14,  # $0.14/M
        output_cost_per_token=0.000_000_28,  # $0.28/M
        ttft_hint_ms=3000,
    ),
    # MiMo-V2.6-Pro via OpenRouter — registered 2026-11-24; the v2.5-pro
    # successor. Same 1M ctx, $0.14/$0.28 per M.
    "openrouter/xiaomi/mimo-v2.6-pro": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=65_536,
        default_output_tokens=8_192,
        input_cost_per_token=0.000_000_14,  # $0.14/M
        output_cost_per_token=0.000_000_28,  # $0.28/M
        ttft_hint_ms=3000,
    ),
    # DeepSeek V4 Pro via OpenRouter — main's primary (2026-04-24)
    # 1.6T MoE / 49B active, 1M ctx, native tool use. Direct provider only
    # (data policy must allow it; io-net is rate-limited on shared pool).
    "openrouter/deepseek/deepseek-v4-pro": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=384_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_001_74,  # $1.74/M
        output_cost_per_token=0.000_003_48,  # $3.48/M
        cache_read_cost_per_token=0.000_000_145,  # $0.145/M
        ttft_hint_ms=1500,  # DeepSeek-direct p50 ~145ms
    ),
    # DeepSeek V4 Flash via OpenRouter — the fleet's single cloud fallback
    # (2026-08-26). Cheaper than the mimo-v2.5 primary it backs up
    # ($0.080/$0.159 vs $0.140/$0.280), same 1M context, native tool use.
    #
    # What it does and does not cover: it is a DIFFERENT MODEL on the SAME
    # OpenRouter credential, so it protects against mimo failing specifically
    # — a 400, a moderation block, that model being down — and NOT against the
    # key capping, which is the outage that actually happened this morning and
    # took a three-deep OpenRouter chain down with it. The on-device tier the
    # engine appends to every chain is the only defence against that.
    "openrouter/deepseek/deepseek-v4-flash": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=65_536,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_000_08,  # $0.080/M
        output_cost_per_token=0.000_000_159,  # $0.159/M
        ttft_hint_ms=900,
        # LEGACY, not deprecated: still live and still a correct fallback.
        # V4.1 Flash supersedes it for new configuration.
        status="legacy",
        replaced_by="openrouter/deepseek/deepseek-v4.1-flash",
    ),
    # Gemini 2.5 Flash
    "gemini/gemini-2.5-flash": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=65_535,
        default_output_tokens=8_192,
        input_cost_per_token=0.000_000_15,  # $0.15/M
        output_cost_per_token=0.000_000_6,  # $0.60/M
        ttft_hint_ms=1000,  # Google direct — fast
        accepts_images=True,
        # Direct-Gemini path. Measured unreliable for tool use on this
        # instance (model fleet notes, 2026-04-25) and two generations behind.
        status="deprecated",
        replaced_by="openrouter/z-ai/glm-5.3-flash",
    ),
    # MiniMax M2.5 via OpenRouter
    "openrouter/minimax/minimax-m2.5": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=131_072,
        default_output_tokens=8_192,
        input_cost_per_token=0.000_000_5,  # $0.50/M
        output_cost_per_token=0.000_002,  # $2/M
        ttft_hint_ms=3000,
        # Never adopted by this fleet, 4x the output price of the current
        # picks, and the registry's context number is the optimistic one
        # (see test_model_registry_drift KNOWN_DRIFT).
        status="deprecated",
        replaced_by="openrouter/z-ai/glm-5.3-flash",
    ),
    # Claude Opus 4.7 via OpenRouter — released 2026-04-16
    "openrouter/anthropic/claude-opus-4.7": ModelLimits(
        max_input_tokens=1_000_000,
        max_output_tokens=128_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_005,  # $5/M
        output_cost_per_token=0.000_025,  # $25/M
        cache_write_cost_per_token=0.000_006_25,  # $6.25/M (1.25x input)
        cache_read_cost_per_token=0.000_000_5,  # $0.50/M (0.1x input)
        supports_thinking=True,
        ttft_hint_ms=3000,
        accepts_images=True,
    ),
    # Gemini 3.1 Pro Preview via OpenRouter
    "openrouter/google/gemini-3.1-pro-preview": ModelLimits(
        max_input_tokens=1_000_000,
        max_output_tokens=65_536,
        default_output_tokens=8_192,
        input_cost_per_token=0.000_002,  # $2/M
        output_cost_per_token=0.000_012,  # $12/M
        ttft_hint_ms=2500,
        accepts_images=True,
    ),
    # GPT-5.4 via OpenRouter
    "openrouter/openai/gpt-5.4": ModelLimits(
        max_input_tokens=1_050_000,
        max_output_tokens=128_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_002_5,  # $2.50/M
        output_cost_per_token=0.000_015,  # $15/M
        ttft_hint_ms=2000,
        accepts_images=True,
        status="legacy",
        replaced_by="openrouter/anthropic/claude-opus-4.7",
    ),
    # Gemini 2.5 Pro
    "gemini/gemini-2.5-pro": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=65_535,
        default_output_tokens=8_192,
        input_cost_per_token=0.000_001_25,  # $1.25/M
        output_cost_per_token=0.000_01,  # $10/M
        ttft_hint_ms=2500,  # Google direct — moderate
        accepts_images=True,
        # Same direct-Gemini path, same generation gap.
        status="deprecated",
        replaced_by="openrouter/google/gemini-3.1-pro-preview",
    ),
    # Gemini 3.8 Flash on Vertex AI. Figures from litellm's catalog
    # (2026-10). supports_thinking stays False although the catalog says it
    # reasons: the engine has always sent this route no thinking block and it
    # answers that way; switching on Anthropic-style `thinking` for Vertex is a
    # separate, measured change.
    "vertex_ai/gemini-3.8-flash": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=65_536,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_000_75,  # $0.75/M
        output_cost_per_token=0.000_003_75,  # $3.75/M
        cache_read_cost_per_token=0.000_000_075,  # $0.075/M
        ttft_hint_ms=1000,
        accepts_images=True,
        # The catalog says it caches prompts, but a marker here becomes Gemini
        # explicit caching, which Vertex refuses on every agent call.
        supports_cache_control=False,
    ),
    # GPT-5.6 Luna on the OpenAI API. Figures from litellm's catalog (2026-10).
    # A reasoning model: llm_client sends it `reasoning_effort`, never the
    # Anthropic `thinking` block, and no `temperature`.
    "openai/gpt-5.6-luna": ModelLimits(
        max_input_tokens=922_000,
        max_output_tokens=128_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_000_2,  # $0.20/M
        output_cost_per_token=0.000_001_2,  # $1.20/M
        cache_write_cost_per_token=0.000_000_25,  # $0.25/M
        cache_read_cost_per_token=0.000_000_02,  # $0.02/M
        supports_thinking=True,
        ttft_hint_ms=2000,
        accepts_images=True,
        priority_cost_multiplier=2.0,
    ),
    # GPT-6 Luna on the OpenAI API. Figures from litellm's catalog (2026-10).
    # The same call shape as GPT-5.6 Luna: `reasoning_effort`, no `thinking`
    # block, no `temperature`. Prices are the standard tier's; a run on the
    # priority tier (`model.service_tier`) is billed at twice these.
    "openai/gpt-6-luna": ModelLimits(
        max_input_tokens=922_000,
        max_output_tokens=128_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_000_1,  # $0.10/M
        output_cost_per_token=0.000_000_5,  # $0.50/M
        cache_write_cost_per_token=0.000_000_125,  # $0.125/M
        cache_read_cost_per_token=0.000_000_01,  # $0.01/M
        supports_thinking=True,
        ttft_hint_ms=2000,
        accepts_images=True,
        priority_cost_multiplier=2.0,
    ),
    # GPT-6.2 Sol on the OpenAI API. Figures from litellm's catalog (2026-11).
    # The same call shape as GPT-6 Luna. Prices are the standard tier's; the
    # priority tier is billed at twice these.
    #
    # max_input_tokens is 272,000, not the catalog's 922,000: above 272,000
    # input tokens the whole request is billed at 2x input and 1.5x output, and
    # this row has no tiered-price field. Compaction fires well before the
    # window and the ceiling enforced after it sits below it, so a request
    # stays on the price stated here.
    "openai/gpt-6.2-sol": ModelLimits(
        max_input_tokens=272_000,
        max_output_tokens=128_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_002,  # $2.00/M
        output_cost_per_token=0.000_01,  # $10.00/M
        cache_write_cost_per_token=0.000_002_5,  # $2.50/M
        cache_read_cost_per_token=0.000_000_1,  # $0.10/M
        supports_thinking=True,
        ttft_hint_ms=2000,
        accepts_images=True,
        priority_cost_multiplier=2.0,
    ),
    # GPT-6.2 Astra on the OpenAI API. Prices from OpenAI's pricing page
    # (2026-12), standard tier; the priority tier is billed at twice these.
    # The same call shape as GPT-6.2 Sol, and the same window decision: the
    # model takes 1.05M input tokens, but above 272,000 the whole request is
    # billed at 2x input and 1.5x output, so the row sizes to that boundary.
    "openai/gpt-6.2-astra": ModelLimits(
        max_input_tokens=272_000,
        max_output_tokens=128_000,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_008,  # $8.00/M
        output_cost_per_token=0.000_04,  # $40.00/M
        cache_write_cost_per_token=0.000_01,  # $10.00/M
        cache_read_cost_per_token=0.000_000_4,  # $0.40/M
        supports_thinking=True,
        ttft_hint_ms=2000,
        accepts_images=True,
        priority_cost_multiplier=2.0,
    ),
    # Gemini 4 on Vertex AI. Prices from the Vertex AI pricing page
    # (2026-12): standard tier, global endpoint (regional endpoints cost 10%
    # more). The context of 1,048,576 tokens is shared by input and output.
    # The call shape is Gemini 3.8 Flash's: no thinking parameter is sent, so
    # each model thinks at its own default level, and no cache marker.
    "vertex_ai/gemini-4-hydrogen": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=65_536,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_001_5,  # $1.50/M
        output_cost_per_token=0.000_007_5,  # $7.50/M
        cache_read_cost_per_token=0.000_000_075,  # $0.075/M
        accepts_images=True,
        supports_cache_control=False,
    ),
    "vertex_ai/gemini-4-neon": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=65_536,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_003,  # $3.00/M
        output_cost_per_token=0.000_015,  # $15.00/M
        cache_read_cost_per_token=0.000_000_15,  # $0.15/M
        accepts_images=True,
        supports_cache_control=False,
    ),
    # Argon and Carbon return at most 32,768 output tokens on a call that is
    # not streamed (65,536 streamed); the row takes the lower, which holds for
    # both. They ignore sampling parameters, so none is sent.
    "vertex_ai/gemini-4-argon": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=32_768,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_004,  # $4.00/M
        output_cost_per_token=0.000_02,  # $20.00/M
        cache_read_cost_per_token=0.000_000_2,  # $0.20/M
        accepts_images=True,
        supports_cache_control=False,
        accepts_sampling=False,
    ),
    "vertex_ai/gemini-4-carbon": ModelLimits(
        max_input_tokens=1_048_576,
        max_output_tokens=32_768,
        default_output_tokens=16_384,
        input_cost_per_token=0.000_004,  # $4.00/M
        output_cost_per_token=0.000_02,  # $20.00/M
        cache_read_cost_per_token=0.000_000_2,  # $0.20/M
        accepts_images=True,
        supports_cache_control=False,
        accepts_sampling=False,
    ),
    # Amazon Nova 2 Lite on Bedrock, US cross-Region profile. Figures from
    # litellm's catalog (2026-10). Here for the dashboard canvas: the fastest
    # full render measured (2026-11). It reasons only when asked to, and the
    # engine does not ask, so supports_thinking stays False.
    "bedrock/us.amazon.nova-2-lite-v1:0": ModelLimits(
        max_input_tokens=1_000_000,
        max_output_tokens=64_000,
        default_output_tokens=8_192,
        input_cost_per_token=0.000_000_33,  # $0.33/M
        output_cost_per_token=0.000_002_75,  # $2.75/M
        cache_read_cost_per_token=0.000_000_082_5,  # $0.0825/M
        ttft_hint_ms=800,
        # The catalog says it caches prompts and sees images. Neither has been
        # exercised on this route, and the canvas call needs neither.
        supports_cache_control=False,
    ),
}

# OpenAI reports the bare id back on a response, and cost accounting looks the
# response id up; _registry_candidates does not strip the `openai/` prefix.
_MODEL_REGISTRY["gpt-5.6-luna"] = _MODEL_REGISTRY["openai/gpt-5.6-luna"]
_MODEL_REGISTRY["gpt-6-luna"] = _MODEL_REGISTRY["openai/gpt-6-luna"]
_MODEL_REGISTRY["gpt-6.2-sol"] = _MODEL_REGISTRY["openai/gpt-6.2-sol"]
_MODEL_REGISTRY["gpt-6.2-astra"] = _MODEL_REGISTRY["openai/gpt-6.2-astra"]
# Vertex reports a Gemini response under the bare id, for the same reason.
_MODEL_REGISTRY["gemini-3.8-flash"] = _MODEL_REGISTRY["vertex_ai/gemini-3.8-flash"]
for _gemini_4 in ("hydrogen", "neon", "argon", "carbon"):
    _MODEL_REGISTRY[f"gemini-4-{_gemini_4}"] = _MODEL_REGISTRY[f"vertex_ai/gemini-4-{_gemini_4}"]
# Bedrock reports the inference profile id, without the `bedrock/` prefix.
_MODEL_REGISTRY["us.amazon.nova-2-lite-v1:0"] = _MODEL_REGISTRY[
    "bedrock/us.amazon.nova-2-lite-v1:0"
]

# Conservative fallback for unknown models
_FALLBACK = ModelLimits(
    max_input_tokens=128_000,
    max_output_tokens=8_192,
    default_output_tokens=8_192,
    input_cost_per_token=0.000_001,
    output_cost_per_token=0.000_003,
)

# Cache of ModelLimits derived from litellm's bundled catalog (G6), keyed by
# model id. None means "litellm has no entry" — don't re-probe every call.
_catalog_cache: dict[str, ModelLimits | None] = {}


def _from_litellm_catalog(model_id: str) -> ModelLimits | None:
    """Build ModelLimits from litellm's bundled model catalog, or None.

    litellm ships ``model_prices_and_context_window.json`` (context windows +
    pricing for hundreds of models) — effectively a Models.dev-style catalog
    with no network dependency. We consult it for models not in our curated
    ``_MODEL_REGISTRY`` so unknown models get accurate limits instead of the
    flat 128K/8K fallback.
    """
    if model_id in _catalog_cache:
        return _catalog_cache[model_id]
    result: ModelLimits | None = None
    try:
        import litellm

        info = litellm.get_model_info(model_id)
        if info:
            max_in = int(info.get("max_input_tokens") or info.get("max_tokens") or 0)
            max_out = int(info.get("max_output_tokens") or 0)
            if max_in > 0:
                default_out = min(16_384, max_out) if max_out else 8_192
                result = ModelLimits(
                    max_input_tokens=max_in,
                    max_output_tokens=max_out or default_out,
                    default_output_tokens=default_out,
                    input_cost_per_token=float(info.get("input_cost_per_token") or 0.0),
                    output_cost_per_token=float(info.get("output_cost_per_token") or 0.0),
                    cache_read_cost_per_token=float(info.get("cache_read_input_token_cost") or 0.0),
                    supports_thinking=bool(info.get("supports_reasoning", False)),
                )
    except Exception as e:  # noqa: BLE001 — litellm raises for unknown models
        logger.debug("litellm catalog lookup failed for '%s': %s", sanitize_log(model_id), e)
    _catalog_cache[model_id] = result
    return result


@lru_cache(maxsize=256)
def _dynamic_model_limits(model_id: str) -> ModelLimits | None:
    """Look up limits from litellm's model catalog (cached). None if unknown.

    Lets the engine size models that aren't in the hand-maintained
    ``_MODEL_REGISTRY`` instead of silently using a wrong 128K fallback.
    """
    try:
        import litellm

        info = litellm.get_model_info(model_id)
    except Exception:
        return None
    if not info:
        return None
    max_in = info.get("max_input_tokens") or info.get("max_tokens")
    if not max_in:
        return None
    max_out = int(info.get("max_output_tokens") or 8_192)
    return ModelLimits(
        max_input_tokens=int(max_in),
        max_output_tokens=max_out,
        default_output_tokens=min(max_out, 8_192),
        input_cost_per_token=float(info.get("input_cost_per_token") or 0.0),
        output_cost_per_token=float(info.get("output_cost_per_token") or 0.0),
    )


_DATED_SLUG_RE = re.compile(r"-2\d{7}$")  # e.g. xiaomi/mimo-v2.5-20260422

# Routing prefixes we add to reach a provider. The provider never echoes them
# back, so they must come off before two ids can be compared.
_ROUTE_PREFIXES = ("openrouter/", "litellm_proxy/", "ollama_chat/", "ollama/")


def canonical_model_id(model_id: str) -> str:
    """Normalize a model id so request and response forms compare equal.

    ``openrouter/xiaomi/mimo-v2.5`` (what a manifest configures) and
    ``xiaomi/mimo-v2.5-20260422`` (what the provider reports back, and what
    ``agent_runs.model_used`` therefore stores) name the same model. Strip the
    routing prefix and the dated release suffix and lowercase. Anything that
    compares a configured model id against a recorded one must go through
    here, or every healthy run looks like a fallback.

    Args:
        model_id: A model id in either request or response form.

    Returns:
        The lowercased id with routing prefix and dated slug removed.
    """
    canonical = (model_id or "").strip().lower()
    if canonical.startswith("endpoint/"):
        parts = canonical.split("/", 2)
        if len(parts) == 3 and parts[2]:
            canonical = parts[2]
    for prefix in _ROUTE_PREFIXES:
        if canonical.startswith(prefix):
            canonical = canonical[len(prefix) :]
            break
    return _DATED_SLUG_RE.sub("", canonical)


def _registry_candidates(model_id: str) -> list[str]:
    """Aliases under which a model id may appear in ``_MODEL_REGISTRY``.

    Provider responses differ from request ids two ways: OpenRouter appends a
    dated release suffix (``xiaomi/mimo-v2.5-20260422``) and drops our
    ``openrouter/`` routing prefix. Cost fallback and context sizing look up
    the *response* id, so both variants must resolve to the curated entry.
    """
    candidates = [model_id]
    stripped = _DATED_SLUG_RE.sub("", model_id)
    if stripped != model_id:
        candidates.append(stripped)
    candidates.extend(
        f"openrouter/{c}" for c in list(candidates) if not c.startswith("openrouter/") and "/" in c
    )
    return candidates


#: Plugin-contributed model limits, and the plugin generation they reflect.
_plugin_models: dict[str, ModelLimits] = {}
_plugin_models_generation: int = -1


def _coerce_limits(value: Any) -> ModelLimits | None:
    """Accept a ModelLimits or a plain mapping; reject anything else.

    Plugin authors should not have to import our dataclass to name a
    context window, but a malformed entry must be dropped rather than
    raised — one bad key in a third-party package cannot be allowed to
    break every model lookup in the engine.
    """
    if isinstance(value, ModelLimits):
        return value
    if isinstance(value, dict):
        try:
            return ModelLimits(**value)
        except (TypeError, ValueError) as exc:
            logger.warning("Plugin model entry rejected: %s", exc)
            return None
    logger.warning(
        "Plugin model entry rejected: expected ModelLimits or dict, got %s", type(value).__name__
    )
    return None


def _plugin_model_limits() -> dict[str, ModelLimits]:
    """Model coverage contributed by installed plugins, cached per generation.

    Curated names are passed as reserved, so a package cannot overwrite an
    entry the platform pinned deliberately — codex is priced at zero here
    because plan quota governs it, and a plugin silently rewriting that
    would corrupt this instance's cost accounting.
    """
    global _plugin_models, _plugin_models_generation
    try:
        from robothor.plugins import generation, load_plugins
    except Exception:  # noqa: BLE001 - plugins are optional
        return {}

    current = generation()
    if current == _plugin_models_generation:
        return _plugin_models

    resolved: dict[str, ModelLimits] = {}
    try:
        loaded = load_plugins(reserved_names=set(_MODEL_REGISTRY))
        for name, value in (loaded.models or {}).items():
            limits = _coerce_limits(value)
            if limits is not None:
                resolved[name] = limits
    except Exception as exc:  # noqa: BLE001 - never break a model lookup
        logger.warning("Plugin model registry unavailable: %s", exc)
        resolved = {}

    _plugin_models = resolved
    _plugin_models_generation = current
    return _plugin_models


def _endpoint_model_limits() -> dict[str, ModelLimits]:
    """Model coverage contributed by configured ``ROBOTHOR_INFERENCE_ENDPOINTS``."""
    try:
        from robothor.engine.endpoints import endpoint_model_limits

        return endpoint_model_limits()
    except Exception:  # noqa: BLE001 - endpoints are optional
        return {}


def _resolve_dynamic_endpoint_limits(model_id: str) -> ModelLimits | None:
    """Resolve limits for any ``endpoint/<known_id>/<model>`` id."""
    if not model_id.startswith("endpoint/"):
        return None
    try:
        from robothor.engine.endpoints import endpoint_to_model_limits, resolve_endpoint

        resolved = resolve_endpoint(model_id)
        if resolved is not None:
            return endpoint_to_model_limits(resolved[0])
    except Exception:  # noqa: BLE001
        return None
    return None


def list_registered_models() -> dict[str, ModelLimits]:
    """All registered models: curated registry + plugins + configured endpoints."""
    combined: dict[str, ModelLimits] = dict(_MODEL_REGISTRY)
    for model_id, limits in _plugin_model_limits().items():
        combined.setdefault(model_id, limits)
    for model_id, limits in _endpoint_model_limits().items():
        combined.setdefault(model_id, limits)
    return combined


def get_model_limits(model_id: str) -> ModelLimits:
    """Look up model limits.

    Order: curated ``_MODEL_REGISTRY`` (authoritative — carries Genus-specific
    facts like codex $0 / cache pins) → configured endpoints → plugins →
    litellm's bundled catalog → conservative fallback.
    """
    for candidate in _registry_candidates(model_id):
        limits = _MODEL_REGISTRY.get(candidate)
        if limits:
            return limits

    ep_limits = _resolve_dynamic_endpoint_limits(model_id)
    if ep_limits is not None:
        return ep_limits

    # Plugin-contributed coverage. Deliberately AFTER the curated registry —
    # a plugin extends what we know about, it never overrides a pin — and
    # BEFORE litellm's catalog, since an instance that took the trouble to
    # declare a model knows it better than a bundled table does.
    plugin_models = _plugin_model_limits()
    if plugin_models:
        for candidate in _registry_candidates(model_id):
            limits = plugin_models.get(candidate)
            if limits:
                return limits

    dynamic = _dynamic_model_limits(model_id)
    if dynamic is not None:
        return dynamic

    logger.warning(
        "Unknown model '%s' — not in the static registry or litellm catalog; "
        "using conservative %dK fallback. Add it to model_registry._MODEL_REGISTRY.",
        sanitize_log(model_id),
        _FALLBACK.max_input_tokens // 1000,
    )
    return _FALLBACK


@dataclass(frozen=True)
class ModelListing:
    """One row of "which models may I choose?".

    Separate from ``ModelLimits`` on purpose: limits answer "how big and how
    expensive is this model", a listing answers "should a human be offered
    it, and in what order". Every surface that shows a model list — today
    that is the Telegram ``/model`` keyboard, tomorrow an admin API — must
    build it from here rather than keeping its own hand-maintained copy.
    A second hand-maintained name list beside an authoritative one is the
    exact shape that produced #329/#330/#331.
    """

    model_id: str
    status: str
    limits: ModelLimits
    label: str = ""


#: Listing order. Deprecated never appears, so it has no rank here.
_STATUS_RANK = {"current": 0, "legacy": 1}


def list_models(*, include_deprecated: bool = False) -> list[ModelListing]:
    """Models this instance offers, current first, deprecated withheld.

    Args:
        include_deprecated: Include entries marked ``deprecated``. Opt-in, and
            only for diagnostics — never for a surface a human chooses from.
            A deprecated id is still RESOLVABLE through ``get_model_limits``;
            what it must not be is *offered*.

    Returns:
        ``ModelListing`` rows sorted by status (current, then legacy) and then
        by model id, so the order is stable across runs.
    """
    rows: list[ModelListing] = []
    seen: set[str] = set()
    for model_id, limits in _MODEL_REGISTRY.items():
        seen.add(model_id)
        if limits.status == "deprecated" and not include_deprecated:
            continue
        rows.append(
            ModelListing(
                model_id=model_id,
                status=limits.status,
                limits=limits,
                label=model_id if limits.status == "current" else f"{model_id} ({limits.status})",
            )
        )
    for model_id, limits in _endpoint_model_limits().items():
        if model_id in seen:
            continue
        seen.add(model_id)
        rows.append(
            ModelListing(
                model_id=model_id,
                status="current",
                limits=limits,
                label=model_id,
            )
        )
    rows.sort(key=lambda r: (_STATUS_RANK.get(r.status, 2), r.model_id))
    return rows


def model_status(model_id: str) -> str:
    """``current`` / ``legacy`` / ``deprecated`` for a model id.

    An id we have never heard of is ``current``: the fallback path already
    warns about it, and calling an unknown model "deprecated" would put a
    misleading replacement in front of the operator.
    """
    for candidate in _registry_candidates(model_id):
        limits = _MODEL_REGISTRY.get(candidate)
        if limits:
            return limits.status
    return "current"


# ─── Vision capability ───────────────────────────────────────────────
#
# Three states, not two. "We have never established anything about this model"
# is a different fact from "this model cannot see", and collapsing them is how
# `view_image` would start withholding pictures from a multimodal model that
# simply is not in the curated table. `unknown` keeps today's behaviour (send
# the blocks, say so) while `rejects` switches to the local description.

#: Models this process has WATCHED a provider refuse an image for, canonicalised
#: so the request form and the response form are the same key. Process-local and
#: deliberately not persisted: a provider adding vision to a model should not be
#: overridden by something this box learned last month. It only ever grows
#: within one process, and it only ever revokes.
_image_rejectors: set[str] = set()

#: The model the current task is actually dialling, so a tool handler can ask
#: what its OWN caller can see. A ContextVar for the same reason the watchdog
#: is one: one LLM client serves every concurrent run, and an instance attribute
#: would hand one run's model to another run's tool call.
_active_model: ContextVar[str] = ContextVar("robothor_active_model", default="")


def note_active_model(model_id: str) -> Any:
    """Record which model this task is calling. Returns a reset token."""
    return _active_model.set(str(model_id or ""))


def reset_active_model(token: Any) -> None:
    """Undo a :func:`note_active_model`, ignoring a token from another context."""
    with contextlib.suppress(ValueError, LookupError):
        _active_model.reset(token)


def active_model() -> str:
    """The model this task is dialling, or ``""`` when nothing has said."""
    return _active_model.get()


def note_image_rejection(model_id: str) -> None:
    """Remember that *model_id* refused an image, for the life of this process.

    Called from ``llm_client._call_with_image_fallback`` at the one moment the
    platform ever learns this for certain: a provider answered a real request
    with a real refusal. Revocation only — there is no counterpart that grants
    the capability, because "the call did not fail" is not evidence that the
    model looked at anything.
    """
    canonical = canonical_model_id(model_id)
    if canonical:
        _image_rejectors.add(canonical)


def reset_image_discoveries() -> None:
    """Forget every runtime rejection. For tests; nothing in production calls it."""
    _image_rejectors.clear()


def image_capability(model_id: str) -> str:
    """``"accepts"``, ``"rejects"`` or ``"unknown"`` for *model_id*.

    Discovery first (it is the only evidence from a real provider), then the
    curated/plugin declaration, then ``unknown`` — which is what a model nobody
    has described gets, so a working multimodal model that simply is not in the
    table keeps being shown pictures.
    """
    if not str(model_id or "").strip():
        return "unknown"
    if canonical_model_id(model_id) in _image_rejectors:
        return "rejects"
    declared = _declared_limits(model_id)
    if declared is None:
        return "unknown"
    return "accepts" if declared.accepts_images else "rejects"


def _declared_limits(model_id: str) -> ModelLimits | None:
    """The curated or plugin entry for *model_id*, or None if nobody declared one.

    Deliberately NOT :func:`get_model_limits`: that one always answers, falling
    back to litellm's catalog and then to a conservative default whose
    ``accepts_images`` is False by construction. Reading a capability off that
    default would report every unknown model as blind.
    """
    for candidate in _registry_candidates(model_id):
        limits = _MODEL_REGISTRY.get(candidate)
        if limits:
            return limits
    ep_limits = _resolve_dynamic_endpoint_limits(model_id)
    if ep_limits is not None:
        return ep_limits
    plugin_models = _plugin_model_limits()
    for candidate in _registry_candidates(model_id):
        limits = plugin_models.get(candidate)
        if limits:
            return limits
    return None


def accepts_sampling(model_id: str) -> bool:
    """Whether a call to *model_id* may carry ``temperature``.

    Read from the declared row only, so a model nobody has described keeps its
    temperature and logs no "unknown model" warning from this question.
    """
    declared = _declared_limits(model_id)
    return declared is None or declared.accepts_sampling


def supports_cache_control(model_id: str) -> bool:
    """Whether ``model_id`` should get Anthropic-style prompt-cache content
    blocks — the ``cache_control`` conversion in ``LLMClient._build_llm_kwargs``.

    Replaces the historical ``model.startswith("anthropic/")`` gate with a
    catalog-driven capability lookup so caching follows fleet model changes
    instead of a string prefix.

    Order:
    1. Curated ``_MODEL_REGISTRY`` override (``ModelLimits.supports_cache_control``,
       when explicitly set) — always wins, including for OpenRouter ids.
    2. OpenRouter-prefixed models default to False. OpenRouter proxies models
       through its OpenAI-compatible completion path, which chokes on mixed
       text/``cache_control`` content blocks and breaks tool_use/tool_result
       pairing — this holds even for ``openrouter/anthropic/*``, where
       litellm's catalog reports the underlying Claude model supports prompt
       caching, but OpenRouter's transport doesn't accept our content-block
       format for it. (Historically documented at the old gate's call site in
       ``llm_client.py``; this is now the single source of truth.)
    3. Gemini on Google's own routes (``gemini/``, ``vertex_ai/gemini…``)
       defaults to False. litellm turns a ``cache_control`` marker there into
       Gemini *explicit* context caching, which the API refuses below 4,096
       tokens and always alongside tools or a system instruction — every
       agent call. Gemini caches implicitly; it needs no marker.
    4. litellm's bundled ``supports_prompt_caching`` — safe against unmapped
       custom providers (e.g. ``codex/*``, a subscription provider litellm
       doesn't catalog; it reports False rather than raising).
    5. Default False.

    Deliberately NO ``anthropic/``-prefix fallback: litellm returns False
    both for models explicitly marked unsupported and for ids it simply
    hasn't mapped, and the two are indistinguishable from the return value —
    a prefix fallback that treats False as "catalog lag, assume True" would
    also flip genuinely unsupported models to True, making this an
    untrustworthy capability oracle. If a newly-released direct-Anthropic
    fleet model lags litellm's catalog, pin it with a curated
    ``supports_cache_control=True`` override in ``_MODEL_REGISTRY``.
    """
    limits = _MODEL_REGISTRY.get(model_id)
    if limits is not None and limits.supports_cache_control is not None:
        return limits.supports_cache_control

    if model_id.startswith("endpoint/"):
        from robothor.engine.endpoints import EndpointProtocol, resolve_endpoint

        resolved = resolve_endpoint(model_id)
        if resolved is None:
            return False
        spec, upstream = resolved
        if spec.protocol is EndpointProtocol.ANTHROPIC:
            return True
        if spec.protocol is EndpointProtocol.LITELLM:
            return supports_cache_control(upstream)
        return False

    if model_id.startswith("openrouter/"):
        return False

    if is_gemini_route(model_id):
        return False

    return _cache_control_from_litellm(model_id)


def is_gemini_route(model_id: str) -> bool:
    """A Gemini model on Google's own routes (``gemini/…``, ``vertex_ai/gemini…``).

    Not ``openrouter/google/…``, which speaks OpenRouter's dialect, and not
    Anthropic models served through ``vertex_ai/``.
    """
    return model_id.startswith("gemini/") or model_id.startswith("vertex_ai/gemini")


@lru_cache(maxsize=256)
def _cache_control_from_litellm(model_id: str) -> bool:
    """litellm's ``supports_prompt_caching`` lookup, cached and exception-safe."""
    try:
        from litellm.utils import supports_prompt_caching

        return bool(supports_prompt_caching(model=model_id))
    except Exception as e:  # noqa: BLE001 — litellm may raise for unusual ids
        logger.debug(
            "supports_prompt_caching lookup failed for '%s': %s",
            sanitize_log(model_id),
            e,
        )
        return False


@contextlib.contextmanager
def _quiet_litellm() -> Iterator[None]:
    """Registering a model litellm's map lacks is the point; its warning is not.

    ``litellm.register_model`` logs "not in built-in cost map" at WARNING for
    every id it does not already know -- which is precisely the set we seed
    (a stealth preview, a deprecated fallback kept for reference, a floating
    alias). Three warnings at every engine start, read by the operator as
    trouble. Real errors still surface: only WARNING and below are held.
    """
    lg = logging.getLogger("LiteLLM")
    previous = lg.level
    lg.setLevel(logging.ERROR)
    try:
        yield
    finally:
        lg.setLevel(previous)


def _register_reasoning_capability() -> None:
    """Tell litellm which curated models reason, so ``thinking`` is accepted.

    ``llm_client._build_kwargs`` attaches an Anthropic-style ``thinking`` block
    whenever a model's :class:`ModelLimits` says ``supports_thinking``. litellm
    honours that parameter only for models its own *bundled* cost map marks
    ``supports_reasoning``, and a model registered the week it launches is
    never in that bundled map yet. The call then fails in-process with
    ``UnsupportedParamsError`` before it reaches OpenRouter — not a degraded
    answer, no answer at all, on every request. On 2026-09-11
    ``openrouter/deepseek/deepseek-v4.1-flash`` failed 100% of its benchmark
    tasks this way (three consecutive failures also tripped the model breaker)
    while ``mimo-v2.5`` and ``glm-5.3-flash`` beside it passed, for no reason
    other than litellm's bundled map already knowing those two.

    Two deliberate choices:

    * **Not gated on rip 17.** That flag chooses where *pricing* comes from.
      This is a precondition for the request being made at all, and rip 17 is
      off on this instance — a fix that only ran with the flag on would have
      been inert exactly where the failure was.
    * **Widens only.** A curated ``supports_thinking=False`` publishes nothing.
      The engine does not send ``thinking`` for such a model anyway, so
      writing a ``False`` could only take a working parameter away from some
      other caller on no evidence. litellm's map stays the authority for
      everything we have not explicitly marked.

    ``register_model`` merges into an existing entry rather than replacing it,
    so a model litellm already prices keeps its costs and cache fields.
    """
    import litellm

    payload = {
        model_id: {"supports_reasoning": True}
        for model_id, limits in _MODEL_REGISTRY.items()
        # codex/* is a custom subscription provider litellm does not catalog.
        if limits.supports_thinking and not model_id.startswith("codex/")
    }
    if payload:
        with _quiet_litellm():
            litellm.register_model(payload)


#: Providers whose rows are published to litellm with tool support, and the
#: provider name litellm's own catalog files their models under.
_TOOL_CAPABLE_PROVIDERS = {"openai": "openai", "vertex_ai": "vertex_ai-language-models"}


def _register_tool_capability() -> None:
    """Tell litellm that a curated direct-provider row takes tools.

    litellm gates ``tool_choice`` for OpenAI reasoning models on its catalog's
    ``supports_tool_choice``, looked up under the bare id. A model the bundled
    catalog does not list is refused with ``UnsupportedParamsError:
    ['tool_choice']`` before the request leaves the process, unless parameter
    dropping happens to be switched on by the environment. The registry knows
    these models take tools; the call must not depend on an env var.

    Widens only, and only for ids litellm does not catalogue (no
    ``litellm_provider`` on its entry): a model litellm knows keeps its own
    answer. Each row is published under its routed id and its bare id.
    """
    import litellm

    payload: dict[str, dict[str, Any]] = {}
    for model_id in _MODEL_REGISTRY:
        provider, _, bare = model_id.partition("/")
        catalog_provider = _TOOL_CAPABLE_PROVIDERS.get(provider)
        if not bare or catalog_provider is None:
            continue
        for key in (model_id, bare):
            if (litellm.model_cost.get(key) or {}).get("litellm_provider"):
                continue
            payload[key] = {
                "litellm_provider": catalog_provider,
                "mode": "chat",
                "supports_function_calling": True,
                "supports_tool_choice": True,
            }
    if payload:
        with _quiet_litellm():
            litellm.register_model(payload)


def register_pricing_with_litellm() -> None:
    """Seed litellm's cost table so ``completion_cost`` prices our models.

    When catalog-backed mode (Rip 17 / G6) is on, registers EVERY model in the
    curated ``_MODEL_REGISTRY`` from that single source — ending the historical
    drift where a separate hand-maintained dict in runner.py held divergent
    prices. When off, registers the legacy two-model dict to preserve exact
    prior behavior until the flag is flipped.

    It also publishes ``supports_reasoning`` — see
    :func:`_register_reasoning_capability`, which runs either way.
    """
    import litellm

    from robothor.engine.feature_flags import catalog_backed_models_enabled

    if catalog_backed_models_enabled():
        with _quiet_litellm():
            litellm.register_model(
                {
                    model_id: {
                        "max_tokens": limits.max_input_tokens,
                        "input_cost_per_token": limits.input_cost_per_token,
                        "output_cost_per_token": limits.output_cost_per_token,
                        "supports_reasoning": limits.supports_thinking,
                    }
                    for model_id, limits in _MODEL_REGISTRY.items()
                    # codex is subscription-billed ($0) — leave it out of litellm pricing.
                    if not model_id.startswith("codex/")
                }
            )
    else:
        # Legacy block (verbatim prior behavior) — kept until Rip 17 is enabled.
        with _quiet_litellm():
            litellm.register_model(
                {
                    "openrouter/xiaomi/mimo-v2-pro": {
                        "max_tokens": 1000000,
                        "input_cost_per_token": 0.000001,
                        "output_cost_per_token": 0.000003,
                    },
                    "openrouter/anthropic/claude-sonnet-4.6": {
                        "max_tokens": 200000,
                        "input_cost_per_token": 0.000003,
                        "output_cost_per_token": 0.000015,
                    },
                }
            )

    _register_tool_capability()
    # Last, so it is the final word on the capability under either branch.
    _register_reasoning_capability()


# Reasoning-effort → thinking-token budget. Promotes the single global
# THINKING_BUDGET_TOKENS into a per-agent setting (AgentConfig.reasoning_effort).
_REASONING_BUDGETS: dict[str, int] = {
    "low": 2_000,
    "medium": THINKING_BUDGET_TOKENS,  # 10_000 — preserves the prior default
    "high": 24_000,
    "max": 48_000,
}


def reasoning_budget_tokens(effort: str) -> int:
    """Thinking-token budget for a reasoning-effort level (default medium)."""
    return _REASONING_BUDGETS.get((effort or "medium").strip().lower(), THINKING_BUDGET_TOKENS)


# Per-run reasoning effort. A ContextVar so concurrent runs (each its own asyncio
# task) don't race; set by the runner at run start, read when building thinking kwargs.
_reasoning_effort_ctx: ContextVar[str] = ContextVar("reasoning_effort", default="medium")


def set_reasoning_effort(effort: str) -> None:
    """Set the reasoning effort for the current run's task context."""
    _reasoning_effort_ctx.set(effort or "medium")


def current_reasoning_effort() -> str:
    """The reasoning effort of the current run (``medium`` by default).

    The EFFORT, not a token count: a thinking budget only means something
    against the ``max_tokens`` of the call it rides on, and that is known to
    the kwargs builder, not here. See ``llm_client._thinking_budget``.
    """
    return _reasoning_effort_ctx.get()


# Per-run service tier, carried the same way as the reasoning effort: set by
# the runner at run start, read wherever a call's kwargs are finished.
_service_tier_ctx: ContextVar[str] = ContextVar("service_tier", default="default")
_prompt_cache_key_ctx: ContextVar[str] = ContextVar("prompt_cache_key", default="")


def set_service_tier(tier: str) -> None:
    """Set the service tier for the current run's task context."""
    _service_tier_ctx.set((tier or "default").strip().lower())


def current_service_tier() -> str:
    """The service tier of the current run: ``default``, ``priority``, or ``flex``."""
    return _service_tier_ctx.get()


def set_prompt_cache_key(tenant_id: str, agent_id: str) -> None:
    """Set the OpenAI prompt-cache routing key (``tenant_id:agent_id``) for this run."""
    t = (tenant_id or "").strip()
    a = (agent_id or "").strip()
    _prompt_cache_key_ctx.set(f"{t}:{a}" if t and a else "")


def current_prompt_cache_key() -> str:
    """The OpenAI prompt-cache key for the current run, or ``""`` when unset."""
    return _prompt_cache_key_ctx.get()


def apply_run_model_settings(agent_config: AgentConfig) -> None:
    """Publish an agent's per-run model settings for every call its run makes.

    Task-local, so concurrent runs do not race: the reasoning effort sizes the
    thinking budget, and the service tier picks the provider's lane. A run
    inside a run shares its parent's task; :func:`run_scoped` is what hands the
    parent its own settings back.
    """
    set_reasoning_effort(agent_config.reasoning_effort)
    set_service_tier(agent_config.service_tier)


_P = ParamSpec("_P")
_R = TypeVar("_R")


def run_scoped(run: Callable[_P, Awaitable[_R]]) -> Callable[_P, Awaitable[_R]]:
    """Give the caller back its own run settings when ``run`` ends.

    A single spawned sub-agent, and a benchmark run, are awaited inline in the
    parent's task rather than in one of their own, so the child's
    :func:`apply_run_model_settings` wrote over the parent's values and nothing
    put them back: for the rest of its run the parent reasoned at the child's
    effort and was billed for, or dropped out of, the child's service tier.
    """

    @wraps(run)
    async def scoped(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        effort = _reasoning_effort_ctx.get()
        tier = _service_tier_ctx.get()
        cache_key = _prompt_cache_key_ctx.get()
        try:
            return await run(*args, **kwargs)
        finally:
            _reasoning_effort_ctx.set(effort)
            _service_tier_ctx.set(tier)
            _prompt_cache_key_ctx.set(cache_key)

    scoped.__run_scoped__ = True  # type: ignore[attr-defined]
    return scoped


def current_thinking_budget() -> int:
    """Thinking-token budget for the current run's reasoning effort."""
    return reasoning_budget_tokens(_reasoning_effort_ctx.get())


def compute_token_budget(model_id: str, max_iterations: int) -> int:
    """Compute estimated token budget for observability/tracking.

    This is NOT enforced as a hard limit. Used for:
    - Soft warnings when approaching 80% usage
    - Post-run analytics (budget_exhausted flag)
    - Sub-agent budget cascade (tracking only)

    Returns 0 (unlimited) if max_iterations is 0.
    """
    if max_iterations <= 0:
        return 0
    limits = get_model_limits(model_id)
    return limits.max_input_tokens * max_iterations


def get_output_tokens(model_id: str, estimated_input_tokens: int = 0) -> int:
    """Calculate the output token limit for a model given estimated input.

    Returns min(default_output, max_output, remaining_window) so the
    output request never overflows the context window.
    """
    limits = get_model_limits(model_id)

    # Remaining window after input
    remaining = limits.max_input_tokens - estimated_input_tokens
    if remaining <= 0:
        # Context is already full — request minimum to get a response
        return min(1024, limits.max_output_tokens)

    return min(limits.default_output_tokens, limits.max_output_tokens, remaining)


def tempo_factor(model_id: str) -> float:
    """How much slower than the calibration baseline this model answers.

    Budgets in manifests were written against cloud latency. Rather than
    re-tune 20 manifests every time the fleet changes model, scale them by the
    model's own registered time-to-first-token.

    Never returns less than 1.0: a manifest number is a FLOOR, and a fast model
    must not silently shrink a budget an operator chose deliberately.
    Unknown models fall back to the registry default, i.e. exactly 1.0.
    """
    try:
        hint = get_model_limits(model_id).ttft_hint_ms
    except Exception:  # noqa: BLE001 - an unknown model is baseline, not an error
        return 1.0
    if not hint or hint <= 0:
        return 1.0
    return max(1.0, hint / _TTFT_BASELINE_MS)


def chain_tempo_factor(models: Sequence[str]) -> float:
    """Tempo of the slowest model a run could fall through to.

    Computed once from the WHOLE configured chain rather than retuned when the
    chain advances. ``_with_last_resort`` guarantees the local tier terminates
    every chain, so sizing by the slowest member means a cloud->local fallback
    finds its budgets already correct. That beats a mid-run rescale three ways:
    nothing mutates a deadline the run is already relying on, the loop's cached
    wall-clock deadline stays valid, and there is no code path that can fail to
    fire.
    """
    factors = [tempo_factor(m) for m in models if m]
    return max(factors) if factors else 1.0
