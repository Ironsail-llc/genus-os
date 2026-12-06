# Self-Hosted Cloud Tokens

Produce your own tokens on a cloud GPU node or secondary workstation and route
them cleanly into Genus OS as a `self_hosted_cloud` tier alongside local GPUs
and commercial APIs.

## Architecture

In `ROBOTHOR_INFERENCE_PROFILE=hybrid`, Genus OS routes across three tiers
in-process (zero mandatory external proxy hop):

1. **Tier 1 (`local`):** Your on-box GPU (Ollama, vLLM, SGLang, or `llama-server`) handles routine traffic at `$0` API cost.
2. **Tier 2 (`self_hosted_cloud`):** Your own remote GPU server receives overflow whenever local hits queue saturation or thermal pacing (`80C` background / `85C` normal / `90C` interactive). When Tier 1 and Tier 2 serve the same model weights, Genus OS preserves `reasoning_content` across spillover turns.
3. **Tier 3 (`commercial`):** Frontier cloud APIs (Anthropic, OpenRouter, OpenAI, Gemini, Bedrock, Vertex) act as the final resilience tier with explicit per-token cost accounting.

## 1. Launch Your Cloud Token Server

Choose either vLLM or SGLang from `infra/inference/`:

```bash
export TOKEN_GATEWAY_API_KEY="$(openssl rand -hex 32)"
export VLLM_MODEL="Qwen/Qwen4-35B-A3B"

# Option A: vLLM with prefix caching and tool/reasoning parsers
docker compose -f infra/inference/docker-compose.vllm.yml up -d

# Option B: SGLang with RadixAttention prefix caching
docker compose -f infra/inference/docker-compose.sglang.yml up -d
```

Both templates bind to `127.0.0.1:8000` by default and require
`Authorization: Bearer $TOKEN_GATEWAY_API_KEY` on every `/v1/*` request.

## 2. Expose Securely Over TLS

Never bind an inference port directly to `0.0.0.0` on the public internet. Put
one of the following in front of `127.0.0.1:8000`:

- **Private mesh / VPC (recommended):** WireGuard or Tailscale between your local host and cloud GPU node, or an internal VPC load balancer.
- **Cloudflare Tunnel + TLS:** Route `https://tokens.example.com` to `http://127.0.0.1:8000` with Bearer auth enforced at the server (and optionally Cloudflare Access service tokens).
- **Optional multi-team gateway:** If multiple teams share one GPU pool, place Bifrost or a LiteLLM proxy in front of vLLM/SGLang for per-team keys and quotas; Genus OS treats the gateway as a standard `self_hosted_cloud` endpoint.

## 3. Wire Into Genus OS

Copy `infra/inference/endpoints.hybrid.example.yaml` to
`/etc/robothor/endpoints.yaml`, replace `https://tokens.example.com/v1` with
your endpoint URL, and export:

```bash
export ROBOTHOR_INFERENCE_PROFILE=hybrid
export ROBOTHOR_INFERENCE_ENDPOINTS=/etc/robothor/endpoints.yaml
export TOKEN_GATEWAY_API_KEY="<same key as server>"
# Optional spare keys for automatic KeyPool rotation:
# export TOKEN_GATEWAY_API_KEY_2="<backup key>"
```

## 4. Decouple Embeddings & Reranking (Optional)

Run `infra/inference/docker-compose.aux-rag.yml` so RAG retrieval never queues
behind long chat generations:

```bash
docker compose -f infra/inference/docker-compose.aux-rag.yml up -d

export ROBOTHOR_EMBEDDING_PROTOCOL=openai
export ROBOTHOR_EMBEDDING_URL=http://127.0.0.1:8001/v1
export ROBOTHOR_EMBEDDING_MODEL=Qwen/Qwen3-Embedding-0.6B
export ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID=qwen3-embedding-0.6b:1024

export ROBOTHOR_RERANKER_PROTOCOL=cohere_v1
export ROBOTHOR_RERANKER_URL=http://127.0.0.1:8002/v1
export ROBOTHOR_RERANKER_MODEL=BAAI/bge-reranker-v2-m3
```

## 5. Kubernetes / Helm Configuration

For Kubernetes deployments using `helm/genus-os`, declare the inference profile
and endpoints directly under `engine.inference`:

```yaml
engine:
  inference:
    profile: cloud
    endpoints:
      - id: cloud-qwen4
        protocol: openai
        base_url: https://tokens.example.com/v1
        api_key_env: TOKEN_GATEWAY_API_KEY
        locality: self_hosted_cloud
        models: [Qwen4-35B-A3B]
```

## 6. Benchmark & Verify Observability

Run the thermal-guarded benchmark against both your local and self-hosted cloud
endpoints (including optional long-context prefix caching and auxiliary RAG):

```bash
python scripts/bench_inference.py \
  --base-url https://tokens.example.com/v1 \
  --api-key-env TOKEN_GATEWAY_API_KEY \
  --model Qwen4-35B-A3B \
  --concurrency 4 \
  --long-context-tokens 32768 \
  --embed-url http://127.0.0.1:8001/v1 \
  --embed-model Qwen/Qwen3-Embedding-0.6B \
  --rerank-url http://127.0.0.1:8002/v1 \
  --rerank-model BAAI/bge-reranker-v2-m3 \
  --json
```

Inspect live topology, endpoint counts, thermal latch state, and spillover
counters on the engine's `/health` (`inference` block) and Prometheus `/metrics`
(`robothor_inference_profile`, `robothor_inference_spillovers_total`).

See also [Inference Deployment Topologies](INFERENCE_DEPLOYMENT.md) and
[Configuration Reference](reference/configuration.md).
