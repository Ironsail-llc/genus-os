"""Tests for Bridge multi-tenant A2A routing, discovery, callbacks, and grant CRUD."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import pytest
from bridge_service import app
from fastapi.testclient import TestClient

from robothor.a2a.grants import HandoffGrant, reset_rate_limiter
from robothor.a2a.models import (
    Artifact,
    Message,
    MessageRole,
    Part,
    Task,
    TaskState,
    TaskStatus,
)
from robothor.auth.tokens import issue_access_token, issue_service_token

KEY = "test-signing-key-at-least-32-bytes-long-xyz"
ROOT = "tenant-root"
CHILD_A = "tenant-a"
CHILD_B = "tenant-b"
TASK_ID = "22222222-2222-4222-8222-222222222222"
REMOTE_TASK_ID = "33333333-3333-4333-8333-333333333333"


def _grant(**overrides: Any) -> HandoffGrant:
    base: dict[str, Any] = {
        "id": "11111111-1111-4111-8111-111111111111",
        "from_tenant_id": CHILD_A,
        "to_tenant_id": ROOT,
        "direction": "child_to_parent",
        "allowed_caller_agents": ("agent-alpha",),
        "allowed_target_agents": ("agent-beta",),
        "allowed_skills": (),
        "data_classification": "phi",
        "required_attestations": (),
        "allow_unattended": True,
        "max_rpm": 30,
        "active": True,
    }
    base.update(overrides)
    return HandoffGrant(**base)


def _sample_task(task_id: str = REMOTE_TASK_ID, **meta: Any) -> Task:
    return Task(
        id=task_id,
        context_id="ctx-1",
        status=TaskStatus(state=TaskState.TASK_STATE_WORKING, timestamp=datetime.now(UTC)),
        artifacts=[],
        history=[Message(message_id="m-1", role=MessageRole.ROLE_USER, parts=[Part(text="hi")])],
        metadata={
            "callerAgentId": "agent-alpha",
            "callerTenantId": CHILD_A,
            "calleeAgentId": "agent-beta",
            "calleeTenantId": ROOT,
            "direction": "outbound",
            **meta,
        },
    )


@pytest.fixture
def strict_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enforce real JWT authentication (no dev-mode header bypass)."""
    reset_rate_limiter()
    monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", KEY)
    monkeypatch.setenv("GENUS_INSECURE_DEV_MODE", "false")
    monkeypatch.setenv("ROBOTHOR_BRIDGE_HOST", "0.0.0.0")
    monkeypatch.setattr("routers._operator.PLATFORM_TENANT", ROOT)
    monkeypatch.setattr("routers.a2a._tenant_is_phi", lambda _tid: False)


def _service_headers(
    tenant: str,
    agent_id: str = "agent-alpha",
    scopes: tuple[str, ...] = ("bridge:read", "bridge:write", "a2a:bridge"),
) -> dict[str, str]:
    tok = issue_service_token(
        f"engine:{agent_id}",
        tenant,
        audience="genus-bridge",
        scopes=scopes,
        agent_id=agent_id,
    )
    return {"Authorization": f"Bearer {tok}"}


def _user_headers(tenant: str, role: str = "owner") -> dict[str, str]:
    tok = issue_access_token(
        str(uuid.uuid4()),
        tenant,
        role=role,
        audience="genus-bridge",
    )
    return {"Authorization": f"Bearer {tok}"}


class TestBridgeA2ADiscovery:
    def test_discover_agents_requires_service_token_with_a2a_scope(self, strict_auth) -> None:
        client = TestClient(app)
        # Human operator cannot call engine discovery
        r_human = client.get("/api/a2a/v1/agents", headers=_user_headers(ROOT, "owner"))
        assert r_human.status_code == 403
        # Service without a2a:bridge scope denied
        r_noscope = client.get(
            "/api/a2a/v1/agents",
            headers=_service_headers(CHILD_A, scopes=("bridge:read",)),
        )
        assert r_noscope.status_code == 403

    def test_discover_agents_filters_by_grant_visibility_and_allowed_targets(
        self, strict_auth
    ) -> None:
        client = TestClient(app)
        grant = _grant(
            from_tenant_id=CHILD_A,
            to_tenant_id=ROOT,
            direction="child_to_parent",
            allowed_caller_agents=("agent-alpha",),
            allowed_target_agents=("agent-beta",),
        )
        seen_calls: list[dict[str, Any]] = []

        async def _fake_engine(method, path, **kwargs):
            seen_calls.append({"method": method, "path": path, **kwargs})
            return 200, {
                "agents": [
                    {
                        "agentId": "agent-beta",
                        "visibility": "org",
                        "name": "Agent Beta",
                        "description": "Allowed org agent",
                        "supportedInterfaces": [{"url": "http://root/a2a/v1", "tenant": ROOT}],
                        "skills": [
                            {
                                "id": "triage",
                                "name": "Triage",
                                "description": "Triage",
                                "tags": ["ops"],
                            }
                        ],
                    },
                    {
                        "agentId": "agent-local-only",
                        "visibility": "local",
                        "name": "Local Only",
                        "description": "Must not leak",
                        "supportedInterfaces": [],
                        "skills": [
                            {
                                "id": "secret",
                                "name": "Secret",
                                "description": "Secret",
                                "tags": ["ops"],
                            }
                        ],
                    },
                    {
                        "agentId": "agent-ungranted",
                        "visibility": "org",
                        "name": "Ungranted",
                        "description": "Not in allowed_target_agents",
                        "supportedInterfaces": [],
                        "skills": [
                            {
                                "id": "other",
                                "name": "Other",
                                "description": "Other",
                                "tags": ["ops"],
                            }
                        ],
                    },
                ]
            }

        with (
            patch("robothor.a2a.grants.list_handoff_grants", return_value=[grant]),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
        ):
            resp = client.get(
                "/api/a2a/v1/agents",
                headers={**_service_headers(CHILD_A, "agent-alpha"), "X-Correlation-Id": "corr-9"},
            )

        assert resp.status_code == 200
        agents = resp.json()["agents"]
        assert len(agents) == 1
        assert agents[0]["agent_id"] == "agent-beta"
        assert agents[0]["tenant"] == ROOT
        assert agents[0]["direction"] == "child_to_parent"
        assert seen_calls[0]["tenant"] == ROOT
        assert seen_calls[0]["extra_headers"]["X-Correlation-Id"] == "corr-9"


