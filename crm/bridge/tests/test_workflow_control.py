"""Pausing, running, rescheduling and editing a workflow from the page: the bridge's half.

It decides who may, tells the acting tenant's engine who asked, and audits it.
What the engine then does: ``robothor/engine/tests/test_admin_workflows.py`` and
``test_admin_workflow_texts.py``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import httpx
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROOT = "acme-parent"
CHILD = "acme-child-a"
ALICE = "11111111-1111-4111-8111-111111111111"
CAROL = "33333333-3333-4333-8333-333333333333"
URL = "/api/workflows/order-flow"
ENGINE_URL = "/api/admin/workflows/order-flow"
SHIPPED = {"written_from": "0 6 * * * America/New_York"}
SCHEDULE = {"cron": "30 14 * * *", "timezone": "Europe/London", **SHIPPED}
#: Spaces at the end of a line, both line endings, a tab, empty lines at the end.
TEXT = 'id: order-flow  \r\nname: "Örder flow"\t\nsteps: []\n\n  \n'
READ = {"read_stamp": "3f1c0a9be27d"}
VERSION = {"version": "20261222T190501.123456Z"}

#: method, what follows the workflow's address, its body, the audited event and its details
CHANGES: list[tuple[str, str, dict[str, str], str, dict[str, Any]]] = [
    ("POST", "pause", {}, "workflow.pause", {}),
    ("POST", "resume", {}, "workflow.resume", {}),
    ("POST", "run", {}, "workflow.run", {"run_id": "run-1"}),
    ("PUT", "schedule", SCHEDULE, "workflow.reschedule", SCHEDULE),
    ("DELETE", "schedule", SHIPPED, "workflow.use_shipped_schedule", SHIPPED),
    ("PUT", "text", {"text": TEXT, **READ}, "workflow.edit", {"chars": len(TEXT)}),
    ("DELETE", "text", READ, "workflow.use_shipped", {}),
    ("POST", "text/restore", {**VERSION, **READ}, "workflow.restore", VERSION),
]
TEXT_CHANGES = [change[:3] for change in CHANGES if change[1].startswith("text")]
TEXT_READS = ["text", "text/history", f"text/history/{VERSION['version']}"]


class Engine:
    """Stands in for the engine: records each call and answers ``answer``."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any, str | None]] = []
        self.timeouts: list[float] = []
        self.answer: tuple[int, Any] = (200, {"workflow_id": "order-flow", "run_id": "run-1"})

    async def __call__(self, method, path, *, json=None, timeout=30, tenant=None):
        self.calls.append((method, path, json, tenant))
        self.timeouts.append(timeout)
        return self.answer


@pytest.fixture(autouse=True)
def _identity(monkeypatch):
    import routers._operator as operator

    from robothor.auth import tokens
    from robothor.settings import reset_settings

    monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", "test-signing-key-at-least-32-bytes-long-xyz")
    monkeypatch.setenv("GENUS_TENANT_SWITCH_MODE", "enforce")
    monkeypatch.setattr(operator, "PLATFORM_TENANT", ROOT)
    tokens.reset_signing_key_cache()
    reset_settings()
    yield
    tokens.reset_signing_key_cache()
    reset_settings()


@pytest.fixture
def audit():
    with patch("routers.workflow_control.audited") as spy:
        yield spy


@pytest.fixture
def engine(audit):
    stand_in = Engine()
    with patch("routers.agent_manifests.engine_request", new=stand_in):
        yield stand_in


def _client(user: str = ALICE, role: str = "owner", tenant: str = CHILD, home: str | None = None):
    from bridge_service import app
    from fastapi.testclient import TestClient

    from robothor.auth import tokens

    token = tokens.issue_access_token(user, tenant, role, home_tenant_id=home)
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


