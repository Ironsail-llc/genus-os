# Self-Hosted Inference & Auxiliary RAG Compose Kit

Ready-to-run templates for serving your own tokens (local or cloud GPU) and
decoupling embeddings/reranking from chat inference:

- `docker-compose.vllm.yml` — vLLM OpenAI `/v1` server with prefix caching and tool/reasoning parsers.
- `docker-compose.sglang.yml` — SGLang server with RadixAttention prefix caching.
- `docker-compose.aux-rag.yml` — Decoupled `/v1/embeddings` (`:8001`) and batched `/v1/rerank` (`:8002`) sidecars.
- `endpoints.hybrid.example.yaml` — 3-tier `ROBOTHOR_INFERENCE_ENDPOINTS` registry combining Local Tier 1, Self-Hosted Cloud Tier 2, and Commercial Tier 3.

See [Self-Hosted Cloud Tokens](../../docs/SELF_HOSTED_TOKENS.md) and
[Inference Deployment Topologies](../../docs/INFERENCE_DEPLOYMENT.md) for full
setup, TLS/tunnel exposure, Bearer key rotation, and thermal benchmarking.
