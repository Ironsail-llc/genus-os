"""The views API end to end, as the application role with row-level security.

Two companies with the same kinds of records; every request below is made by
someone in the first, with a real token through the real middleware.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from robothor.views.tests.conftest import firms  # noqa: E402, F401 - pytest fixture
from tests.rls_app_role import app_role  # noqa: E402, F401 - pytest fixture

pytestmark = pytest.mark.integration

SPEC = {
    "version": 1,
    "title": "Open tasks",
    "blocks": [{"id": "b1", "component": "render_data_table", "source": {"name": "tasks"}}],
}


@pytest.fixture
def published(monkeypatch) -> list[tuple[str, dict[str, Any]]]:
    sent: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "routers.views.publish", lambda _s, kind, body, **_: sent.append((kind, body))
    )
    return sent


@pytest.fixture
def audits(monkeypatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "routers.views.audited",
        lambda _r, event, **details: rows.append({"event": event, **details}),
    )
    return rows


@pytest.fixture
def as_role(firms, app_role, _controls_auth_key, published, audits, monkeypatch):  # noqa: F811
    from bridge_service import app
    from fastapi.testclient import TestClient

    from robothor.auth import tokens

    monkeypatch.setattr(
        "routers.fleet._tenant_manifests", lambda _t: [{"id": "helper", "name": "Helper"}]
    )

    def client(role: str, firm: Any = None) -> Any:
        firm = firm or firms.ours
        token = tokens.issue_access_token(
            firm.people.get(role, str(uuid.uuid4())), firm.tenant, role
        )
        made = TestClient(app)
        made.headers.update({"Authorization": f"Bearer {token}"})
        return made

    return client


def query(client, source, **params):
    return client.post("/api/views/query", json={"source": source, "params": params})


def act(client, action, kind, record, given=None, **more):
    body = {"action": action, "target": {"type": kind, "id": record}, "input": given or {}, **more}
    return client.post("/api/views/action", json=body)


def test_every_role_reads_the_lists_it_may(as_role, firms):  # noqa: F811
    for role in ("owner", "admin", "member", "user", "viewer"):
        found = query(as_role(role), "people")
        assert found.status_code == 200, role
        assert found.json()["total"] == 2
        assert "South" not in found.text
        system = query(as_role(role), "runs")
        assert system.status_code == (200 if role in ("owner", "admin") else 403), role
    assert query(as_role("admin"), "agents").json()["rows"][0]["cells"]["name"] == "Helper"


def test_the_contract_shape_of_an_answer(as_role):
    body = query(as_role("member"), "tasks", limit=1).json()
    assert body["total"] == 5 and len(body["rows"]) == 1
    row = body["rows"][0]
    assert row["ref"]["type"] == "task" and isinstance(row["rev"], int)
    assert {"key", "label", "type", "sortable", "filterable"} <= set(body["columns"][0])
    assert set(row["cells"]) == {c["key"] for c in body["columns"]}


@pytest.mark.parametrize(
    "body",
    [
        {"source": "user_accounts"},
        {
            "source": "people",
            "params": {"filters": [{"field": "tenant_id", "op": "eq", "value": "x"}]},
        },
        {
            "source": "people",
            "params": {"sort": [{"field": "1; DROP TABLE crm_people", "dir": "asc"}]},
        },
        {"source": "people", "params": {"where": "1=1"}},
        {"source": "people", "tenant_id": "other"},
        {"params": {}},
    ],
)
def test_what_is_off_the_list_is_422_in_the_one_shape(as_role, body):
    refused = as_role("owner").post("/api/views/query", json=body)
    assert refused.status_code == 422
    detail = refused.json()["detail"]
    assert detail["error"] == "invalid_request" and detail["message"]
    assert "Traceback" not in refused.text and "SELECT" not in refused.text


def test_only_the_query_is_open_to_a_viewer(as_role, firms):  # noqa: F811
    viewer = as_role("viewer")
    assert query(viewer, "tasks").status_code == 200
    assert act(viewer, "task.complete", "task", firms.ours.tasks["TODO"]).status_code == 403
    assert viewer.post("/api/views", json={"spec": SPEC}).status_code == 403
    for path in ("/api/views/query/", "/api/views/query/x", "/api/views/queryx"):
        assert viewer.post(path, json={}).status_code in (403, 404, 405, 307)


def test_a_service_is_refused_everywhere(firms, app_role, _controls_auth_key, monkeypatch):  # noqa: F811
    """An agent's token, with every scope and an open capability manifest."""
    from bridge_service import app
    from fastapi.testclient import TestClient

    from robothor.auth import tokens

    monkeypatch.setattr("middleware.check_endpoint_access", lambda *a, **k: True)
    token = tokens.issue_service_token(
        "main", firms.ours.tenant, scopes=("bridge:read", "bridge:write", "task:approve")
    )
    agent = TestClient(app)
    agent.headers.update({"Authorization": f"Bearer {token}"})
    task = firms.ours.tasks["REVIEW"]
    assert query(agent, "tasks").status_code == 403
    assert act(agent, "task.approve", "task", task, {"note": "ok"}).status_code == 403
    assert agent.get("/api/views").status_code == 403
    assert agent.get("/api/views/catalog").status_code == 403
    assert agent.post("/api/views", json={"spec": SPEC}).status_code == 403


