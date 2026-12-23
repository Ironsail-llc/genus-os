"""Tests for Engine Phase 2 multi-tenant A2A verification, confinement, callbacks, and tools."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import yaml

from robothor.a2a import dispatcher as disp_mod
from robothor.a2a import store as a2a_store
from robothor.a2a.models import (
    Message,
    MessageRole,
    Part,
    Task,
    TaskState,
    TaskStatus,
)
from robothor.auth.tokens import issue_service_token
from robothor.engine.config import EngineConfig
from robothor.engine.health import create_health_app
from robothor.engine.models import A2AConfig, AgentConfig, AgentRun, RunStatus, TriggerType
from robothor.engine.run_identity import attach_tenant_access
from robothor.engine.tests.test_offloop_sync_calls import SlowProbe, warm_executor
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers import a2a as a2a_handlers
from robothor.engine.tools.handlers import crm as crm_handlers

if TYPE_CHECKING:
    from pathlib import Path

KEY = "test-signing-key-at-least-32-bytes-long-xyz"


def _write_manifest(
    directory: Path,
    agent_id: str,
    *,
    exposed: bool = True,
    visibility: str = "org",
) -> None:
    data = {
        "id": agent_id,
        "name": f"Agent {agent_id}",
        "description": f"Worker {agent_id}",
        "version": "2026-01-01",
        "department": "operations",
        "a2a": {
            "exposed": exposed,
            "visibility": visibility,
            "skills": [
                {
                    "id": "handle",
                    "name": "Handle",
                    "description": "Handle work",
                    "tags": ["ops"],
                }
            ],
        },
    }
    (directory / f"{agent_id}.yaml").write_text(yaml.safe_dump(data))


def _engine_token(service_id: str, tenant_id: str) -> str:
    return issue_service_token(
        service_id,
        tenant_id,
        audience="genus-engine",
        scopes=("engine:control",),
    )


class TestEngineInboundTargetVerification:
    @pytest.mark.asyncio
    async def test_inbound_cross_tenant_requires_genus_bridge_principal_and_org_visibility(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", KEY)
        monkeypatch.setenv("GENUS_INSECURE_DEV_MODE", "false")
        monkeypatch.setenv("ROBOTHOR_ENGINE_HOST", "0.0.0.0")

        _write_manifest(tmp_path, "agent-org", exposed=True, visibility="org")
        _write_manifest(tmp_path, "agent-local", exposed=True, visibility="local")
        _write_manifest(tmp_path, "agent-hidden", exposed=False, visibility="org")

        cfg = EngineConfig(tenant_id="tenant-root", workspace=tmp_path, manifest_dir=tmp_path)
        app = create_health_app(cfg, runner=MagicMock(), restore_sessions=False)

        sample_task = Task(
            id=str(uuid.uuid4()),
            context_id="ctx-1",
            status=TaskStatus(state=TaskState.TASK_STATE_SUBMITTED, timestamp=datetime.now(UTC)),
            metadata={"direction": "inbound", "callerTenantId": "tenant-a", "grantId": "g-1"},
        )
        fake_disp = MagicMock()
        fake_disp.send_message = AsyncMock(return_value=sample_task)
        disp_mod.set_dispatcher(fake_disp)

        audits: list[dict[str, Any]] = []
        monkeypatch.setattr("robothor.audit.logger.log_event", lambda **kw: audits.append(kw))

        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                body = {
                    "configuration": {"returnImmediately": True},
                    "message": {"role": "ROLE_USER", "parts": [{"text": "escalated"}]},
                }
                # 1) Non-bridge service principal spoofing X-A2A-Caller-Tenant -> 403
                r_spoof = await client.post(
                    "/a2a/v1/agents/agent-org/message:send",
                    headers={
                        "Authorization": f"Bearer {_engine_token('some-other-service', 'tenant-root')}",
                        "X-A2A-Caller-Tenant": "tenant-a",
                        "X-A2A-Caller-Agent": "agent-alpha",
                    },
                    json=body,
                )
                assert r_spoof.status_code == 403

                bridge_tok = _engine_token("genus-bridge", "tenant-root")

                # 2) Local-only target agent rejected for cross-tenant -> 403
                r_local = await client.post(
                    "/a2a/v1/agents/agent-local/message:send",
                    headers={
                        "Authorization": f"Bearer {bridge_tok}",
                        "X-A2A-Caller-Tenant": "tenant-a",
                        "X-A2A-Caller-Agent": "agent-alpha",
                    },
                    json=body,
                )
                assert r_local.status_code == 403

                # 3) Unexposed target agent rejected -> 403
                r_hidden = await client.post(
                    "/a2a/v1/agents/agent-hidden/message:send",
                    headers={
                        "Authorization": f"Bearer {bridge_tok}",
                        "X-A2A-Caller-Tenant": "tenant-a",
                        "X-A2A-Caller-Agent": "agent-alpha",
                    },
                    json=body,
                )
                assert r_hidden.status_code == 403

                # 4) Valid genus-bridge call to visibility="org" returns SendMessageResponse
                r_ok = await client.post(
                    "/a2a/v1/agents/agent-org/message:send",
                    headers={
                        "Authorization": f"Bearer {bridge_tok}",
                        "X-A2A-Caller-Tenant": "tenant-a",
                        "X-A2A-Caller-Agent": "agent-alpha",
                        "X-A2A-Grant-Id": "grant-42",
                        "X-A2A-Callback-Url": "http://bridge.local/api/a2a/v1/callback",
                        "X-A2A-Hop-Count": "1",
                        "X-A2A-Call-Chain": "tenant-a:agent-alpha",
                    },
                    json=body,
                )
                assert r_ok.status_code == 200
                assert r_ok.json()["task"]["id"] == sample_task.id
                kw = fake_disp.send_message.await_args.kwargs
                assert kw["direction"] == "inbound"
                assert kw["caller_tenant_id"] == "tenant-a"
                assert kw["caller_agent_id"] == "agent-alpha"
                assert kw["metadata"]["grantId"] == "grant-42"
                assert (
                    kw["metadata"]["pushCallbackUrl"] == "http://bridge.local/api/a2a/v1/callback"
                )
        finally:
            disp_mod.set_dispatcher(None)


class TestCalleeTenantConfinementAndCallbacks:
    @pytest.mark.asyncio
    async def test_inbound_a2a_run_is_strictly_confined_to_own_tenant(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """CRITICAL SECURITY INVARIANT: even when root tenant's `main` has
        child_data_access=True and v2.child_tenant_access=True, an inbound
        cross-tenant A2A run MUST have accessible_tenant_ids == (callee_tenant_id,)
        so a child cell can never pivot through the hub into a sibling tenant.
        """
        run = AgentRun(
            id=str(uuid.uuid4()),
            agent_id="main",
            trigger_type=TriggerType.EVENT,
            trigger_detail="a2a:11111111-1111-4111-8111-111111111111",
            tenant_id="tenant-root",
        )
        with (
            patch("robothor.crm.dal.tenant_child_data_access", return_value=True),
            patch("robothor.engine.run_identity._agent_opts_in", return_value=True),
            patch(
                "robothor.engine.permissions.resolve_accessible_tenants",
                return_value=("tenant-root", "tenant-a", "tenant-b"),
            ),
        ):
            await attach_tenant_access(run, "tenant-root", identity=None)

        assert run.accessible_tenant_ids == ("tenant-root",)

    @pytest.mark.asyncio
    async def test_dispatcher_passes_confinement_and_fires_callback_on_inbound_completion(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from robothor.a2a.tests.test_dispatcher import _InMemoryA2AStore

        mem = _InMemoryA2AStore()
        monkeypatch.setattr(a2a_store, "create_task", mem.create_task)
        monkeypatch.setattr(a2a_store, "get_task", mem.get_task)
        monkeypatch.setattr(a2a_store, "update_task_state", mem.update_task_state)
        monkeypatch.setattr(a2a_store, "append_message", mem.append_message)
        monkeypatch.setattr(a2a_store, "append_artifact", mem.append_artifact)
        monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
        monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)
        monkeypatch.setattr("robothor.engine.dedup.try_acquire", AsyncMock(return_value=True))
        monkeypatch.setattr("robothor.engine.dedup.release", AsyncMock())

        org_agent = AgentConfig(
            id="main",
            name="Main",
            a2a=A2AConfig(exposed=True, visibility="org"),
        )
        monkeypatch.setattr(
            "robothor.a2a.dispatcher.load_agent_config",
            lambda agent_id, *_a, **_kw: org_agent if agent_id == "main" else None,
        )

        runner_calls: list[dict[str, Any]] = []

        async def _fake_execute(agent_id: str, message: str, **kwargs: Any) -> AgentRun:
            runner_calls.append({"agent_id": agent_id, **kwargs})
            return AgentRun(
                id=str(uuid.uuid4()),
                agent_id=agent_id,
                status=RunStatus.COMPLETED,
                output_text="Hub decision: approved.",
            )

        runner = MagicMock()
        runner.execute = _fake_execute

        callbacks_sent: list[dict[str, Any]] = []

        async def _fake_post_callback(
            url: str, payload: dict[str, Any], tenant_id: str, agent_id: str
        ) -> None:
            callbacks_sent.append(
                {"url": url, "payload": payload, "tenant_id": tenant_id, "agent_id": agent_id}
            )

        monkeypatch.setattr(disp_mod, "_send_push_callback", _fake_post_callback)

        cfg = EngineConfig(tenant_id="tenant-root", workspace=tmp_path, manifest_dir=tmp_path)
        dispatcher = disp_mod.A2ADispatcher(cfg, runner)

        task = await dispatcher.send_message(
            target_agent_id="main",
            message=Message(role=MessageRole.ROLE_USER, parts=[Part(text="escalate case")]),
            caller_agent_id="agent-alpha",
            caller_tenant_id="tenant-a",
            tenant_id="tenant-root",
            direction="inbound",
            wait_seconds=5,
            metadata={
                "grantId": "g-1",
                "callerTaskId": "99999999-9999-4999-8999-999999999999",
                "pushCallbackUrl": "http://bridge.local/api/a2a/v1/callback",
            },
        )

        assert task.status.state == TaskState.TASK_STATE_COMPLETED
        assert len(runner_calls) == 1
        assert runner_calls[0]["trigger_detail"].startswith("a2a:")
        assert runner_calls[0]["accessible_tenant_ids"] == ("tenant-root",)
        assert runner_calls[0]["user_id"] is None

        assert len(callbacks_sent) == 1
        assert callbacks_sent[0]["url"] == "http://bridge.local/api/a2a/v1/callback"
        assert callbacks_sent[0]["payload"]["state"] == "TASK_STATE_COMPLETED"
        assert (
            callbacks_sent[0]["payload"]["caller_task_id"] == "99999999-9999-4999-8999-999999999999"
        )
        assert callbacks_sent[0]["payload"]["caller_tenant_id"] == "tenant-a"


class TestCrossTenantA2AToolsAndEscalateCase:
    @pytest.mark.asyncio
    async def test_a2a_discover_org_and_all_fetches_bridge_cards(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_manifest(tmp_path, "agent-local", exposed=True, visibility="local")
        fake_disp = MagicMock()
        fake_disp.config = EngineConfig(
            tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path
        )
        fake_disp.base_url = "http://127.0.0.1:18800"
        disp_mod.set_dispatcher(fake_disp)

        async def _fake_bridge_request(method: str, path: str, ctx: ToolContext, **kw: Any):
            assert method == "GET"
            assert path == "/api/a2a/v1/agents"
            return 200, {
                "agents": [
                    {
                        "agent_id": "main",
                        "tenant": "tenant-root",
                        "direction": "child_to_parent",
                        "visibility": "org",
                        "card": {"name": "Main", "skills": [{"id": "triage", "tags": ["ops"]}]},
                    }
                ]
            }

        monkeypatch.setattr(a2a_handlers, "_bridge_request", _fake_bridge_request)
        ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a", workspace=str(tmp_path))
        try:
            org_res = await a2a_handlers.HANDLERS["a2a_discover"]({"scope": "org"}, ctx)
            assert [a["agent_id"] for a in org_res["agents"]] == ["main"]
            assert org_res["agents"][0]["tenant"] == "tenant-root"

            all_res = await a2a_handlers.HANDLERS["a2a_discover"]({"scope": "all"}, ctx)
            assert {a["agent_id"] for a in all_res["agents"]} == {"agent-local", "main"}
        finally:
            disp_mod.set_dispatcher(None)

    @pytest.mark.asyncio
    async def test_a2a_delegate_cross_tenant_parent_syntax_idempotency_and_reply_status_proxy(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from robothor.a2a.tests.test_dispatcher import _InMemoryA2AStore

        mem = _InMemoryA2AStore()
        monkeypatch.setattr(a2a_store, "create_task", mem.create_task)
        monkeypatch.setattr(a2a_store, "get_task", mem.get_task)
        monkeypatch.setattr(a2a_store, "update_task_state", mem.update_task_state)
        monkeypatch.setattr(a2a_store, "append_message", mem.append_message)
        monkeypatch.setattr(a2a_store, "append_artifact", mem.append_artifact)

        fake_disp = MagicMock()
        fake_disp.get_task = AsyncMock(
            side_effect=lambda tid, tenant_id=None, **_kw: mem.get_task(
                tid, tenant_id=tenant_id or "tenant-a"
            )
        )
        disp_mod.set_dispatcher(fake_disp)

        remote_id = str(uuid.uuid4())
        bridge_calls: list[dict[str, Any]] = []

        async def _fake_bridge_request(method: str, path: str, ctx: ToolContext, **kw: Any):
            bridge_calls.append({"method": method, "path": path, **kw})
            if path == "/api/a2a/v1/message:send":
                return 200, {
                    "task": {
                        "id": remote_id,
                        "contextId": "ctx-r",
                        "status": {"state": "TASK_STATE_WORKING"},
                        "artifacts": [],
                        "history": [],
                    }
                }
            if path == f"/api/a2a/v1/tasks/{remote_id}":
                return 200, {
                    "id": remote_id,
                    "contextId": "ctx-r",
                    "status": {"state": "TASK_STATE_COMPLETED"},
                    "artifacts": [{"artifactId": "a-1", "parts": [{"text": "done"}]}],
                    "history": [],
                }
            if path == f"/api/a2a/v1/tasks/{remote_id}:reply":
                return 200, {
                    "id": remote_id,
                    "contextId": "ctx-r",
                    "status": {"state": "TASK_STATE_WORKING"},
                    "artifacts": [],
                    "history": [],
                }
            return 404, {"error": "not found"}

        audits: list[dict[str, Any]] = []
        monkeypatch.setattr(a2a_handlers, "_bridge_request", _fake_bridge_request)
        monkeypatch.setattr(a2a_handlers, "_resolve_parent_tenant_sync", lambda tid: "tenant-root")
        monkeypatch.setattr("robothor.audit.logger.log_event", lambda **kw: audits.append(kw))

        ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a", trace_id="trace-77")
        try:
            # 1) parent:main resolves to tenant-root:main, auto-generates idempotency key
            res1 = await a2a_handlers.HANDLERS["a2a_delegate"](
                {"target": "parent:main", "message": "Need approval", "idempotency_key": "idem-x"},
                ctx,
            )
            assert "task" in res1
            local_task_id = res1["task"]["id"]
            assert res1["task"]["metadata"]["direction"] == "outbound"
            assert res1["task"]["metadata"]["calleeTenantId"] == "tenant-root"
            assert res1["task"]["metadata"]["remoteTaskId"] == remote_id
            assert len(bridge_calls) == 1
            assert bridge_calls[0]["body"]["tenant"] == "tenant-root"
            assert bridge_calls[0]["body"]["metadata"]["targetAgent"] == "main"
            assert bridge_calls[0]["body"]["metadata"]["idempotencyKey"] == "idem-x"
            assert bridge_calls[0]["body"]["configuration"]["returnImmediately"] is True

            # 2) Retry with same idempotency_key returns existing task WITHOUT second bridge call
            res_retry = await a2a_handlers.HANDLERS["a2a_delegate"](
                {"target": "parent:main", "message": "Need approval", "idempotency_key": "idem-x"},
                ctx,
            )
            assert res_retry["task"]["id"] == local_task_id
            assert len(bridge_calls) == 1

            # 3) Omitted idempotency_key auto-generates a UUID
            res_auto = await a2a_handlers.HANDLERS["a2a_delegate"](
                {"target": "tenant-root:main", "message": "Fresh task"},
                ctx,
            )
            assert "task" in res_auto
            assert uuid.UUID(bridge_calls[1]["body"]["metadata"]["idempotencyKey"])

            # 4) a2a_reply proxies via Bridge for outbound task
            rep = await a2a_handlers.HANDLERS["a2a_reply"](
                {"task_id": local_task_id, "message": "Additional detail"},
                ctx,
            )
            assert "task" in rep
            assert any(c["path"] == f"/api/a2a/v1/tasks/{remote_id}:reply" for c in bridge_calls)

            # 5) a2a_task_status proxies via Bridge for outbound task
            st = await a2a_handlers.HANDLERS["a2a_task_status"]({"task_id": local_task_id}, ctx)
            assert st["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
            assert any(c["path"] == f"/api/a2a/v1/tasks/{remote_id}" for c in bridge_calls)
        finally:
            disp_mod.set_dispatcher(None)

    @pytest.mark.asyncio
    async def test_escalate_case_cross_tenant_delegates_via_a2a(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        delegated: list[dict[str, Any]] = []

        async def _fake_delegate(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
            delegated.append(args)
            return {
                "task": {
                    "id": "44444444-4444-4444-8444-444444444444",
                    "status": {"state": "TASK_STATE_SUBMITTED"},
                }
            }

        monkeypatch.setattr(crm_handlers, "escalation_target", lambda _a: "parent:main")
        monkeypatch.setattr(a2a_handlers, "_handle_a2a_delegate", _fake_delegate)

        ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
        with patch("robothor.crm.dal.create_task") as mock_crm_create:
            result = await crm_handlers.HANDLERS["escalate_case"](
                {
                    "summary": "Escalate billing exception",
                    "case": {"ticket": "T-99"},
                    "caseKey": "T-99",
                },
                ctx,
            )

        mock_crm_create.assert_not_called()
        assert result["id"] == "44444444-4444-4444-8444-444444444444"
        assert result["assigned_to_agent"] == "parent:main"
        assert len(delegated) == 1
        assert delegated[0]["target"] == "parent:main"
        assert delegated[0]["idempotency_key"] == "escalate:agent-alpha:T-99"

    @pytest.mark.asyncio
    async def test_cross_tenant_delegate_parent_lookup_runs_off_the_event_loop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await warm_executor()
        probe = SlowProbe(asyncio.get_running_loop(), result=None)
        monkeypatch.setattr(a2a_handlers, "_resolve_parent_tenant_sync", probe)
        disp_mod.set_dispatcher(MagicMock())

        ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
        try:
            res = await a2a_handlers.HANDLERS["a2a_delegate"](
                {"target": "parent:main", "message": "check off-loop"},
                ctx,
            )
            assert "error" in res
            await probe.settle()
            probe.assert_loop_free()
        finally:
            disp_mod.set_dispatcher(None)
