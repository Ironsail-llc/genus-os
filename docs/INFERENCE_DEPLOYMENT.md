# Inference Deployment Topologies

Genus OS uses a unified, protocol-agnostic inference plane that supports every
major local and cloud backend — OpenAI `/v1` servers (vLLM, SGLang,
`llama-server`, Ollama `/v1`, LM Studio, MLX, self-hosted GPU clusters),
Anthropic Messages (`/v1/messages`), native Ollama (`/api/chat`), Google Gemini,
and any LiteLLM provider (AWS Bedrock, Google Vertex AI, Azure OpenAI,
OpenRouter, Cohere, Mistral, DeepSeek, etc.) — through a single declarative
endpoint registry.

## Endpoint Registry (`ROBOTHOR_INFERENCE_ENDPOINTS`)

Declare custom inference endpoints via `ROBOTHOR_INFERENCE_ENDPOINTS` (either an
inline JSON string or a path to a YAML/JSON file) and reference models in agent
manifests using the `endpoint/<endpoint_id>/<model_name>` prefix.

Each endpoint declares a `protocol` (default `openai`):

- `openai`: OpenAI `/v1/chat/completions` (vLLM, SGLang, `llama-server`, Ollama `/v1`, self-hosted cloud GPU gateways, OpenAI-compatible commercial APIs)
- `anthropic`: Anthropic Messages `/v1/messages` (direct or custom gateway; enables prompt `cache_control` and native thinking blocks)
- `ollama`: native Ollama `/api/chat` and `/api/tags` (preserves `num_ctx` and `keep_alive`)
- `gemini`: Google Gemini API (direct or custom gateway)
- `litellm`: passes `<model_name>` verbatim to LiteLLM (`bedrock/...`, `vertex_ai/...`, `azure/...`, `openrouter/...`, etc. — `base_url` and `api_key_env` are optional for IAM/ADC auth)

If `locality` is omitted on an endpoint spec, Genus OS infers `local` only for
loopback (`localhost`, `127.0.0.1`, `::1`), private RFC1918/link-local IPs, and
`.local` hostnames; all other URLs (including plain LAN hostnames such as
`http://gpu-box:8000/v1`) are inferred as non-local with an info log so cloud
endpoints can never bypass `ROBOTHOR_INFERENCE_PROFILE=local`. Set
`locality: local` explicitly for plain LAN hostnames.

For turnkey Docker Compose templates to serve your own cloud tokens, see
[Self-Hosted Cloud Tokens](SELF_HOSTED_TOKENS.md).

Example `endpoints.yaml`:

```yaml
endpoints:
  - id: local-qwen4
    base_url: http://127.0.0.1:8000/v1
    locality: local
    models:
      - Qwen4-35B-A3B
    reasoning_dialect: qwen_template
    supports_developer_role: false
    supports_images: true
    max_input_tokens: 262144
    max_output_tokens: 32768
    default_output_tokens: 8192
    ttft_hint_ms: 1800

  - id: cloud-gpu
    base_url: https://inference.example.com/v1
    api_key_env: CLOUD_GPU_API_KEY
    locality: self_hosted_cloud
    models:
      - Qwen4-35B-A3B
    reasoning_dialect: openai
    supports_developer_role: true
    supports_images: true
    supports_thinking: true
    max_input_tokens: 262144
    max_output_tokens: 32768
    default_output_tokens: 8192
    ttft_hint_ms: 1200
```

### Protocol-Aware Wire Hygiene

When dispatching `endpoint/<id>/<model>`:

- Requests translate to the declared wire protocol (`openai/<model>`,
  `anthropic/<model>`, `ollama_chat/<model>`, `gemini/<model>`, or `<model>`
  verbatim for `litellm`).
- Ollama-only kwargs (`num_ctx`, `keep_alive`) are emitted only for `ollama`
  endpoints and stripped for all other protocols.
- Anthropic `cache_control` breakpoints are enabled for `protocol: anthropic`
  and omitted for other protocols while preserving byte-stable system prompt
  prefixes (`Current time:` moves out of the system message) so vLLM and SGLang
  automatic prefix caching hits across runs.
- `reasoning_dialect` selects the right wire parameter:
  - `qwen_template` -> `extra_body.chat_template_kwargs.enable_thinking`
  - `openai` -> `reasoning_effort` (when `supports_thinking: true`)
  - `ollama` -> `reasoning_effort` (for `ollama_chat/` thinking models)
  - `anthropic` -> native `thinking` block (`budget_tokens`) with `temperature: 1.0`
  - `none` -> strips all thinking/reasoning parameters
