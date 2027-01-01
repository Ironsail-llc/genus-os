"""The connections API end to end: real tokens, the real middleware, Postgres."""

from __future__ import annotations

import logging
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from robothor.connections.tests.fake_app import fake_app  # noqa: E402, F401 - fixture
from robothor.connections.tests.support import (  # noqa: E402, F401 - fixtures
    connections_dsn,
    world,
)

pytestmark = pytest.mark.integration

REDIRECT = "https://genus.example.com/connections/callback"


class _ToTheFakeApp(httpx.AsyncBaseTransport):
    """A real connection, to the fake app only. This suite refuses any other."""

    def __init__(self, base: str) -> None:
        self._allowed, self._real = httpx.URL(base), httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        assert (request.url.host, request.url.port) == (self._allowed.host, self._allowed.port)
        return await self._real.handle_async_request(request)

    async def aclose(self) -> None:
        await self._real.aclose()


@pytest.fixture
def audits(monkeypatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "routers.connections.audited",
        lambda _r, event, **details: rows.append({"event": event, **details}),
    )
    return rows


@pytest.fixture
def notes(world, fake_app, monkeypatch):  # noqa: F811
    from robothor.connections import catalog, oauth

    monkeypatch.setenv("GENUS_CONNECTIONS_REDIRECT_URL", REDIRECT)
    monkeypatch.setattr(
        oauth,
        "_client",
        lambda _url: httpx.AsyncClient(transport=_ToTheFakeApp(fake_app.base), timeout=5),
    )
    for tenant in (world.ours, world.theirs):
        catalog.put(tenant, catalog.Connector.model_validate(fake_app.declaration()))
    return fake_app


@pytest.fixture
def signed_in(world, notes, _controls_auth_key, audits):  # noqa: F811
    from bridge_service import app
    from fastapi.testclient import TestClient

    from robothor.auth import tokens

    def client(name: str = "alice", role: str = "member", **claims: Any) -> Any:
        tenant = claims.pop("tenant", world.theirs if name == "carol" else world.ours)
        token = tokens.issue_access_token(getattr(world, name), tenant, role, **claims)
        made = TestClient(app)
        made.headers.update({"Authorization": f"Bearer {token}"})
        return made

    return client


def connect(client: Any, app: Any) -> Any:
    begun = client.post("/api/connections/notes/start")
    assert begun.status_code == 200, begun.text
    return client.get(
        "/api/connections/callback", params=app.approve(begun.json()["authorizationUrl"])
    )


def test_a_person_connects_an_app_sees_it_and_disconnects(signed_in, notes, audits):
    alice = signed_in()
    before = alice.get("/api/connections").json()["connections"]
    assert before == [
        {
            "connector": "notes",
            "name": "Notes",
            "description": "",
            "state": "not_connected",
            "accountLabel": "",
            "scopes": [],
            "connectedAt": None,
        }
    ]
    done = connect(alice, notes)
    assert done.status_code == 200
    assert done.json()["connection"]["state"] == "connected"
    (listed,) = alice.get("/api/connections").json()["connections"]
    assert listed["state"] == "connected"
    assert listed["connectedAt"]
    assert signed_in("bob").get("/api/connections").json()["connections"] == before

    gone = alice.delete("/api/connections/notes")
    assert (gone.status_code, gone.json()) == (200, {"ok": True, "revoked": True})
    assert alice.get("/api/connections").json()["connections"] == before
    assert alice.delete("/api/connections/notes").status_code == 404
    assert [a["event"] for a in audits] == [
        "connection.started",
        "connection.connected",
        "connection.disconnected",
    ]


def test_an_app_may_have_a_line_of_description(signed_in, notes, world):  # noqa: F811
    from robothor.connections import catalog

    line = "Your notes. Ask Bob before you share one."
    offer = notes.declaration(description=line)
    catalog.put(world.ours, catalog.Connector.model_validate(offer))
    alice = signed_in()
    assert connect(alice, notes).json()["connection"]["description"] == line
    (listed,) = alice.get("/api/connections").json()["connections"]
    assert (listed["state"], listed["description"]) == ("connected", line)
    with pytest.raises(ValueError):
        catalog.Connector.model_validate(notes.declaration(description="x" * 201))


def test_no_answer_audit_row_or_log_line_holds_a_token(signed_in, notes, audits, caplog):
    alice = signed_in()
    with caplog.at_level(logging.DEBUG):
        seen = [connect(alice, notes), alice.get("/api/connections")]
        begun = alice.post("/api/connections/notes/start").json()
        answer = notes.approve(begun["authorizationUrl"])
        notes.codes.clear()
        seen.append(alice.get("/api/connections/callback", params=answer))
        seen.append(alice.delete("/api/connections/notes"))
    tokens = [s for s in notes.secrets if not s.startswith("code-")]
    written = "".join(r.text + str(r.headers) for r in seen) + str(audits)
    written += "\n".join(r.getMessage() for r in caplog.records if r.name != "httpx")
    assert tokens
    assert not [s for s in notes.secrets if s in written]
    assert not [s for s in tokens if s in caplog.text]


