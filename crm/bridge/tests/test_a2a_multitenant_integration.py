"""Real-Postgres multi-cell A2A handoff integration suite.

Exercises the full cross-tenant A2A stack against real PostgreSQL 16 running as
the non-superuser ``robothor_app`` role (``FORCE ROW LEVEL SECURITY`` enforced
on ``a2a_tasks``, ``a2a_messages``, and ``a2a_artifacts``):

- Real ``a2a.store``, ``a2a.grants``, ``crm.dal``, and ``audit.logger`` SQL
- Real ``genus tenant set-phi | grant-handoff | revoke-handoff`` CLI handlers
- Real Bridge FastAPI app (``bridge_service.app``) with strict JWT verification
- Real Target Engine FastAPI app (``create_health_app``) and ``A2ADispatcher``
- Real ``a2a_delegate`` and ``a2a_reply`` engine tool handlers over ASGI
- Strict ``a2a-sdk`` ProtoJSON wire validation (``ignore_unknown_fields=False``)

The target Engine uses a deterministic stub callee runner so the full
HTTP / Bridge / Engine / Postgres-RLS / JSON-Schema / CLI / audit plumbing is
verified end-to-end without live LLM calls. All rows live inside the per-test
``db_conn`` transaction under unique per-test tenant IDs and are rolled back at
teardown so nothing leaks across tests.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pytestmark = pytest.mark.integration

KEY = "test-signing-key-at-least-32-bytes-long-xyz"

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["defect", "ops"]},
        "correlation_ref": {"type": "string", "format": "uuid"},
    },
    "required": ["category", "correlation_ref"],
    "additionalProperties": False,
}

REPLY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "confirmed": {"type": "boolean"},
    },
    "required": ["confirmed"],
    "additionalProperties": False,
}


class _LockedAppRoleConn:
    """Thread-serialized view of ``db_conn`` running under ``SET ROLE robothor_app``.

    Commit and rollback are no-ops so the fixture's transaction rollback keeps
    per-test isolation; close resets the role and releases the serialization lock.
    """

    def __init__(self, real: Any, lock: threading.RLock, depth: list[int]) -> None:
        self._real = real
        self._lock = lock
        self._depth = depth
        self._closed = False
        self._lock.acquire()
        try:
            if self._depth[0] == 0:
                with real.cursor() as cur:
                    cur.execute("SET ROLE robothor_app")
            self._depth[0] += 1
        except Exception:
            self._lock.release()
            raise

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._depth[0] = max(0, self._depth[0] - 1)
            if self._depth[0] == 0:
                with self._real.cursor() as cur:
                    cur.execute("RESET ROLE")
        finally:
            self._lock.release()


def _parse_cli(*argv: str) -> Any:
    from robothor.cli import _build_parser

    return _build_parser().parse_args(["tenant", *argv])


def _service_headers(tenant_id: str, agent_id: str) -> dict[str, str]:
    from robothor.a2a.grants import SCOPE_A2A_BRIDGE
    from robothor.auth.tokens import issue_service_token

    tok = issue_service_token(
        f"engine:{agent_id}",
        tenant_id,
        audience="genus-bridge",
        scopes=("bridge:read", "bridge:write", SCOPE_A2A_BRIDGE),
        agent_id=agent_id,
    )
    return {"Authorization": f"Bearer {tok}"}


def _assert_valid_a2a_sdk_task(wire: dict[str, Any]) -> None:
    import a2a.types as sdk
    from google.protobuf import json_format

    json_format.ParseDict(wire, sdk.Task(), ignore_unknown_fields=False)


@pytest.fixture
def tenants(db_conn) -> dict[str, str]:
    suffix = uuid.uuid4().hex[:8]
    ids = {
        "root": f"tenant-root-{suffix}",
        "a": f"tenant-a-{suffix}",
        "b": f"tenant-b-{suffix}",
    }
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s)",
            (ids["root"], "Tenant Root"),
        )
        for key, label in (("a", "Tenant A"), ("b", "Tenant B")):
            cur.execute(
                "INSERT INTO crm_tenants (id, display_name, parent_tenant_id) VALUES (%s, %s, %s)",
                (ids[key], label, ids["root"]),
            )
    return ids


@pytest.fixture
def app_role(db_conn, monkeypatch: pytest.MonkeyPatch):
    """Route every platform DB & audit connection through ``robothor_app``."""
    from robothor.audit import logger as audit_logger
    from robothor.db import connection
    from tests import conftest_integration

    db_lock = threading.RLock()
    role_depth = [0]
    monkeypatch.setenv("ROBOTHOR_RLS_ENABLED", "1")
    monkeypatch.setenv("ROBOTHOR_DEFAULT_TENANT", "default")
    monkeypatch.delenv("ROBOTHOR_TENANT_ID", raising=False)

    @contextmanager
    def scoped(autocommit: bool = False, read_only: bool = False):
        conn = _LockedAppRoleConn(db_conn, db_lock, role_depth)
        try:
            connection._apply_tenant_scope(conn)  # type: ignore[arg-type]
            yield conn
        finally:
            conn.close()

    def audit_conn_factory() -> _LockedAppRoleConn:
        conn = _LockedAppRoleConn(db_conn, db_lock, role_depth)
        connection._apply_tenant_scope(conn)  # type: ignore[arg-type]
        return conn

    real = conftest_integration._current_holder.get("real")
    proxy = conftest_integration._session_fake_get_connection
    monkeypatch.setitem(conftest_integration._current_holder, "real", scoped)
    monkeypatch.setitem(conftest_integration._current_holder, "conn", None)
    # Keep connection.get_connection pointing at the session proxy (never at
    # the test-local ``scoped`` closure), so modules imported mid-test such as
    # ``robothor.engine.chat_store`` bind the shared proxy and automatically
    # see the restored connection after this test tears down.
    monkeypatch.setattr(connection, "get_connection", proxy)
    for name, module in list(sys.modules.items()):
        if module is None or not name.startswith(("robothor.", "routers.", "crm.")):
            continue
        local = getattr(module, "get_connection", None)
        if local is not None and local is real:
            monkeypatch.setattr(module, "get_connection", proxy)
    monkeypatch.setattr(audit_logger, "_conn_factory", audit_conn_factory)
    monkeypatch.setattr(audit_logger, "_release_connection", lambda c: c.close())
    monkeypatch.setattr(
        "robothor.engine.event_writer.get_event_writer",
        lambda: SimpleNamespace(submit=lambda fn, *a, **kw: fn(*a, **kw)),
    )
    monkeypatch.setattr("robothor.events.bus.publish", lambda *_a, **_kw: "1-0")
    monkeypatch.setattr("robothor.engine.dedup.try_acquire", AsyncMock(return_value=True))
    monkeypatch.setattr("robothor.engine.dedup.release", AsyncMock())
    return scoped


@pytest.fixture(autouse=True)
def _strict_a2a_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", KEY)
    monkeypatch.setenv("GENUS_INSECURE_DEV_MODE", "false")
    monkeypatch.setenv("ROBOTHOR_BRIDGE_HOST", "0.0.0.0")
    monkeypatch.setenv("ROBOTHOR_ENGINE_HOST", "0.0.0.0")
    from robothor.a2a.grants import reset_rate_limiter
    from robothor.auth import tokens
    from robothor.settings import reset_settings

    tokens.reset_signing_key_cache()
    reset_settings()
    reset_rate_limiter()
    yield
    tokens.reset_signing_key_cache()
    reset_settings()
    reset_rate_limiter()


def _write_target_manifest(manifest_dir: Path) -> None:
    (manifest_dir / "agent-triage.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "agent-triage",
                "name": "Agent Triage",
                "description": "Cross-cell defect triage specialist",
                "version": "2026-01-01",
                "department": "operations",
                "tools_opt_in": ["a2a_reply"],
                "a2a": {
                    "exposed": True,
                    "visibility": "org",
                    "skills": [
                        {
                            "id": "report-defect",
                            "name": "Report Defect",
                            "description": "Triage a structured defect report",
                            "tags": ["ops", "defect"],
                        }
                    ],
                },
            }
        )
    )


@pytest.mark.asyncio
async def test_multitenant_a2a_rls_cli_schema_ownership_hops_audit_and_revocation(
    db_conn,
    tenants: dict[str, str],
    app_role,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full real-PG16 multi-cell A2A lifecycle under non-superuser ``robothor_app``."""
    from bridge_service import app as bridge_app
    from routers import _engine_client
    from routers import a2a as bridge_a2a_router

    from robothor.a2a import dispatcher as disp_mod
    from robothor.a2a import grants as a2a_grants
    from robothor.a2a import store as a2a_store
    from robothor.a2a.models import Message, MessageRole, Part, TaskState
    from robothor.cli.tenant import cmd_tenant
    from robothor.db.connection import get_connection, tenant_scope
    from robothor.engine.config import EngineConfig
    from robothor.engine.health import create_health_app
    from robothor.engine.models import AgentRun, RunStatus
    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.tools.handlers import a2a as a2a_handlers

    root_id = tenants["root"]
    tenant_a = tenants["a"]
    tenant_b = tenants["b"]

    # ── 1) FORCE RLS isolation + atomic ON CONFLICT idempotency on a2a_tasks ──
    init_msg = Message(role=MessageRole.ROLE_USER, parts=[Part(data={"probe": True})])
    task_a, created_1 = a2a_store.create_task(
        tenant_id=tenant_a,
        caller_agent_id="agent-lead",
        callee_agent_id="agent-local",
        caller_tenant_id=tenant_a,
        callee_tenant_id=tenant_a,
        message=init_msg,
        idempotency_key="rls-idem-1",
    )
    assert created_1 is True

    same_task_a, created_2 = a2a_store.create_task(
        tenant_id=tenant_a,
        caller_agent_id="agent-lead",
        callee_agent_id="agent-local",
        caller_tenant_id=tenant_a,
        callee_tenant_id=tenant_a,
        message=init_msg,
        idempotency_key="rls-idem-1",
    )
    assert created_2 is False
    assert same_task_a.id == task_a.id

    # Under robothor_app + FORCE RLS, tenant_b cannot see tenant_a's row even without WHERE tenant_id
    assert a2a_store.get_task(task_a.id, tenant_id=tenant_b) is None
    with tenant_scope(tenant_b), get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM a2a_tasks WHERE id = %s", (task_a.id,))
        assert cur.fetchall() == []
    assert a2a_store.get_task(task_a.id, tenant_id=tenant_a) is not None

    # ── 2) Mark tenant_a regulated (contains_phi=True) via real CLI set-phi ──
    monkeypatch.setenv("ROBOTHOR_TENANT_ID", root_id)
    assert cmd_tenant(_parse_cli("set-phi", tenant_a, "--contains-phi", "true")) == 0
    assert bridge_a2a_router._tenant_is_phi(tenant_a) is True
    assert bridge_a2a_router._tenant_is_phi(tenant_b) is False

    # ── 3) Reject non_phi without input_schema, non_phi allow_input_required
    #       without reply_schema, and phi touching regulated tenant without 'baa' ──
    rc_no_schema = cmd_tenant(
        _parse_cli(
            "grant-handoff",
            "--source-tenant",
            tenant_a,
            "--target-tenant",
            tenant_b,
            "--direction",
            "sibling",
            "--allowed-caller-agents",
            "agent-lead",
            "--allowed-target-agents",
            "agent-triage",
            "--allowed-skills",
            "report-defect",
            "--data-classification",
            "non_phi",
            "--allow-unattended",
        )
    )
    assert rc_no_schema == 1

    rc_no_reply_schema = cmd_tenant(
        _parse_cli(
            "grant-handoff",
            "--source-tenant",
            tenant_a,
            "--target-tenant",
            tenant_b,
            "--direction",
            "sibling",
            "--allowed-caller-agents",
            "agent-lead",
            "--allowed-target-agents",
            "agent-triage",
            "--allowed-skills",
            "report-defect",
            "--data-classification",
            "non_phi",
            "--input-schema",
            json.dumps(INPUT_SCHEMA),
            "--allow-input-required",
            "--allow-unattended",
        )
    )
    assert rc_no_reply_schema == 1

    rc_phi_no_baa = cmd_tenant(
        _parse_cli(
            "grant-handoff",
            "--source-tenant",
            tenant_a,
            "--target-tenant",
            tenant_b,
            "--direction",
            "sibling",
            "--allowed-caller-agents",
            "agent-lead",
            "--allowed-target-agents",
            "agent-triage",
            "--data-classification",
            "phi",
            "--allow-unattended",
        )
    )
    assert rc_phi_no_baa == 1
    assert a2a_grants.list_handoff_grants(from_tenant_id=tenant_a, to_tenant_id=tenant_b) == []

    # ── 4) Create non_phi sibling grant with closed input_schema + reply_schema ──
    rc_grant = cmd_tenant(
        _parse_cli(
            "grant-handoff",
            "--source-tenant",
            tenant_a,
            "--target-tenant",
            tenant_b,
            "--direction",
            "sibling",
            "--allowed-caller-agents",
            "agent-lead",
            "--allowed-target-agents",
            "agent-triage",
            "--allowed-skills",
            "report-defect",
            "--data-classification",
            "non_phi",
            "--input-schema",
            json.dumps(INPUT_SCHEMA),
            "--reply-schema",
            json.dumps(REPLY_SCHEMA),
            "--allow-input-required",
            "--allow-unattended",
            "--max-rpm",
            "30",
        )
    )
    assert rc_grant == 0
    persisted_grant = a2a_grants.get_active_grant(tenant_a, tenant_b, direction="sibling")
    assert persisted_grant is not None
    assert persisted_grant.input_schema == INPUT_SCHEMA
    assert persisted_grant.reply_schema == REPLY_SCHEMA
    assert persisted_grant.allow_input_required is True

    # ── Wire real Target Engine (tenant_b) with deterministic stub callee runner ──
    _write_target_manifest(tmp_path)
    target_cfg = EngineConfig(tenant_id=tenant_b, workspace=tmp_path, manifest_dir=tmp_path)

    turn_counts: dict[str, int] = {}
    recorded_exec_kwargs: list[dict[str, Any]] = []
    pause_ctx_id = str(uuid.uuid4())

    async def _deterministic_callee_execute(
        agent_id: str,
        prompt: str,
        **kwargs: Any,
    ) -> AgentRun:
        recorded_exec_kwargs.append({"agent_id": agent_id, **kwargs})
        trigger_detail = str(kwargs.get("trigger_detail") or "")
        inbound_task_id = trigger_detail.split(":", 1)[1] if ":" in trigger_detail else ""
        turn = turn_counts.get(inbound_task_id, 0) + 1
        turn_counts[inbound_task_id] = turn

        # First turn on a multi-turn defect pauses with INPUT_REQUIRED;
        # second turn completes cleanly.
        if turn == 1 and pause_ctx_id in prompt:
            disp = disp_mod.get_dispatcher()
            assert disp is not None
            await disp.reply_task(
                inbound_task_id,
                Message(
                    role=MessageRole.ROLE_AGENT,
                    parts=[Part(text="Please confirm defect severity")],
                    task_id=inbound_task_id,
                ),
                caller_agent_id=agent_id,
                tenant_id=tenant_b,
                requested_state=TaskState.TASK_STATE_INPUT_REQUIRED,
                allow_privileged=False,
            )
            return AgentRun(
                id=str(uuid.uuid4()),
                agent_id=agent_id,
                status=RunStatus.COMPLETED,
                output_text="",
            )

        return AgentRun(
            id=str(uuid.uuid4()),
            agent_id=agent_id,
            status=RunStatus.COMPLETED,
            output_text="Defect triaged and closed.",
        )

    target_runner = MagicMock()
    target_runner.execute = AsyncMock(side_effect=_deterministic_callee_execute)
    target_engine_app = create_health_app(target_cfg, runner=target_runner, restore_sessions=False)

    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        _engine_client,
        "engine_base_url",
        lambda tenant=None: f"http://engine-{tenant or 'root'}.local",
    )
    monkeypatch.setattr(
        _engine_client.httpx,
        "AsyncClient",
        lambda **kw: real_async_client(transport=httpx.ASGITransport(app=target_engine_app), **kw),
    )
    monkeypatch.setattr(_engine_client, "_shared_client", lambda: None)
    monkeypatch.setattr(disp_mod, "_send_push_callback", AsyncMock())

    bridge_client = real_async_client(
        transport=httpx.ASGITransport(app=bridge_app),
        base_url="http://bridge.local",
    )
    monkeypatch.setattr("robothor.http_clients.shared_async_client", lambda _n: bridge_client)
    monkeypatch.setattr(a2a_handlers, "_bridge_url", lambda path: f"http://bridge.local{path}")

    valid_ref = str(uuid.uuid4())
    lead_headers = _service_headers(tenant_a, "agent-lead")

    try:
        # ── 5) Regulated source tenant omitting data_classification -> 403 ──
        r_unlabeled = await bridge_client.post(
            "/api/a2a/v1/message:send",
            headers=lead_headers,
            json={
                "tenant": tenant_b,
                "attended": False,
                "metadata": {"targetAgent": "agent-triage", "skillId": "report-defect"},
                "message": {
                    "role": "ROLE_USER",
                    "parts": [{"data": {"category": "defect", "correlation_ref": valid_ref}}],
                },
            },
        )
        assert r_unlabeled.status_code == 403

        # ── 6) Part & JSON Schema validation (422) ──
        r_text = await bridge_client.post(
            "/api/a2a/v1/message:send",
            headers=lead_headers,
            json={
                "tenant": tenant_b,
                "attended": False,
                "metadata": {
                    "targetAgent": "agent-triage",
                    "skillId": "report-defect",
                    "dataClassification": "non_phi",
                },
                "message": {"role": "ROLE_USER", "parts": [{"text": "free text"}]},
            },
        )
        assert r_text.status_code == 422
        assert r_text.json()["error"] == "non_phi_structured_data_only"

        r_smuggled = await bridge_client.post(
            "/api/a2a/v1/message:send",
            headers=lead_headers,
            json={
                "tenant": tenant_b,
                "attended": False,
                "metadata": {
                    "targetAgent": "agent-triage",
                    "skillId": "report-defect",
                    "dataClassification": "non_phi",
                },
                "message": {
                    "role": "ROLE_USER",
                    "parts": [
                        {
                            "data": {
                                "category": "defect",
                                "correlation_ref": valid_ref,
                                "notes": "smuggled free text",
                            }
                        }
                    ],
                },
            },
        )
        assert r_smuggled.status_code == 422
        assert r_smuggled.json()["error"] == "non_phi_schema_violation"

        r_bad_uuid = await bridge_client.post(
            "/api/a2a/v1/message:send",
            headers=lead_headers,
            json={
                "tenant": tenant_b,
                "attended": False,
                "metadata": {
                    "targetAgent": "agent-triage",
                    "skillId": "report-defect",
                    "dataClassification": "non_phi",
                },
                "message": {
                    "role": "ROLE_USER",
                    "parts": [{"data": {"category": "defect", "correlation_ref": "not-a-uuid"}}],
                },
            },
        )
        assert r_bad_uuid.status_code == 422
        assert r_bad_uuid.json()["error"] == "non_phi_schema_violation"

        r_bad_ctx = await bridge_client.post(
            "/api/a2a/v1/message:send",
            headers=lead_headers,
            json={
                "tenant": tenant_b,
                "attended": False,
                "metadata": {
                    "targetAgent": "agent-triage",
                    "skillId": "report-defect",
                    "dataClassification": "non_phi",
                },
                "message": {
                    "role": "ROLE_USER",
                    "contextId": "non-uuid-context",
                    "parts": [{"data": {"category": "defect", "correlation_ref": valid_ref}}],
                },
            },
        )
        assert r_bad_ctx.status_code == 422
        assert r_bad_ctx.json()["error"] == "non_phi_invalid_context_id"

        # ── 7) Cross-tenant ownership enforcement (403 on local & other-caller tasks) ──
        target_local_task, _ = a2a_store.create_task(
            tenant_id=tenant_b,
            caller_agent_id="agent-lead",  # same agent name, local to tenant_b
            callee_agent_id="agent-triage",
            caller_tenant_id=tenant_b,
            callee_tenant_id=tenant_b,
            direction="local",
            message=init_msg,
        )
        other_caller_inbound, _ = a2a_store.create_task(
            tenant_id=tenant_b,
            caller_agent_id="agent-other",  # different caller agent in tenant_a
            callee_agent_id="agent-triage",
            caller_tenant_id=tenant_a,
            callee_tenant_id=tenant_b,
            direction="inbound",
            message=init_msg,
        )

        for forbidden_id in (target_local_task.id, other_caller_inbound.id):
            r_get = await bridge_client.get(
                f"/api/a2a/v1/tasks/{forbidden_id}",
                params={"target_tenant": tenant_b},
                headers=lead_headers,
            )
            assert r_get.status_code == 403

            r_cancel = await bridge_client.post(
                f"/api/a2a/v1/tasks/{forbidden_id}:cancel",
                headers=lead_headers,
                json={"targetTenant": tenant_b},
            )
            assert r_cancel.status_code == 403

        # ── 8a) Valid structured delegation -> INPUT_REQUIRED -> reply -> COMPLETED ──
        # Use a valid UUID context_id matching pause_ctx_id so turn 1 pauses cleanly.
        corr_id = f"corr-pg-e2e-{uuid.uuid4().hex[:8]}"
        ctx = ToolContext(agent_id="agent-lead", tenant_id=tenant_a, trace_id=corr_id)
        del_res = await a2a_handlers.HANDLERS["a2a_delegate"](
            {
                "target": f"{tenant_b}:agent-triage",
                "message": "",
                "data": {"category": "defect", "correlation_ref": valid_ref},
                "skill": "report-defect",
                "context_id": pause_ctx_id,
                "data_classification": "non_phi",
                "wait_seconds": 5,
            },
            ctx,
        )
        assert "error" not in del_res, f"Delegation failed: {del_res}"
        outbound_wire = del_res["task"]
        _assert_valid_a2a_sdk_task(outbound_wire)
        assert outbound_wire["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"

        # Verify callee tenant confinement on real Engine execution
        assert recorded_exec_kwargs[-1]["accessible_tenant_ids"] == (tenant_b,)
        assert recorded_exec_kwargs[-1]["user_id"] is None

        # Structured reply against reply_schema -> completes task
        rep_res = await a2a_handlers.HANDLERS["a2a_reply"](
            {
                "task_id": outbound_wire["id"],
                "message": "",
                "data": {"confirmed": True},
                "data_classification": "non_phi",
                "wait_seconds": 5,
            },
            ctx,
        )
        assert "error" not in rep_res, f"Reply failed: {rep_res}"
        completed_wire = rep_res["task"]
        _assert_valid_a2a_sdk_task(completed_wire)
        assert completed_wire["status"]["state"] == "TASK_STATE_COMPLETED"

        # Verify all 3 correlated audit_log rows exist in real PostgreSQL
        with db_conn.cursor() as cur:
            cur.execute(
                """SELECT event_type, status
                     FROM audit_log
                    WHERE details->>'correlation_id' = %s""",
                (corr_id,),
            )
            audit_events = {row[0] for row in cur.fetchall()}
        assert {"a2a.outbound.task", "a2a.bridge.route", "a2a.inbound.task"} <= audit_events

        # ── 8b) 2-hop relay (hopCount == 2) and 4th-hop refusal (409) ──
        hop2_resp = await bridge_client.post(
            "/api/a2a/v1/message:send",
            headers={
                **lead_headers,
                "X-A2A-Hop-Count": "1",
                "X-A2A-Call-Chain": f"{root_id}:agent-root,{tenant_a}:agent-lead",
            },
            json={
                "tenant": tenant_b,
                "attended": False,
                "configuration": {"returnImmediately": False},
                "metadata": {
                    "targetAgent": "agent-triage",
                    "skillId": "report-defect",
                    "dataClassification": "non_phi",
                    "waitSeconds": 5,
                },
                "message": {
                    "role": "ROLE_USER",
                    "parts": [{"data": {"category": "ops", "correlation_ref": str(uuid.uuid4())}}],
                },
            },
        )
        assert hop2_resp.status_code == 200
        hop2_task = hop2_resp.json()["task"]
        _assert_valid_a2a_sdk_task(hop2_task)
        assert hop2_task["metadata"]["hopCount"] == 2

        hop4_resp = await bridge_client.post(
            "/api/a2a/v1/message:send",
            headers={
                **lead_headers,
                "X-A2A-Hop-Count": "3",
                "X-A2A-Call-Chain": (
                    f"{root_id}:agent-root,{tenant_a}:agent-lead,tenant-other:agent-x"
                ),
            },
            json={
                "tenant": tenant_b,
                "attended": False,
                "metadata": {
                    "targetAgent": "agent-triage",
                    "skillId": "report-defect",
                    "dataClassification": "non_phi",
                },
                "message": {
                    "role": "ROLE_USER",
                    "parts": [{"data": {"category": "ops", "correlation_ref": str(uuid.uuid4())}}],
                },
            },
        )
        assert hop4_resp.status_code == 409

        # ── 8b-2) Target-tenant PHI callee-response redaction on non_phi grant ──
        assert cmd_tenant(_parse_cli("set-phi", tenant_b, "--contains-phi", "true")) == 0
        assert bridge_a2a_router._tenant_is_phi(tenant_b) is True
        r_target_phi_text = await bridge_client.post(
            "/api/a2a/v1/message:send",
            headers=lead_headers,
            json={
                "tenant": tenant_b,
                "attended": False,
                "configuration": {"returnImmediately": False},
                "metadata": {
                    "targetAgent": "agent-triage",
                    "skillId": "report-defect",
                    "dataClassification": "non_phi",
                    "waitSeconds": 5,
                },
                "message": {
                    "role": "ROLE_USER",
                    "parts": [{"data": {"category": "ops", "correlation_ref": str(uuid.uuid4())}}],
                },
            },
        )
        assert r_target_phi_text.status_code == 200
        redacted_task = r_target_phi_text.json()["task"]
        _assert_valid_a2a_sdk_task(redacted_task)
        assert redacted_task["status"]["state"] == "TASK_STATE_COMPLETED"
        assert "Defect triaged and closed." not in str(redacted_task)
        assert redacted_task["artifacts"] == []
        assert all(
            p.get("data") is not None and p.get("text") is None
            for m in redacted_task["history"]
            for p in m.get("parts") or []
        )
        assert cmd_tenant(_parse_cli("set-phi", tenant_b, "--contains-phi", "false")) == 0

        # ── 8c) Immediate revocation -> 403 ──
        rc_revoke = cmd_tenant(
            _parse_cli(
                "revoke-handoff",
                "--source-tenant",
                tenant_a,
                "--target-tenant",
                tenant_b,
                "--direction",
                "sibling",
            )
        )
        assert rc_revoke == 0

        r_revoked = await bridge_client.post(
            "/api/a2a/v1/message:send",
            headers=lead_headers,
            json={
                "tenant": tenant_b,
                "attended": False,
                "metadata": {
                    "targetAgent": "agent-triage",
                    "skillId": "report-defect",
                    "dataClassification": "non_phi",
                },
                "message": {
                    "role": "ROLE_USER",
                    "parts": [{"data": {"category": "ops", "correlation_ref": str(uuid.uuid4())}}],
                },
            },
        )
        assert r_revoked.status_code == 403

        # ── 8d) Verify migration 204 seeded platform_triage role_permissions in real PG16 ──
        from robothor.engine import permissions

        permissions.invalidate_permission_cache()
        for allowed_tool in (
            "jira_search",
            "jira_create_issue",
            "create_task",
            "update_task",
            "resolve_task",
        ):
            assert (
                permissions.check_tool_permission("platform_triage", tenant_b, allowed_tool) is None
            )
        assert permissions.check_tool_permission("platform_triage", tenant_b, "exec") is not None
    finally:
        active_disp = disp_mod.get_dispatcher()
        if active_disp is not None and active_disp._active_tasks:
            await asyncio.gather(*list(active_disp._active_tasks.values()), return_exceptions=True)
        await bridge_client.aclose()
        disp_mod.set_dispatcher(None)