@pytest.mark.parametrize(("method", "action", "body", "event", "details"), CHANGES)
class TestAChange:
    def test_the_engine_is_told_who_asked(
        self, engine, audit, method, action, body, event, details
    ):
        claimed = {**body, "requested_by": "mallory", "acting_from": "elsewhere"}
        answer = _client().request(method, f"{URL}/{action}", json=claimed)
        assert answer.status_code == 200, answer.text
        assert answer.json() == engine.answer[1]
        asked = {**body, "requested_by": ALICE}
        assert engine.calls == [(method, f"{ENGINE_URL}/{action}", asked, CHILD)]

    def test_it_is_audited(self, engine, audit, method, action, body, event, details):
        _client().request(method, f"{URL}/{action}", json=body)
        audit.assert_called_once()
        assert audit.call_args.args[1:] == (event,)
        assert audit.call_args.kwargs == {"action": "order-flow", **details}

    def test_an_admin_of_the_parent_tenant_who_switched_in(
        self, engine, audit, method, action, body, event, details
    ):
        client = _client(CAROL, "admin", CHILD, home=ROOT)
        assert client.request(method, f"{URL}/{action}", json=body).status_code == 200
        ((_, _, asked, tenant),) = engine.calls
        assert (asked["requested_by"], asked["acting_from"], tenant) == (CAROL, ROOT, CHILD)

    @pytest.mark.parametrize("role", ["member", "user", "viewer", "auditor"])
    def test_nobody_else_may(self, engine, audit, method, action, body, event, details, role):
        answer = _client(role=role).request(method, f"{URL}/{action}", json=body)
        assert answer.status_code == 403
        assert engine.calls == []

    @pytest.mark.parametrize(
        "refusal",
        [
            (409, {"detail": "This workflow is paused. Resume it to run it."}),
            # An admin a minute ago: the token still says so, the account does not.
            (403, {"detail": "only an owner or admin can do this"}),
        ],
    )
    def test_a_refusal_keeps_its_reason_and_is_not_audited(
        self, engine, audit, method, action, body, event, details, refusal
    ):
        engine.answer = refusal
        answer = _client().request(method, f"{URL}/{action}", json=body)
        assert (answer.status_code, answer.json()) == refusal
        audit.assert_not_called()

    def test_a_lost_answer_is_audited_as_an_error(
        self, engine, audit, method, action, body, event, details
    ):
        engine.answer = (502, {"error": "engine unavailable"})
        assert _client().request(method, f"{URL}/{action}", json=body).status_code == 502
        audit.assert_called_once()
        assert audit.call_args.args[1:] == (event,)
        assert audit.call_args.kwargs["status"] == "error"

    def test_an_id_with_path_characters_never_reaches_the_engine(
        self, engine, audit, method, action, body, event, details
    ):
        for name in ("..", "../../x", "a/../b", ".pause", "a b", "a%2Fb", "a" * 300):
            url = f"/api/workflows/{quote(name, safe='')}/{action}"
            answer = _client().request(method, url, json=body)
            assert answer.status_code in (404, 405, 422), (name, answer.status_code)
        assert engine.calls == []


def test_a_new_schedule_says_which_one_it_was_made_from(engine):
    body = {"cron": "30 14 * * *", "timezone": "Europe/London"}
    assert _client().put(f"{URL}/schedule", json=body).status_code == 422
    assert _client().delete(f"{URL}/schedule").status_code == 422
    assert engine.calls == []


@pytest.mark.parametrize(
    "answer", [(200, {}), (502, {"error": "engine unavailable"})], ids=["saved", "answer lost"]
)
def test_the_text_is_never_in_the_audit_row(answer):
    """The real ``audited``, down to the row it writes."""
    stand_in = Engine()
    stand_in.answer = answer
    with (
        patch("routers.agent_manifests.engine_request", new=stand_in),
        patch("routers._audit.log_event") as row,
    ):
        _client().put(f"{URL}/text", json={"text": "message: only for the engine", **READ})
    assert stand_in.calls[0][2]["text"] == "message: only for the engine"
    row.assert_called_once()
    assert row.call_args.kwargs["details"]["chars"] == len("message: only for the engine")
    assert "only for the engine" not in repr(row.call_args)


@pytest.mark.parametrize(("method", "action", "body"), TEXT_CHANGES)
class TestAChangeOfTheText:
    def test_it_says_which_text_it_was_made_from(self, engine, audit, method, action, body):
        unread = {key: value for key, value in body.items() if key != "read_stamp"}
        assert _client().request(method, f"{URL}/{action}", json=unread).status_code == 422
        assert engine.calls == []

    def test_a_refusal_names_the_line(self, engine, audit, method, action, body):
        engine.answer = (422, {"detail": [{"msg": "line 8: a colon is missing", "line": 8}]})
        answer = _client().request(method, f"{URL}/{action}", json=body)
        assert (answer.status_code, answer.json()) == engine.answer
        audit.assert_not_called()

    def test_the_engine_gets_the_time_a_write_may_take(self, engine, audit, method, action, body):
        from routers.agent_manifests import WRITE_TIMEOUT_SECONDS

        assert _client().request(method, f"{URL}/{action}", json=body).status_code == 200
        assert engine.timeouts == [WRITE_TIMEOUT_SECONDS]