@pytest.mark.parametrize("name", ["bob", "carol"])
def test_only_the_person_who_started_can_finish(signed_in, notes, name):
    begun = signed_in().post("/api/connections/notes/start").json()
    answer = notes.approve(begun["authorizationUrl"])
    other = signed_in(name)
    refused = other.get("/api/connections/callback", params=answer)
    assert refused.status_code == 400
    assert refused.json()["detail"]["error"] == "sign_in_refused"
    assert other.get("/api/connections").json()["connections"][0]["state"] == "not_connected"
    assert signed_in().get("/api/connections/callback", params=answer).status_code == 200


def test_an_answer_cannot_be_replayed_and_a_no_is_said_plainly(signed_in, notes):
    alice = signed_in()
    begun = alice.post("/api/connections/notes/start").json()
    answer = notes.approve(begun["authorizationUrl"])
    assert alice.get("/api/connections/callback", params=answer).status_code == 200
    assert alice.get("/api/connections/callback", params=answer).status_code == 400
    begun = alice.post("/api/connections/notes/start").json()
    state = notes.approve(begun["authorizationUrl"])["state"]
    said_no = alice.get(
        "/api/connections/callback",
        params={"state": state, "error": "access_denied", "error_description": "<b>x</b>"},
    )
    assert said_no.status_code == 400
    assert "<b>" not in said_no.text
    assert alice.get("/api/connections/callback").status_code == 400


def test_a_service_or_an_admin_acting_elsewhere_has_no_connections(
    signed_in,
    world,  # noqa: F811
    notes,
):
    from bridge_service import app
    from fastapi.testclient import TestClient

    from robothor.auth import tokens

    service = TestClient(app)
    token = tokens.issue_service_token("email-classifier", world.ours, scopes=["bridge:*"])
    service.headers.update({"Authorization": f"Bearer {token}"})
    for method, path in (
        ("GET", "/api/connections"),
        ("POST", "/api/connections/notes/start"),
        ("GET", "/api/connections/callback"),
        ("DELETE", "/api/connections/notes"),
    ):
        assert service.request(method, path).status_code == 403, path
        assert TestClient(app).request(method, path).status_code in (401, 403), path


def test_the_router_itself_refuses_services_and_an_acting_admin(world):  # noqa: F811
    from types import SimpleNamespace

    from routers.connections import _person

    from robothor.auth.deps import AuthContext
    from robothor.connections.errors import AccountInactive

    def asked_by(**who: Any) -> Any:
        auth = AuthContext(**{"user_id": world.alice, "tenant_id": world.ours, **who})
        return SimpleNamespace(state=SimpleNamespace(auth=auth))

    assert _person(asked_by(role="viewer", typ="user")) == (world.ours, world.alice)
    for who in (
        {"role": "service", "typ": "service", "agent_id": "helper"},
        {"role": "owner", "typ": "user", "home_tenant_id": world.theirs},
    ):
        with pytest.raises(AccountInactive):
            _person(asked_by(**who))


def test_an_app_that_is_not_offered_is_not_found(signed_in):
    missing = signed_in().post(f"/api/connections/x{uuid.uuid4().hex[:6]}/start")
    assert missing.status_code == 404
    assert missing.json()["detail"]["error"] == "unknown_connector"


def test_a_wrong_client_secret_sends_the_person_to_their_administrator(
    signed_in,
    world,  # noqa: F811
    notes,
):
    from robothor.connections import catalog

    notes.client_secret = notes.secret("client")
    catalog.set_client_secret(world.ours, "notes", "last-years-secret")
    refused = connect(signed_in(), notes)
    assert refused.status_code == 503
    assert refused.json()["detail"]["error"] == "app_setup_problem"
    assert "administrator" in refused.json()["detail"]["message"]
    assert "last-years-secret" not in refused.text


def test_a_disabled_account_is_refused(signed_in, world, notes):  # noqa: F811
    alice = signed_in()
    connect(alice, notes)
    world.sql("UPDATE user_accounts SET status = 'disabled' WHERE id = %s", (world.alice,))
    assert alice.post("/api/connections/notes/start").status_code == 403


def test_a_viewer_sees_the_list_and_changes_nothing(signed_in, notes, audits):
    viewer = signed_in(role="viewer")
    (listed,) = viewer.get("/api/connections").json()["connections"]
    assert listed["state"] == "not_connected"
    assert viewer.post("/api/connections/notes/start").status_code == 403
    assert notes.requests == []

    assert connect(signed_in(), notes).status_code == 200
    audits.clear()
    assert viewer.delete("/api/connections/notes").status_code == 403
    (listed,) = viewer.get("/api/connections").json()["connections"]
    assert listed["state"] == "connected"
    assert (notes.revoked, audits) == ([], [])


def test_disconnecting_without_the_vault_key_is_answered_and_audited(
    signed_in, notes, audits, monkeypatch
):
    alice = signed_in()
    connect(alice, notes)
    audits.clear()

    def missing() -> bytes:
        raise FileNotFoundError("Vault master key not found")

    monkeypatch.setattr("robothor.vault.crypto.get_master_key", missing)
    gone = alice.delete("/api/connections/notes")
    assert (gone.status_code, gone.json()) == (200, {"ok": True, "revoked": False})
    assert audits == [{"event": "connection.disconnected", "action": "notes", "revoked": False}]
