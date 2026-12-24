"""Tests for the Engine A2A v1.0 HTTP+SSE server routes and authentication."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import yaml

from robothor.a2a.models import (
    Artifact,
    Message,
    MessageRole,
    Part,
    Task,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)
from robothor.engine.config import EngineConfig
from robothor.engine.health import create_health_app

if TYPE_CHECKING:
    from pathlib import Path


def _write_manifest(directory: Path, agent_id: str, *, exposed: bool = True) -> None:
    data = {
        "id": agent_id,
        "name": f"Agent {agent_id}",
        "description": f"Worker {agent_id}",
        "version": "2026-01-01",
        "department": "operations",
        "a2a": {
            "exposed": exposed,
            "visibility": "local",
            "skills": [
                {
                    "id": "process",
                    "name": "Process",
                    "description": "Process input",
                    "tags": ["ops"],
                }
            ],
        },
    }
    (directory / f"{agent_id}.yaml").write_text(yaml.safe_dump(data))


def _sample_task(
    task_id: str | None = None, state: TaskState = TaskState.TASK_STATE_COMPLETED
) -> Task:
    tid = task_id or str(uuid.uuid4())
    return Task(
        id=tid,
        context_id="ctx-1",
        status=TaskStatus(state=state, timestamp=datetime.now(UTC)),
        artifacts=[Artifact(artifact_id="art-1", parts=[Part(text="done")])],
        history=[Message(message_id="m-1", role=MessageRole.ROLE_USER, parts=[Part(text="hi")])],
        metadata={"calleeAgentId": "agent-beta", "callerAgentId": "agent-alpha"},
    )


@pytest.mark.asyncio
async def test_a2a_endpoints_require_auth_when_not_in_dev_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GENUS_INSECURE_DEV_MODE", raising=False)
    monkeypatch.setenv("ROBOTHOR_ENGINE_HOST", "0.0.0.0")
    _write_manifest(tmp_path, "agent-beta", exposed=True)

    cfg = EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path)
    app = create_health_app(cfg, runner=None, restore_sessions=False)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/a2a/v1/agents")
        assert resp.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["member", "viewer"])
async def test_a2a_endpoints_require_engine_control_and_reject_member_and_viewer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    from robothor.auth import session_standing, tokens

    monkeypatch.delenv("GENUS_INSECURE_DEV_MODE", raising=False)
    monkeypatch.setenv("ROBOTHOR_ENGINE_HOST", "0.0.0.0")
    monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", "test-signing-key-at-least-32-bytes-long-xyz")
    tokens.reset_signing_key_cache()
    monkeypatch.setattr(session_standing, "stands", lambda *_a, **_kw: True)
    _write_manifest(tmp_path, "agent-beta", exposed=True)

    cfg = EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path)
    app = create_health_app(cfg, runner=None, restore_sessions=False)
    token = tokens.issue_access_token(
        "alice",
        "tenant-a",
        role,
        audience="genus-engine",
        scopes=("engine:read", "engine:write"),
    )
    headers = {"Authorization": f"Bearer {token}"}
    task_id = str(uuid.uuid4())
    msg_body = {
        "tenant": "tenant-a",
        "message": {"role": "ROLE_USER", "parts": [{"text": "hello"}]},
        "metadata": {"targetAgent": "agent-beta"},
    }

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (
                await client.post("/a2a/v1/message:send", json=msg_body, headers=headers)
            ).status_code == 403
            assert (
                await client.post(
                    "/a2a/v1/agents/agent-beta/message:send", json=msg_body, headers=headers
                )
            ).status_code == 403
            assert (
                await client.get(f"/a2a/v1/tasks/{task_id}", headers=headers)
            ).status_code == 403
            assert (
                await client.post(
                    f"/a2a/v1/tasks/{task_id}:reply",
                    json={"message": {"role": "ROLE_USER", "parts": [{"text": "hi"}]}},
                    headers=headers,
                )
            ).status_code == 403
            assert (
                await client.post(f"/a2a/v1/tasks/{task_id}:cancel", json={}, headers=headers)
            ).status_code == 403
    finally:
        tokens.reset_signing_key_cache()


@pytest.mark.asyncio
async def test_a2a_http_and_sse_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GENUS_INSECURE_DEV_MODE", "true")
    monkeypatch.setenv("ROBOTHOR_ENGINE_HOST", "127.0.0.1")
    monkeypatch.delenv("GENUS_ENVIRONMENT", raising=False)
    monkeypatch.delenv("ROBOTHOR_ENVIRONMENT", raising=False)

    _write_manifest(tmp_path, "agent-beta", exposed=True)
    _write_manifest(tmp_path, "agent-private", exposed=False)

    cfg = EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path)
    app = create_health_app(cfg, runner=MagicMock(), restore_sessions=False)

    from robothor.a2a import dispatcher as disp_mod

    task = _sample_task()
    fake_dispatcher = MagicMock()
    fake_dispatcher.send_message = AsyncMock(return_value=task)
    fake_dispatcher.get_task = AsyncMock(
        side_effect=lambda tid, **_kw: task if tid == task.id else None
    )
    fake_dispatcher.reply_task = AsyncMock(return_value=task)
    canceled = _sample_task(task.id, state=TaskState.TASK_STATE_CANCELED)
    fake_dispatcher.cancel_task = AsyncMock(return_value=canceled)

    async def _fake_subscribe(task_id: str, **_kw: Any):
        yield TaskStatusUpdateEvent(
            task_id=task_id,
            context_id="ctx-1",
            status=TaskStatus(state=TaskState.TASK_STATE_WORKING),
        )
        yield TaskArtifactUpdateEvent(
            task_id=task_id,
            context_id="ctx-1",
            artifact=Artifact(artifact_id="art-1", parts=[Part(text="chunk-1")]),
            last_chunk=True,
        )
        yield TaskStatusUpdateEvent(
            task_id=task_id,
            context_id="ctx-1",
            status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED),
        )

    fake_dispatcher.subscribe_task = _fake_subscribe
    disp_mod.set_dispatcher(fake_dispatcher)

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1) List exposed agents
            r_agents = await client.get("/a2a/v1/agents")
            assert r_agents.status_code == 200
            cards = r_agents.json()["agents"]
            assert [c["name"] for c in cards] == ["Agent agent-beta"]

            # 2) Get individual card (exposed vs unexposed)
            r_card = await client.get("/a2a/v1/agents/agent-beta/agent-card")
            assert r_card.status_code == 200
            assert r_card.json()["supportedInterfaces"][0]["protocolVersion"] == "1.0"
            assert "stateTransitionHistory" not in r_card.json().get("capabilities", {})

            r_private = await client.get("/a2a/v1/agents/agent-private/agent-card")
            assert r_private.status_code == 404

            # 3) Standard agent-scoped SendMessage returning {"task": <Task>}
            r_send = await client.post(
                "/a2a/v1/agents/agent-beta/message:send",
                json={
                    "tenant": "tenant-a",
                    "message": {"role": "ROLE_USER", "parts": [{"text": "hello"}]},
                    "configuration": {"returnImmediately": False},
                },
            )
            assert r_send.status_code == 200
            assert set(r_send.json().keys()) == {"task"}
            assert r_send.json()["task"]["id"] == task.id
            assert r_send.json()["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
            assert fake_dispatcher.send_message.await_args.kwargs["wait_seconds"] > 0

            # 3b) Generic /a2a/v1/message:send routes via metadata.targetAgent + returnImmediately=True
            r_send_meta = await client.post(
                "/a2a/v1/message:send",
                json={
                    "tenant": "tenant-a",
                    "message": {"role": "ROLE_USER", "parts": [{"text": "async"}]},
                    "configuration": {"returnImmediately": True},
                    "metadata": {"targetAgent": "agent-beta"},
                },
            )
            assert r_send_meta.status_code == 200
            assert r_send_meta.json()["task"]["id"] == task.id
            assert fake_dispatcher.send_message.await_args.kwargs["wait_seconds"] == 0

            # 4) Stream message (SSE) wrapped in StreamResponse {"statusUpdate": ...} / {"artifactUpdate": ...}
            r_stream = await client.post(
                "/a2a/v1/agents/agent-beta/message:stream",
                json={
                    "tenant": "tenant-a",
                    "message": {"role": "ROLE_USER", "parts": [{"text": "stream me"}]},
                },
            )
            assert r_stream.status_code == 200
            assert "text/event-stream" in r_stream.headers["content-type"]
            data_lines = [
                json.loads(line.removeprefix("data: "))
                for line in r_stream.text.splitlines()
                if line.startswith("data: ")
            ]
            assert len(data_lines) == 3
            assert data_lines[0]["statusUpdate"]["status"]["state"] == "TASK_STATE_WORKING"
            assert "final" not in data_lines[0]["statusUpdate"]
            assert data_lines[1]["artifactUpdate"]["artifact"]["artifactId"] == "art-1"
            assert data_lines[2]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"

            # 5) Get task
            r_get = await client.get(f"/a2a/v1/tasks/{task.id}")
            assert r_get.status_code == 200
            assert r_get.json()["id"] == task.id

            r_missing = await client.get(f"/a2a/v1/tasks/{uuid.uuid4()}")
            assert r_missing.status_code == 404

            # 6) Reply task
            r_reply = await client.post(
                f"/a2a/v1/tasks/{task.id}:reply",
                json={"message": {"role": "ROLE_USER", "parts": [{"text": "more info"}]}},
            )
            assert r_reply.status_code == 200
            assert r_reply.json()["id"] == task.id

            # 7) Cancel task (A2A v1.0 CancelTaskRequest)
            r_cancel = await client.post(
                f"/a2a/v1/tasks/{task.id}:cancel",
                json={"tenant": "tenant-a", "id": task.id, "metadata": {"reason": "stop"}},
            )
            assert r_cancel.status_code == 200
            assert r_cancel.json()["status"]["state"] == "TASK_STATE_CANCELED"

            # 8) Ownership PermissionError -> HTTP 403
            fake_dispatcher.cancel_task = AsyncMock(
                side_effect=PermissionError("not a participant")
            )
            r_forbidden = await client.post(f"/a2a/v1/tasks/{task.id}:cancel", json={})
            assert r_forbidden.status_code == 403
    finally:
        disp_mod.set_dispatcher(None)
