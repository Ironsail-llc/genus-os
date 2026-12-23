"""``/api/admin/workflows``: pause, resume, run and reschedule, for an owner or admin only."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import quote

import httpx
import pytest
import yaml
from fastapi import APIRouter

from robothor.auth import tokens
from robothor.engine.config import EngineConfig
from robothor.engine.models import RunStatus, WorkflowRun
from robothor.engine.scheduler import CronScheduler
from robothor.engine.tests.test_offloop_sync_calls import SlowProbe, warm_executor
from robothor.engine.workflow import WorkflowEngine, parse_workflow
from robothor.engine_control import control_token

if TYPE_CHECKING:
    from pathlib import Path

TENANT = "test-tenant"
PARENT = "test-tenant-parent"
ALICE = "11111111-1111-4111-8111-111111111111"  # an owner
BOB = "22222222-2222-4222-8222-222222222222"  # a member
CAROL = "33333333-3333-4333-8333-333333333333"  # an admin of the parent tenant
BASE = "/api/admin/workflows"

FLOWS: dict[str, dict[str, Any]] = {
    "nightly-report": {"type": "cron", "cron": "0 6 * * *", "timezone": "America/New_York"},
    "order-flow": {"type": "hook", "stream": "example", "event_type": "order.created"},
}


def _account(user_id: str, role: str, tenant: str = TENANT, status: str = "active") -> dict:
    return {"id": user_id, "tenant_id": tenant, "role": role, "status": status}


@pytest.fixture
def accounts(monkeypatch):
    rows = {
        ALICE: _account(ALICE, "owner"),
        BOB: _account(BOB, "member"),
        CAROL: _account(CAROL, "admin", PARENT),
    }
    monkeypatch.setattr("robothor.auth.accounts.get_account_by_id", rows.get)
    monkeypatch.setattr("robothor.engine.auth.session_stands", lambda context: True)
    monkeypatch.setattr(
        "robothor.engine.permissions.resolve_accessible_tenants",
        lambda home, role: [home, TENANT] if home == PARENT else [home],
    )
    return rows


@pytest.fixture
def waiting(monkeypatch):
    """What waits for each workflow; an exception in its place is raised."""
    found: dict[str, Any] = {}

    def read(client: Any, tenant: str, ids: list[str]) -> dict[str, tuple[int, float]]:
        assert tenant == TENANT
        for value in found.values():
            if isinstance(value, Exception):
                raise value
        return {i: found[i] for i in ids if i in found}

    monkeypatch.setattr("robothor.engine.workflow_control.waiting_events", read)
    monkeypatch.setattr("robothor.engine.workflow_waiting.counts", lambda tenant: {})
    return found


async def running(workspace: Path, tenant: str = TENANT) -> CronScheduler:
    """An engine with both workflows and its scheduler, as after a start."""
    shipped = workspace / "docs" / "workflows"
    shipped.mkdir(parents=True)
    for workflow_id, trigger in FLOWS.items():
        steps = [{"id": "s", "type": "noop"}]
        text = yaml.safe_dump({"id": workflow_id, "triggers": [trigger], "steps": steps})
        (shipped / f"{workflow_id}.yaml").write_text(text)
    config = EngineConfig(workspace=workspace, manifest_dir=workspace, tenant_id=tenant)
    engine = WorkflowEngine(config, runner=MagicMock())
    engine.load_workflows(shipped)
    cron = CronScheduler(config, MagicMock(), workflow_engine=engine)
    await cron._register_workflow_cron_jobs()
    cron.scheduler.start(paused=True)
    return cron


@pytest.fixture
async def app(tmp_path: Path, monkeypatch, accounts, waiting):
    monkeypatch.delenv("GENUS_INSECURE_DEV_MODE", raising=False)
    monkeypatch.setenv("ROBOTHOR_ENGINE_HOST", "0.0.0.0")
    monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", "engine-auth-test-key-that-is-at-least-32-bytes")
    monkeypatch.setenv("GENUS_TENANT_SWITCH_MODE", "enforce")
    tokens.reset_signing_key_cache()
    names = {ALICE: "Alice"}
    monkeypatch.setattr(
        "robothor.engine.workflow_control.named",
        lambda rows: [{**r, "actor": names.get(r["actor"], r["actor"])} for r in rows],
    )
    cron = await running(tmp_path)
    config, engine = cron.config, cron.workflow_engine
    from robothor.engine.health import create_health_app

    with (
        patch("robothor.engine.dashboards.get_dashboard_router", return_value=APIRouter()),
        patch("robothor.engine.dashboards.get_public_router", return_value=APIRouter()),
        patch("robothor.engine.dashboards.get_completion_router", return_value=APIRouter()),
        patch("robothor.engine.webhooks.get_webhook_router", return_value=APIRouter()),
    ):
        app = create_health_app(config, runner=None, workflow_engine=engine, scheduler=cron)
    app.engine = engine
    yield app
    cron.scheduler.shutdown(wait=False)


def _bridge() -> dict[str, str]:
    token = control_token("genus-bridge", TENANT, require_existing_key=False)
    return {"Authorization": f"Bearer {token}"}


def _own(user_id: str, role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens.issue_access_token(user_id, TENANT, role)}"}


async def _call(
    app: Any, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(
            method, path, json=body, headers=_bridge() if headers is None else headers
        )


async def _row(app: Any, workflow_id: str) -> dict[str, Any]:
    answer = await _call(app, "GET", BASE)
    assert answer.status_code == 200, answer.text
    (row,) = [w for w in answer.json()["workflows"] if w["workflow_id"] == workflow_id]
    return row


AS_ALICE = {"requested_by": ALICE}
PAUSED = "This workflow is paused. Resume it to run it."
#: What the row gives for the shipped schedule, and a change of it gives back.
SHIPPED = {"written_from": "0 6 * * * America/New_York"}
CHANGES: list[tuple[str, str, dict[str, Any]]] = [
    ("POST", "pause", {}),
    ("POST", "resume", {}),
    ("POST", "run", {}),
    ("PUT", "schedule", {"cron": "30 14 * * *", "timezone": "UTC", **SHIPPED}),
    ("DELETE", "schedule", SHIPPED),
]


class TestOverview:
    async def test_every_workflow_says_whether_it_is_paused_what_waits_and_when_it_runs(
        self, app, waiting
    ):
        waiting["order-flow"] = (3, 1_800_000_000.0)
        report, orders = await _row(app, "nightly-report"), await _row(app, "order-flow")
        assert report["paused"] is None
        assert report["waiting"] == {"count": 0, "since": None}
        assert report["schedule"]["cron"] == "0 6 * * *"
        assert report["schedule"]["set"] is None
        assert "T06:00:00" in report["schedule"]["next_run"]
        assert orders["schedule"] is None
        assert orders["waiting"] == {"count": 3, "since": "2027-01-15T08:00:00+00:00"}

    async def test_what_waits_is_unknown_when_it_cannot_be_read(self, app, waiting):
        waiting["order-flow"] = ConnectionError("refused")
        assert (await _row(app, "order-flow"))["waiting"] is None

    async def test_what_waits_is_read_off_the_event_loop(self, app, monkeypatch):
        await warm_executor()
        probe = SlowProbe(asyncio.get_running_loop(), {})
        monkeypatch.setattr("robothor.engine.workflow_control.waiting_events", probe)
        await _call(app, "GET", BASE)
        await probe.settle()
        probe.assert_loop_free()

    async def test_names_that_are_not_read_in_time_are_left_out(self, app, monkeypatch):
        await _call(app, "POST", f"{BASE}/order-flow/pause", AS_ALICE)
        monkeypatch.setattr("robothor.engine.workflow_control._READ_SECONDS", 0.05)
        monkeypatch.setattr(
            "robothor.engine.workflow_control.named", lambda rows: time.sleep(1) or rows
        )
        asked = time.monotonic()
        paused = (await _row(app, "order-flow"))["paused"]
        assert time.monotonic() - asked < 0.9
        assert (paused["by"], paused["by_name"]) == (ALICE, "")


class TestPause:
    async def test_a_pause_shows_who_and_when_until_the_resume(self, app):
        answer = await _call(app, "POST", f"{BASE}/order-flow/pause", AS_ALICE)
        assert answer.status_code == 200, answer.text
        row = await _row(app, "order-flow")
        assert row == answer.json()
        assert row["paused"]["by"] == ALICE
        assert row["paused"]["by_name"] == "Alice"
        assert row["paused"]["at"] == app.engine.edits.paused("order-flow").at
        assert (await _row(app, "nightly-report"))["paused"] is None

        answer = await _call(app, "POST", f"{BASE}/order-flow/resume", AS_ALICE)
        assert answer.status_code == 200
        row = await _row(app, "order-flow")
        assert row["paused"] is None
        assert (row["resumed"]["by"], row["resumed"]["by_name"]) == (ALICE, "Alice")

    async def test_no_pause_without_a_place_to_keep_the_events(self, app, monkeypatch):
        def gone(tenant: str) -> dict:
            raise RuntimeError("relation does not exist")

        monkeypatch.setattr("robothor.engine.workflow_waiting.counts", gone)
        answer = await _call(app, "POST", f"{BASE}/order-flow/pause", AS_ALICE)
        assert answer.status_code == 503
        assert "events" in answer.json()["detail"]
        assert "relation" not in answer.text
        assert app.engine.edits.paused("order-flow") is None


def _stock_check(app: Any) -> list[tuple[str, str]]:
    """A workflow whose tool takes only the workflow's own identity, as tools of
    plugins do. Returns the identities the tool was called with."""
    step = {"id": "s", "type": "tool", "tool_name": "stock_check"}
    trigger = {"type": "cron", "cron": "0 6 * * *"}
    data = {"id": "stock-check", "triggers": [trigger], "steps": [step]}
    app.engine._workflows["stock-check"] = parse_workflow(data)
    callers: list[tuple[str, str]] = []

    async def stock_check(name: str, args: dict[str, Any], **kw: Any) -> dict[str, Any]:
        callers.append((kw["user_id"], kw["user_role"]))
        if callers[-1] != ("service:workflow:stock-check", "service"):
            return {"error": "stock_check requires the workflow's service identity"}
        return {"in_stock": 3}

    app.engine.runner.registry.execute = stock_check
    return callers


class TestRunNow:
    async def test_it_runs_once_and_says_who_started_it(self, app):
        app.engine.execute = AsyncMock(
            side_effect=lambda **kw: WorkflowRun(
                id=kw["run_id"], workflow_id=kw["workflow_id"], status=RunStatus.COMPLETED
            )
        )
        answer = await _call(app, "POST", f"{BASE}/order-flow/run", AS_ALICE)
        assert answer.status_code == 200, answer.text
        app.engine.execute.assert_awaited_once()
        asked = app.engine.execute.await_args.kwargs
        assert answer.json()["run_id"] == asked["run_id"]
        assert (asked["trigger_type"], asked["trigger_detail"]) == ("manual", f"user:{ALICE}")
        # Alice started it; it runs as the workflow, as on its schedule.
        assert asked["user_id"] == "service:workflow:order-flow"
        assert asked["user_role"] == "service"

    async def test_its_tools_work_as_they_do_on_the_schedule(self, app):
        callers = _stock_check(app)
        scheduled = await app.engine.execute("stock-check", trigger_type="cron")
        assert scheduled.status == RunStatus.COMPLETED
        answer = await _call(app, "POST", f"{BASE}/stock-check/run", AS_ALICE)
        assert answer.json()["status"] == "completed", answer.text
        assert len(set(callers)) == 1

    async def test_a_step_that_names_the_event_finds_it_empty(self, app):
        """Not the text of its template: that is what the tool would work on."""
        step = {"id": "s", "type": "tool", "tool_name": "find_order"}
        step["tool_args"] = {"number": "{{ event.payload.number }}"}
        trigger = FLOWS["order-flow"]
        data = {"id": "order-flow", "triggers": [trigger], "steps": [step]}
        app.engine._workflows["order-flow"] = parse_workflow(data)
        app.engine.runner.registry.execute = AsyncMock(return_value={"error": "no number"})
        await _call(app, "POST", f"{BASE}/order-flow/run", AS_ALICE)
        assert app.engine.runner.registry.execute.await_args.args == ("find_order", {"number": ""})

    async def test_a_long_run_is_answered_before_it_ends(self, app, monkeypatch):
        monkeypatch.setattr("robothor.engine.workflow_control.START_GRACE_SECONDS", 0.05)
        go_on = asyncio.Event()

        async def slow(**kw: Any) -> WorkflowRun:
            await go_on.wait()
            return WorkflowRun(id=kw["run_id"], workflow_id=kw["workflow_id"])

        app.engine.execute = slow
        answer = await _call(app, "POST", f"{BASE}/order-flow/run", AS_ALICE)
        assert answer.json()["status"] == "started"
        go_on.set()

    async def test_a_paused_workflow_says_why_it_does_not_run(self, app):
        await _call(app, "POST", f"{BASE}/order-flow/pause", AS_ALICE)
        answer = await _call(app, "POST", f"{BASE}/order-flow/run", AS_ALICE)
        assert (answer.status_code, answer.json()) == (409, {"detail": PAUSED})

    async def test_a_workflow_that_is_running_says_so(self, app):
        app.engine.execute = AsyncMock(
            return_value=WorkflowRun(workflow_id="order-flow", status=RunStatus.SKIPPED)
        )
        answer = await _call(app, "POST", f"{BASE}/order-flow/run", AS_ALICE)
        assert answer.status_code == 409
        assert "running" in answer.json()["detail"]


class TestTheEngineSOwnRoutes:
    """``/api/workflows``, which existed before and has no person behind it."""

    async def test_the_list_shows_the_schedule_in_force_and_a_pause(self, app):
        schedule = {"cron": "30 14 * * *", "timezone": "Europe/London", **SHIPPED, **AS_ALICE}
        await _call(app, "PUT", f"{BASE}/nightly-report/schedule", schedule)
        await _call(app, "POST", f"{BASE}/order-flow/pause", AS_ALICE)
        # The bridge's token controls the engine; this list takes a reader's.
        listed = await _call(app, "GET", "/api/workflows", headers=_own(ALICE, "owner"))
        by_id = {w["id"]: w for w in listed.json()["workflows"]}
        (cron,) = by_id["nightly-report"]["triggers"]
        assert (cron["cron"], cron["timezone"]) == ("30 14 * * *", "Europe/London")
        assert by_id["nightly-report"]["paused"] is None
        assert by_id["order-flow"]["paused"] == PAUSED

    async def test_execute_does_not_say_started_while_paused(self, app, monkeypatch):
        execute = AsyncMock()
        monkeypatch.setattr(app.engine, "execute", execute)
        await _call(app, "POST", f"{BASE}/order-flow/pause", AS_ALICE)
        answer = (await _call(app, "POST", "/api/workflows/order-flow/execute")).json()
        assert answer["error"] == PAUSED
        execute.assert_not_called()

        await _call(app, "POST", f"{BASE}/order-flow/resume", AS_ALICE)
        answer = (await _call(app, "POST", "/api/workflows/order-flow/execute")).json()
        assert answer == {"status": "started", "workflow_id": "order-flow"}

    @pytest.mark.parametrize("by", ["a person", "a service"])
    async def test_execute_runs_as_the_workflow_and_says_who_started_it(self, app, by):
        callers, runs = _stock_check(app), []
        execute = app.engine.execute

        async def seen(**kw: Any) -> WorkflowRun:
            runs.append(await execute(**kw))
            return runs[-1]

        app.engine.execute = seen
        headers = _own(ALICE, "owner") if by == "a person" else _bridge()
        await _call(app, "POST", "/api/workflows/stock-check/execute", headers=headers)
        async with asyncio.timeout(10):
            while not runs:
                await asyncio.sleep(0.01)
        assert runs[0].status == RunStatus.COMPLETED, callers
        assert runs[0].trigger_detail == (f"user:{ALICE}" if by == "a person" else "api")


class TestSchedule:
    async def test_another_schedule_and_back(self, app):
        body = {**AS_ALICE, **SHIPPED, "cron": "30 14 * * *", "timezone": "Europe/London"}
        answer = await _call(app, "PUT", f"{BASE}/nightly-report/schedule", body)
        assert answer.status_code == 200, answer.text
        schedule = (await _row(app, "nightly-report"))["schedule"]
        assert schedule == answer.json()["schedule"]
        assert (schedule["cron"], schedule["timezone"]) == ("30 14 * * *", "Europe/London")
        assert "T14:30:00" in schedule["next_run"]
        assert (schedule["set"]["by"], schedule["set"]["by_name"]) == (ALICE, "Alice")
        assert schedule["shipped"] == {"cron": "0 6 * * *", "timezone": "America/New_York"}

        body = {**AS_ALICE, "written_from": schedule["stamp"]}
        answer = await _call(app, "DELETE", f"{BASE}/nightly-report/schedule", body)
        assert answer.status_code == 200
        schedule = (await _row(app, "nightly-report"))["schedule"]
        assert (schedule["cron"], schedule["set"]) == ("0 6 * * *", None)
        assert schedule["stamp"] == SHIPPED["written_from"]

    async def test_a_schedule_somebody_changed_meanwhile_is_not_overwritten(self, app):
        path = f"{BASE}/nightly-report/schedule"
        body = {**AS_ALICE, "cron": "0 7 * * *", "timezone": "UTC"}
        assert (await _call(app, "PUT", path, body)).status_code == 422, "it must say from which"
        assert (await _call(app, "DELETE", path, AS_ALICE)).status_code == 422
        first = await _call(app, "PUT", path, {**body, **SHIPPED})
        assert first.status_code == 200, first.text
        for method, late in (("PUT", {**body, "cron": "0 8 * * *"}), ("DELETE", AS_ALICE)):
            answer = await _call(app, method, path, {**late, **SHIPPED})
            assert answer.status_code == 409
            assert "0 7 * * * (UTC)" in answer.json()["detail"]
        assert (await _row(app, "nightly-report"))["schedule"]["cron"] == "0 7 * * *"

    async def test_a_refusal_carries_its_reason(self, app):
        body = {**AS_ALICE, **SHIPPED, "cron": "0 25 * * *", "timezone": "UTC"}
        answer = await _call(app, "PUT", f"{BASE}/nightly-report/schedule", body)
        assert answer.status_code == 422
        assert "25" in answer.json()["detail"]
        body["cron"] = "0 7 * * *"
        answer = await _call(app, "PUT", f"{BASE}/order-flow/schedule", body)
        assert answer.status_code == 409


class TestWhoMay:
    @pytest.mark.parametrize(("method", "action", "body"), CHANGES)
    async def test_a_member_s_request_sent_straight_to_the_engine(self, app, method, action, body):
        path = f"{BASE}/nightly-report/{action}"
        app.engine.execute = AsyncMock()
        for headers, named in (
            ({}, AS_ALICE),  # nobody signed in
            (_own(BOB, "member"), AS_ALICE),  # their own token, naming the owner
            (_bridge(), {"requested_by": BOB}),  # named by the bridge
            (_bridge(), {"requested_by": "not-an-account"}),
            (_bridge(), {}),
        ):
            answer = await _call(app, method, path, {**named, **body}, headers)
            assert answer.status_code in (400, 401, 403), answer.text
        app.engine.execute.assert_not_called()
        assert not (app.engine.config.workspace / "brain").exists()

    async def test_a_member_does_not_see_the_overview(self, app):
        answer = await _call(app, "GET", BASE, headers=_own(BOB, "member"))
        assert answer.status_code == 403

    @pytest.mark.parametrize("status", ["disabled", "invited"])
    async def test_an_account_that_is_not_active(self, app, accounts, status):
        accounts[ALICE]["status"] = status
        answer = await _call(app, "POST", f"{BASE}/order-flow/pause", AS_ALICE)
        assert answer.status_code == 403
        assert app.engine.edits.paused("order-flow") is None

    async def test_only_the_bridge_speaks_for_a_person(self, app):
        token = control_token("another-service", TENANT, require_existing_key=False)
        headers = {"Authorization": f"Bearer {token}"}
        answer = await _call(app, "POST", f"{BASE}/order-flow/pause", AS_ALICE, headers)
        assert answer.status_code == 403

    async def test_an_owner_s_own_token_is_recorded_as_that_owner(self, app):
        body = {"requested_by": BOB}
        headers = _own(ALICE, "owner")
        answer = await _call(app, "POST", f"{BASE}/order-flow/pause", body, headers)
        assert answer.status_code == 200, answer.text
        assert app.engine.edits.paused("order-flow").by == ALICE

    async def test_an_admin_of_the_parent_tenant_who_switched_in(self, app):
        body = {"requested_by": CAROL, "acting_from": PARENT}
        answer = await _call(app, "POST", f"{BASE}/order-flow/pause", body)
        assert answer.status_code == 200, answer.text
        assert app.engine.edits.paused("order-flow").by == CAROL
        paused = answer.json()["paused"]
        assert (paused["by"], paused["by_name"]) == (CAROL, ""), "no account of this tenant's"
        body["acting_from"] = "another-tenant"
        answer = await _call(app, "POST", f"{BASE}/order-flow/resume", body)
        assert answer.status_code == 403


@pytest.mark.parametrize(("method", "action", "body"), CHANGES)
async def test_a_workflow_that_is_not_there(app, method, action, body):
    app.engine.execute = AsyncMock()
    names = [
        "another-flow",
        "..",
        "../../brain/x",
        "order-flow/../x",
        ".pause",
        "a\x00b",
        "a" * 300,
    ]
    for name in names:
        path = f"{BASE}/{quote(name, safe='')}/{action}"
        answer = await _call(app, method, path, {**AS_ALICE, **body})
        assert answer.status_code in (404, 405, 422), (name, answer.status_code, answer.text)
    app.engine.execute.assert_not_called()
    assert not (app.engine.config.workspace / "brain").exists()