def test_only_a_version_stamp_is_restored_or_read(engine, audit):
    """It becomes part of the audit row, or of an engine address."""
    for stamp in ("latest", "", "20261222T190501.123456Z.yaml", "message: go"):
        body = {"version": stamp, **READ}
        assert _client().post(f"{URL}/text/restore", json=body).status_code == 422
        if stamp:
            answer = _client().get(f"{URL}/text/history/{quote(stamp, safe='')}")
            assert answer.status_code == 422
    assert engine.calls == []
    audit.assert_not_called()


@pytest.mark.parametrize("path", TEXT_READS)
class TestReadingTheText:
    def test_the_answer_is_the_engine_s(self, engine, audit, path):
        engine.answer = (200, {"workflow_id": "order-flow", "text": TEXT})
        answer = _client().get(f"{URL}/{path}")
        assert (answer.status_code, answer.json()) == engine.answer
        assert engine.calls == [("GET", f"{ENGINE_URL}/{path}", None, CHILD)]
        audit.assert_not_called()

    @pytest.mark.parametrize("role", ["member", "user", "viewer", "auditor"])
    def test_nobody_but_an_owner_or_admin_may(self, engine, path, role):
        assert _client(role=role).get(f"{URL}/{path}").status_code == 403
        assert engine.calls == []

    def test_an_id_with_path_characters_never_reaches_the_engine(self, engine, path):
        for name in ("..", "../../x", "a/../b", ".pause", "a b", "a%2Fb", "a" * 300):
            answer = _client().get(f"/api/workflows/{quote(name, safe='')}/{path}")
            assert answer.status_code in (404, 422), (name, answer.status_code)
        assert engine.calls == []


class TestWhatIsSet:
    def test_it_says_which_account_is_asking(self, engine, audit):
        engine.answer = (200, {"workflows": [{"workflow_id": "order-flow"}]})
        answer = _client().get("/api/workflows/state")
        assert answer.json() == {"workflows": [{"workflow_id": "order-flow"}], "you": ALICE}
        assert engine.calls == [("GET", "/api/admin/workflows", None, CHILD)]
        audit.assert_not_called()

    def test_a_member_does_not_see_it(self, engine):
        assert _client(role="member").get("/api/workflows/state").status_code == 403
        assert engine.calls == []


def test_a_pause_through_the_real_engine_routes(tmp_path, audit, monkeypatch):
    """What the bridge sends is what the engine reads."""
    from fastapi import FastAPI

    from robothor.auth.deps import AuthContext
    from robothor.engine import admin_workflows
    from robothor.engine.config import EngineConfig
    from robothor.engine.workflow import WorkflowEngine

    shipped = tmp_path / "docs" / "workflows"
    shipped.mkdir(parents=True)
    (shipped / "order-flow.yaml").write_text(
        yaml.safe_dump({"id": "order-flow", "steps": [{"id": "s", "type": "noop"}]})
    )
    config = EngineConfig(workspace=tmp_path, manifest_dir=tmp_path, tenant_id=CHILD)
    workflows = WorkflowEngine(config, runner=MagicMock())
    workflows.load_workflows(shipped)
    account = {"id": ALICE, "tenant_id": CHILD, "role": "owner", "status": "active"}
    monkeypatch.setattr("robothor.auth.accounts.get_account_by_id", {ALICE: account}.get)
    monkeypatch.setattr("robothor.engine.workflow_waiting.counts", lambda tenant: {})
    monkeypatch.setattr("robothor.engine.workflow_control.waiting_events", lambda *a: {})
    monkeypatch.setattr("robothor.engine.workflow_control.named", lambda rows: rows)
    app = FastAPI()

    @app.middleware("http")
    async def as_the_bridge(request, call_next):
        request.state.auth = AuthContext(
            user_id="genus-bridge", tenant_id=CHILD, role="service", typ="service"
        )
        return await call_next(request)

    admin_workflows.register(app, workflows)

    async def in_process(method, path, *, json=None, timeout=30, tenant=None):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://engine.test") as client:
            response = await client.request(method, path, json=json)
        return response.status_code, response.json()

    with patch("routers.agent_manifests.engine_request", new=in_process):
        assert _client().post(f"{URL}/pause").status_code == 200
        (row,) = _client().get("/api/workflows/state").json()["workflows"]
        assert row["paused"]["by"] == ALICE
        refused = _client().post(f"{URL}/run")
        assert refused.status_code == 409
        assert "paused" in refused.json()["detail"]
        assert _client().post(f"{URL}/resume").status_code == 200
        (row,) = _client().get("/api/workflows/state").json()["workflows"]
        assert (row["paused"], row["resumed"]["by"]) == (None, ALICE)
