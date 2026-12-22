# Models

Genus OS talks to language models through one registry,
`robothor/engine/model_registry.py`. Every id the platform will dial is declared
there with its context window, output ceiling, per-token prices and whether it
is a reasoning ("thinking") model. Anything not declared falls back to
conservative limits and is not offered anywhere a person picks a model.

## The stack today (2026-09-11)

| Role | Model id | Notes |
|---|---|---|
| Fleet primary (shipped default) | `openrouter/xiaomi/mimo-v2.5` | 1M context, tools, reasoning, cheapest cached input |
| Candidate primary | `openrouter/deepseek/deepseek-v4.1-flash` | 1M context, tools, reasoning, image input; launched 2026-09-10 |
| Value alternative | `openrouter/z-ai/glm-5.3-flash` | 1.3M context, tools, reasoning; verbose by default |
| Budget worker | `openrouter/~deepseek/deepseek-v4-flash-latest` | floating alias — never a primary for an interactive agent |
| Escalation | `openrouter/xiaomi/mimo-v2.5-pro`, `openrouter/deepseek/deepseek-v4-pro` | judge and hard tasks |
| On-device tier | `ollama_chat/qwen3.8:27b` | appended to every chain; the only defence against a capped key |

The instance's actual default lives in `docs/agents/_defaults.yaml` (instance
data, not in git): `model.primary` and `model.fallbacks`. Change it there, or
with `scripts/set-fleet-model.py`, and restart the engine — or use **Save
default** on the dashboard's Providers page, which has the engine write the
file into its own manifest directory and reload it, with no restart. A per-chat override
(`chat_sessions.model_override`, set by the Telegram `/model` picker) beats the
manifest for that chat until it is cleared.

## Status of an entry

Each registry entry carries `status`:

- `current` — offered in every picker, recommended.
- `legacy` — still valid and resolvable, offered after the current ones, not recommended for new agents.
- `deprecated` — resolvable so old manifests keep loading, withheld from every picker; the manifest validator warns and names `replaced_by`.

Ids that disappear from the provider are marked `deprecated` the day it is
noticed (2026-09-11: `openrouter/stealth/ox-alpha` and `openrouter/xiaomi/mimo-v2-pro`
left OpenRouter). Do not delete an entry: an agent manifest may still reference it.

## Reasoning models and the client library

The OpenRouter client (litellm) only forwards the `thinking` parameter for models
its own bundled table marks as reasoning-capable. A newly released model is not
in that table, so a registry entry with `supports_thinking: True` would make
every call fail with `UnsupportedParamsError` until the library ships an update.
`register_pricing_with_litellm()` therefore publishes `supports_reasoning` for
every thinking model in the registry, unconditionally; the test suite asserts it
for each such entry. Register the model here and it works the same day.

### OpenAI reasoning models

A reasoning model on the OpenAI API itself (`openai/gpt-5…`, an o-series model,
or the same id without the `openai/` prefix) takes a different request shape.
The engine sends it `reasoning_effort` instead of the `thinking` block, which the
client library refuses for OpenAI, and sends no `temperature`, which OpenAI
rejects for these models. The effort follows the agent's own reasoning-effort
setting: `low`, `medium` and `high` pass through, `max` becomes `xhigh` only
where the library's catalog says the model offers it (otherwise `high`), and the
re-ask after a reasoning-only reply uses `low`. The model is recognised as
reasoning from its registry entry or, failing that, the library's catalog, so a
model with no entry still gets the right shape. OpenRouter's `openrouter/openai/…`
routes and `codex/…` are unaffected.

OpenAI accepts at most 128 tools on one request. An agent with broad tool access
can exceed that; deferred tool loading keeps the
advertised set small.

The registry carries four models on the OpenAI API, each also under the bare id
the API reports back on a response:

| Model id | Window the engine sizes to | Output | Price per 1M tokens (input / cached input / cache write / output) |
|---|---|---|---|
| `openai/gpt-5.6-luna` | 922,000 | 128,000 | $0.20 / $0.02 / $0.25 / $1.20 |
| `openai/gpt-6-luna` | 922,000 | 128,000 | $0.10 / $0.01 / $0.125 / $0.50 |
| `openai/gpt-6.2-sol` | 272,000 | 128,000 | $2.00 / $0.10 / $2.50 / $10.00 |
| `openai/gpt-6.2-astra` | 272,000 | 128,000 | $8.00 / $0.40 / $10.00 / $40.00 |

