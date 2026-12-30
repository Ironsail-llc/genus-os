"""The bridge routes behind the Records screen: who may read what, and edits.

Real tokens for a viewer, a member and an admin. A person's agent runs, what
the instance remembers about them and their private chats with the assistant
are operator reads everywhere else, so the CRM routes must not be the way
around that.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PID = "11111111-2222-3333-4444-555555555555"
CID = "66666666-7777-8888-9999-000000000000"
STAMP = "2026-01-02T03:04:05.678901+00:00"
PAGE = {"people": [], "total": 0, "offset": 0, "limit": 50, "hasMore": False}


@pytest.fixture
def client_as(_controls_auth_key):
    from bridge_service import app
    from fastapi.testclient import TestClient

    from robothor.auth import tokens

    def make(role: str, tenant: str = "test-tenant"):
        client = TestClient(app)
        token = tokens.issue_access_token(str(uuid.uuid4()), tenant, role)
        client.headers.update({"Authorization": f"Bearer {token}"})
        return client

    return make


READERS = ["viewer", "auditor", "member", "admin"]
PRIVATE = {"agent_run", "memory_fact", "telegram_message", "webchat_message"}


# ── Lists ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("role", READERS)
def test_every_reader_gets_the_page_for_their_own_tenant(client_as, role):
    with patch("routers.people.list_people_page", return_value=PAGE) as mock:
        r = client_as(role).get(
            f"/api/people/page?search=al&role=owner&companyId={CID}&activeWithinDays=30"
            "&sort=name&direction=asc&limit=25&offset=50"
        )
    assert r.status_code == 200
    kw = mock.call_args.kwargs
    assert kw["tenant_id"] == "test-tenant"
    assert (kw["role"], kw["company_id"], kw["active_within_days"]) == ("owner", CID, 30)
    assert (kw["sort"], kw["direction"], kw["limit"], kw["offset"]) == ("name", "asc", 25, 50)
    assert set(kw["hidden_types"]) == (set() if role == "admin" else PRIVATE)


def test_filters_are_optional_and_unaffiliated_passes_through(client_as):
    with patch("routers.people.list_people_page", return_value=PAGE) as mock:
        client_as("viewer").get("/api/people/page?unaffiliated=true&doNotContact=true")
    kw = mock.call_args.kwargs
    assert kw["unaffiliated"] is True
    assert kw["do_not_contact"] is True
    assert kw["role"] is None


@pytest.mark.parametrize(
    "query", ["sort=password", "direction=up", "limit=0", "limit=5000", "offset=-1"]
)
def test_a_bad_list_question_is_refused(client_as, query):
    with patch("routers.people.list_people_page", return_value=PAGE) as mock:
        r = client_as("viewer").get(f"/api/people/page?{query}")
    assert r.status_code == 422
    mock.assert_not_called()


def test_a_bad_company_filter_is_refused(client_as):
    assert client_as("viewer").get("/api/people/page?companyId=nope").status_code == 400


def test_companies_page_and_roles(client_as):
    page = {"companies": [], "total": 0, "offset": 0, "limit": 50, "hasMore": False}
    with patch("routers.people.list_companies_page", return_value=page) as mock:
        r = client_as("viewer").get("/api/companies/page?search=ac&withoutPeople=true&sort=people")
    assert r.status_code == 200
    assert mock.call_args.args == ("ac",)
    assert mock.call_args.kwargs["without_people"] is True
    assert mock.call_args.kwargs["tenant_id"] == "test-tenant"
    roles = [{"role": "owner", "count": 1}]
    with patch("routers.people.list_affiliation_roles", return_value=roles):
        r = client_as("viewer").get("/api/affiliations/roles")
    assert r.json() == {"roles": roles}


# ── What a role may read ─────────────────────────────────────────────────────


@pytest.mark.parametrize("role", ["viewer", "auditor", "member"])
@pytest.mark.parametrize("rest", ["runs", "memory"])
def test_runs_and_memory_are_operator_reads(client_as, role, rest):
    with patch(f"routers.people.get_person_{rest}") as mock:
        r = client_as(role).get(f"/api/people/{PID}/{rest}")
    assert r.status_code == 403
    mock.assert_not_called()


def test_an_admin_reads_runs_and_memory(client_as):
    for rest in ("runs", "memory"):
        with patch(f"routers.people.get_person_{rest}", return_value=[]):
            assert client_as("admin").get(f"/api/people/{PID}/{rest}").status_code == 200


@pytest.mark.parametrize("role", READERS)
def test_history_leaves_out_what_the_role_cannot_read(client_as, role):
    client = client_as(role)
    hidden = set() if role == "admin" else PRIVATE
    with patch("routers.people.get_person_timeline", return_value=[]) as mock:
        body = client.get(f"/api/people/{PID}/timeline").json()
    assert set(mock.call_args.kwargs.get("exclude_types") or ()) == hidden
    assert body == {"activities": [], **({} if role == "admin" else {"limited": True})}
    with patch("routers.people.get_person_summary", return_value={}) as mock:
        client.get(f"/api/people/{PID}/summary")
    assert set(mock.call_args.kwargs.get("exclude_types") or ()) == hidden
    with (
        patch("routers.people.get_company", return_value={"id": CID}),
        patch("routers.people.get_company_timeline", return_value=[]) as mock,
    ):
        client.get(f"/api/companies/{CID}/timeline")
    assert set(mock.call_args.kwargs["hidden_types"]) == hidden


@pytest.mark.parametrize("role", READERS)
def test_messages_leave_out_private_chats(client_as, role):
    with patch("routers.people.get_person_messages", return_value=[]) as mock:
        client_as(role).get(f"/api/people/{PID}/messages")
    hidden = set(mock.call_args.kwargs.get("exclude_channels") or ())
    assert hidden == (set() if role == "admin" else {"telegram", "webchat"})


def test_contact_360_is_trimmed_for_a_member(client_as):
    full = {
        "person": {"id": PID},
        "summary": {"counts": {"agent_run": 2, "email": 1}, "last_touched_at": None},
        "timeline": [{"activity_type": "agent_run"}, {"activity_type": "email"}],
        "memory": [{"fact_text": "private"}],
    }
    trimmed = {"counts": {"email": 1}, "last_touched_at": None}
    with (
        patch("routers.people.get_contact_360", return_value=full),
        patch("routers.people.get_person_summary", return_value=trimmed) as summary,
        patch("routers.people.get_person_timeline", return_value=[]) as timeline,
    ):
        admin = client_as("admin").get(f"/api/people/{PID}/contact-360").json()
        summary.assert_not_called()
        member = client_as("member").get(f"/api/people/{PID}/contact-360").json()
    assert admin == full
    assert "memory" not in member
    assert member["timeline"] == []
    assert member["summary"] == trimmed
    assert set(timeline.call_args.kwargs["exclude_types"]) == PRIVATE
    assert set(summary.call_args.kwargs["exclude_types"]) == PRIVATE


# ── Writes ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("role", ["viewer", "auditor"])
def test_a_read_only_role_cannot_write(client_as, role):
    client = client_as(role)
    with patch("routers.people.update_person") as mock:
        assert client.patch(f"/api/people/{PID}", json={"city": "X"}).status_code == 403
        assert client.post("/api/companies", json={"name": "Acme"}).status_code == 403
        assert client.post("/api/people", json={"firstName": "Alice"}).status_code == 403
    mock.assert_not_called()


def test_a_stale_edit_is_a_conflict_with_the_current_record(client_as):
    current = {"id": PID, "updatedAt": STAMP}
    with (
        patch("routers.people.update_person", return_value=False) as mock,
        patch("routers.people.get_person", return_value=current),
    ):
        r = client_as("member").patch(
            f"/api/people/{PID}",
            json={"city": "X", "expectedUpdatedAt": "2026-01-01T00:00:00+00:00"},
        )
    assert r.status_code == 409
    assert r.json()["current"] == current
    assert mock.call_args.kwargs["expected_updated_at"].isoformat() == "2026-01-01T00:00:00+00:00"


def test_editing_a_record_that_is_not_there_is_a_404(client_as):
    with (
        patch("routers.people.update_person", return_value=False),
        patch("routers.people.get_person", return_value=None),
        patch("routers.people.update_company", return_value=False),
        patch("routers.people.get_company", return_value=None),
    ):
        client = client_as("member")
        assert client.patch(f"/api/people/{PID}", json={"city": "X"}).status_code == 404
        assert client.patch(f"/api/companies/{CID}", json={"name": "Xy"}).status_code == 404


@pytest.mark.parametrize(
    ("body", "field"),
    [({"email": "not an email"}, "email"), ({"firstName": "  "}, "firstName")],
)
def test_invalid_person_fields_are_named(client_as, body, field):
    with patch("routers.people.update_person") as mock:
        r = client_as("member").patch(f"/api/people/{PID}", json=body)
    assert r.status_code == 422
    assert field in r.json()["fields"]
    mock.assert_not_called()


def test_a_person_cannot_be_put_in_another_tenants_company(client_as):
    with (
        patch("routers.people.get_company", return_value=None) as company,
        patch("routers.people.update_person") as mock,
    ):
        r = client_as("member").patch(f"/api/people/{PID}", json={"companyId": CID})
    assert r.status_code == 422
    assert "companyId" in r.json()["fields"]
    assert company.call_args.kwargs["tenant_id"] == "test-tenant"
    mock.assert_not_called()


def test_creating_a_company(client_as):
    with patch("routers.people.create_company", return_value=CID) as mock:
        r = client_as("member").post(
            "/api/companies", json={"name": " Acme ", "domainName": "acme.example.com"}
        )
    assert r.status_code == 201
    assert r.json() == {"id": CID, "name": "Acme"}
    assert mock.call_args.args == ("Acme",)
    assert mock.call_args.kwargs["tenant_id"] == "test-tenant"


def test_creating_with_a_refused_name_says_which_field(client_as):
    client = client_as("member")
    assert "name" in client.post("/api/companies", json={"name": "x"}).json()["fields"]
    r = client.post("/api/people", json={"firstName": "A"})
    assert r.status_code == 422
    assert "firstName" in r.json()["fields"]
    r = client.post("/api/people", json={"firstName": "Alice", "email": "nope"})
    assert "email" in r.json()["fields"]


def test_a_malformed_id_never_reaches_the_database(client_as):
    client = client_as("admin")
    for path in (
        "/api/people/nope/duplicates",
        "/api/companies/nope/duplicates",
        "/api/companies/nope/timeline",
        "/api/companies/nope/tasks",
        "/api/people/nope",
        "/api/companies/nope",
    ):
        assert client.get(path).status_code == 400, path


# ── Another tenant, on the real database ─────────────────────────────────────


@pytest.mark.integration
def test_another_tenants_records_are_not_there(client_as, db_cursor, mock_get_connection):
    mine, theirs = (f"test-tenant-{uuid.uuid4().hex[:8]}" for _ in range(2))
    person, company = str(uuid.uuid4()), str(uuid.uuid4())
    for tenant in (mine, theirs):
        db_cursor.execute(
            "INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Test')", (tenant,)
        )
    db_cursor.execute(
        "INSERT INTO crm_companies (id, name, tenant_id) VALUES (%s, 'Theirs', %s)",
        (company, theirs),
    )
    db_cursor.execute(
        "INSERT INTO crm_people (id, first_name, tenant_id) VALUES (%s, 'Eve', %s)",
        (person, theirs),
    )
    client = client_as("admin", mine)
    assert client.get("/api/people/page").json()["total"] == 0
    assert client.get("/api/companies/page").json()["total"] == 0
    assert client.get(f"/api/people/{person}").status_code == 404
    assert client.get(f"/api/people/{person}/duplicates").status_code == 404
    assert client.get(f"/api/companies/{company}/timeline").status_code == 404
    assert client.get(f"/api/companies/{company}/tasks").status_code == 404
    assert client.patch(f"/api/people/{person}", json={"city": "X"}).status_code == 404
    assert client.patch(f"/api/companies/{company}", json={"name": "Mine"}).status_code == 404
    assert client_as("viewer", theirs).get("/api/people/page").json()["total"] == 1
