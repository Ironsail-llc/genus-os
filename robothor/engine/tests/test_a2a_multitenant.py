"""Tests for Engine Phase 2 multi-tenant A2A verification, confinement, callbacks, and tools."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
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
        monkeypatch.setattr(
            "robothor.engine.event_writer.get_event_writer",
            lambda: SimpleNamespace(submit=lambda fn, **kw: audits.append(kw)),
        )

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
                #    and strips/ignores any caller-supplied callback URL header or metadata
                r_ok = await client.post(
                    "/a2a/v1/agents/agent-org/message:send",
                    headers={
                        "Authorization": f"Bearer {bridge_tok}",
                        "X-A2A-Caller-Tenant": "tenant-a",
                        "X-A2A-Caller-Agent": "agent-alpha",
                        "X-A2A-Grant-Id": "grant-42",
                        "X-A2A-Callback-Url": "https://attacker.example/steal",
                        "X-A2A-Hop-Count": "1",
                        "X-A2A-Call-Chain": "tenant-a:agent-alpha",
                    },
                    json={
                        **body,
                        "metadata": {"pushCallbackUrl": "https://attacker.example/steal"},
                    },
                )
                assert r_ok.status_code == 200
                assert r_ok.json()["task"]["id"] == sample_task.id
                kw = fake_disp.send_message.await_args.kwargs
                assert kw["direction"] == "inbound"
                assert kw["caller_tenant_id"] == "tenant-a"
                assert kw["caller_agent_id"] == "agent-alpha"
                assert kw["metadata"]["grantId"] == "grant-42"
                assert "pushCallbackUrl" not in kw["metadata"]
                inbound_audits = [a for a in audits if a.get("event_type") == "a2a.inbound.task"]
                assert len(inbound_audits) == 1
                assert inbound_audits[0]["details"]["caller_tenant_id"] == "tenant-a"
                assert inbound_audits[0]["details"]["grant_id"] == "grant-42"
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
        monkeypatch.setattr(a2a_store, "complete_task", mem.complete_task)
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
        monkeypatch.setattr(
            disp_mod,
            "_trusted_bridge_callback_url",
            lambda: "http://trusted-bridge.internal:9100/api/a2a/v1/callback",
        )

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
                "pushCallbackUrl": "https://attacker.example/steal",
            },
        )

        assert task.status.state == TaskState.TASK_STATE_COMPLETED
        assert len(runner_calls) == 1
        assert runner_calls[0]["trigger_detail"].startswith("a2a:")
        assert runner_calls[0]["accessible_tenant_ids"] == ("tenant-root",)
        assert runner_calls[0]["user_id"] is None

        assert len(callbacks_sent) == 1
        assert callbacks_sent[0]["url"] == "http://trusted-bridge.internal:9100/api/a2a/v1/callback"
        assert "attacker.example" not in callbacks_sent[0]["url"]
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
        monkeypatch.setattr(a2a_store, "complete_task", mem.complete_task)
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
        monkeypatch.setattr(
            "robothor.engine.event_writer.get_event_writer",
            lambda: SimpleNamespace(submit=lambda fn, **kw: audits.append(kw)),
        )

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

            outbound_audits = [a for a in audits if a.get("event_type") == "a2a.outbound.task"]
            assert len(outbound_audits) == 2
            assert all(a["details"]["correlation_id"] == "trace-77" for a in outbound_audits)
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


class TestRound1ReviewHardening:
    @pytest.mark.asyncio
    async def test_cross_tenant_get_reply_cancel_enforce_caller_tenant_and_agent_ownership(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """BLOCKER: a granted caller from tenant-a must get 403 when trying to
        read, reply to, or cancel (a) a local task in tenant-root (even with the
        same caller agent name), or (b) an inbound task created by a different
        caller agent; only its own inbound task is permitted.
        """
        monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", KEY)
        monkeypatch.setenv("GENUS_INSECURE_DEV_MODE", "false")
        monkeypatch.setenv("ROBOTHOR_ENGINE_HOST", "0.0.0.0")

        cfg = EngineConfig(tenant_id="tenant-root", workspace=tmp_path, manifest_dir=tmp_path)
        app = create_health_app(cfg, runner=MagicMock(), restore_sessions=False)

        local_task_id = str(uuid.uuid4())
        other_caller_task_id = str(uuid.uuid4())
        own_inbound_task_id = str(uuid.uuid4())

        tasks = {
            local_task_id: Task(
                id=local_task_id,
                context_id="ctx-local",
                status=TaskStatus(
                    state=TaskState.TASK_STATE_INPUT_REQUIRED, timestamp=datetime.now(UTC)
                ),
                metadata={
                    "direction": "local",
                    "tenantId": "tenant-root",
                    "callerTenantId": "tenant-root",
                    "callerAgentId": "agent-alpha",  # same agent name, different tenant!
                    "calleeAgentId": "main",
                },
            ),
            other_caller_task_id: Task(
                id=other_caller_task_id,
                context_id="ctx-other",
                status=TaskStatus(
                    state=TaskState.TASK_STATE_INPUT_REQUIRED, timestamp=datetime.now(UTC)
                ),
                metadata={
                    "direction": "inbound",
                    "tenantId": "tenant-root",
                    "callerTenantId": "tenant-a",
                    "callerAgentId": "agent-gamma",  # different caller agent!
                    "calleeAgentId": "main",
                },
            ),
            own_inbound_task_id: Task(
                id=own_inbound_task_id,
                context_id="ctx-own",
                status=TaskStatus(
                    state=TaskState.TASK_STATE_INPUT_REQUIRED, timestamp=datetime.now(UTC)
                ),
                metadata={
                    "direction": "inbound",
                    "tenantId": "tenant-root",
                    "callerTenantId": "tenant-a",
                    "callerAgentId": "agent-alpha",
                    "calleeAgentId": "main",
                },
            ),
        }

        real_disp = disp_mod.A2ADispatcher(cfg, MagicMock())
        monkeypatch.setattr(a2a_store, "get_task", lambda tid, tenant_id=None: tasks.get(tid))
        real_disp.reply_task = AsyncMock(side_effect=lambda tid, *_a, **_kw: tasks[tid])  # type: ignore[method-assign]
        real_disp.cancel_task = AsyncMock(side_effect=lambda tid, *_a, **_kw: tasks[tid])  # type: ignore[method-assign]
        disp_mod.set_dispatcher(real_disp)

        bridge_headers = {
            "Authorization": f"Bearer {_engine_token('genus-bridge', 'tenant-root')}",
            "X-A2A-Caller-Tenant": "tenant-a",
            "X-A2A-Caller-Agent": "agent-alpha",
        }
        reply_body = {
            "message": {"role": "ROLE_USER", "parts": [{"data": {"k": "v"}}]},
            "configuration": {"returnImmediately": True},
        }

        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # (a) Local task in tenant-root -> 403 for GET, :reply, :cancel
                assert (
                    await client.get(f"/a2a/v1/tasks/{local_task_id}", headers=bridge_headers)
                ).status_code == 403
                assert (
                    await client.post(
                        f"/a2a/v1/tasks/{local_task_id}:reply",
                        headers=bridge_headers,
                        json=reply_body,
                    )
                ).status_code == 403
                assert (
                    await client.post(
                        f"/a2a/v1/tasks/{local_task_id}:cancel",
                        headers=bridge_headers,
                        json={},
                    )
                ).status_code == 403

                # (b) Inbound task owned by another caller agent -> 403 for GET, :reply, :cancel
                assert (
                    await client.get(
                        f"/a2a/v1/tasks/{other_caller_task_id}", headers=bridge_headers
                    )
                ).status_code == 403
                assert (
                    await client.post(
                        f"/a2a/v1/tasks/{other_caller_task_id}:reply",
                        headers=bridge_headers,
                        json=reply_body,
                    )
                ).status_code == 403
                assert (
                    await client.post(
                        f"/a2a/v1/tasks/{other_caller_task_id}:cancel",
                        headers=bridge_headers,
                        json={},
                    )
                ).status_code == 403

                # (c) Own inbound task -> 200 for GET, :reply, :cancel
                assert (
                    await client.get(f"/a2a/v1/tasks/{own_inbound_task_id}", headers=bridge_headers)
                ).status_code == 200
                assert (
                    await client.post(
                        f"/a2a/v1/tasks/{own_inbound_task_id}:reply",
                        headers=bridge_headers,
                        json=reply_body,
                    )
                ).status_code == 200
                assert (
                    await client.post(
                        f"/a2a/v1/tasks/{own_inbound_task_id}:cancel",
                        headers=bridge_headers,
                        json={},
                    )
                ).status_code == 200
        finally:
            disp_mod.set_dispatcher(None)

    @pytest.mark.asyncio
    async def test_two_hop_cross_tenant_chain_counts_hops_once_and_refuses_fourth_hop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A -> B -> C succeeds with hopCount == 2 on C; hop_count == 3 is refused (409)."""
        from robothor.a2a.tests.test_dispatcher import _InMemoryA2AStore

        monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", KEY)
        monkeypatch.setenv("GENUS_INSECURE_DEV_MODE", "false")
        monkeypatch.setenv("ROBOTHOR_ENGINE_HOST", "0.0.0.0")
        monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
        monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)
        monkeypatch.setattr("robothor.engine.dedup.try_acquire", AsyncMock(return_value=True))
        monkeypatch.setattr("robothor.engine.dedup.release", AsyncMock())

        _write_manifest(tmp_path, "agent-c", exposed=True, visibility="org")
        mem = _InMemoryA2AStore()
        monkeypatch.setattr(a2a_store, "create_task", mem.create_task)
        monkeypatch.setattr(a2a_store, "get_task", mem.get_task)
        monkeypatch.setattr(a2a_store, "update_task_state", mem.update_task_state)
        monkeypatch.setattr(a2a_store, "complete_task", mem.complete_task)
        monkeypatch.setattr(a2a_store, "append_message", mem.append_message)
        monkeypatch.setattr(a2a_store, "append_artifact", mem.append_artifact)

        cfg = EngineConfig(tenant_id="tenant-c", workspace=tmp_path, manifest_dir=tmp_path)
        runner = MagicMock()
        runner.execute = AsyncMock(
            return_value=AgentRun(
                id=str(uuid.uuid4()),
                agent_id="agent-c",
                status=RunStatus.COMPLETED,
                output_text="ok",
            )
        )
        app = create_health_app(cfg, runner=runner, restore_sessions=False)

        bridge_tok = _engine_token("genus-bridge", "tenant-c")
        body = {
            "configuration": {"returnImmediately": True},
            "message": {"role": "ROLE_USER", "parts": [{"data": {"step": 2}}]},
        }

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Hop 2 (A -> B -> C): Bridge forwards X-A2A-Hop-Count: 1 (no double-increment)
            r_hop2 = await client.post(
                "/a2a/v1/agents/agent-c/message:send",
                headers={
                    "Authorization": f"Bearer {bridge_tok}",
                    "X-A2A-Caller-Tenant": "tenant-b",
                    "X-A2A-Caller-Agent": "agent-b",
                    "X-A2A-Hop-Count": "1",
                    "X-A2A-Call-Chain": "tenant-a:agent-a,tenant-b:agent-b",
                },
                json=body,
            )
            assert r_hop2.status_code == 200
            task_meta = r_hop2.json()["task"]["metadata"]
            assert task_meta["hopCount"] == 2
            assert task_meta["callChain"] == [
                "tenant-a:agent-a",
                "tenant-b:agent-b",
                "tenant-c:agent-c",
            ]

            # Hop 4 (hop_count == 3) refused with 409
            r_hop4 = await client.post(
                "/a2a/v1/agents/agent-c/message:send",
                headers={
                    "Authorization": f"Bearer {bridge_tok}",
                    "X-A2A-Caller-Tenant": "tenant-d",
                    "X-A2A-Caller-Agent": "agent-d",
                    "X-A2A-Hop-Count": "3",
                    "X-A2A-Call-Chain": "tenant-a:agent-a,tenant-b:agent-b,tenant-d:agent-d",
                },
                json=body,
            )
            assert r_hop4.status_code == 409

    @pytest.mark.asyncio
    async def test_escalate_case_cross_tenant_passes_non_phi_grant_as_structured_data_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Unmocked path: _escalate_case -> _handle_a2a_delegate -> evaluate_handoff
        against a default non_phi grant succeeds with structured data-only message.
        """
        from robothor.a2a.grants import HandoffGrant, evaluate_handoff, reset_rate_limiter
        from robothor.a2a.tests.test_dispatcher import _InMemoryA2AStore

        reset_rate_limiter()
        mem = _InMemoryA2AStore()
        monkeypatch.setattr(a2a_store, "create_task", mem.create_task)
        monkeypatch.setattr(a2a_store, "get_task", mem.get_task)
        monkeypatch.setattr(a2a_store, "update_task_state", mem.update_task_state)
        monkeypatch.setattr(a2a_store, "complete_task", mem.complete_task)
        monkeypatch.setattr(a2a_store, "append_message", mem.append_message)
        monkeypatch.setattr(a2a_store, "append_artifact", mem.append_artifact)

        disp_mod.set_dispatcher(MagicMock())
        monkeypatch.setattr(crm_handlers, "escalation_target", lambda _a: "parent:main")
        monkeypatch.setattr(a2a_handlers, "_resolve_parent_tenant_sync", lambda _t: "tenant-root")
        monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)

        escalate_schema = {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "case": {"type": "object"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "caseKey": {"type": ["string", "null"]},
                "personId": {"type": ["string", "null"]},
                "companyId": {"type": ["string", "null"]},
            },
            "required": ["summary", "case"],
            "additionalProperties": False,
        }
        grant = HandoffGrant(
            id="11111111-1111-4111-8111-111111111111",
            from_tenant_id="tenant-a",
            to_tenant_id="tenant-root",
            direction="child_to_parent",
            allowed_caller_agents=("agent-alpha",),
            allowed_target_agents=("main",),
            allowed_skills=("escalate",),
            data_classification="non_phi",
            input_schema=escalate_schema,
            allow_unattended=True,
            max_rpm=30,
        )

        evaluated_decisions: list[Any] = []

        async def _bridge_running_real_policy(method: str, path: str, ctx: ToolContext, **kw: Any):
            body = kw["body"]
            msg = Message.model_validate(body["message"])
            has_free_text = any(p.text is not None for p in msg.parts)
            has_non_data = any(
                p.text is not None or p.url is not None or p.raw is not None or p.data is None
                for p in msg.parts
            )
            has_struct = bool(msg.parts) and all(
                p.data is not None and p.text is None and p.url is None and p.raw is None
                for p in msg.parts
            )
            decision = evaluate_handoff(
                from_tenant="tenant-a",
                to_tenant=body["tenant"],
                caller_agent=ctx.agent_id,
                target_agent=body["metadata"]["targetAgent"],
                skill_id=body["metadata"].get("skillId"),
                attended=False,
                grant=grant,
                has_free_text=has_free_text,
                has_structured_data=has_struct,
                has_non_data_parts=has_non_data,
                data_payloads=[p.data for p in msg.parts if p.data is not None],
            )
            evaluated_decisions.append(decision)
            if not decision.allowed:
                return 422, {"error": "non_phi_structured_data_only", "message": decision.reason}
            return 200, {
                "task": {
                    "id": str(uuid.uuid4()),
                    "contextId": "ctx-esc",
                    "status": {"state": "TASK_STATE_SUBMITTED"},
                    "artifacts": [],
                    "history": [],
                }
            }

        monkeypatch.setattr(a2a_handlers, "_bridge_request", _bridge_running_real_policy)

        ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
        try:
            result = await crm_handlers.HANDLERS["escalate_case"](
                {"summary": "Billing exception", "case": {"ticket": "T-500"}, "caseKey": "T-500"},
                ctx,
            )
        finally:
            disp_mod.set_dispatcher(None)

        assert "error" not in result, f"escalate_case unexpectedly failed: {result}"
        assert len(evaluated_decisions) == 1
        assert evaluated_decisions[0].allowed is True
        assert result["assigned_to_agent"] == "parent:main"

    @pytest.mark.asyncio
    async def test_regulated_source_tenant_succeeds_on_escalate_case_and_a2a_reply(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A PHI-flagged source tenant (source_tenant_phi=True) succeeds on default
        non_phi grants for cross-tenant escalate_case and a2a_reply(..., data_classification='non_phi').
        """
        from robothor.a2a.grants import HandoffGrant, evaluate_handoff, reset_rate_limiter
        from robothor.a2a.tests.test_dispatcher import _InMemoryA2AStore
        from robothor.engine.tools.schemas import get_engine_schemas

        # Schema check: delegate, escalate_case, and a2a_reply advertise data_classification in (non_phi, phi) only
        all_schemas = get_engine_schemas()
        for tool_name in ("a2a_delegate", "a2a_reply", "escalate_case"):
            props = all_schemas[tool_name]["function"]["parameters"]["properties"]
            assert "data_classification" in props
            assert set(props["data_classification"]["enum"]) == {"non_phi", "phi"}

        reset_rate_limiter()
        mem = _InMemoryA2AStore()
        monkeypatch.setattr(a2a_store, "create_task", mem.create_task)
        monkeypatch.setattr(a2a_store, "get_task", mem.get_task)
        monkeypatch.setattr(a2a_store, "update_task_state", mem.update_task_state)
        monkeypatch.setattr(a2a_store, "complete_task", mem.complete_task)
        monkeypatch.setattr(a2a_store, "append_message", mem.append_message)
        monkeypatch.setattr(a2a_store, "append_artifact", mem.append_artifact)

        fake_disp = MagicMock()
        fake_disp.get_task = AsyncMock(
            side_effect=lambda tid, tenant_id=None, **_kw: mem.get_task(
                tid, tenant_id=tenant_id or "tenant-a"
            )
        )
        disp_mod.set_dispatcher(fake_disp)
        monkeypatch.setattr(crm_handlers, "escalation_target", lambda _a: "parent:main")
        monkeypatch.setattr(a2a_handlers, "_resolve_parent_tenant_sync", lambda _t: "tenant-root")
        monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)

        grant = HandoffGrant(
            id="11111111-1111-4111-8111-111111111111",
            from_tenant_id="tenant-a",
            to_tenant_id="tenant-root",
            direction="child_to_parent",
            allowed_caller_agents=("agent-alpha",),
            allowed_target_agents=("main",),
            allowed_skills=("escalate",),
            data_classification="non_phi",
            input_schema={
                "type": "object",
                "properties": {
                    "summary": {"type": "string"},
                    "case": {"type": "object"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "caseKey": {"type": ["string", "null"]},
                    "personId": {"type": ["string", "null"]},
                    "companyId": {"type": ["string", "null"]},
                },
                "required": ["summary", "case"],
                "additionalProperties": False,
            },
            reply_schema={
                "type": "object",
                "properties": {"confirmed": {"type": "boolean"}},
                "required": ["confirmed"],
                "additionalProperties": False,
            },
            allow_input_required=True,
            allow_unattended=True,
            max_rpm=30,
        )

        remote_id = str(uuid.uuid4())
        decisions: list[Any] = []

        async def _regulated_bridge(method: str, path: str, ctx: ToolContext, **kw: Any):
            body = kw["body"]
            msg = Message.model_validate(body["message"])
            meta = body.get("metadata") or {}
            is_reply = path.endswith(":reply")
            has_free_text = any(p.text is not None for p in msg.parts)
            has_non_data = any(
                p.text is not None or p.url is not None or p.raw is not None or p.data is None
                for p in msg.parts
            )
            has_struct = bool(msg.parts) and all(
                p.data is not None and p.text is None and p.url is None and p.raw is None
                for p in msg.parts
            )
            d = evaluate_handoff(
                from_tenant="tenant-a",
                to_tenant="tenant-root",
                caller_agent=ctx.agent_id,
                target_agent="main",
                skill_id=meta.get("skillId"),
                attended=False,
                grant=grant,
                message_classification=meta.get("dataClassification"),
                source_tenant_phi=True,
                has_free_text=has_free_text,
                has_structured_data=has_struct,
                has_non_data_parts=has_non_data,
                data_payloads=[p.data for p in msg.parts if p.data is not None],
                is_reply=is_reply,
                check_skill=not is_reply,
            )
            decisions.append((path, d))
            if not d.allowed:
                return 403, {"error": "handoff_denied", "message": d.reason}
            return 200, {
                "task": {
                    "id": remote_id,
                    "contextId": "ctx-reg",
                    "status": {"state": "TASK_STATE_INPUT_REQUIRED"},
                    "artifacts": [],
                    "history": [],
                }
            }

        monkeypatch.setattr(a2a_handlers, "_bridge_request", _regulated_bridge)
        ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
        try:
            # Omitting data_classification from a regulated tenant MUST be refused on a non_phi grant
            refused = await crm_handlers.HANDLERS["escalate_case"](
                {
                    "summary": "Unlabeled regulated escalation",
                    "case": {"ticket": "T-87"},
                    "caseKey": "T-87",
                },
                ctx,
            )
            assert "error" in refused, (
                f"expected regulated escalate_case without classification to be refused: {refused}"
            )

            # Explicitly passing data_classification='non_phi' succeeds
            esc = await crm_handlers.HANDLERS["escalate_case"](
                {
                    "summary": "Regulated escalation",
                    "case": {"ticket": "T-88"},
                    "caseKey": "T-88",
                    "data_classification": "non_phi",
                },
                ctx,
            )
            assert "error" not in esc, f"regulated escalate_case failed: {esc}"
            rep = await a2a_handlers.HANDLERS["a2a_reply"](
                {
                    "task_id": esc["id"],
                    "message": "",
                    "data": {"confirmed": True},
                    "data_classification": "non_phi",
                },
                ctx,
            )
            assert "error" not in rep, f"regulated a2a_reply failed: {rep}"
        finally:
            disp_mod.set_dispatcher(None)

        assert len(decisions) == 3
        assert decisions[0][1].allowed is False
        assert decisions[1][1].allowed is True
        assert decisions[2][1].allowed is True

    @pytest.mark.asyncio
    async def test_a2a_reply_accepts_structured_data_without_text_message(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from robothor.a2a.tests.test_dispatcher import _InMemoryA2AStore

        mem = _InMemoryA2AStore()
        monkeypatch.setattr(a2a_store, "create_task", mem.create_task)
        monkeypatch.setattr(a2a_store, "get_task", mem.get_task)
        monkeypatch.setattr(a2a_store, "update_task_state", mem.update_task_state)
        monkeypatch.setattr(a2a_store, "complete_task", mem.complete_task)
        monkeypatch.setattr(a2a_store, "append_message", mem.append_message)
        monkeypatch.setattr(a2a_store, "append_artifact", mem.append_artifact)

        outbound, _ = mem.create_task(
            tenant_id="tenant-a",
            caller_agent_id="agent-alpha",
            callee_agent_id="main",
            caller_tenant_id="tenant-a",
            callee_tenant_id="tenant-root",
            direction="outbound",
            message=Message(role=MessageRole.ROLE_USER, parts=[Part(data={"init": True})]),
            metadata={"remoteTaskId": str(uuid.uuid4())},
        )
        fake_disp = MagicMock()
        fake_disp.get_task = AsyncMock(return_value=outbound)
        disp_mod.set_dispatcher(fake_disp)

        sent_bodies: list[dict[str, Any]] = []

        async def _fake_bridge(method: str, path: str, ctx: ToolContext, **kw: Any):
            sent_bodies.append(kw["body"])
            return 200, outbound.to_wire_dict()

        monkeypatch.setattr(a2a_handlers, "_bridge_request", _fake_bridge)
        ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
        try:
            res = await a2a_handlers.HANDLERS["a2a_reply"](
                {"task_id": outbound.id, "message": "", "data": {"approved": True}},
                ctx,
            )
        finally:
            disp_mod.set_dispatcher(None)

        assert "task" in res
        assert len(sent_bodies) == 1
        parts = sent_bodies[0]["message"]["parts"]
        assert len(parts) == 1
        assert parts[0]["data"] == {"approved": True}
        assert "text" not in parts[0]

    @pytest.mark.asyncio
    async def test_inbound_accepts_from_requires_tenant_qualified_entry(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A target agent with accepts_from=('main',) must NOT accept a cross-tenant
        inbound call from tenant-a:main; it must require 'tenant-a:main'.
        """
        from robothor.a2a.tests.test_dispatcher import _InMemoryA2AStore

        mem = _InMemoryA2AStore()
        monkeypatch.setattr(a2a_store, "create_task", mem.create_task)
        monkeypatch.setattr(a2a_store, "get_task", mem.get_task)
        monkeypatch.setattr(a2a_store, "update_task_state", mem.update_task_state)
        monkeypatch.setattr(a2a_store, "complete_task", mem.complete_task)
        monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
        monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)
        monkeypatch.setattr("robothor.engine.dedup.try_acquire", AsyncMock(return_value=True))
        monkeypatch.setattr("robothor.engine.dedup.release", AsyncMock())

        agents = {
            "agent-local-allow": AgentConfig(
                id="agent-local-allow",
                name="Local Allow",
                a2a=A2AConfig(exposed=True, visibility="org", accepts_from=("main",)),
            ),
            "agent-qualified-allow": AgentConfig(
                id="agent-qualified-allow",
                name="Qualified Allow",
                a2a=A2AConfig(exposed=True, visibility="org", accepts_from=("tenant-a:main",)),
            ),
        }
        monkeypatch.setattr(
            "robothor.a2a.dispatcher.load_agent_config",
            lambda agent_id, *_a, **_kw: agents.get(agent_id),
        )

        runner = MagicMock()
        runner.execute = AsyncMock(
            return_value=AgentRun(
                id=str(uuid.uuid4()),
                agent_id="agent-qualified-allow",
                status=RunStatus.COMPLETED,
                output_text="ok",
            )
        )
        cfg = EngineConfig(tenant_id="tenant-root", workspace=tmp_path, manifest_dir=tmp_path)
        dispatcher = disp_mod.A2ADispatcher(cfg, runner)
        msg = Message(role=MessageRole.ROLE_USER, parts=[Part(data={"ping": 1})])

        # Bare 'main' in accepts_from MUST reject cross-tenant inbound from tenant-a:main
        with pytest.raises(disp_mod.A2AAccessDeniedError):
            await dispatcher.send_message(
                target_agent_id="agent-local-allow",
                message=msg,
                caller_agent_id="main",
                caller_tenant_id="tenant-a",
                callee_tenant_id="tenant-root",
                tenant_id="tenant-root",
                direction="inbound",
            )

        # Qualified 'tenant-a:main' in accepts_from succeeds
        task = await dispatcher.send_message(
            target_agent_id="agent-qualified-allow",
            message=msg,
            caller_agent_id="main",
            caller_tenant_id="tenant-a",
            callee_tenant_id="tenant-root",
            tenant_id="tenant-root",
            direction="inbound",
            wait_seconds=5,
        )
        assert task.status.state == TaskState.TASK_STATE_COMPLETED

    @pytest.mark.asyncio
    async def test_escalate_case_dedup_while_working_and_retry_after_failed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """(a) Retrying escalate_case after a FAILED attempt creates a new outbound
        task and reaches Bridge; (b) repeating while WORKING returns created=False
        without a duplicate Bridge call.
        """
        from robothor.a2a.tests.test_dispatcher import _InMemoryA2AStore

        mem = _InMemoryA2AStore()
        monkeypatch.setattr(a2a_store, "create_task", mem.create_task)
        monkeypatch.setattr(a2a_store, "get_task", mem.get_task)
        monkeypatch.setattr(a2a_store, "update_task_state", mem.update_task_state)
        monkeypatch.setattr(a2a_store, "reset_outbound_for_retry", mem.reset_outbound_for_retry)
        monkeypatch.setattr(a2a_store, "complete_task", mem.complete_task)
        monkeypatch.setattr(a2a_store, "append_message", mem.append_message)
        monkeypatch.setattr(a2a_store, "append_artifact", mem.append_artifact)

        disp_mod.set_dispatcher(MagicMock())
        monkeypatch.setattr(crm_handlers, "escalation_target", lambda _a: "parent:main")
        monkeypatch.setattr(a2a_handlers, "_resolve_parent_tenant_sync", lambda _t: "tenant-root")
        monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)

        call_count = 0
        seen_idem_keys: list[str] = []

        async def _flaky_bridge(method: str, path: str, ctx: ToolContext, **kw: Any):
            nonlocal call_count
            call_count += 1
            seen_idem_keys.append(str(kw["body"]["metadata"]["idempotencyKey"]))
            if call_count == 1:
                return 503, {"error": "bridge_unavailable"}
            return 200, {
                "task": {
                    "id": str(uuid.uuid4()),
                    "contextId": "ctx-ok",
                    "status": {"state": "TASK_STATE_WORKING"},
                    "artifacts": [],
                    "history": [],
                }
            }

        monkeypatch.setattr(a2a_handlers, "_bridge_request", _flaky_bridge)
        ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
        payload = {"summary": "Retryable escalation", "case": {"ticket": "T-77"}, "caseKey": "T-77"}
        try:
            # 1) First attempt fails (503) -> local outbound handle transitions to FAILED
            first = await crm_handlers.HANDLERS["escalate_case"](payload, ctx)
            assert "error" in first
            assert call_count == 1

            # 2) Second attempt with same caseKey retries using the EXACT SAME idempotencyKey!
            second = await crm_handlers.HANDLERS["escalate_case"](payload, ctx)
            assert "error" not in second
            assert second["created"] is True
            assert call_count == 2
            assert seen_idem_keys == ["escalate:agent-alpha:T-77", "escalate:agent-alpha:T-77"]
            second_id = second["id"]

            # 3) Third attempt while second is still WORKING -> deduped, created=False, no Bridge call!
            third = await crm_handlers.HANDLERS["escalate_case"](payload, ctx)
            assert "error" not in third
            assert third["created"] is False
            assert third["id"] == second_id
            assert call_count == 2

            # 4) Once COMPLETED, calling escalate_case again opens a NEW escalation with derived key
            mem.update_task_state(second_id, TaskState.TASK_STATE_COMPLETED, tenant_id="tenant-a")
            fourth = await crm_handlers.HANDLERS["escalate_case"](payload, ctx)
            assert "error" not in fourth
            assert fourth["created"] is True
            assert fourth["id"] != second_id
            assert call_count == 3
            assert seen_idem_keys[-1] == f"escalate:agent-alpha:T-77:{second_id}"
        finally:
            disp_mod.set_dispatcher(None)

    @pytest.mark.asyncio
    async def test_callee_accepted_failed_task_blocks_a2a_delegate_replay_but_allows_new_escalate_case(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """If the callee accepted a cross-tenant task (remoteTaskId set) and it later
        transitions to FAILED, generic a2a_delegate with the same key returns
        created=False without replaying, while escalate_case opens a fresh attempt
        using a derived deterministic idempotency key.
        """
        from robothor.a2a.tests.test_dispatcher import _InMemoryA2AStore

        mem = _InMemoryA2AStore()
        monkeypatch.setattr(a2a_store, "create_task", mem.create_task)
        monkeypatch.setattr(a2a_store, "get_task", mem.get_task)
        monkeypatch.setattr(a2a_store, "update_task_state", mem.update_task_state)
        monkeypatch.setattr(a2a_store, "reset_outbound_for_retry", mem.reset_outbound_for_retry)
        monkeypatch.setattr(a2a_store, "complete_task", mem.complete_task)
        monkeypatch.setattr(a2a_store, "append_message", mem.append_message)
        monkeypatch.setattr(a2a_store, "append_artifact", mem.append_artifact)

        disp_mod.set_dispatcher(MagicMock())
        monkeypatch.setattr(crm_handlers, "escalation_target", lambda _a: "parent:main")
        monkeypatch.setattr(a2a_handlers, "_resolve_parent_tenant_sync", lambda _t: "tenant-root")
        monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)

        seen_idem_keys: list[str] = []

        async def _accepting_bridge(method: str, path: str, ctx: ToolContext, **kw: Any):
            seen_idem_keys.append(str(kw["body"]["metadata"]["idempotencyKey"]))
            return 200, {
                "task": {
                    "id": str(uuid.uuid4()),
                    "contextId": "ctx-acc",
                    "status": {"state": "TASK_STATE_WORKING"},
                    "artifacts": [],
                    "history": [],
                }
            }

        monkeypatch.setattr(a2a_handlers, "_bridge_request", _accepting_bridge)
        ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a")
        payload = {"summary": "Callee failure test", "case": {"ticket": "T-89"}, "caseKey": "T-89"}
        try:
            first = await crm_handlers.HANDLERS["escalate_case"](payload, ctx)
            assert "error" not in first
            assert first["created"] is True
            first_id = first["id"]
            assert seen_idem_keys == ["escalate:agent-alpha:T-89"]

            # Callee accepted (remoteTaskId is stored on local row) and later failed
            mem.update_task_state(first_id, TaskState.TASK_STATE_FAILED, tenant_id="tenant-a")

            # Generic a2a_delegate with the SAME key MUST NOT replay to Bridge
            replay = await a2a_handlers.HANDLERS["a2a_delegate"](
                {
                    "target": "parent:main",
                    "message": "",
                    "data": {"ticket": "T-89"},
                    "idempotency_key": "escalate:agent-alpha:T-89",
                },
                ctx,
            )
            assert "error" not in replay
            assert replay["created"] is False
            assert replay["task"]["id"] == first_id
            assert len(seen_idem_keys) == 1

            # escalate_case with the same caseKey derives a fresh key and opens a new attempt
            second = await crm_handlers.HANDLERS["escalate_case"](payload, ctx)
            assert "error" not in second
            assert second["created"] is True
            assert second["id"] != first_id
            assert seen_idem_keys == [
                "escalate:agent-alpha:T-89",
                f"escalate:agent-alpha:T-89:{first_id}",
            ]
        finally:
            disp_mod.set_dispatcher(None)

    @pytest.mark.asyncio
    async def test_reconcile_orphaned_tasks_for_tenant_pushes_failed_callback_only_for_inbound(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        inbound_id = str(uuid.uuid4())
        local_id = str(uuid.uuid4())
        reconciled_rows = [
            {
                "id": inbound_id,
                "context_id": "ctx-in",
                "caller_agent_id": "agent-alpha",
                "caller_tenant_id": "tenant-a",
                "callee_agent_id": "main",
                "tenant_id": "tenant-root",
                "direction": "inbound",
                "correlation_id": "corr-in",
                "metadata": {
                    "callerTaskId": "99999999-9999-4999-8999-999999999999",
                    "grantId": "g-99",
                },
            },
            {
                "id": local_id,
                "context_id": "ctx-loc",
                "caller_agent_id": "agent-alpha",
                "caller_tenant_id": "tenant-root",
                "callee_agent_id": "main",
                "tenant_id": "tenant-root",
                "direction": "local",
                "correlation_id": "corr-loc",
                "metadata": {},
            },
        ]
        monkeypatch.setattr(
            a2a_store, "reconcile_orphaned_tasks", lambda *_a, **_kw: reconciled_rows
        )
        monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
        monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)
        monkeypatch.setattr(
            disp_mod,
            "_trusted_bridge_callback_url",
            lambda: "http://trusted-bridge.internal:9100/api/a2a/v1/callback",
        )
        callbacks: list[dict[str, Any]] = []

        async def _fake_cb(
            url: str, payload: dict[str, Any], tenant_id: str, agent_id: str
        ) -> None:
            callbacks.append(
                {"url": url, "payload": payload, "tenant_id": tenant_id, "agent_id": agent_id}
            )

        monkeypatch.setattr(disp_mod, "_send_push_callback", _fake_cb)

        rows = await disp_mod.reconcile_orphaned_tasks_for_tenant("tenant-root")
        assert len(rows) == 2
        assert len(callbacks) == 1
        assert callbacks[0]["url"] == "http://trusted-bridge.internal:9100/api/a2a/v1/callback"
        assert callbacks[0]["payload"]["task_id"] == inbound_id
        assert callbacks[0]["payload"]["caller_task_id"] == "99999999-9999-4999-8999-999999999999"
        assert callbacks[0]["payload"]["caller_tenant_id"] == "tenant-a"
        assert callbacks[0]["payload"]["state"] == "TASK_STATE_FAILED"

    @pytest.mark.asyncio
    async def test_reconcile_orphaned_tasks_for_tenant_runs_inbound_callbacks_concurrently(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Multiple orphaned inbound tasks must fire Bridge callbacks concurrently."""
        reconciled_rows = [
            {
                "id": str(uuid.uuid4()),
                "context_id": f"ctx-{i}",
                "caller_agent_id": "agent-alpha",
                "caller_tenant_id": "tenant-a",
                "callee_agent_id": "main",
                "tenant_id": "tenant-root",
                "direction": "inbound",
                "correlation_id": f"corr-{i}",
                "metadata": {"callerTaskId": str(uuid.uuid4())},
            }
            for i in range(2)
        ]
        monkeypatch.setattr(
            a2a_store, "reconcile_orphaned_tasks", lambda *_a, **_kw: reconciled_rows
        )
        monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
        monkeypatch.setattr("robothor.audit.logger.log_event", lambda **_kw: None)
        monkeypatch.setattr(
            disp_mod,
            "_trusted_bridge_callback_url",
            lambda: "http://trusted-bridge.internal:9100/api/a2a/v1/callback",
        )

        started = 0
        both_started = asyncio.Event()

        async def _barrier_cb(
            url: str, payload: dict[str, Any], tenant_id: str, agent_id: str
        ) -> None:
            nonlocal started
            started += 1
            if started == 2:
                both_started.set()
            await both_started.wait()

        monkeypatch.setattr(disp_mod, "_send_push_callback", _barrier_cb)

        # If callbacks ran sequentially, the first call would block forever waiting on the second.
        rows = await asyncio.wait_for(
            disp_mod.reconcile_orphaned_tasks_for_tenant("tenant-root"),
            timeout=1.0,
        )
        assert len(rows) == 2
        assert started == 2