- GPT-5.4 and later stay on `/v1/chat/completions` when the endpoint has an
  address of its own. With tools and a `reasoning_effort`, LiteLLM would call
  `/v1/responses` instead. They are sent no `temperature`, which they refuse
  beside a `reasoning_effort`.
- OpenAI and Azure want those calls on `/v1/responses`, so there they still go to
  that path. The engine knows the two by host, subdomains included:
  `api.openai.com`; `openai.azure.com`, `cognitiveservices.azure.com` and
  `services.ai.azure.com`, and the same three under `azure.us`; and the regional
  `api.cognitive.microsoft.com` and `api.cognitive.microsoft.us`. If your
  endpoint passes calls on to OpenAI or Azure unchanged, list the model as
  `responses/<model>` to have it called on `/v1/responses` too.
- Credentials resolve through `KeyPool` via `api_key_env` (supporting `_2`, `_3`
  spare key rotation). When a custom `base_url` is configured without
  `api_key_env` on `openai`/`anthropic`/`gemini` — or on `litellm` for a keyed
  provider prefix — a `"not-needed"` sentinel prevents leaking host provider
  env keys to arbitrary URLs; `ollama` and keyless IAM/ADC `litellm` prefixes
  (`bedrock/`, `vertex_ai/`) omit `api_key`.
  Endpoints with an unset or exhausted `api_key_env` are refused/skipped rather
  than leaking another provider's key.
- Local concurrency is enforced by `local_gate` (`ROBOTHOR_LOCAL_MAX_CONCURRENT`).
- For `locality: commercial` endpoints billed per token, declare
  `input_cost_per_token` and `output_cost_per_token` on the endpoint spec so
  runaway USD breakers, hourly cost caps, and per-agent `max_cost_usd`
  budgets account for spend accurately.

### Per-Model Request Defaults (`model_defaults`)

One endpoint often serves several models that each want different sampling.
`model_defaults`, keyed by the upstream model id, sets how a model is called
once, for every agent that uses it. Each model takes up to two modes:
`thinking` for normal calls, and `thinking_off` for the engine's reduced
re-ask (the call it makes with thinking turned down after a reply that held
only reasoning). Model makers often publish different sampling for each.

```yaml
endpoints:
  - id: gateway
    base_url: https://inference.example.com/v1
    api_key_env: GATEWAY_API_KEY
    reasoning_dialect: qwen_template
    models:
      - example-reasoning-model
      - example-hosted-model
    model_defaults:
      example-reasoning-model:
        thinking:
          temperature: 1.0
          top_p: 0.95
          top_k: 20
          min_p: 0.0
          chat_template_kwargs:
            reasoning_effort: medium
        thinking_off:
          temperature: 0.7
          top_p: 0.8
          top_k: 20
          presence_penalty: 1.5
```

- Settings: `temperature`, `top_p`, `top_k`, `min_p`, `presence_penalty`,
  `frequency_penalty`, `repetition_penalty` (numbers) and
  `chat_template_kwargs` (a mapping). `top_k`, `min_p`, `repetition_penalty`
  and `chat_template_kwargs` are not OpenAI parameters; they are sent through
  `extra_body`, so they arrive as top-level fields of the request body.
- Temperature precedence: a `temperature` set on the agent manifest's `model:`
  block wins, then the endpoint's default for the model and mode, then the
  engine's `0.3`. A manifest that sets `temperature: 0.3` counts as set.
  Engine helpers that choose their own temperature (compaction, planning,
  judging) keep it and take the other defaults.
- Each call takes the defaults of the model it actually goes to, so a run that
  falls back from one model to another switches settings with it.
- `chat_template_kwargs` merge key by key with what `reasoning_dialect`
  produces; the block's keys win on a normal call. On a `thinking_off` call
  `enable_thinking` is always `false`, whatever the block says.
- Models without an entry (here `example-hosted-model`) are sent exactly as
  before. An invalid entry (unknown mode or setting, a non-number, a
  `chat_template_kwargs` that is not a mapping) logs a warning and is ignored;
  the rest of the endpoint loads as usual.

### Answering People First (`service_class`)

A shared gateway can answer a person's chat before a nightly sweep, but only if
it is told which is which. When yours reads a request header for that, name the
header on the endpoint:

