"""Pressure advice is accepted only from a completed, trusted local response."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from robothor.engine.endpoints import apply_endpoint_kwargs, reset_endpoints_cache
from robothor.engine.llm_client import LLMClient
from robothor.engine.session import AgentSession


class PressureServer:
    def __init__(
        self, *, pressure: str = "high", served_model: str = "local-model", complete: bool = True
    ) -> None:
        self.pressure = pressure
        self.served_model = served_model
        self.complete = complete
        self.requests: list[dict[str, Any]] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                server.requests.append({"headers": dict(self.headers), "body": body})
                model = body["model"]
                self.send_response(200)
                self.send_header("X-Inference-Pressure", server.pressure)
                self.send_header("X-Inference-Served-Model", server.served_model)
                if body.get("stream"):
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    events = [({"role": "assistant"}, None), ({"content": "ok"}, None)]
                    if server.complete:
                        events.append(({}, "stop"))
                    for delta, finish in events:
                        chunk = {
                            "id": "stub",
                            "object": "chat.completion.chunk",
                            "created": 1,
                            "model": model,
                            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                        }
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    if server.complete:
                        self.wfile.write(b"data: [DONE]\n\n")
                    else:
                        self.wfile.write(b"data: {broken-json\n\n")
                else:
                    payload = {
                        "id": "stub",
                        "object": "chat.completion",
                        "created": 1,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": "ok"},
                            }
                        ],
                        "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
                    }
                    data = json.dumps(payload).encode()
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> PressureServer:
        self.thread.start()
        return self

    def __exit__(self, *_args: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_port}/v1"


def _configure(
    monkeypatch: pytest.MonkeyPatch, url: str, *, profile: str = "local", locality: str = "local"
) -> str:
    monkeypatch.setenv("ROBOTHOR_INFERENCE_PROFILE", profile)
    monkeypatch.setenv("PRESSURE_TEST_KEY", "synthetic-test-key")
    monkeypatch.setenv(
        "ROBOTHOR_INFERENCE_ENDPOINTS",
        json.dumps(
            [
                {
                    "id": "test-local",
                    "base_url": url,
                    "protocol": "openai",
                    "locality": locality,
                    "api_key_env": "PRESSURE_TEST_KEY",
                    "models": ["local-model"],
                    "reasoning_dialect": "none",
                    "max_input_tokens": 4096,
                }
            ]
        ),
    )
    reset_endpoints_cache()
    return "endpoint/test-local/local-model"


@pytest.mark.parametrize(
    "profile,locality,expected",
    [
        ("local", "local", "true"),
        ("hybrid", "local", None),
        ("local", "self_hosted_cloud", None),
    ],
)
def test_local_only_header_requires_explicit_local_profile_and_route(
    monkeypatch, profile, locality, expected
):
    model = _configure(monkeypatch, "http://127.0.0.1:1/v1", profile=profile, locality=locality)
    kwargs = {"model": model}
    apply_endpoint_kwargs(model, kwargs)
    assert (kwargs.get("extra_headers") or {}).get("X-Inference-Local-Only") == expected
    reset_endpoints_cache()


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_pressure_from_real_json_and_sse_transport(monkeypatch, stream):
    with PressureServer() as server:
        model = _configure(monkeypatch, server.url)
        session = AgentSession("test-agent", tenant_id="test-tenant")
        client = LLMClient()
        messages = [{"role": "user", "content": "hello"}]
        if stream:
            response = await client._call_llm_streaming(messages, [model], [], session=session)
        else:
            response = await client._call_llm(messages, [model], [], session=session)
        assert response is not None
        wire_headers = {key.lower(): value for key, value in server.requests[0]["headers"].items()}
        assert wire_headers.get("x-inference-local-only") == "true", wire_headers
        assert session.fresh_inference_pressure() == "high"
        assert (
            AgentSession("test-agent", tenant_id="test-tenant").fresh_inference_pressure() is None
        )
    reset_endpoints_cache()


@pytest.mark.asyncio
async def test_caller_local_only_constraint_survives_hybrid_endpoint_translation(monkeypatch):
    from robothor.engine.pooled_completion import acompletion

    with PressureServer() as server:
        model = _configure(monkeypatch, server.url, profile="hybrid", locality="self_hosted_cloud")
        response = await acompletion(
            model=model,
            messages=[{"role": "user", "content": "hello"}],
            extra_headers={"X-Inference-Local-Only": "true", "X-Trace": "synthetic"},
        )
        assert response is not None
        wire = {key.lower(): value for key, value in server.requests[0]["headers"].items()}
        assert wire.get("x-inference-local-only") == "true"
        assert wire.get("x-trace") == "synthetic"
    reset_endpoints_cache()


@pytest.mark.asyncio
@pytest.mark.parametrize("pressure,served", [("extreme", "local-model"), ("high", "other-model")])
async def test_untrusted_or_wrong_model_header_is_ignored(monkeypatch, pressure, served):
    with PressureServer(pressure=pressure, served_model=served) as server:
        model = _configure(monkeypatch, server.url)
        session = AgentSession("test-agent", tenant_id="test-tenant")
        assert await LLMClient()._call_llm(
            [{"role": "user", "content": "hello"}], [model], [], session=session
        )
        assert session.fresh_inference_pressure() is None
    reset_endpoints_cache()


@pytest.mark.asyncio
async def test_incomplete_stream_never_sets_pressure(monkeypatch):
    with PressureServer(complete=False) as server:
        model = _configure(monkeypatch, server.url)
        session = AgentSession("test-agent", tenant_id="test-tenant")
        await LLMClient()._call_llm_streaming(
            [{"role": "user", "content": "hello"}], [model], [], session=session
        )
        assert session.fresh_inference_pressure() is None
    reset_endpoints_cache()


@pytest.mark.asyncio
async def test_advisory_parse_failure_does_not_fail_completed_turn(monkeypatch):
    import robothor.engine.inference_pressure as pressure_module

    def broken_advice(*_args):
        raise ValueError("malformed advisory")

    monkeypatch.setattr(pressure_module, "served_pressure", broken_advice)
    with PressureServer() as server:
        model = _configure(monkeypatch, server.url)
        session = AgentSession("test-agent", tenant_id="test-tenant")
        response = await LLMClient()._call_llm(
            [{"role": "user", "content": "hello"}], [model], [], session=session
        )
        assert response is not None
        assert session.fresh_inference_pressure() is None
    reset_endpoints_cache()


def test_pressure_expires_with_monotonic_clock(monkeypatch):
    import robothor.engine.session as session_module

    clock = [100.0]
    monkeypatch.setattr(session_module.time, "monotonic", lambda: clock[0])
    session = AgentSession("test-agent", tenant_id="test-tenant")
    session.note_inference_pressure("normal", model="endpoint/test-local/local-model")
    assert session.fresh_inference_pressure() == "normal"
    clock[0] += 60
    assert session.fresh_inference_pressure() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
async def test_missing_advice_does_not_reuse_previous_turn(monkeypatch, stream):
    with PressureServer(pressure="unrecognized") as server:
        model = _configure(monkeypatch, server.url)
        session = AgentSession("test-agent", tenant_id="test-tenant")
        session.note_inference_pressure("high", model=model)
        client = LLMClient()
        call = client._call_llm_streaming if stream else client._call_llm
        assert await call([{"role": "user", "content": "hello"}], [model], [], session=session)
        assert session.fresh_inference_pressure() is None
    reset_endpoints_cache()
