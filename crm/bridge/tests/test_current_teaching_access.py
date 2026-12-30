"""A staff editor needs a current assignment before the bridge calls the engine."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from routers import (
    agent_manifests,
    agent_operator_instructions,
    agent_skills,
    memory_facts,
    team_knowledge,
)

from robothor.auth import accounts, acting
from robothor.auth.deps import AuthContext

PROMPT = "/api/agent-manifests/demo-agent/operator-instructions"
MANIFESTS = "/api/agent-manifests"
MANIFEST = MANIFESTS + "/demo-agent"
SKILLS = "/api/agent-manifests/demo-agent/skills"
SKILL = SKILLS + "/guide"
BOOK = "/api/knowledge"
MEMORY = "/api/memory/facts"
STAMP = "20260101T120000.000001Z"
EDIT = {"read_stamp": STAMP, "reason": "Review"}
ITEM = {"reason": "Review", "title": "Examples", "body": "Sample", "staff_only": True}
VERSION = {"reason": "Review", "expected_version": 2}
ACTIONS = [
    ("GET", PROMPT, None),
    ("GET", PROMPT + "/history", None),
    ("GET", PROMPT + "/history/" + STAMP, None),
    ("PUT", PROMPT, {"text": "Example", "read_stamp": STAMP}),
    ("PUT", PROMPT, {"text": "Prior", "read_stamp": STAMP, "restored_from": STAMP}),
    ("GET", SKILLS, None),
    ("GET", SKILL, None),
    ("GET", SKILL + "/history", None),
    ("PUT", SKILL, EDIT | {"text": "Example"}),
    ("PUT", SKILL, EDIT | {"restored_from": STAMP}),
    ("GET", BOOK, None),
    ("GET", BOOK + "/example", None),
    ("GET", BOOK + "/example/history", None),
    ("POST", BOOK, ITEM),
    ("POST", BOOK + "/search-preview", {"query": "Hours"}),
    ("PUT", BOOK + "/example", ITEM | VERSION),
    ("DELETE", BOOK + "/example", VERSION),
    ("POST", BOOK + "/example/restore", VERSION | {"version": 1}),
    ("GET", MEMORY, None),
    ("POST", MEMORY + "/1/forget/preview", None),
    ("POST", MEMORY + "/1/forget", {"reason": "Obsolete fact"}),
    ("PATCH", MEMORY + "/1", {"fact_text": "Updated fact", "reason": "Correction"}),
    ("GET", MANIFESTS, None),
    ("GET", MANIFEST, None),
    ("POST", MANIFESTS + "/validate", {"yaml": "id: demo-agent\nname: Demo\n"}),
    ("POST", MANIFESTS, {"name": "Demo", "instructions": "Prompt"}),
    ("PATCH", MANIFEST, {"name": "Demo"}),
    ("POST", MANIFEST + "/enable", None),
    ("POST", MANIFEST + "/disable", None),
    ("DELETE", MANIFEST, {"confirm_id": "demo-agent"}),
    ("POST", MANIFEST + "/run", None),
]


@pytest.fixture
def editor(monkeypatch, request):
    app = FastAPI()
    tenant, role = getattr(request, "param", ("home", "admin"))
    auth = AuthContext(
        user_id="staff", home_tenant_id="home", tenant_id=tenant, role=role, typ="user"
    )
    assignment = {"id": "staff", "tenant_id": "home", "status": "active", "role": "owner"}
    lookups = []
    # A stand-in for the engine boundary. No external request or edit can happen.
    engine = AsyncMock(return_value=(503, {"detail": "Test destination"}))

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.auth = auth
        return await call_next(request)

    def lookup(user_id, tenant_id):
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        lookups.append((user_id, tenant_id))
        return assignment.copy() if assignment else None

    def _no_memory_db(*_args, **_kwargs):
        raise AssertionError("memory_facts must not open a database connection when unauthorized")

    monkeypatch.setattr(accounts, "get_admin_account", lookup)
    monkeypatch.setattr(memory_facts, "get_connection", _no_memory_db)
    for module in (agent_manifests, agent_skills, team_knowledge):
        monkeypatch.setattr(module, "engine_request", engine)
    for module in (
        agent_manifests,
        agent_operator_instructions,
        agent_skills,
        team_knowledge,
        memory_facts,
    ):
        app.include_router(module.router)
        monkeypatch.setattr(module, "audited", lambda *_a, **_kw: None)
    return TestClient(app), assignment, engine, lookups


@pytest.mark.parametrize(("method", "path", "body"), ACTIONS)
def test_staff_actions_require_a_current_assignment(editor, method, path, body):
    client, assignment, engine, _ = editor
    assignment["role"] = "viewer"
    assert client.request(method, path, json=body).status_code == 403
    engine.assert_not_awaited()


@pytest.mark.parametrize("change", [{"status": "disabled"}, {"tenant_id": "other"}, {}])
def test_assignment_is_read_each_time_in_the_home_tenant(editor, change):
    client, assignment, engine, lookups = editor
    client.get(SKILLS)
    engine.assert_awaited_once()
    engine.reset_mock()
    if change:
        assignment.update(change)
    else:
        assignment.clear()
    assert client.get(SKILLS).status_code == 403
    engine.assert_not_awaited()
    assert lookups == [("staff", "home"), ("staff", "home")]


def test_an_unavailable_assignment_store_cannot_authorize_an_edit(editor, monkeypatch):
    client, _, engine, _ = editor

    def unavailable(*_args):
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr(accounts, "get_admin_account", unavailable)
    response = client.post(BOOK, json=ITEM)
    assert response.status_code == 403
    assert "private diagnostic" not in response.text
    engine.assert_not_awaited()


@pytest.mark.parametrize("editor", [("child", "admin")], indirect=True)
def test_switching_requires_current_home_authority_over_the_acting_tenant(editor, monkeypatch):
    client, _, engine, lookups = editor
    available = True

    def role(user_id, home, here):
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        lookups.append((user_id, home, here))
        return "admin" if available else None

    monkeypatch.setattr(acting, "acting_role", role)
    client.get(PROMPT)
    engine.assert_awaited_once()
    engine.reset_mock()
    available = False
    assert client.get(PROMPT).status_code == 403
    engine.assert_not_awaited()
    assert lookups == [("staff", "home", "child")] * 2


@pytest.mark.parametrize("editor", [("home", "member")], indirect=True)
def test_a_current_owner_assignment_cannot_elevate_a_member_request(editor):
    client, _, engine, lookups = editor
    assert client.get(BOOK).status_code == 403
    engine.assert_not_awaited()
    assert not lookups


@pytest.mark.parametrize("editor", [("child", "admin")], indirect=True)
def test_memory_facts_requires_current_acting_authority_and_fails_closed(editor, monkeypatch):
    client, _, _, lookups = editor
    monkeypatch.setattr(acting, "acting_role", lambda *_args: None)
    assert client.get(MEMORY).status_code == 403
    assert client.post(MEMORY + "/1/forget", json={"reason": "Obsolete"}).status_code == 403
    assert lookups == []


def test_memory_facts_unavailable_directory_fails_closed(editor, monkeypatch):
    client, _, _, _ = editor

    def unavailable(*_args):
        raise RuntimeError("private directory error")

    monkeypatch.setattr(accounts, "get_admin_account", unavailable)
    resp = client.patch(MEMORY + "/1", json={"fact_text": "Updated", "reason": "Fix"})
    assert resp.status_code == 403
    assert "private directory error" not in resp.text