```yaml
endpoints:
  - id: gateway
    base_url: https://inference.example.com/v1
    api_key_env: GATEWAY_API_KEY
    models:
      - example-model
    service_class:
      header: X-Service-Class      # the header your gateway reads
      interactive: interactive     # optional; these are the defaults
      background: background
```

Every chat-model call to that endpoint then carries the header, on any
`protocol`:

- **Interactive** is a turn a person is waiting on: web chat, Telegram, Slack,
  plugin channels, the IDE, and runs started by hand. The sub-agents, plan
  steps, compaction and retries inside that turn are interactive too, and so
  are the description of a photo sent in Telegram, dashboard completions and
  the doctor's one-token probe.
- **Background** is everything else: scheduled, hook, event and workflow runs,
  a room's scheduled updates, channel wakes, a task continued after a repair,
  maintenance, memory extraction (also when a chat asked for it and was told it
  is queued), and benchmark runs, even one started from a chat. Work left running after a
  turn has ended is background, and so is any call that does not say.
- A fallback to another endpoint sends what that endpoint declares. An endpoint
  without `service_class` is sent nothing new.
- Memory generation with `ROBOTHOR_MEMORY_GENERATION_BASE_URL`, and image
  description, dial a URL rather than an `endpoint/` model. They send the
  header when that URL belongs to a declared endpoint with `service_class`.
- Embedding and reranking requests do not carry it.
- An invalid entry (no header, a header the request itself needs such as
  `Authorization`, an unknown key, an empty value) logs a warning and is
  ignored; the rest of the endpoint loads as usual.

Use a gateway key that is allowed interactive traffic. Background work asks for
less than the key permits, which a gateway can always honour; a background-only
key would leave people waiting behind it.

### Auxiliary Planes (Embeddings, Reranking, Memory)

All auxiliary planes are equally protocol-agnostic:

- **Embeddings (`ROBOTHOR_EMBEDDING_PROTOCOL`)**: `auto` (default), `ollama`
  (`/api/embed`), `openai` (batched `/v1/embeddings` for vLLM, Infinity, TEI,
  `llama-server`, Ollama `/v1`, or cloud gateways), or `litellm` (AWS Bedrock
  Titan, Google Vertex/Gemini, Cohere, Voyage, Mistral, Azure, etc.). Failover
  strictly enforces matching non-empty `ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID` and
  `ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID`.
- **Reranking (`ROBOTHOR_RERANKER_PROTOCOL`)**: `cohere_v1` (batched
  `/v1/rerank` for Cohere, Jina, vLLM, Infinity, TEI), `llama_rerank` (raw
  logits with deterministic logistic sigmoid), `litellm` (Bedrock Rerank,
  Cohere, Jina, Together, Voyage), `ollama_logprob`, or `none` (zero HTTP).
- **Memory Generation (`ROBOTHOR_MEMORY_GENERATION_PROVIDER`)**: `ollama`,
  `openrouter`, `litellm` (Anthropic, Gemini, Bedrock, Azure, etc.), or
  `openai_compat` (any local or self-hosted `/v1/chat/completions` server).

## The Three Topologies (`ROBOTHOR_INFERENCE_PROFILE`)

### 1. Cloud-Only (`ROBOTHOR_INFERENCE_PROFILE=cloud`)

For containerized or Kubernetes deployments with no local GPU:

- Host capability discovery skips `systemctl show ollama.service` and
  `/sys/class/thermal` sensor probes.
- Readiness (`/ready`) and `genus doctor` do not require Ollama.
- Local thermal/queue spillover never runs.
- Point `ROBOTHOR_INFERENCE_ENDPOINTS` at a self-hosted cloud GPU cluster or
  optional upstream token gateway (Bifrost or LiteLLM proxy), or use commercial
  providers directly (`openrouter/*`, `openai/*`, `anthropic/*`).

```bash
export ROBOTHOR_INFERENCE_PROFILE=cloud
export ROBOTHOR_INFERENCE_ENDPOINTS=/etc/robothor/endpoints.yaml
```

### 2. Hybrid (`ROBOTHOR_INFERENCE_PROFILE=hybrid`)

Local GPU primary for low-cost day-to-day execution, paired with a self-hosted
cloud token gateway and commercial fallback for burst load or thermal pressure:

