"""Team knowledge through the authenticated dashboard and the real engine router."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from routers import _engine_client
from routers._operator import PLATFORM_TENANT

from robothor.engine import services
from robothor.engine.config import EngineConfig
from robothor.engine.health import create_health_app
from robothor.engine_control import control_token

URL = "/api/knowledge"
ADMIN = "/api/admin/knowledge"
TEXT = {"title": "Hours", "body": "Close at six.", "staff_only": True}
ITEM = {"id": "entry-1", "kind": "taught", **TEXT, "version": 4, "removed": False}
WHY = {"reason": "Winter hours"}
CURRENT = {"expected_version": 3}
WRITES = [
    ("POST", "", "create", TEXT | WHY),
    ("PUT", "/entry-1", "update", TEXT | WHY | CURRENT),
    ("DELETE", "/entry-1", "remove", WHY | CURRENT),
    ("POST", "/entry-1/restore", "restore", WHY | CURRENT | {"version": 1}),
]


@pytest.fixture
def engine(monkeypatch, _controls_auth_key, active_teaching_account):
    """Use signed service tokens and the actual routing and auth on both sides."""
    monkeypatch.delenv("GENUS_INSECURE_DEV_MODE", raising=False)

    def connect(tenant=PLATFORM_TENANT):
        app = create_health_app(EngineConfig(tenant_id=tenant), restore_sessions=False)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app))
        monkeypatch.setattr(_engine_client, "_shared_client", lambda: client)
        return TestClient(app)

    return connect


@pytest.fixture
def provider(monkeypatch):
    def handle(**call):
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        action = call["action"]
        if action == "list":
            body = {"items": [], "next_cursor": None}
        elif action == "history":
            body = {"versions": [{"version": 1, **TEXT}]}
        else:
            body = {"item": {**ITEM, "removed": action == "remove"}}
        return {"status": 200, "body": body}

    service = Mock(side_effect=handle)
    monkeypatch.setattr(services, "_services", lambda: {"team_knowledge_v1": service})
    return service


@pytest.mark.parametrize(
    "fixture",
    [
        "controls_client_as_user",
        "controls_client_as_viewer",
        "controls_client_as_auditor",
        "controls_client_as_service",
    ],
)
def test_only_human_administrators_reach_any_route(request, fixture, provider, monkeypatch):
    client = request.getfixturevalue(fixture)
    connect = Mock(side_effect=AssertionError("no request should leave the bridge"))
    monkeypatch.setattr(_engine_client, "_shared_client", connect)
    for path in ("", "/entry-1", "/entry-1/history"):
        assert client.get(URL + path).status_code == 403
    assert client.post(URL + "/search-preview", json={"query": "Hours"}).status_code == 403
    for method, path, _, payload in WRITES:
        assert client.request(method, URL + path, json=payload).status_code == 403
    connect.assert_not_called()
    provider.assert_not_called()


def test_page_reads_the_acting_tenants_service_and_has_no_private_inventory(
    engine, provider, controls_client_as_other_tenant_owner
):
    client = controls_client_as_other_tenant_owner
    engine("acme-corp")
    assert client.get(URL, headers={"X-Tenant-Id": "other"}).status_code == 403
    provider.assert_not_called()
    response = client.get(
        URL + "?q=hours&include_removed=true&limit=10&cursor=5",
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"items": [], "next_cursor": None}
    assert "no-store" in response.headers["Cache-Control"]
    provider.assert_called_once_with(
        tenant_id="acme-corp",
        actor="human-1",
        action="list",
        params={"q": "hours", "include_removed": True, "cursor": "5", "limit": 10},
    )
    for suffix, action, field in (("", "read", "item"), ("/history", "history", "versions")):
        response = client.get(URL + "/entry-1" + suffix)
        assert response.status_code == 200 and field in response.json()
        assert provider.call_args.kwargs["action"] == action
        assert provider.call_args.kwargs["params"] == {"id": "entry-1"}


def test_list_passes_optional_consumer_agents_through_engine_and_bridge(
    engine, provider, controls_client_as_admin
):
    engine()
    provider.side_effect = None
    provider.return_value = {
        "status": 200,
        "body": {"items": [], "next_cursor": None, "consumer_agents": ["agent-one"]},
    }
    response = controls_client_as_admin.get(URL)
    assert response.status_code == 200
    assert response.json()["consumer_agents"] == ["agent-one"]


def test_preview_is_unavailable_for_a_plugin_even_if_it_claims_the_panel(
    engine, provider, controls_client_as_admin
):
    engine()
    provider.side_effect = None
    provider.return_value = {"status": 200, "body": {"items": [], "built_in_recall": True}}
    client = controls_client_as_admin
    listing = client.get(URL)
    assert listing.status_code == 200
    assert "built_in_recall" not in listing.json()
    provider.reset_mock()
    response = client.post(URL + "/search-preview", json={"query": "Hours"})
    assert response.status_code == 503
    provider.assert_not_called()


def test_preview_forwards_only_the_search_terms_to_the_builtin_reader(
    engine, controls_client_as_other_tenant_owner, monkeypatch
):
    from robothor.knowledge import team

    engine("acme-corp")
    client = controls_client_as_other_tenant_owner
    monkeypatch.setattr(services, "_services", lambda: {"team_knowledge_v1": team.team_knowledge})
    monkeypatch.setattr(team, "get_connection", lambda: nullcontext(Mock()))
    monkeypatch.setattr(team, "_read", Mock(return_value={"status": 200, "body": {"items": []}}))
    result = {"match": None, "suggestions": [], "related_only": False}
    preview = Mock(return_value={"status": 200, "body": result})
    monkeypatch.setattr(team, "preview_search", preview)
    listing = client.get(URL)
    assert listing.status_code == 200 and listing.json()["built_in_recall"] is True
    response = client.post(URL + "/search-preview", json={"query": "  Opening hours  "})
    assert response.status_code == 200 and response.json() == result
    assert "no-store" in response.headers["cache-control"]
    preview.assert_called_once_with(tenant_id="acme-corp", params={"query": "Opening hours"})


@pytest.mark.parametrize(
    "body", [{"query": " "}, {"query": "x" * 201}, {"query": "y", "draft": "z"}]
)
def test_invalid_search_terms_stay_in_the_bridge(body, controls_client_as_admin, monkeypatch):
    from routers import team_knowledge

    forward = Mock(side_effect=AssertionError("the request should fail validation"))
    monkeypatch.setattr(team_knowledge, "engine_request", forward)
    response = controls_client_as_admin.post(URL + "/search-preview", json=body)
    assert response.status_code == 422
    forward.assert_not_called()


@pytest.mark.parametrize(("method", "path", "action", "payload"), WRITES)
def test_writes_bind_verified_identity_keep_versions_and_audit_without_content(
    method, path, action, payload, engine, provider, controls_client_as_admin, monkeypatch
):
    engine()
    log = Mock()
    monkeypatch.setattr("routers._audit.log_event", log)
    response = controls_client_as_admin.request(method, URL + path, json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["item"]["version"] == 4
    params = payload | ({"id": "entry-1"} if path else {})
    provider.assert_called_once_with(
        tenant_id=PLATFORM_TENANT, actor="human-1", action=action, params=params
    )
    events = [call for call in log.call_args_list if call.args[0] == "helm.knowledge." + action]
    assert len(events) == 1
    assert events[0].kwargs["actor"] == "human-1"
    assert events[0].kwargs["details"]["version"] == 4
    detail = json.dumps(events[0].kwargs)
    assert not any(value in detail for value in [TEXT["body"], TEXT["title"], WHY["reason"]])


def test_no_implicit_overwrite_or_claimed_identity(engine, provider, controls_client_as_operator):
    engine()
    client = controls_client_as_operator
    for extra in (
        {},
        CURRENT | {"actor": "someone-else"},
        CURRENT | {"tenant_id": "other"},
        {"expected_version": True},
        CURRENT | {"reason": "   "},
    ):
        assert client.put(URL + "/entry-1", json=TEXT | WHY | extra).status_code == 422
    assert client.request("DELETE", URL + "/entry-1", json=WHY).status_code == 422
    assert client.post(URL + "/entry-1/restore", json=WHY | {"version": 1}).status_code == 422
    assert client.get(URL + "?limit=501").status_code == 422
    provider.assert_not_called()


def test_stale_write_is_not_retried_or_presented_as_success(
    engine, provider, controls_client_as_operator
):
    engine()
    provider.side_effect = None
    provider.return_value = {"status": 409, "body": {"detail": "Changed since reading."}}
    response = controls_client_as_operator.put(URL + "/entry-1", json=TEXT | WHY | CURRENT)
    assert response.status_code == 409
    assert response.json()["detail"] == "Changed since reading."
    assert provider.call_count == 1


def test_created_entry_is_returned_and_audited_once(
    engine, provider, controls_client_as_admin, monkeypatch
):
    engine()
    entry = {**ITEM, "version": 1}
    provider.side_effect = None
    provider.return_value = {"status": 201, "body": {"item": entry}}
    log = Mock()
    monkeypatch.setattr("routers._audit.log_event", log)
    response = controls_client_as_admin.post(URL, json=TEXT | WHY)
    assert response.status_code == 201
    assert response.json() == {"item": entry}
    assert response.headers["cache-control"] == "no-store"
    assert provider.call_count == 1
    events = [call for call in log.call_args_list if call.args[0] == "helm.knowledge.create"]
    assert len(events) == 1
    assert events[0].kwargs["status"] == "ok"
    assert events[0].kwargs["details"]["entry_id"] == entry["id"]
    assert TEXT["body"] not in json.dumps(events[0].kwargs)


def test_tenant_refusal_is_distinct_from_an_outage(
    engine, provider, controls_client_as_admin, monkeypatch
):
    engine()
    provider.side_effect = None
    provider.return_value = {"status": 403, "body": {"detail": TEXT["body"]}}
    log = Mock()
    monkeypatch.setattr("routers._audit.log_event", log)
    response = controls_client_as_admin.post(URL, json=TEXT | WHY)
    assert response.status_code == 403
    assert TEXT["body"] not in response.text
    assert provider.call_count == 1
    events = [call for call in log.call_args_list if call.args[0] == "helm.knowledge.create"]
    assert len(events) == 1 and events[0].kwargs["status"] == "denied"


def test_unavailable_service_never_falls_back_to_personal_memory(
    engine, provider, controls_client_as_operator, monkeypatch
):
    engine()
    client = controls_client_as_operator
    provider.side_effect = RuntimeError(TEXT["body"])
    response = client.get(URL)
    assert response.status_code == 503 and TEXT["body"] not in response.text
    monkeypatch.setattr(services, "_services", lambda: {})
    assert client.get(URL).status_code == 503
    assert client.post(URL, json=TEXT | WHY).status_code == 503


def test_engine_accepts_only_its_bridge_identity(engine, provider):
    app = engine()
    for service, tenant in (
        ("another-service", PLATFORM_TENANT),
        (_engine_client.SERVICE_ID, "other"),
    ):
        token = control_token(service, tenant, require_existing_key=False)
        response = app.post(
            ADMIN,
            headers={"Authorization": f"Bearer {token}"},
            json={"action": "list", "actor": "operator-1", "params": {}},
        )
        assert response.status_code in {401, 403}
    provider.assert_not_called()


@pytest.mark.parametrize(
    "item",
    [
        None,
        "private draft",
        {"id": "entry-1", "version": True},
        {"id": "entry-1", **TEXT, "version": 4},
        {**ITEM, "id": "different-entry"},
        {**ITEM, "version": 2**53},
        {**ITEM, "kind": "external"},
        {**ITEM, "body": None},
        {**ITEM, "title": 1},
        {**ITEM, "staff_only": "false"},
        {**ITEM, "removed": 0},
    ],
)
def test_missing_receipt_is_never_a_confirmed_edit(
    item, engine, provider, controls_client_as_admin, monkeypatch
):
    engine()
    provider.side_effect = None
    provider.return_value = {"status": 200, "body": {"item": item}}
    log = Mock()
    monkeypatch.setattr("routers._audit.log_event", log)
    response = controls_client_as_admin.put(URL + "/entry-1", json=TEXT | WHY | CURRENT)
    assert response.status_code == 503
    assert provider.call_count == 1
    events = [c for c in log.call_args_list if c.args[0] == "helm.knowledge.update"]
    assert len(events) == 1 and events[0].kwargs["status"] == "error"
    assert "private draft" not in response.text + str(events)


@pytest.mark.parametrize(
    ("path", "field"), [("", "items"), ("/entry-1", "item"), ("/entry-1/history", "versions")]
)
def test_render_names_for_staff_without_mutating_the_author_record(
    engine, provider, controls_client_as_admin, monkeypatch, path, field
):
    engine()
    original = {**ITEM, "updated_by": "human-1", "version": 3, "source": "chat"}
    external = {"id": "remote", "updated_by": "remote-editor", "kind": "external"}
    provider.side_effect = None
    provider.return_value = {
        "status": 200,
        "body": {
            field: original
            if field == "item"
            else [original, external]
            if field == "items"
            else [original]
        },
    }

    def names(rows):
        assert rows == [{"actor": "human-1"}]
        return [{"actor": "Alice"}]

    monkeypatch.setattr("robothor.engine.operator_access.named", names)
    response = controls_client_as_admin.get(URL + path)
    assert response.status_code == 200
    returned = response.json()[field]
    entry = returned if field == "item" else returned[0]
    assert entry["updated_by_name"] == "Alice" and entry["updated_by"] == "human-1"
    assert "updated_by_name" not in original
    if field == "items":
        assert returned[1] == external
