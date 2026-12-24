"""Tests for extra header forwarding in bridge _engine_client."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.mark.asyncio
async def test_engine_client_forwards_extra_headers_without_overwriting_auth(monkeypatch):
    from routers import _engine_client

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(_engine_client, "_shared_client", lambda: None)
    monkeypatch.setattr(_engine_client, "_engine_token", lambda tenant=None: "minted-token")
    monkeypatch.setattr(_engine_client, "engine_base_url", lambda tenant=None: "http://engine.test")

    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: real_async_client(transport=httpx.MockTransport(handler), **kw),
    )

    status, body = await _engine_client.engine_request(
        "POST",
        "/api/admin/remote-tools/call",
        json={"tool": "example_read"},
        headers={"X-Correlation-Id": "corr-xyz", "Authorization": "Bearer spoofed"},
    )
    assert status == 200 and body == {"ok": True}
    assert seen[0].headers["x-correlation-id"] == "corr-xyz"
    assert seen[0].headers["authorization"] == "Bearer minted-token"
