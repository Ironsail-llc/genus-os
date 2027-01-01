"""A private chat's session key is the server's: every chat route refuses it from a caller."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from robothor.assistant.keys import assistant_session_key
from robothor.auth.deps import AuthContext
from robothor.engine import chat
from robothor.engine.chat import _sessions, init_chat, router
from robothor.engine.chat_steer import router as steer_router

PERSON = str(uuid.uuid4())
KEY = assistant_session_key(str(uuid.uuid4()))

CALLERS = {
    "owner": AuthContext(user_id=PERSON, tenant_id="test-tenant", role="owner", typ="user"),
    "admin": AuthContext(user_id=PERSON, tenant_id="test-tenant", role="admin", typ="user"),
    "member": AuthContext(user_id=PERSON, tenant_id="test-tenant", role="member", typ="user"),
    "service": AuthContext(
        user_id="svc", tenant_id="test-tenant", role="service", typ="service", agent_id="main"
    ),
}


@pytest.fixture
async def client(engine_config, current_chat_cache):
    from fastapi import FastAPI

    _sessions.clear()
    runner = MagicMock()
    runner.config = engine_config
    runner.execute = AsyncMock()
    app = FastAPI()
    with patch("robothor.engine.chat.load_all_sessions", return_value={}):
        init_chat(runner, engine_config)
    app.include_router(router)
    app.include_router(steer_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        c.runner = runner
        yield c
    _sessions.clear()


def _flat(mounted: Any) -> list[Any]:
    """Every route, those of an included router too (FastAPI nests them)."""
    found = []
    for route in mounted.routes:
        nested = getattr(route, "original_router", None)
        found += _flat(nested) if nested is not None else [route]
    return found


def _routes() -> list[tuple[str, str]]:
    return sorted(
        (method, route.path)
        for mounted in (router, steer_router)
        for route in _flat(mounted)
        for method in route.methods
        if method in ("GET", "POST")
    )


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
@pytest.mark.parametrize("who", sorted(CALLERS))
@pytest.mark.parametrize(("method", "path"), _routes())
async def test_every_chat_route_refuses_the_key(client, monkeypatch, method, path, who, mode):
    monkeypatch.setenv("ROBOTHOR_PER_USER_SESSIONS", mode)
    monkeypatch.setattr(chat, "_resolve_webchat_identity", lambda auth: None)
    body: dict[str, Any] = {
        "session_key": KEY,
        "message": "hello",
        "text": "hello",
        "plan_id": "p",
        "feedback": "f",
        "model": "m",
        "query": "q",
        "request_id": str(uuid.uuid4()),
    }
    with patch("robothor.engine.chat._auth_context", return_value=CALLERS[who]):
        if method == "GET":
            res = await client.get(path, params={"session_key": KEY, "request_id": PERSON})
        else:
            res = await client.post(path, json=body)
    assert res.status_code == 404, (path, res.text)
    assert KEY not in res.text
    client.runner.execute.assert_not_awaited()
    assert KEY not in _sessions


@pytest.mark.parametrize("key", ["agent:assistant:chat:", "agent:assistant:chat:not-a-chat"])
async def test_a_damaged_key_is_refused_too(client, key):
    with patch("robothor.engine.chat._auth_context", return_value=CALLERS["owner"]):
        res = await client.get("/chat/history", params={"session_key": key})
    assert res.status_code == 404