- Hybrid spillover is strictly opt-in: it activates only when
  `ROBOTHOR_INFERENCE_PROFILE=hybrid` is explicitly set or at least one
  `self_hosted_cloud` endpoint is configured. Unconfigured installs keep
  existing wait-on-local-slot behavior.
- Routine `normal` and `background` turns check `local_gate.is_hot_or_busy(lane)`
  without blocking.
- When the local host is hot or saturated, spillover reorders the chain to prefer
  **same-model `self_hosted_cloud` first** (preserving `reasoning_content` replay
  continuity across the spillover), then other `self_hosted_cloud` endpoints, then
  `commercial` fallbacks, keeping local as the tail fallback.
- Active multi-turn loops stay sticky on the local prefix cache under queue
  contention, and spill cleanly when local is thermally paced or at critical
  heat (`>= 90C`); once spilled, subsequent turns stay sticky on the spilled
  cloud endpoint.
- `interactive` turns retain priority local access unless critical thermal
  (`>= 90C`) is reached.

```bash
export ROBOTHOR_INFERENCE_PROFILE=hybrid
export ROBOTHOR_INFERENCE_ENDPOINTS=/etc/robothor/endpoints.yaml
```

### 3. Local-Only / Air-Gapped (`ROBOTHOR_INFERENCE_PROFILE=local`)

For air-gapped or zero-egress environments:

- Spillover never routes to `self_hosted_cloud` or `commercial` endpoints — non-local
  models are filtered out of dispatch chains, vision endpoint resolution
  (including `ROBOTHOR_VISION_URL`), embeddings (`/v1/embeddings` and `litellm`),
  reranking (`/v1/rerank` and `litellm`), and memory generation (`openai_compat`
  and `openrouter`). Loopback and private RFC1918/LAN hosts remain allowed.
- Local thermal pacing (`local_gate`) throttles background and normal work cleanly
  without cloud egress.
- Configure `ROBOTHOR_VISION_URL=http://127.0.0.1:8000/v1` (or mark your local
  endpoint `supports_images: true`) so camera and `view_image` calls use the local
  OpenAI-compatible VLM endpoint.

```bash
export ROBOTHOR_INFERENCE_PROFILE=local
export ROBOTHOR_INFERENCE_ENDPOINTS=/etc/robothor/endpoints.yaml
export ROBOTHOR_VISION_URL=http://127.0.0.1:8000/v1
export ROBOTHOR_VISION_MODEL=Qwen4-35B-A3B
```

## Serving Engine Recipes

### vLLM (262K Context + Prefix Caching + Qwen Reasoning Parser)

```bash
vllm serve Qwen/Qwen4-35B-A3B \
  --host 127.0.0.1 --port 8000 \
  --max-model-len 262144 \
  --enable-prefix-caching \
  --enable-auto-tool-choice \
  --tool-call-parser hermes \
  --reasoning-parser qwen3
```

### SGLang (RadixAttention Prefix Cache)

```bash
python3 -m sglang.launch_server \
  --model-path Qwen/Qwen4-35B-A3B \
  --host 127.0.0.1 --port 8000 \
  --context-length 262144 \
  --tool-call-parser qwen25 \
  --reasoning-parser qwen3
```

### `llama-server` (`llama.cpp`)

```bash
llama-server \
  -m /var/lib/models/qwen4-35b-a3b.gguf \
  --host 127.0.0.1 --port 8000 \
  --ctx-size 262144 \
  --parallel 2 \
  --jinja
```

### Optional Upstream Token Gateway (Bifrost / LiteLLM Proxy)

For multi-team cloud GPU sharing, place Bifrost or a LiteLLM proxy in front of
your cloud GPU pool and declare it as a `self_hosted_cloud` endpoint with
`api_key_env: TOKEN_GATEWAY_API_KEY`. Genus OS handles spare key rotation via
`KeyPool` (`TOKEN_GATEWAY_API_KEY`, `TOKEN_GATEWAY_API_KEY_2`, ...).

## Benchmarking and Thermal Validation

Use `scripts/bench_inference.py` to validate throughput, prefix-cache speedup,
concurrent scaling, and tool-call JSON validity with an automatic thermal abort:

```bash
python3 scripts/bench_inference.py --dry-run --json
python3 scripts/bench_inference.py \
  --base-url http://127.0.0.1:8000/v1 \
  --model Qwen4-35B-A3B \
  --max-temp-c 84 \
  --concurrency 2
```