def test_an_auditor_and_nobody_have_no_views(as_role, firms, _controls_auth_key):  # noqa: F811
    from bridge_service import app
    from fastapi.testclient import TestClient

    assert query(as_role("auditor"), "people").status_code == 403
    assert TestClient(app).post("/api/views/query", json={"source": "people"}).status_code in (
        401,
        403,
    )


def test_an_action_is_done_announced_and_audited_without_its_text(
    as_role, firms, published, audits  # noqa: F811
):  # fmt: skip
    member, task = as_role("member"), firms.ours.tasks["IN_PROGRESS"]
    done = act(member, "task.complete", "task", task, {"note": "private words"})
    assert done.status_code == 200
    assert done.json() == {
        "ok": True, "target": {"type": "task", "id": task}, "message": "Task completed.",
    }  # fmt: skip
    assert published == [
        (
            "task.resolved",
            {
                "task_id": task,
                "agent_id": firms.ours.people["member"],
                "tenant_id": firms.ours.tenant,
            },
        )
    ]
    assert audits[-1]["fields"] == ["note"] and "private words" not in str(audits)


def test_a_member_cannot_approve_and_an_admin_can(as_role, firms, audits):  # noqa: F811
    task = firms.ours.tasks["REVIEW"]
    refused = act(as_role("member"), "task.approve", "task", task)
    assert refused.status_code == 403
    assert audits[-1] == {"event": "view.action", "action": "task.approve", "status": "denied"}
    assert act(as_role("admin"), "task.approve", "task", task).status_code == 200


def test_another_companys_record_is_404_for_reading_and_acting(as_role, firms):  # noqa: F811
    owner, theirs = as_role("owner"), firms.theirs
    asked = query(owner, "tasks", filters=[{"field": "id", "op": "eq", "value": theirs.needs}])
    assert asked.json()["total"] == 0
    foreign = act(owner, "person.edit", "person", theirs.alice, {"city": "x"})
    missing = act(owner, "person.edit", "person", str(uuid.uuid4()), {"city": "x"})
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()


def test_a_stale_action_and_a_stale_save_are_409(as_role, firms):  # noqa: F811
    member = as_role("member")
    row = query(member, "people", search="Alice").json()["rows"][0]
    stale = act(
        member, "person.edit", "person", row["ref"]["id"], {"city": "x"}, expectedRev=row["rev"] - 1
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["currentRev"] == row["rev"]

    made = member.post("/api/views", json={"spec": SPEC}).json()
    path = f"/api/views/{made['id']}"
    assert member.put(path, json={"expectedRev": 1, "title": "Two"}).json()["rev"] == 2
    again = member.put(path, json={"expectedRev": 1, "title": "Three"})
    assert (again.status_code, again.json()["detail"]["currentRev"]) == (409, 2)


def test_saved_views_are_private_or_shared(as_role):
    member, colleague = as_role("member"), as_role("user")
    made = member.post("/api/views", json={"spec": SPEC, "title": "Mine"})
    assert made.status_code == 201
    path = f"/api/views/{made.json()['id']}"
    assert colleague.get(path).status_code == 404
    assert colleague.get("/api/views").json() == {"views": []}
    member.put(path, json={"expectedRev": 1, "visibility": "shared"})
    assert colleague.get(path).json()["canEdit"] is False
    assert colleague.put(path, json={"expectedRev": 2, "title": "x"}).status_code == 403
    assert colleague.delete(f"{path}?expectedRev=2").status_code == 403
    assert member.delete(f"{path}?expectedRev=2").status_code == 204
    assert member.get(path).status_code == 404


def test_a_view_from_another_company_cannot_be_reached(as_role, firms):  # noqa: F811
    theirs = as_role("owner", firms.theirs)
    made = theirs.post("/api/views", json={"spec": SPEC, "visibility": "shared"}).json()
    ours = as_role("owner")
    path = f"/api/views/{made['id']}"
    assert ours.get(path).status_code == 404
    assert ours.put(path, json={"expectedRev": 1, "title": "x"}).status_code == 404
    assert ours.delete(f"{path}?expectedRev=1").status_code == 404


def test_the_catalog_and_the_current_draft(as_role, firms):  # noqa: F811
    from robothor.db.connection import tenant_scope
    from robothor.views import store

    member = as_role("member")
    names = {s["name"] for s in member.get("/api/views/catalog").json()["sources"]}
    assert names == {"people", "companies", "tasks", "workspaces"}
    assert member.get("/api/views/current").json() == {"view": None}
    with tenant_scope(firms.ours.tenant):
        draft = store.create_view(firms.ours.actor("member"), SPEC)
    assert member.get("/api/views/current").json()["view"]["id"] == draft["id"]
    kept = member.put(f"/api/views/{draft['id']}", json={"expectedRev": 1, "save": True})
    assert kept.json()["state"] == "saved"
    assert as_role("user").get("/api/views/current").json() == {"view": None}