All four take images and are billed at twice these prices on the priority
tier. GPT-6.2 Sol accepts up to 922,000 input tokens and GPT-6.2 Astra up to
1,050,000, but on both a request above 272,000 is billed at twice the input
rate and 1.5 times the output rate for the whole request. The registry has no
field for a tiered price, so their entries size the window to that boundary:
compaction fires long before it, and the ceiling the engine enforces after
compaction keeps every request below it.

### Gemini on Vertex AI

The registry carries five Gemini models on Vertex AI, each also under the bare
id Vertex reports back on a response. Prices are the standard tier on the
global endpoint; a regional endpoint costs 10% more.

| Model id | Context | Output | Price per 1M tokens (input / cached input / output) |
|---|---|---|---|
| `vertex_ai/gemini-3.8-flash` | 1,048,576 | 65,536 | $0.75 / $0.075 / $3.75 |
| `vertex_ai/gemini-4-hydrogen` | 1,048,576 | 65,536 | $1.50 / $0.075 / $7.50 |
| `vertex_ai/gemini-4-neon` | 1,048,576 | 65,536 | $3.00 / $0.15 / $15.00 |
| `vertex_ai/gemini-4-argon` | 1,048,576 | 32,768 | $4.00 / $0.20 / $20.00 |
| `vertex_ai/gemini-4-carbon` | 1,048,576 | 32,768 | $4.00 / $0.20 / $20.00 |

A Gemini 4 model's context is shared by input and output. Argon and Carbon
return at most 32,768 tokens on a call that is not streamed, so their entries
use that ceiling. All five take tools, `tool_choice` and the JSON response
format, and are sent no thinking parameter: each thinks at its own default
level. Argon and Carbon ignore sampling parameters, so the engine sends them no
`temperature`.

The client library refuses `tool_choice` for an OpenAI reasoning model its
bundled catalog does not list, unless parameter dropping is switched on. At
start the engine tells the library that each OpenAI and Vertex AI entry it
carries takes tools, for ids the catalog does not list, so a call does not depend
on that setting. A model the catalog does list keeps the catalog's answer.

### Service tier

Shared pay-as-you-go capacity is first come, first served, so a standard
request waits when the provider is busy. Some providers sell a faster lane per
request. `model.service_tier: priority`, in a manifest or in the fleet defaults,
asks for it on every call a run makes: the agent loop and the planning,
verification and compaction calls around it.

```yaml
model:
  primary: openai/gpt-6-luna
  service_tier: priority   # default | priority
```

Today the setting reaches the OpenAI API only (`openai/…` and bare `gpt-…`
ids), as `service_tier="priority"`; OpenAI bills that lane at a multiple of the
standard price. A call is recorded at the tier its response reports, and at the
tier the request asked for when the response does not say, which is the case for
every agent turn that carries tools: recorded cost can overstate such a call if
the provider served it on the standard lane, never understate it. That is
decided where the call is sent, so a call on a route that was never sent the
tier is never recorded as priority, whatever model id its response carries.
Every other route is sent nothing, including a fallback in the same chain, so
adding the setting to a mixed chain is safe. The dashboard canvas runs outside
any agent's run and stays on the standard lane.

### A different chain per trigger

A manifest's `when:` clauses override its configuration for one trigger type,
applied per run. An interactive chat can take a stronger model on the priority
lane while the same agent's scheduled runs stay on the cheap chain:

```yaml
when:
  - trigger_type: webchat
    overrides:
      model:
        primary: openai/gpt-6.2-sol
        fallbacks: [openai/gpt-6-luna]
        service_tier: priority
```

A run of any other trigger type (here a hook, a cron or a manual run) keeps the
chain from the manifest and the instance's fleet defaults. The trigger types are
`cron` (scheduled, heartbeat, worker and ambient runs), `hook`, `event`,
`manual`, `telegram`, `webchat`, `slack`, `workflow`, `sub_agent`,
`federation`, `webhook`, `ide`, `channel_event` and `channel`. Pages that show an
agent's configuration outside a run, such as the doctor or the admin pages,
show it without the clauses.

