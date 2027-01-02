"""A local OpenAI-compatible ``/v1/chat/completions`` stub that records what it was sent.

Tests point an ``endpoint/`` spec at it and assert on the JSON body litellm
actually put on the wire, which is the only proof that a parameter reached the
server: kwargs handed to litellm can still be dropped or renamed on the way.

Each request is answered by the next queued reply (a ``message`` dict, an HTTP
status to fail with, or the default plain answer). A ``stream: true`` request
gets the same message as server-sent events, with reasoning under whichever
field name the reply used. Any other path is answered 404, as by a server that
serves chat completions only.
"""

from __future__ import annotations

import json
import threading
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_DEFAULT_MESSAGE: dict[str, Any] = {"role": "assistant", "content": "done"}


class StubOpenAIServer:
    """Threaded stub on 127.0.0.1; use as a context manager."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.paths: list[str] = []
        #: Request headers, names lowercased, one dict per request.
        self.headers: list[dict[str, str]] = []
        self._replies: deque[dict[str, Any] | int] = deque()
        self._failing: dict[str, int] = {}
        stub = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802 - http.server's name
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                stub.bodies.append(body)
                stub.paths.append(self.path)
                stub.headers.append({k.lower(): v for k, v in self.headers.items()})
                reply: dict[str, Any] | int
                if self.path != "/v1/chat/completions":
                    reply = 404
                elif body.get("model") in stub._failing:
                    reply = stub._failing[body["model"]]
                else:
                    reply = stub._replies.popleft() if stub._replies else _DEFAULT_MESSAGE
                if isinstance(reply, int):
                    self._send_json(reply, {"error": {"message": "stub failure", "code": reply}})
                elif body.get("stream"):
                    self._send_stream(body, reply)
                else:
                    self._send_json(200, _completion(body, reply))

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _send_stream(self, body: dict[str, Any], message: dict[str, Any]) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for chunk in _stream_chunks(body, message):
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_port}/v1"

    def queue(self, *replies: dict[str, Any] | int) -> None:
        """Answer the next requests with these messages (or HTTP error statuses)."""
        self._replies.extend(replies)

    def fail(self, model: str, status: int) -> None:
        """Answer every request for upstream ``model`` with HTTP ``status``."""
        self._failing[model] = status

    def __enter__(self) -> StubOpenAIServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


def _finish_reason(message: dict[str, Any]) -> str:
    return "tool_calls" if message.get("tool_calls") else "stop"


def _completion(body: dict[str, Any], message: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "stub",
        "object": "chat.completion",
        "created": 1,
        "model": body.get("model", ""),
        "choices": [{"index": 0, "finish_reason": _finish_reason(message), "message": message}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def _stream_chunks(body: dict[str, Any], message: dict[str, Any]) -> list[dict[str, Any]]:
    deltas: list[dict[str, Any]] = [{"role": "assistant"}]
    deltas.extend(
        {field: message[field]}
        for field in ("reasoning_content", "reasoning")
        if message.get(field)
    )
    if message.get("content"):
        deltas.append({"content": message["content"]})
    for index, call in enumerate(message.get("tool_calls") or []):
        deltas.append({"tool_calls": [{"index": index, **call}]})

    def chunk(delta: dict[str, Any], finish: str | None) -> dict[str, Any]:
        return {
            "id": "stub",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": body.get("model", ""),
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }

    chunks = [chunk(delta, None) for delta in deltas]
    chunks.append(chunk({}, _finish_reason(message)))
    chunks.append(
        {
            "id": "stub",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": body.get("model", ""),
            "choices": [],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
    )
    return chunks