class TestBridgeA2ARouting:
    def test_message_send_denies_without_grant(self, strict_auth) -> None:
        client = TestClient(app)
        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=None),
            patch("routers.a2a.audited"),
        ):
            resp = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "message": {"role": "ROLE_USER", "parts": [{"text": "escalate"}]},
                },
            )
        assert resp.status_code == 403

    def test_message_send_forwards_with_headers_attestations_and_audits(self, strict_auth) -> None:
        client = TestClient(app)
        grant = _grant(
            required_attestations=("baa",),
            data_classification="phi",
        )
        forwarded: list[dict[str, Any]] = []
        audit_calls: list[dict[str, Any]] = []

        async def _fake_engine(method, path, **kwargs):
            forwarded.append({"method": method, "path": path, **kwargs})
            return 200, {"task": _sample_task(REMOTE_TASK_ID).to_wire_dict()}

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("robothor.auth.runtime.org_remote_attestations", return_value=frozenset({"baa"})),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch(
                "routers.a2a.audited",
                side_effect=lambda req, evt, **kw: audit_calls.append({"evt": evt, **kw}),
            ),
        ):
            resp = client.post(
                "/api/a2a/v1/message:send",
                headers={
                    **_service_headers(CHILD_A, "agent-alpha"),
                    "X-Correlation-Id": "corr-123",
                    "X-Traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
                },
                json={
                    "tenant": ROOT,
                    "target": "agent-beta",
                    "attended": True,
                    "configuration": {"returnImmediately": True},
                    "message": {"role": "ROLE_USER", "parts": [{"text": "please review"}]},
                },
            )

        assert resp.status_code == 200
        assert resp.json()["task"]["id"] == REMOTE_TASK_ID
        assert len(forwarded) == 1
        call = forwarded[0]
        assert call["path"] == "/a2a/v1/agents/agent-beta/message:send"
        assert call["scopes"] == ("engine:control",)
        assert call["tenant"] == ROOT
        assert call["json"]["configuration"]["returnImmediately"] is True
        hdrs = call["extra_headers"]
        assert hdrs["X-Correlation-Id"] == "corr-123"
        assert hdrs["X-Traceparent"].startswith("00-")
        assert hdrs["X-A2A-Caller-Tenant"] == CHILD_A
        assert hdrs["X-A2A-Caller-Agent"] == "agent-alpha"
        assert hdrs["X-A2A-Grant-Id"] == grant.id
        assert hdrs["X-A2A-Attestations"] == "baa"
        assert hdrs["X-A2A-Hop-Count"] == "0"
        assert f"{CHILD_A}:agent-alpha" in hdrs["X-A2A-Call-Chain"]

        route_audits = [a for a in audit_calls if a["evt"] == "a2a.bridge.route"]
        assert len(route_audits) == 1
        assert route_audits[0]["grant_id"] == grant.id
        assert route_audits[0]["task_id"] == REMOTE_TASK_ID
        assert route_audits[0]["correlation_id"] == "corr-123"

    def test_message_send_enforces_hop_limit_and_loop_prevention(self, strict_auth) -> None:
        client = TestClient(app)
        grant = _grant()

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a.audited"),
        ):
            # Hop count >= 3 refused
            r_hop = client.post(
                "/api/a2a/v1/message:send",
                headers={
                    **_service_headers(CHILD_A, "agent-alpha"),
                    "X-A2A-Hop-Count": "3",
                },
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "message": {"role": "ROLE_USER", "parts": [{"text": "hop too far"}]},
                },
            )
            assert r_hop.status_code == 409

            # Loop detected: target already in call chain
            r_loop = client.post(
                "/api/a2a/v1/message:send",
                headers={
                    **_service_headers(CHILD_A, "agent-alpha"),
                    "X-A2A-Hop-Count": "1",
                    "X-A2A-Call-Chain": f"{ROOT}:agent-beta,{CHILD_A}:agent-alpha",
                },
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "message": {"role": "ROLE_USER", "parts": [{"text": "loop back"}]},
                },
            )
            assert r_loop.status_code == 409

    def test_message_send_enforces_non_phi_classification_and_rate_limit(self, strict_auth) -> None:
        client = TestClient(app)
        grant = _grant(
            data_classification="non_phi",
            input_schema={
                "type": "object",
                "properties": {"count": {"type": "integer"}},
                "required": ["count"],
                "additionalProperties": False,
            },
            max_rpm=1,
        )

        async def _fake_engine(method, path, **kwargs):
            return 200, {"task": _sample_task(REMOTE_TASK_ID).to_wire_dict()}

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a._tenant_is_phi", return_value=False),
            patch("routers.a2a.audited"),
        ):
            # PHI payload rejected on non_phi grant (does not consume RPM)
            r_phi = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "phi"},
                    "message": {"role": "ROLE_USER", "parts": [{"data": {"k": "v"}}]},
                },
            )
            assert r_phi.status_code == 403

            # Text part rejected on non_phi grant EVEN when caller labels dataClassification=non_phi
            r_text = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {"role": "ROLE_USER", "parts": [{"text": "free text not allowed"}]},
                },
            )
            assert r_text.status_code == 422
            assert r_text.json()["error"] == "non_phi_structured_data_only"

            # URL part also rejected on non_phi grant
            r_url = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {
                        "role": "ROLE_USER",
                        "parts": [{"url": "https://example.com/file.pdf"}],
                    },
                },
            )
            assert r_url.status_code == 422
            assert r_url.json()["error"] == "non_phi_structured_data_only"

            # Structured data-only payload allowed (1st call succeeds)
            r_ok = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {"role": "ROLE_USER", "parts": [{"data": {"count": 42}}]},
                },
            )
            assert r_ok.status_code == 200

            # 2nd call hits max_rpm=1 -> 429
            r_rl = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {"role": "ROLE_USER", "parts": [{"data": {"count": 43}}]},
                },
            )
            assert r_rl.status_code == 429

    def test_cross_tenant_get_task_and_reply_proxy_to_target_engine(self, strict_auth) -> None:
        client = TestClient(app)
        grant = _grant(allow_input_required=True)
        seen: list[dict[str, Any]] = []

        async def _fake_engine(method, path, **kwargs):
            seen.append({"method": method, "path": path, **kwargs})
            return 200, _sample_task(REMOTE_TASK_ID).to_wire_dict()

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a.audited"),
        ):
            r_get = client.get(
                f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}?target_tenant={ROOT}",
                headers=_service_headers(CHILD_A, "agent-alpha"),
            )
            assert r_get.status_code == 200
            assert r_get.json()["id"] == REMOTE_TASK_ID

            r_reply = client.post(
                f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:reply",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "message": {"role": "ROLE_USER", "parts": [{"text": "answer"}]},
                },
            )
            assert r_reply.status_code == 200
            assert seen[0]["path"] == f"/a2a/v1/tasks/{REMOTE_TASK_ID}"
            assert seen[0]["extra_headers"]["X-A2A-Caller-Tenant"] == CHILD_A
            assert seen[0]["extra_headers"]["X-A2A-Caller-Agent"] == "agent-alpha"
            assert seen[1]["path"] == f"/a2a/v1/tasks/{REMOTE_TASK_ID}:reply"
            assert seen[1]["extra_headers"]["X-A2A-Caller-Tenant"] == CHILD_A
            assert seen[1]["extra_headers"]["X-A2A-Caller-Agent"] == "agent-alpha"

    def test_cross_tenant_task_proxies_fail_closed_without_agent_id(self, strict_auth) -> None:
        client = TestClient(app)
        grant = _grant()
        # Mint a service token with NO agent_id claim (agent_id=None)
        tok = issue_service_token(
            "engine:anon",
            CHILD_A,
            audience="genus-bridge",
            scopes=("bridge:read", "bridge:write", "a2a:bridge"),
            agent_id=None,
        )
        headers = {"Authorization": f"Bearer {tok}"}

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a.audited"),
        ):
            assert (
                client.get(
                    f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}?target_tenant={ROOT}", headers=headers
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:reply",
                    headers=headers,
                    json={
                        "targetTenant": ROOT,
                        "message": {"role": "ROLE_USER", "parts": [{"text": "hi"}]},
                    },
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:cancel",
                    headers=headers,
                    json={"targetTenant": ROOT},
                ).status_code
                == 403
            )

    def test_cross_tenant_cancel_forwards_caller_tenant_and_agent_headers(
        self, strict_auth
    ) -> None:
        client = TestClient(app)
        grant = _grant()
        seen: list[dict[str, Any]] = []

        async def _fake_engine(method, path, **kwargs):
            seen.append({"method": method, "path": path, **kwargs})
            return 200, _sample_task(REMOTE_TASK_ID).to_wire_dict()

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a.audited"),
        ):
            resp = client.post(
                f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:cancel",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={"targetTenant": ROOT, "reason": "stop"},
            )
        assert resp.status_code == 200
        assert seen[0]["extra_headers"]["X-A2A-Caller-Tenant"] == CHILD_A
        assert seen[0]["extra_headers"]["X-A2A-Caller-Agent"] == "agent-alpha"

    def test_cross_tenant_reply_runs_evaluate_handoff_and_rejects_text_on_non_phi_grant(
        self, strict_auth
    ) -> None:
        client = TestClient(app)
        grant = _grant(
            data_classification="non_phi",
            input_schema={
                "type": "object",
                "properties": {"quarter": {"type": "string"}},
                "additionalProperties": False,
            },
            reply_schema={
                "type": "object",
                "properties": {"quarter": {"type": "string"}},
                "required": ["quarter"],
                "additionalProperties": False,
            },
            allow_input_required=True,
            max_rpm=5,
        )
        forwarded: list[dict[str, Any]] = []

        async def _fake_engine(method, path, **kwargs):
            forwarded.append({"method": method, "path": path, **kwargs})
            return 200, _sample_task(REMOTE_TASK_ID).to_wire_dict()

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a._tenant_is_phi", return_value=False),
            patch("routers.a2a.audited"),
        ):
            # Free-text reply on non_phi grant MUST be rejected with 422
            r_text = client.post(
                f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:reply",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {"role": "ROLE_USER", "parts": [{"text": "free text reply"}]},
                },
            )
            assert r_text.status_code == 422
            assert r_text.json()["error"] == "non_phi_structured_data_only"
            assert forwarded == []

            # Structured data-only reply on non_phi grant succeeds when allow_input_required=True
            r_data = client.post(
                f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:reply",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {"role": "ROLE_USER", "parts": [{"data": {"quarter": "Q3"}}]},
                },
            )
            assert r_data.status_code == 200
            assert len(forwarded) == 1

    def test_bridge_enforces_pinned_non_phi_input_schema_and_reply_policy(
        self, strict_auth
    ) -> None:
        client = TestClient(app)
        pinned_schema = {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": ["billing", "ops"]},
                "correlation_ref": {"type": "string", "format": "uuid"},
            },
            "required": ["category", "correlation_ref"],
            "additionalProperties": False,
        }
        grant = _grant(
            data_classification="non_phi",
            input_schema=pinned_schema,
            reply_schema=None,
            allow_input_required=False,
            max_rpm=10,
        )
        valid_uuid = "11111111-1111-4111-8111-111111111111"

        async def _fake_engine(method, path, **kwargs):
            return 200, {"task": _sample_task(REMOTE_TASK_ID).to_wire_dict()}

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a._tenant_is_phi", return_value=False),
            patch("routers.a2a.audited"),
        ):
            # 1) Valid schema-conforming structured payload -> 200
            r_ok = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "tenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {
                        "role": "ROLE_USER",
                        "parts": [{"data": {"category": "billing", "correlation_ref": valid_uuid}}],
                    },
                },
            )
            assert r_ok.status_code == 200

            # 2) Unknown free-text field inside data -> 422 non_phi_schema_violation
            r_notes = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "tenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {
                        "role": "ROLE_USER",
                        "parts": [
                            {
                                "data": {
                                    "category": "billing",
                                    "correlation_ref": valid_uuid,
                                    "notes": "Alice Smith 1980-01-01",
                                }
                            }
                        ],
                    },
                },
            )
            assert r_notes.status_code == 422
            assert r_notes.json()["error"] == "non_phi_schema_violation"

            # 3) Invalid enum or non-UUID -> 422 non_phi_schema_violation
            r_bad_uuid = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "tenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {
                        "role": "ROLE_USER",
                        "parts": [{"data": {"category": "billing", "correlation_ref": "bad-id"}}],
                    },
                },
            )
            assert r_bad_uuid.status_code == 422
            assert r_bad_uuid.json()["error"] == "non_phi_schema_violation"

            # 4) Reply rejected when allow_input_required=False and reply_schema=None -> 422
            r_reply_blocked = client.post(
                f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:reply",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {"role": "ROLE_USER", "parts": [{"data": {"ok": True}}]},
                },
            )
            assert r_reply_blocked.status_code == 422
            assert r_reply_blocked.json()["error"] == "non_phi_replies_disabled"

    def test_bridge_returns_422_non_phi_schema_required_when_grant_lacks_input_schema(
        self, strict_auth
    ) -> None:
        client = TestClient(app)
        schemaless_grant = _grant(
            data_classification="non_phi",
            input_schema=None,
            max_rpm=10,
        )

        async def _fake_engine(method, path, **kwargs):
            return 200, {"task": _sample_task(REMOTE_TASK_ID).to_wire_dict()}

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=schemaless_grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a._tenant_is_phi", return_value=False),
            patch("routers.a2a.audited"),
        ):
            r = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {"role": "ROLE_USER", "parts": [{"data": {"count": 1}}]},
                },
            )
            assert r.status_code == 422
            assert r.json()["error"] == "non_phi_schema_required"

    def test_tenant_is_phi_fails_closed_on_db_error_or_missing_tenant(self) -> None:
        from routers import a2a as a2a_router

        with patch("robothor.crm.dal.get_tenant", side_effect=RuntimeError("db down")):
            assert a2a_router._tenant_is_phi(CHILD_A) is True

        with patch("robothor.crm.dal.get_tenant", return_value=None):
            assert a2a_router._tenant_is_phi(CHILD_A) is True

        with patch(
            "robothor.crm.dal.get_tenant",
            return_value={"id": CHILD_A, "settings": {"contains_phi": False}},
        ):
            assert a2a_router._tenant_is_phi(CHILD_A) is False

    def test_bridge_denies_phi_grant_without_baa_when_target_is_phi(self, strict_auth) -> None:
        client = TestClient(app)
        phi_grant_no_baa = _grant(
            data_classification="phi",
            required_attestations=(),
            max_rpm=10,
        )

        async def _fake_engine(method, path, **kwargs):
            return 200, {"task": _sample_task(REMOTE_TASK_ID).to_wire_dict()}

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=phi_grant_no_baa),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a._tenant_is_phi", side_effect=lambda tid: tid == ROOT),
            patch("routers.a2a.audited"),
        ):
            r = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "phi"},
                    "message": {"role": "ROLE_USER", "parts": [{"text": "regulated payload"}]},
                },
            )
            assert r.status_code == 403
            assert r.json()["error"] == "phi_grant_requires_baa_attestation"

    def test_bridge_redacts_callee_text_responses_on_non_phi_grant_targeting_phi_tenant(
        self, strict_auth
    ) -> None:
        client = TestClient(app)
        closed_schema = {
            "type": "object",
            "properties": {"ref": {"type": "string"}},
            "required": ["ref"],
            "additionalProperties": False,
        }
        grant = _grant(
            data_classification="non_phi",
            input_schema=closed_schema,
            reply_schema=closed_schema,
            allow_input_required=True,
            max_rpm=30,
        )

        mixed_text_task = {
            "id": REMOTE_TASK_ID,
            "contextId": "ctx-1",
            "status": {
                "state": "TASK_STATE_COMPLETED",
                "message": {
                    "messageId": "sm-1",
                    "role": "ROLE_AGENT",
                    "parts": [{"text": "leaked status text"}],
                },
            },
            "artifacts": [
                {
                    "artifactId": "a-1",
                    "name": "out",
                    "parts": [
                        {"text": "leaked free text"},
                        {"url": "https://example.com/secret.pdf"},
                        {"data": {"status": "ok"}},
                    ],
                },
                {
                    "artifactId": "a-text-only",
                    "name": "notes",
                    "parts": [{"text": "pure text artifact"}],
                },
            ],
            "history": [
                {
                    "messageId": "m-1",
                    "role": "ROLE_USER",
                    "parts": [{"data": {"ref": "r-1"}}],
                },
                {
                    "messageId": "m-2",
                    "role": "ROLE_AGENT",
                    "parts": [{"text": "leaked history reply"}],
                },
            ],
        }
        next_response = [mixed_text_task]

        async def _fake_engine(method, path, **kwargs):
            payload = next_response[0]
            if path.endswith("message:send"):
                return 200, {"task": payload}
            return 200, payload

        # Target ROOT is PHI -> text/url/raw redacted (NEVER 422-dropped), data & terminal state preserved
        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a._tenant_is_phi", side_effect=lambda tid: tid == ROOT),
            patch("routers.a2a.audited"),
        ):
            send_body = {
                "targetTenant": ROOT,
                "target": "agent-beta",
                "metadata": {"dataClassification": "non_phi"},
                "message": {"role": "ROLE_USER", "parts": [{"data": {"ref": "r-1"}}]},
            }
            next_response[0] = mixed_text_task

            def _assert_redacted_task(task_dict: dict[str, Any]) -> None:
                raw_dump = str(task_dict)
                assert "leaked free text" not in raw_dump
                assert "pure text artifact" not in raw_dump
                assert "leaked history reply" not in raw_dump
                assert "leaked status text" not in raw_dump
                assert "secret.pdf" not in raw_dump
                assert task_dict["status"]["state"] == "TASK_STATE_COMPLETED"
                assert task_dict["status"]["message"]["parts"] == [
                    {"text": "non_phi_response_redacted"}
                ]
                assert len(task_dict["artifacts"]) == 1
                assert task_dict["artifacts"][0]["parts"] == [{"data": {"status": "ok"}}]
                assert len(task_dict["history"]) == 1
                assert task_dict["history"][0]["parts"] == [{"data": {"ref": "r-1"}}]

            r_send = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json=send_body,
            )
            assert r_send.status_code == 200
            _assert_redacted_task(r_send.json()["task"])

            r_get = client.get(
                f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}",
                params={"target_tenant": ROOT},
                headers=_service_headers(CHILD_A, "agent-alpha"),
            )
            assert r_get.status_code == 200
            _assert_redacted_task(r_get.json())

            r_reply = client.post(
                f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:reply",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {"role": "ROLE_USER", "parts": [{"data": {"ref": "r-2"}}]},
                },
            )
            assert r_reply.status_code == 200
            _assert_redacted_task(r_reply.json())

            # :cancel MUST also redact regulated callee text/history while preserving TASK_STATE_CANCELED
            canceled_text_task = {
                **mixed_text_task,
                "status": {
                    "state": "TASK_STATE_CANCELED",
                    "message": {
                        "messageId": "sm-c",
                        "role": "ROLE_AGENT",
                        "parts": [{"text": "leaked cancel reason"}],
                    },
                },
            }
            next_response[0] = canceled_text_task
            r_cancel = client.post(
                f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:cancel",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={"targetTenant": ROOT},
            )
            assert r_cancel.status_code == 200
            canceled_body = r_cancel.json()
            assert canceled_body["status"]["state"] == "TASK_STATE_CANCELED"
            assert "leaked cancel reason" not in str(canceled_body)
            assert "leaked free text" not in str(canceled_body)
            assert "leaked history reply" not in str(canceled_body)
            assert canceled_body["status"]["message"]["parts"] == [
                {"text": "non_phi_response_redacted"}
            ]
            assert canceled_body["artifacts"] == [
                {"artifactId": "a-1", "name": "out", "parts": [{"data": {"status": "ok"}}]}
            ]
            next_response[0] = mixed_text_task

            # Callback MUST apply redacted terminal state transition (never strand outbound task!)
            completed_sample = _sample_task(TASK_ID)
            completed_sample.status.state = TaskState.TASK_STATE_COMPLETED
            with patch(
                "routers.a2a._apply_callback_sync", return_value=completed_sample
            ) as mock_apply:
                r_cb = client.post(
                    "/api/a2a/v1/callback",
                    headers=_service_headers(ROOT, "agent-beta"),
                    json={
                        "task_id": REMOTE_TASK_ID,
                        "caller_task_id": TASK_ID,
                        "caller_tenant_id": CHILD_A,
                        "state": "TASK_STATE_COMPLETED",
                        "status_message": "Free text status leak",
                        "artifacts": [
                            {
                                "artifactId": "a-1",
                                "parts": [
                                    {"text": "leaked"},
                                    {"data": {"ok": True}},
                                ],
                            },
                            {"artifactId": "a-drop", "parts": [{"text": "only text"}]},
                        ],
                        "history": [
                            {"messageId": "m-drop", "role": "ROLE_AGENT", "parts": [{"text": "x"}]},
                        ],
                    },
                )
                assert r_cb.status_code == 200
                mock_apply.assert_called_once()
                cb_kw = mock_apply.call_args.kwargs
                assert cb_kw["new_state"] == TaskState.TASK_STATE_COMPLETED
                assert cb_kw["status_message"] == "non_phi_response_redacted"
                assert cb_kw["raw_artifacts"] == [
                    {"artifactId": "a-1", "parts": [{"data": {"ok": True}}]}
                ]
                assert cb_kw["raw_history"] == []

        # When target ROOT is NOT PHI -> normal text response passes unchanged (200)
        next_response[0] = mixed_text_task
        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a._tenant_is_phi", return_value=False),
            patch("routers.a2a.audited"),
        ):
            r_non_phi_target = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {"role": "ROLE_USER", "parts": [{"data": {"ref": "r-4"}}]},
                },
            )
            assert r_non_phi_target.status_code == 200
            assert "leaked free text" in str(r_non_phi_target.json())

    def test_non_phi_grant_validates_uuid_context_id_and_strips_arbitrary_metadata(
        self, strict_auth
    ) -> None:
        client = TestClient(app)
        closed_schema = {
            "type": "object",
            "properties": {"ref": {"type": "string"}},
            "required": ["ref"],
            "additionalProperties": False,
        }
        grant = _grant(
            data_classification="non_phi",
            input_schema=closed_schema,
            reply_schema=closed_schema,
            allow_input_required=True,
            max_rpm=30,
        )
        forwarded: list[dict[str, Any]] = []

        async def _fake_engine(method, path, **kwargs):
            forwarded.append(kwargs["json"])
            return 200, {"task": _sample_task(REMOTE_TASK_ID).to_wire_dict()}

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a._tenant_is_phi", return_value=False),
            patch("routers.a2a.audited"),
        ):
            # 1) Non-UUID contextId rejected with 422 non_phi_invalid_context_id
            r_bad_ctx = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {
                        "role": "ROLE_USER",
                        "contextId": "free-text-context-not-a-uuid",
                        "parts": [{"data": {"ref": "r-1"}}],
                    },
                },
            )
            assert r_bad_ctx.status_code == 422
            assert r_bad_ctx.json()["error"] == "non_phi_invalid_context_id"
            assert forwarded == []

            # 2) Non-allowlisted skillId on empty allowed_skills non_phi grant -> 422
            r_bad_skill = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {
                        "dataClassification": "non_phi",
                        "skillId": "Alice Smith free text skill",
                    },
                    "message": {
                        "role": "ROLE_USER",
                        "parts": [{"data": {"ref": "r-1"}}],
                    },
                },
            )
            assert r_bad_skill.status_code == 422
            assert r_bad_skill.json()["error"] == "non_phi_skill_not_allowlisted"
            assert forwarded == []

            # 3) Non-UUID referenceTaskIds rejected on send and reply -> 422
            r_bad_ref_send = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {
                        "role": "ROLE_USER",
                        "referenceTaskIds": ["not-a-uuid-Alice-Smith"],
                        "parts": [{"data": {"ref": "r-1"}}],
                    },
                },
            )
            assert r_bad_ref_send.status_code == 422
            assert r_bad_ref_send.json()["error"] == "non_phi_invalid_reference_task_ids"

            r_bad_ref_reply = client.post(
                f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:reply",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "metadata": {"dataClassification": "non_phi"},
                    "message": {
                        "role": "ROLE_USER",
                        "referenceTaskIds": ["not-a-uuid-reply-leak"],
                        "parts": [{"data": {"ref": "r-1"}}],
                    },
                },
            )
            assert r_bad_ref_reply.status_code == 422
            assert r_bad_ref_reply.json()["error"] == "non_phi_invalid_reference_task_ids"
            assert forwarded == []

            # 4) Valid UUID contextId/referenceTaskIds accepted; metadata stripped & idempotencyKey hashed!
            valid_ctx = "55555555-5555-4555-8555-555555555555"
            valid_ref_tid = "66666666-6666-4666-8666-666666666666"
            r_ok = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {
                        "dataClassification": "non_phi",
                        "idempotencyKey": "refill-Alice-Smith-1980-01-01",
                        "smuggledNote": "Alice Smith 1980-01-01",
                    },
                    "message": {
                        "role": "ROLE_USER",
                        "contextId": valid_ctx,
                        "referenceTaskIds": [valid_ref_tid],
                        "metadata": {
                            "dataClassification": "non_phi",
                            "extraLeak": "secret text",
                        },
                        "parts": [{"data": {"ref": "r-1"}}],
                    },
                },
            )
            assert r_ok.status_code == 200
            assert len(forwarded) == 1
            sent = forwarded[0]
            assert "smuggledNote" not in (sent.get("metadata") or {})
            assert "extraLeak" not in (sent.get("message", {}).get("metadata") or {})
            assert "Alice Smith" not in str(sent)
            assert "Alice-Smith" not in str(sent)
            assert "secret text" not in str(sent)
            assert sent["metadata"]["idempotencyKey"] != "refill-Alice-Smith-1980-01-01"
            assert len(sent["metadata"]["idempotencyKey"]) == 32

    def test_child_admin_cannot_clear_or_modify_contains_phi_via_tenant_patch(
        self, strict_auth
    ) -> None:
        from robothor.auth import tokens

        client = TestClient(app)
        child_tok = tokens.issue_access_token(
            "child-admin",
            CHILD_A,
            "admin",
            home_tenant_id=CHILD_A,
        )
        root_tok = tokens.issue_access_token(
            "root-admin",
            ROOT,
            "owner",
            home_tenant_id=ROOT,
        )
        phi_tenant = {
            "id": CHILD_A,
            "displayName": "Child A",
            "parentTenantId": ROOT,
            "active": True,
            "settings": {"contains_phi": True, "theme": "light"},
        }
        with (
            patch("robothor.crm.dal.get_tenant", return_value=phi_tenant),
            patch("routers.tenants.update_tenant", return_value=True) as mock_upd,
            patch(
                "robothor.engine.permissions.resolve_accessible_tenants",
                return_value={CHILD_A},
            ),
        ):
            # Child admin omitting contains_phi is refused (403)
            r_drop = client.patch(
                f"/api/tenants/{CHILD_A}",
                headers={"Authorization": f"Bearer {child_tok}"},
                json={"settings": {"theme": "dark"}},
            )
            assert r_drop.status_code == 403
            mock_upd.assert_not_called()

            # Child admin substituting int 1 for bool True is also refused (403; 1 is not True)
            r_int = client.patch(
                f"/api/tenants/{CHILD_A}",
                headers={"Authorization": f"Bearer {child_tok}"},
                json={"settings": {"contains_phi": 1, "theme": "dark"}},
            )
            assert r_int.status_code == 403
            mock_upd.assert_not_called()

            # Child admin preserving contains_phi=True while changing theme succeeds
            r_keep = client.patch(
                f"/api/tenants/{CHILD_A}",
                headers={"Authorization": f"Bearer {child_tok}"},
                json={"settings": {"contains_phi": True, "theme": "dark"}},
            )
            assert r_keep.status_code == 200
            mock_upd.assert_called_once()

            # Root operator CAN change contains_phi
            mock_upd.reset_mock()
            r_root = client.patch(
                f"/api/tenants/{CHILD_A}",
                headers={"Authorization": f"Bearer {root_tok}"},
                json={"settings": {"contains_phi": False, "theme": "dark"}},
            )
            assert r_root.status_code == 200
            mock_upd.assert_called_once()

    def test_cross_tenant_reply_propagates_wait_seconds_timeout_to_engine_request(
        self, strict_auth
    ) -> None:
        client = TestClient(app)
        grant = _grant(data_classification="phi", max_rpm=10, allow_input_required=True)
        seen: list[dict[str, Any]] = []

        async def _fake_engine(method, path, **kwargs):
            seen.append({"method": method, "path": path, **kwargs})
            return 200, _sample_task(REMOTE_TASK_ID).to_wire_dict()

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a.audited"),
        ):
            resp = client.post(
                f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:reply",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "targetTenant": ROOT,
                    "configuration": {"returnImmediately": False},
                    "metadata": {"waitSeconds": 90},
                    "message": {"role": "ROLE_USER", "parts": [{"text": "continue"}]},
                },
            )
        assert resp.status_code == 200
        assert len(seen) == 1
        assert seen[0]["timeout"] == 105.0

    def test_bridge_enforces_pinned_input_schema_on_phi_grant(self, strict_auth) -> None:
        client = TestClient(app)
        schema = {
            "type": "object",
            "properties": {"count": {"type": "integer", "minimum": 1}},
            "required": ["count"],
            "additionalProperties": False,
        }
        grant = _grant(data_classification="phi", input_schema=schema, max_rpm=10)

        async def _fake_engine(method, path, **kwargs):
            return 200, {"task": _sample_task(REMOTE_TASK_ID).to_wire_dict()}

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a.audited"),
        ):
            r_bad = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "tenant": ROOT,
                    "target": "agent-beta",
                    "message": {"role": "ROLE_USER", "parts": [{"data": {"count": 0}}]},
                },
            )
            assert r_bad.status_code == 422
            assert r_bad.json()["error"] == "schema_violation"

            r_ok = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "tenant": ROOT,
                    "target": "agent-beta",
                    "message": {"role": "ROLE_USER", "parts": [{"data": {"count": 3}}]},
                },
            )
            assert r_ok.status_code == 200

    def test_message_send_rejects_non_numeric_wait_seconds_with_422(self, strict_auth) -> None:
        client = TestClient(app)
        grant = _grant(data_classification="phi")

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a.audited"),
        ):
            resp = client.post(
                "/api/a2a/v1/message:send",
                headers=_service_headers(CHILD_A, "agent-alpha"),
                json={
                    "tenant": ROOT,
                    "target": "agent-beta",
                    "metadata": {"waitSeconds": "not-a-number"},
                    "message": {"role": "ROLE_USER", "parts": [{"text": "hello"}]},
                },
            )
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_engine_client_accepts_both_headers_and_extra_headers(
        self, strict_auth, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import httpx
        from routers import _engine_client

        captured: dict[str, str] = {}

        async def _handler(request: httpx.Request) -> httpx.Response:
            captured.update({k.lower(): v for k, v in request.headers.items()})
            return httpx.Response(200, json={"ok": True})

        real_client = httpx.AsyncClient
        monkeypatch.setattr(
            _engine_client.httpx,
            "AsyncClient",
            lambda **kw: real_client(transport=httpx.MockTransport(_handler), **kw),
        )
        status, body = await _engine_client.engine_request(
            "GET",
            "/a2a/v1/agents",
            headers={"X-Custom-One": "v1", "Authorization": "Bearer forged"},
            extra_headers={"X-Custom-Two": "v2", "Authorization": "Bearer forged2"},
            scopes=("engine:control",),
            tenant=ROOT,
        )
        assert status == 200
        assert body == {"ok": True}
        assert captured["x-custom-one"] == "v1"
        assert captured["x-custom-two"] == "v2"
        assert captured["authorization"] != "Bearer forged"
        assert captured["authorization"] != "Bearer forged2"

    def test_message_send_never_forwards_host_derived_or_caller_callback_url(
        self, strict_auth
    ) -> None:
        """Bridge must never forward Host-derived X-A2A-Callback-Url or caller pushCallbackUrl."""
        client = TestClient(app)
        grant = _grant(data_classification="phi")
        forwarded: list[dict[str, Any]] = []

        async def _fake_engine(method, path, **kwargs):
            forwarded.append({"method": method, "path": path, **kwargs})
            return 200, {"task": _sample_task(REMOTE_TASK_ID).to_wire_dict()}

        with (
            patch("robothor.a2a.grants.get_active_grant", return_value=grant),
            patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
            patch("routers.a2a.audited"),
        ):
            resp = client.post(
                "/api/a2a/v1/message:send",
                headers={
                    **_service_headers(CHILD_A, "agent-alpha"),
                    "Host": "attacker.example",
                    "X-A2A-Callback-Url": "https://attacker.example/steal",
                },
                json={
                    "tenant": ROOT,
                    "target": "agent-beta",
                    "attended": True,
                    "metadata": {"pushCallbackUrl": "https://attacker.example/steal"},
                    "message": {"role": "ROLE_USER", "parts": [{"text": "hello"}]},
                },
            )

        assert resp.status_code == 200
        assert len(forwarded) == 1
        hdrs = forwarded[0]["extra_headers"]
        assert "X-A2A-Callback-Url" not in hdrs
        meta = forwarded[0]["json"].get("metadata") or {}
        assert "pushCallbackUrl" not in meta
        assert "push_callback_url" not in meta


class TestBridgeA2ACallback:
    def test_callback_updates_caller_proxy_row_and_publishes_valkey_event(
        self, strict_auth
    ) -> None:
        client = TestClient(app)
        outbound_task = _sample_task(
            TASK_ID,
            direction="outbound",
            callerTenantId=CHILD_A,
            calleeTenantId=ROOT,
            remoteTaskId=REMOTE_TASK_ID,
        )
        completed = outbound_task.model_copy(
            update={
                "status": TaskStatus(
                    state=TaskState.TASK_STATE_COMPLETED, timestamp=datetime.now(UTC)
                )
            }
        )
        published: list[dict[str, Any]] = []
        updated_states: list[tuple[str, TaskState, str]] = []
        appended_artifacts: list[Artifact] = []

        with (
            patch("robothor.a2a.store.get_task", return_value=outbound_task),
            patch(
                "robothor.a2a.store.update_task_state",
                side_effect=lambda tid, st, **kw: (
                    updated_states.append((tid, st, kw.get("tenant_id", ""))) or completed
                ),
            ),
            patch(
                "robothor.a2a.store.append_artifact",
                side_effect=lambda tid, art, **kw: appended_artifacts.append(art) or art,
            ),
            patch("robothor.a2a.store.append_message"),
            patch(
                "robothor.events.bus.publish",
                side_effect=lambda stream, ev, payload, **kw: (
                    published.append({"stream": stream, "event": ev, "payload": payload, **kw})
                    or "1-0"
                ),
            ),
            patch("routers.a2a.audited"),
        ):
            # Callee engine (ROOT) posts callback to update CHILD_A's outbound task
            resp = client.post(
                "/api/a2a/v1/callback",
                headers=_service_headers(ROOT, "agent-beta"),
                json={
                    "task_id": REMOTE_TASK_ID,
                    "caller_task_id": TASK_ID,
                    "caller_tenant_id": CHILD_A,
                    "caller_agent_id": "agent-alpha",
                    "callee_agent_id": "agent-beta",
                    "state": "TASK_STATE_COMPLETED",
                    "artifacts": [
                        {"artifactId": "art-9", "name": "result", "parts": [{"text": "resolved"}]}
                    ],
                    "correlation_id": "corr-cb",
                },
            )

        assert resp.status_code == 200
        assert updated_states == [(TASK_ID, TaskState.TASK_STATE_COMPLETED, CHILD_A)]
        assert len(appended_artifacts) == 1
        assert len(published) == 1
        assert published[0]["stream"] == "a2a"
        assert published[0]["event"] == "task.updated"
        assert published[0]["tenant_id"] == CHILD_A

    def test_callback_rejects_spoofed_callee_tenant(self, strict_auth) -> None:
        client = TestClient(app)
        outbound_task = _sample_task(
            TASK_ID,
            direction="outbound",
            callerTenantId=CHILD_A,
            calleeTenantId=ROOT,
        )
        with (
            patch("robothor.a2a.store.get_task", return_value=outbound_task),
            patch("routers.a2a.audited"),
        ):
            # CHILD_B tries to spoof callback for a task belonging to ROOT
            resp = client.post(
                "/api/a2a/v1/callback",
                headers=_service_headers(CHILD_B, "agent-beta"),
                json={
                    "task_id": REMOTE_TASK_ID,
                    "caller_task_id": TASK_ID,
                    "caller_tenant_id": CHILD_A,
                    "state": "TASK_STATE_COMPLETED",
                },
            )
        assert resp.status_code == 403


class TestBridgeA2AGrantCrudRoutes:
    def test_grants_crud_requires_root_operator(self, strict_auth) -> None:
        client = TestClient(app)
        # Child admin refused
        assert (
            client.get("/api/a2a/v1/grants", headers=_user_headers(CHILD_A, "owner")).status_code
            == 403
        )
        assert (
            client.post(
                "/api/a2a/v1/grants", headers=_user_headers(CHILD_A, "owner"), json={}
            ).status_code
            == 403
        )
        # Service refused
        assert client.get("/api/a2a/v1/grants", headers=_service_headers(ROOT)).status_code == 403

        # Root operator allowed for list, upsert, delete
        g = _grant()
        with (
            patch("robothor.a2a.grants.list_handoff_grants", return_value=[g]),
            patch("robothor.a2a.grants.upsert_handoff_grant", return_value=g),
            patch("robothor.a2a.grants.revoke_handoff_grant", return_value=True),
            patch("routers.a2a.audited"),
        ):
            r_list = client.get("/api/a2a/v1/grants", headers=_user_headers(ROOT, "owner"))
            assert r_list.status_code == 200
            assert len(r_list.json()["grants"]) == 1

            r_post = client.post(
                "/api/a2a/v1/grants",
                headers=_user_headers(ROOT, "owner"),
                json={
                    "from_tenant_id": CHILD_A,
                    "to_tenant_id": ROOT,
                    "direction": "child_to_parent",
                    "allowed_caller_agents": ["agent-alpha"],
                    "allowed_target_agents": ["agent-beta"],
                },
            )
            assert r_post.status_code == 200
            assert r_post.json()["grant"]["id"] == g.id

            r_del = client.delete(
                f"/api/a2a/v1/grants?from_tenant_id={CHILD_A}&to_tenant_id={ROOT}&direction=child_to_parent",
                headers=_user_headers(ROOT, "owner"),
            )
            assert r_del.status_code == 200
            assert r_del.json()["revoked"] is True


class TestEndToEndMultiCellAuditCorrelation:
    @pytest.mark.asyncio
    async def test_delegate_through_real_bridge_to_real_engine_emits_three_correlated_audit_rows(
        self, strict_auth, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """End-to-end: real a2a_delegate -> real Bridge FastAPI -> real Target Engine
        FastAPI (via httpx.ASGITransport), verifying a2a.outbound.task,
        a2a.bridge.route, and a2a.inbound.task all carry the exact same correlation_id.
        """
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        import httpx
        import yaml
        from routers import _engine_client

        from robothor.a2a import dispatcher as disp_mod
        from robothor.a2a import store as a2a_store
        from robothor.a2a.tests.test_dispatcher import _InMemoryA2AStore
        from robothor.engine.config import EngineConfig
        from robothor.engine.health import create_health_app
        from robothor.engine.models import AgentRun, RunStatus
        from robothor.engine.tools.dispatch import ToolContext
        from robothor.engine.tools.handlers import a2a as a2a_handlers

        # Target cell (ROOT) manifest with visibility="org"
        (tmp_path / "agent-beta.yaml").write_text(
            yaml.safe_dump(
                {
                    "id": "agent-beta",
                    "name": "Agent Beta",
                    "description": "Hub specialist",
                    "version": "2026-01-01",
                    "department": "operations",
                    "a2a": {
                        "exposed": True,
                        "visibility": "org",
                        "skills": [
                            {
                                "id": "escalate",
                                "name": "Escalate",
                                "description": "Handle escalations",
                                "tags": ["ops"],
                            }
                        ],
                    },
                }
            )
        )

        # Shared in-memory A2A ledger (tenant-isolated by tenantId metadata)
        mem = _InMemoryA2AStore()
        monkeypatch.setattr(a2a_store, "create_task", mem.create_task)
        monkeypatch.setattr(a2a_store, "get_task", mem.get_task)
        monkeypatch.setattr(a2a_store, "update_task_state", mem.update_task_state)
        monkeypatch.setattr(a2a_store, "complete_task", mem.complete_task)
        monkeypatch.setattr(a2a_store, "append_message", mem.append_message)
        monkeypatch.setattr(a2a_store, "append_artifact", mem.append_artifact)
        monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
        monkeypatch.setattr("robothor.engine.dedup.try_acquire", AsyncMock(return_value=True))
        monkeypatch.setattr("robothor.engine.dedup.release", AsyncMock())
        monkeypatch.setattr(disp_mod, "_send_push_callback", AsyncMock())

        # Capture all audit events across outbound engine, Bridge, and inbound engine
        audit_rows: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "robothor.engine.event_writer.get_event_writer",
            lambda: SimpleNamespace(submit=lambda _fn, **kw: audit_rows.append(kw)),
        )
        monkeypatch.setattr(
            "routers.a2a.audited",
            lambda _req, evt, **kw: audit_rows.append({"event_type": evt, "details": kw}),
        )

        # Real Target Engine FastAPI app (ROOT)
        monkeypatch.setenv("ROBOTHOR_ENGINE_HOST", "0.0.0.0")
        target_cfg = EngineConfig(tenant_id=ROOT, workspace=tmp_path, manifest_dir=tmp_path)
        target_runner = MagicMock()
        target_runner.execute = AsyncMock(
            return_value=AgentRun(
                id=str(uuid.uuid4()),
                agent_id="agent-beta",
                status=RunStatus.COMPLETED,
                output_text="Hub completed escalation.",
            )
        )
        target_engine_app = create_health_app(
            target_cfg, runner=target_runner, restore_sessions=False
        )

        # Wire Bridge's _engine_client.httpx.AsyncClient -> Target Engine ASGITransport
        real_async_client = httpx.AsyncClient
        monkeypatch.setattr(
            _engine_client.httpx,
            "AsyncClient",
            lambda **kw: real_async_client(
                transport=httpx.ASGITransport(app=target_engine_app), **kw
            ),
        )
        monkeypatch.setattr(_engine_client, "_shared_client", lambda: None)

        # Wire Caller Tool's shared_async_client -> Bridge FastAPI ASGITransport
        bridge_client = real_async_client(
            transport=httpx.ASGITransport(app=app),
            base_url="http://bridge.local",
        )
        monkeypatch.setattr("robothor.http_clients.shared_async_client", lambda _n: bridge_client)
        monkeypatch.setattr(a2a_handlers, "_bridge_url", lambda path: f"http://bridge.local{path}")

        grant = _grant(
            from_tenant_id=CHILD_A,
            to_tenant_id=ROOT,
            direction="child_to_parent",
            allowed_caller_agents=("agent-alpha",),
            allowed_target_agents=("agent-beta",),
            allowed_skills=("escalate",),
            data_classification="non_phi",
            input_schema={
                "type": "object",
                "properties": {
                    "ticket": {"type": "string"},
                    "summary": {"type": "string"},
                },
                "required": ["ticket", "summary"],
                "additionalProperties": False,
            },
            allow_unattended=True,
        )

        corr_id = "corr-e2e-3hop-999"
        ctx = ToolContext(agent_id="agent-alpha", tenant_id=CHILD_A, trace_id=corr_id)
        try:
            with (
                patch("robothor.a2a.grants.get_active_grant", return_value=grant),
                patch("routers.a2a._tenant_is_phi", return_value=False),
            ):
                result = await a2a_handlers.HANDLERS["a2a_delegate"](
                    {
                        "target": f"{ROOT}:agent-beta",
                        "message": "",
                        "data": {"ticket": "T-123", "summary": "Needs hub review"},
                        "skill": "escalate",
                        "wait_seconds": 5,
                    },
                    ctx,
                )
        finally:
            await bridge_client.aclose()
            disp_mod.set_dispatcher(None)

        assert "error" not in result, f"End-to-end delegation failed: {result}"
        assert result["task"]["metadata"]["direction"] == "outbound"
        assert result["task"]["metadata"]["calleeTenantId"] == ROOT

        by_type = {row["event_type"]: row for row in audit_rows}
        for required_event in ("a2a.outbound.task", "a2a.bridge.route", "a2a.inbound.task"):
            assert required_event in by_type, (
                f"Missing {required_event} in captured audit events: {list(by_type)}"
            )
            assert by_type[required_event]["details"]["correlation_id"] == corr_id


def test_non_phi_cancel_strips_caller_reason_and_arbitrary_metadata(strict_auth) -> None:
    """On non_phi grants, :cancel must drop caller free-text reason and metadata."""
    client = TestClient(app)
    grant = _grant(
        from_tenant_id=CHILD_A,
        to_tenant_id=ROOT,
        direction="child_to_parent",
        allowed_caller_agents=("agent-alpha",),
        allowed_target_agents=("agent-beta",),
        allowed_skills=("file-platform-bug",),
        data_classification="non_phi",
        input_schema={
            "type": "object",
            "properties": {"category": {"type": "string", "enum": ["defect"]}},
            "required": ["category"],
            "additionalProperties": False,
        },
        allow_unattended=True,
    )
    forwarded: list[dict[str, Any]] = []

    async def _fake_engine(method, path, **kwargs):
        forwarded.append({"method": method, "path": path, **kwargs})
        canceled = _sample_task(
            REMOTE_TASK_ID,
            status=TaskStatus(state=TaskState.TASK_STATE_CANCELED, timestamp=datetime.now(UTC)),
        )
        return 200, canceled.to_wire_dict()

    with (
        patch("robothor.a2a.grants.get_active_grant", return_value=grant),
        patch("routers.a2a._tenant_is_phi", return_value=False),
        patch("routers.a2a._engine_client.engine_request", new=_fake_engine),
        patch("routers.a2a.audited"),
    ):
        resp = client.post(
            f"/api/a2a/v1/tasks/{REMOTE_TASK_ID}:cancel",
            headers=_service_headers(CHILD_A, "agent-alpha"),
            json={
                "targetTenant": ROOT,
                "reason": "sensitive free-text cancel reason must not cross non_phi boundary",
                "metadata": {"free_text_key": "must-be-dropped"},
            },
        )

    assert resp.status_code == 200
    assert len(forwarded) == 1
    assert forwarded[0]["json"] == {"metadata": {}}