## Prompt caching

Providers cache a request's prefix, so whatever changes from one run to the next
has to come after whatever does not. The engine's system prompt ends with a
`Current time:` line, and the session's system message also carries the per-run
task-context record (run id, request, objective). On the wire both move out of
the system prompt into one `[engine]` turn just before the latest user message,
never into the operator's own text. The session keeps the record in its own
system message, where compaction and its readers expect it; only the request
sent to the provider changes. The system prompt (guardrail summary included),
the tool list and the earlier conversation then stay byte-identical between
turns. What each route gets on top:

| Route | Caching | What the engine sends |
|---|---|---|
| Anthropic direct (`anthropic/…`) | explicit breakpoints | `cache_control` on the last tool, the system prompt, and the last user or tool message before the final two turns (three of the four allowed) |
| Other Claude routes the library marks cacheable (`vertex_ai/claude…`, `bedrock/…`) | explicit | the system-prompt breakpoint only |
| OpenAI (`openai/…`, `azure/…`, bare `gpt-…`) | automatic for prefixes of 1024+ tokens | no `cache_control` |
| Gemini (`gemini/…`, `vertex_ai/gemini…`) | implicit | no `cache_control` (a marker would request explicit context caching, which Gemini refuses on agent calls) |
| OpenRouter (`openrouter/…`) | whatever the upstream does | no `cache_control` |
| Amazon Nova on Bedrock (`bedrock/…amazon.nova…`) | not requested | no `cache_control` (not measured on this route) |

The time turn is sent as role `developer`; on Anthropic and Gemini it is
rewritten to a user turn like every other engine turn. The cache-hit rate is in
the run's `cache_read_tokens` and the emitted cache-hit-rate metric.

## Where models are chosen

| Surface | Source |
|---|---|
| Telegram `/model` keyboard | `AVAILABLE_MODELS` in `robothor/engine/telegram_handlers.py` (checked against the registry by tests; deprecated ids are never listed) |
| New-instance wizard default | `openrouter/xiaomi/mimo-v2.5` |
| Benchmark judge default | `openrouter/xiaomi/mimo-v2.5-pro` (every shipped suite pins its judge explicitly) |
| Fleet default | `docs/agents/_defaults.yaml` on the instance (`model.primary`, `model.fallbacks`, and optional `models.tiers.{fast,standard,reasoning}`) |

### Unified model tiers (`models.tiers`)

Instances can declare fleet-wide tier assignments in `docs/agents/_defaults.yaml`:

```yaml
models:
  tiers:
    fast: vertex_ai/gemini-2.5-flash
    standard: openai/gpt-5
    reasoning: anthropic/claude-sonnet-4-6
```

Engine subsystems resolve models in order **explicit override → configured tier → caller fallback**:
- **Planner, replanner, verifier (`v2.verification_model`), compaction (`model.compaction`), LiteLLM memory generation, and lightweight workflow `llm`/`classify` steps** default to `models.tiers.fast`. (`RouteConfig.model_tier` and `resolve_route_model()` expose an opt-in helper for callers that want tier-based routing on simple turns without changing default main-loop models.)
- **Judge and buddy critic** resolve `models.tiers.reasoning` (or `models.tiers.standard`), then the first model of the fleet's own chain (`model.primary`, else `ROBOTHOR_LAST_RESORT_MODEL`). Their built-in default is an outside model and applies only when the instance configures none of these. A grader should differ from the agent it grades, and a review tier is how you arrange that: without one, agents on the fleet default are graded by their own model.
- **`analyze_pdf`** names no model: a question about a PDF's text walks the fleet's chain, and scanned pages go to the instance's [vision model](TOOLS.md#pdfs-analyze_pdf).
- **Prefix-cache preservation**: plan-mode, deep-plan, and execution-mode preambles are delivered in the `developer` (`ENGINE_CONTEXT_ROLE`) turn instead of mutating the static `system` message, and background review forks reuse the parent session's cached system prompt via `system_prompt_override`.

Changing the fleet default is decided by a matched benchmark through the real
tools (`docs/benchmarks/`), never by a single run: run-to-run noise on this
harness has been measured at ±9 points.
