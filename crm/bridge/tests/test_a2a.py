"""Tests for Bridge read-only A2A v1.0 task endpoints."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from routers import a2a as a2a_router

from robothor.a2a.models import (
    Artifact,
    Message,
    MessageRole,
    Part,
    Task,
    TaskState,
    TaskStatus,
)

if TYPE_CHECKING:
    import pytest

TASK_ID = "22222222-2222-4222-8222-222222222222"


def _sample_task(task_id: str = TASK_ID) -> Task:
    return Task(
        id=task_id,
        context_id="ctx-1",
        status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED, timestamp=datetime.now(UTC)),
        artifacts=[Artifact(artifact_id="art-1", name="result", parts=[Part(text="ok")])],
        history=[Message(message_id="msg-1", role=MessageRole.ROLE_USER, parts=[Part(text="run")])],
        metadata={
            "callerAgentId": "agent-alpha",
            "calleeAgentId": "agent-beta",
            "direction": "local",
        },
    )


def test_a2a_router_exposes_expected_phase_1_and_phase_2_routes() -> None:
    paths = {getattr(route, "path", "") for route in a2a_router.router.routes}
    assert "/api/a2a/v1/tasks" in paths
    assert "/api/a2a/v1/tasks/{task_id}" in paths
    assert "/api/a2a/v1/agents" in paths
    assert "/api/a2a/v1/message:send" in paths
    assert "/api/a2a/v1/callback" in paths
    assert "/api/a2a/v1/grants" in paths


def test_list_tasks_requires_tenant_admin(
    controls_client_as_viewer, controls_client_as_service
) -> None:
    assert controls_client_as_viewer.get("/api/a2a/v1/tasks").status_code == 403
    assert controls_client_as_service.get("/api/a2a/v1/tasks").status_code == 403


def test_list_tasks_passes_filters_and_clamps_limit(
    controls_client_as_operator, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict = {}

    def _fake_list_tasks(**kwargs):
        seen.update(kwargs)
        return [_sample_task()]

    monkeypatch.setattr(a2a_router, "_list_tasks", _fake_list_tasks)

    resp = controls_client_as_operator.get(
        "/api/a2a/v1/tasks?agent_id=agent-beta&state=TASK_STATE_COMPLETED&limit=9999"
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["tasks"]) == 1
    assert body["tasks"][0]["id"] == TASK_ID
    assert seen["agent_id"] == "agent-beta"
    assert seen["state"] == "TASK_STATE_COMPLETED"
    assert seen["limit"] == 200


def test_get_task_returns_hydrated_task_and_404_on_missing(
    controls_client_as_operator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        a2a_router,
        "_get_task",
        lambda task_id, tenant_id: _sample_task(task_id) if task_id == TASK_ID else None,
    )

    resp = controls_client_as_operator.get(f"/api/a2a/v1/tasks/{TASK_ID}")
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-store"
    body = resp.json()
    assert body["id"] == TASK_ID
    assert body["history"][0]["messageId"] == "msg-1"
    assert body["artifacts"][0]["artifactId"] == "art-1"

    assert controls_client_as_operator.get(f"/api/a2a/v1/tasks/{uuid.uuid4()}").status_code == 404
    assert controls_client_as_operator.get("/api/a2a/v1/tasks/not-a-uuid").status_code == 404
