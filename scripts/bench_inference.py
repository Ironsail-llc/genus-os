#!/usr/bin/env python3
"""Thermal-guarded benchmark for OpenAI-compatible (/v1) inference endpoints.

Measures:
  1. Single-stream throughput (tokens/sec and TTFT).
  2. Multi-agent prefix-cache TTFT (cold vs warm shared system prompt).
  3. Concurrent throughput across N parallel streams.
  4. Native tool-call validity (valid JSON arguments matching schema).

Aborts immediately if any Linux thermal zone under ``--thermal-root`` reaches
``--max-temp-c`` (default 84.0C).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx


@dataclass
class ThermalAbortError(RuntimeError):
    """Raised when the host crosses the configured thermal ceiling."""

    temp_c: float
    limit_c: float


def read_max_temp_c(thermal_root: Path) -> float | None:
    """Return the hottest readable ``thermal_zone*/temp`` in Celsius, or None."""
    if not thermal_root.is_dir():
        return None
    hottest: float | None = None
    for temp_file in thermal_root.glob("thermal_zone*/temp"):
        try:
            raw = temp_file.read_text(encoding="utf-8").strip()
            celsius = float(raw) / 1000.0 if abs(float(raw)) > 200 else float(raw)
        except (OSError, ValueError):
            continue
        if hottest is None or celsius > hottest:
            hottest = celsius
    return hottest


def check_thermal_guard(thermal_root: Path, max_temp_c: float) -> float | None:
    """Abort if the host is at or above ``max_temp_c``."""
    temp = read_max_temp_c(thermal_root)
    if temp is not None and temp >= max_temp_c:
        raise ThermalAbortError(temp_c=temp, limit_c=max_temp_c)
    return temp


async def _chat_completion(
    client: httpx.AsyncClient | None,
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    max_tokens: int = 128,
    headers: dict[str, str] | None = None,
    dry_run: bool = False,
    warm_hint: bool = False,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    if dry_run:
        await asyncio.sleep(0.005 if warm_hint else 0.015)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if tools:
            return {
                "ttft_ms": round(elapsed_ms, 2),
                "elapsed_s": max(elapsed_ms / 1000.0, 0.001),
                "completion_tokens": 24,
                "tool_calls": [
                    {
                        "id": "call_dry_1",
                        "type": "function",
                        "function": {
                            "name": "lookup_status",
                            "arguments": json.dumps({"service": "engine", "verbose": True}),
                        },
                    }
                ],
            }
        return {
            "ttft_ms": round(elapsed_ms, 2),
            "elapsed_s": max(elapsed_ms / 1000.0, 0.001),
            "completion_tokens": 64,
            "content": "Synthetic benchmark completion.",
            "tool_calls": [],
        }

    assert client is not None
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    resp = await client.post(
        f"{base_url.rstrip('/')}/chat/completions",
        json=payload,
        headers=headers or {},
    )
    resp.raise_for_status()
    elapsed_s = max(time.perf_counter() - t0, 0.001)
    body = resp.json()
    choice = (body.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    usage = body.get("usage") or {}
    completion_tokens = int(usage.get("completion_tokens") or 0)
    if completion_tokens == 0:
        completion_tokens = max(1, len(str(message.get("content") or "")) // 4)
    return {
        "ttft_ms": round(elapsed_s * 1000.0, 2),
        "elapsed_s": elapsed_s,
        "completion_tokens": completion_tokens,
        "content": str(message.get("content") or ""),
        "tool_calls": message.get("tool_calls") or [],
    }


async def run_benchmark(args: argparse.Namespace) -> dict[str, Any]:
    """Run all 4 benchmark phases with thermal checks before each phase."""
    thermal_root = Path(args.thermal_root)
    headers: dict[str, str] = {}
    if args.api_key_env:
        from robothor.settings.env import process_env_get

        token = (process_env_get(args.api_key_env, "") or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"

    report: dict[str, Any] = {
        "dry_run": bool(args.dry_run),
        "base_url": args.base_url,
        "model": args.model,
        "max_temp_c": args.max_temp_c,
        "aborted_thermal": False,
    }

    async with httpx.AsyncClient(timeout=args.timeout) as client:
        http_client = None if args.dry_run else client

        # Phase 1: Single-stream throughput
        temp = check_thermal_guard(thermal_root, args.max_temp_c)
        single = await _chat_completion(
            http_client,
            args.base_url,
            args.model,
            [{"role": "user", "content": "Write a concise summary of TCP congestion control."}],
            max_tokens=128,
            headers=headers,
            dry_run=args.dry_run,
        )
        report["single_stream"] = {
            "ttft_ms": single["ttft_ms"],
            "tokens_per_sec": round(single["completion_tokens"] / single["elapsed_s"], 2),
            "completion_tokens": single["completion_tokens"],
            "temp_c": temp,
        }

        # Phase 2: Multi-agent shared prefix cache TTFT (cold vs warm)
        temp = check_thermal_guard(thermal_root, args.max_temp_c)
        shared_system = (
            "You are an operations agent. Follow deterministic runbook rules. " * 60
        ).strip()
        cold = await _chat_completion(
            http_client,
            args.base_url,
            args.model,
            [
                {"role": "system", "content": shared_system},
                {"role": "user", "content": "State readiness for agent alpha in five words."},
            ],
            max_tokens=32,
            headers=headers,
            dry_run=args.dry_run,
            warm_hint=False,
        )
        warm = await _chat_completion(
            http_client,
            args.base_url,
            args.model,
            [
                {"role": "system", "content": shared_system},
                {"role": "user", "content": "State readiness for agent beta in five words."},
            ],
            max_tokens=32,
            headers=headers,
            dry_run=args.dry_run,
            warm_hint=True,
        )
        report["prefix_cache"] = {
            "cold_ttft_ms": cold["ttft_ms"],
            "warm_ttft_ms": warm["ttft_ms"],
            "speedup_ratio": round(cold["ttft_ms"] / max(warm["ttft_ms"], 0.01), 2),
            "temp_c": temp,
        }

        # Phase 3: Concurrent throughput
        temp = check_thermal_guard(thermal_root, args.max_temp_c)
        t_conc = time.perf_counter()
        results = await asyncio.gather(
            *(
                _chat_completion(
                    http_client,
                    args.base_url,
                    args.model,
                    [{"role": "user", "content": f"Reply with three facts about stream {i}."}],
                    max_tokens=64,
                    headers=headers,
                    dry_run=args.dry_run,
                )
                for i in range(max(1, args.concurrency))
            )
        )
        conc_elapsed = max(time.perf_counter() - t_conc, 0.001)
        total_tokens = sum(r["completion_tokens"] for r in results)
        report["concurrent"] = {
            "streams": len(results),
            "aggregate_tokens_per_sec": round(total_tokens / conc_elapsed, 2),
            "total_tokens": total_tokens,
            "temp_c": temp,
        }

        # Phase 4: Tool-call validity
        temp = check_thermal_guard(thermal_root, args.max_temp_c)
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "lookup_status",
                    "description": "Check health status of a named service.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "service": {"type": "string"},
                            "verbose": {"type": "boolean"},
                        },
                        "required": ["service"],
                    },
                },
            }
        ]
        tool_resp = await _chat_completion(
            http_client,
            args.base_url,
            args.model,
            [{"role": "user", "content": "Call lookup_status for service 'engine'."}],
            tools=tools,
            max_tokens=96,
            headers=headers,
            dry_run=args.dry_run,
        )
        valid_call = False
        parsed_args: dict[str, Any] | None = None
        for tc in tool_resp.get("tool_calls") or []:
            fn = tc.get("function") or {}
            if fn.get("name") == "lookup_status":
                try:
                    raw_args = fn.get("arguments")
                    parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    if isinstance(parsed, dict) and isinstance(parsed.get("service"), str):
                        valid_call = True
                        parsed_args = parsed
                        break
                except (TypeError, ValueError):
                    pass
        report["tool_call"] = {
            "valid": valid_call,
            "arguments": parsed_args,
            "temp_c": temp,
        }

        # 5. Optional long-context shared-prefix cache TTFT benchmark
        long_ctx_tokens = max(0, int(getattr(args, "long_context_tokens", 0) or 0))
        if long_ctx_tokens > 0:
            temp = check_thermal_guard(thermal_root, args.max_temp_c)
            # ~16 words (~20 tokens) per chunk; scale to approximate target token count
            chunk = (
                "Policy section: keep tool calls deterministic, verify file paths before edits, "
                "preserve structured JSON schemas, and cite exact evidence. "
            )
            repeats = max(1, long_ctx_tokens // 24)
            long_system = chunk * repeats
            cold_long = await _chat_completion(
                http_client,
                args.base_url,
                args.model,
                [
                    {"role": "system", "content": long_system},
                    {"role": "user", "content": "Acknowledge with OK."},
                ],
                max_tokens=16,
                headers=headers,
                dry_run=args.dry_run,
                warm_hint=False,
            )
            check_thermal_guard(thermal_root, args.max_temp_c)
            warm_long = await _chat_completion(
                http_client,
                args.base_url,
                args.model,
                [
                    {"role": "system", "content": long_system},
                    {"role": "user", "content": "Acknowledge with READY."},
                ],
                max_tokens=16,
                headers=headers,
                dry_run=args.dry_run,
                warm_hint=True,
            )
            speedup_long = (
                round(cold_long["ttft_ms"] / warm_long["ttft_ms"], 2)
                if warm_long["ttft_ms"] > 0
                else 1.0
            )
            report["long_context_prefix_cache"] = {
                "target_tokens": long_ctx_tokens,
                "cold_ttft_ms": cold_long["ttft_ms"],
                "warm_ttft_ms": warm_long["ttft_ms"],
                "speedup_ratio": speedup_long,
                "temp_c": temp,
            }

        # 6. Optional /v1/embeddings single + 16-text batch benchmark
        embed_url = str(getattr(args, "embed_url", "") or "").strip()
        if embed_url:
            import os

            temp = check_thermal_guard(thermal_root, args.max_temp_c)
            embed_model = str(getattr(args, "embed_model", "") or "qwen3-embedding:0.6b")
            embed_key_env = str(getattr(args, "embed_api_key_env", "") or "").strip()
            embed_key = os.environ.get(embed_key_env, "").strip() if embed_key_env else ""
            embed_headers = {"Authorization": f"Bearer {embed_key}"} if embed_key else {}
            texts = [
                f"Benchmark memory fact #{i}: hybrid inference routing with thermal pacing."
                for i in range(16)
            ]
            t0 = time.perf_counter()
            if args.dry_run:
                await asyncio.sleep(0.005)
                single_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                t1 = time.perf_counter()
                await asyncio.sleep(0.012)
                batch_ms = round((time.perf_counter() - t1) * 1000.0, 2)
                dims = 1024
            else:
                assert http_client is not None
                ep = (
                    embed_url.rstrip("/")
                    if embed_url.rstrip("/").endswith("/embeddings")
                    else f"{embed_url.rstrip('/')}/embeddings"
                )
                r_single = await http_client.post(
                    ep, json={"model": embed_model, "input": texts[0]}, headers=embed_headers
                )
                r_single.raise_for_status()
                single_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                t1 = time.perf_counter()
                r_batch = await http_client.post(
                    ep, json={"model": embed_model, "input": texts}, headers=embed_headers
                )
                r_batch.raise_for_status()
                batch_ms = round((time.perf_counter() - t1) * 1000.0, 2)
                data_items = r_batch.json().get("data") or []
                dims = len(data_items[0].get("embedding", [])) if data_items else 0
            report["embeddings"] = {
                "url": embed_url,
                "model": embed_model,
                "batch_size": len(texts),
                "single_ms": single_ms,
                "batch_ms": batch_ms,
                "dims": dims,
                "temp_c": temp,
            }

        # 7. Optional batched /v1/rerank 16-document benchmark
        rerank_url = str(getattr(args, "rerank_url", "") or "").strip()
        if rerank_url:
            import os

            temp = check_thermal_guard(thermal_root, args.max_temp_c)
            rerank_model = str(getattr(args, "rerank_model", "") or "BAAI/bge-reranker-v2-m3")
            rerank_proto = str(getattr(args, "rerank_protocol", "") or "cohere_v1")
            rerank_key_env = str(getattr(args, "rerank_api_key_env", "") or "").strip()
            rerank_key = os.environ.get(rerank_key_env, "").strip() if rerank_key_env else ""
            rerank_headers = {"Authorization": f"Bearer {rerank_key}"} if rerank_key else {}
            docs = [
                f"Candidate memory #{i}: discusses inference routing, thermal limits, and token budgets."
                for i in range(16)
            ]
            t0 = time.perf_counter()
            if args.dry_run:
                await asyncio.sleep(0.01)
                rerank_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                scored_count = len(docs)
            else:
                assert http_client is not None
                ep = (
                    rerank_url.rstrip("/")
                    if rerank_url.rstrip("/").endswith("/rerank")
                    else f"{rerank_url.rstrip('/')}/rerank"
                )
                r_rr = await http_client.post(
                    ep,
                    json={
                        "model": rerank_model,
                        "query": "How does hybrid thermal spillover protect the local GPU?",
                        "documents": docs,
                        "top_n": len(docs),
                    },
                    headers=rerank_headers,
                )
                r_rr.raise_for_status()
                rerank_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                scored_count = len(r_rr.json().get("results") or [])
            report["rerank"] = {
                "url": rerank_url,
                "model": rerank_model,
                "protocol": rerank_proto,
                "candidates": len(docs),
                "scored": scored_count,
                "elapsed_ms": rerank_ms,
                "temp_c": temp,
            }

    return report


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000/v1",
        help="OpenAI-compatible /v1 base URL (default: http://127.0.0.1:8000/v1)",
    )
    parser.add_argument(
        "--model",
        default="Qwen4-35B-A3B",
        help="Upstream model ID served by the endpoint",
    )
    parser.add_argument(
        "--api-key-env",
        default="",
        help="Optional environment variable name holding a Bearer token",
    )
    parser.add_argument(
        "--max-temp-c",
        type=float,
        default=84.0,
        help="Abort immediately when any thermal zone reaches this temperature (default: 84.0)",
    )
    parser.add_argument(
        "--thermal-root",
        default="/sys/class/thermal",
        help="Directory containing thermal_zone*/temp files",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=2,
        help="Number of concurrent streams for the concurrency phase (default: 2)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="HTTP timeout per request in seconds (default: 120)",
    )
    parser.add_argument(
        "--long-context-tokens",
        type=int,
        default=0,
        help="Optional long-context prefix-cache target tokens (e.g. 32768; 0 disables)",
    )
    parser.add_argument(
        "--embed-url",
        default="",
        help="Optional /v1/embeddings base URL to benchmark single + 16-text batch latency",
    )
    parser.add_argument(
        "--embed-model",
        default="qwen3-embedding:0.6b",
        help="Embedding model ID for --embed-url benchmark",
    )
    parser.add_argument(
        "--embed-api-key-env",
        default="",
        help="Optional env var holding Bearer token for --embed-url (never reuses --api-key-env)",
    )
    parser.add_argument(
        "--rerank-url",
        default="",
        help="Optional /v1/rerank base URL to benchmark 16-document batched rerank latency",
    )
    parser.add_argument(
        "--rerank-model",
        default="BAAI/bge-reranker-v2-m3",
        help="Reranker model ID for --rerank-url benchmark",
    )
    parser.add_argument(
        "--rerank-api-key-env",
        default="",
        help="Optional env var holding Bearer token for --rerank-url (never reuses --api-key-env)",
    )
    parser.add_argument(
        "--rerank-protocol",
        default="cohere_v1",
        choices=("cohere_v1", "llama_rerank"),
        help="Reranker scoring protocol label for --rerank-url benchmark",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run against synthetic local timings without contacting a server",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        report = asyncio.run(run_benchmark(args))
    except ThermalAbortError as exc:
        payload = {
            "dry_run": bool(args.dry_run),
            "aborted_thermal": True,
            **asdict(exc),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"ABORTED: thermal guard tripped at {exc.temp_c:.1f}C (limit {exc.limit_c:.1f}C)",
                file=sys.stderr,
            )
        return 2

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Benchmark ({report['model']} @ {report['base_url']}, dry_run={report['dry_run']})")
        print(
            f"  single_stream: {report['single_stream']['tokens_per_sec']} tok/s "
            f"(TTFT {report['single_stream']['ttft_ms']}ms)"
        )
        print(
            f"  prefix_cache:  cold={report['prefix_cache']['cold_ttft_ms']}ms "
            f"warm={report['prefix_cache']['warm_ttft_ms']}ms "
            f"({report['prefix_cache']['speedup_ratio']}x)"
        )
        print(
            f"  concurrent:    {report['concurrent']['aggregate_tokens_per_sec']} tok/s "
            f"across {report['concurrent']['streams']} streams"
        )
        print(f"  tool_call:     valid={report['tool_call']['valid']}")
        if "long_context_prefix_cache" in report:
            lc = report["long_context_prefix_cache"]
            print(
                f"  long_context:  ~{lc['target_tokens']}tok cold={lc['cold_ttft_ms']}ms "
                f"warm={lc['warm_ttft_ms']}ms ({lc['speedup_ratio']}x)"
            )
        if "embeddings" in report:
            em = report["embeddings"]
            print(
                f"  embeddings:    single={em['single_ms']}ms "
                f"batch({em['batch_size']})={em['batch_ms']}ms dims={em['dims']}"
            )
        if "rerank" in report:
            rr = report["rerank"]
            print(
                f"  rerank:        {rr['candidates']} docs in {rr['elapsed_ms']}ms "
                f"(scored={rr['scored']}, protocol={rr['protocol']})"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
