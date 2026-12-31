"""The Records lists over a parent organization and those below it.

Real Postgres with forced row-level security, through the real routes with real
tokens. Who sees what is the point: an owner or admin of a parent sees the
organizations below it, a member and a service token only their own, a child
never its parent or a sibling, and someone who switched into a child that child
and what is below it.

    parent > a > a1
           > b
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.rls_app_role import app_role  # noqa: E402, F401 - pytest fixture

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

KEYS = ("parent", "a", "b", "a1")
ABOVE = {"parent": None, "a": "parent", "b": "parent", "a1": "a"}
LISTS = [("/api/people/page", "people"), ("/api/companies/page", "companies")]


@pytest.fixture(autouse=True)
def _auth(monkeypatch):
    monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", "test-signing-key-at-least-32-bytes-long-xyz")
    monkeypatch.setenv("GENUS_TENANT_SWITCH_MODE", "enforce")
    from robothor.auth import tokens
    from robothor.settings import reset_settings

    tokens.reset_signing_key_cache()
    reset_settings()
    yield
    tokens.reset_signing_key_cache()
    reset_settings()


@pytest.fixture
def world(db_conn, app_role):  # noqa: F811
    """One person and one company in every organization, and who they are."""
    tail = uuid.uuid4().hex[:8]
    tenants = {k: f"acme-{k}-{tail}" for k in KEYS}
    ids: dict[str, dict[str, str]] = {"people": {}, "companies": {}}
    with db_conn.cursor() as cur:
        for key in KEYS:
            up = ABOVE[key]
            cur.execute(
                "INSERT INTO crm_tenants (id, display_name, parent_tenant_id) VALUES (%s, %s, %s)",
                (tenants[key], f"Acme {key.upper()}", tenants[up] if up else None),
            )
            person, company = str(uuid.uuid4()), str(uuid.uuid4())
            cur.execute(
                "INSERT INTO crm_people (id, first_name, last_name, tenant_id) "
                "VALUES (%s, 'Alice', %s, %s)",
                (person, key, tenants[key]),
            )
            cur.execute(
                "INSERT INTO crm_companies (id, name, tenant_id) VALUES (%s, %s, %s)",
                (company, f"Clinic {key}", tenants[key]),
            )
            ids["people"][key], ids["companies"][key] = person, company
    return type("World", (), {"tenants": tenants, "ids": ids})


def _headers(world, acting, role, *, home=None):
    from robothor.auth import tokens

    token = tokens.issue_access_token(
        str(uuid.uuid4()), world.tenants[acting], role, home_tenant_id=world.tenants[home or acting]
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize(("path", "kind"), LISTS)
@pytest.mark.parametrize(
    ("acting", "role", "home", "sees"),
    [
        ("parent", "owner", None, {"parent", "a", "b", "a1"}),
        ("parent", "admin", None, {"parent", "a", "b", "a1"}),
        ("parent", "member", None, {"parent"}),
        ("parent", "viewer", None, {"parent"}),
        ("parent", "auditor", None, {"parent"}),
        ("a", "admin", None, {"a", "a1"}),
        ("a", "admin", "parent", {"a", "a1"}),
        ("a", "member", None, {"a"}),
        ("b", "admin", None, {"b"}),
        ("a1", "admin", "parent", {"a1"}),
    ],
)
async def test_who_sees_which_organizations(
    test_client, world, path, kind, acting, role, home, sees
):
    r = await test_client.get(
        f"{path}?includeBelow=true", headers=_headers(world, acting, role, home=home)
    )
    assert r.status_code == 200, r.text
    body = r.json()
    label = {
        k: {"id": world.tenants[k], "name": f"Acme {k.upper()}", "kind": "local"} for k in KEYS
    }
    assert {row["id"]: row["organization"] for row in body[kind]} == {
        world.ids[kind][k]: label[k] for k in sees
    }
    assert body["total"] == len(sees)
    assert body["organizations"][0] == label[acting]
    assert {o["id"] for o in body["organizations"]} == {world.tenants[k] for k in sees}


@pytest.mark.parametrize(("path", "kind"), LISTS)
async def test_without_asking_the_answer_is_what_it_always_was(test_client, world, path, kind):
    r = await test_client.get(path, headers=_headers(world, "parent", "owner"))
    body = r.json()
    assert set(body) == {kind, "total", "offset", "limit", "hasMore"}
    assert [row["id"] for row in body[kind]] == [world.ids[kind]["parent"]]
    assert "organization" not in body[kind][0]


@pytest.mark.parametrize(("path", "kind"), LISTS)
async def test_an_organization_with_nothing_below_gets_the_same_rows(
    test_client, world, path, kind
):
    headers = _headers(world, "b", "owner")
    plain = (await test_client.get(path, headers=headers)).json()
    asked = (await test_client.get(f"{path}?includeBelow=true", headers=headers)).json()
    for row in asked[kind]:
        assert row.pop("organization")["id"] == world.tenants["b"]
    assert {k: asked[k] for k in plain} == plain
    assert len(asked["organizations"]) == 1


@pytest.mark.parametrize(
    ("acting", "role", "asked", "status"),
    [
        ("parent", "owner", "b", 200),
        ("parent", "owner", "a1", 200),
        ("parent", "member", "a", 404),
        ("a", "admin", "parent", 404),
        ("a", "admin", "b", 404),
    ],
)
async def test_one_organization_can_be_picked_within_reach(
    test_client, world, acting, role, asked, status
):
    r = await test_client.get(
        f"/api/people/page?organization={world.tenants[asked]}",
        headers=_headers(world, acting, role),
    )
    assert r.status_code == status, r.text
    if status == 200:
        assert [p["id"] for p in r.json()["people"]] == [world.ids["people"][asked]]


async def test_an_acting_admin_cannot_name_an_organization_outside_the_one_acted_in(
    test_client, world
):
    r = await test_client.get(
        f"/api/people/page?organization={world.tenants['b']}",
        headers=_headers(world, "a", "admin", home="parent"),
    )
    assert r.status_code == 404


@pytest.mark.parametrize("path", [*(path for path, _ in LISTS), "/api/affiliations/roles"])
@pytest.mark.parametrize("unknown_below", ["parent", "a"])
async def test_an_unreadable_hierarchy_is_an_error_and_never_a_shorter_list(
    test_client, world, monkeypatch, path, unknown_below
):
    from robothor.crm import dal

    whole = dal.list_tenants

    def broken(parent_id=None, active_only=True):
        if parent_id == world.tenants[unknown_below]:
            raise RuntimeError("connection pool exhausted")
        return whole(parent_id=parent_id, active_only=active_only)

    monkeypatch.setattr(dal, "list_tenants", broken)
    r = await test_client.get(
        f"{path}?includeBelow=true", headers=_headers(world, "parent", "admin")
    )
    assert r.status_code == 503
    assert "could not be read" in r.json()["error"]


async def test_a_service_token_keeps_its_one_tenant(test_client, world):
    from robothor.auth import tokens

    token = tokens.issue_service_token(
        "helm-user", world.tenants["parent"], agent_id="helm-user", scopes=["bridge:read"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    mine = world.ids["people"]["parent"]
    r = await test_client.get("/api/people/page?includeBelow=true", headers=headers)
    assert r.status_code == 200, r.text
    assert [p["id"] for p in r.json()["people"]] == [mine]
    assert (
        "organization" not in (await test_client.get(f"/api/people/{mine}", headers=headers)).json()
    )


async def test_every_other_organization_read_is_audited_under_it(test_client, world, monkeypatch):
    import routers._audit as audit

    rows = []
    monkeypatch.setattr(audit, "log_event", lambda event, **kw: rows.append((event, kw)))
    headers = _headers(world, "parent", "owner")
    await test_client.get("/api/people/page?includeBelow=true&search=secret", headers=headers)
    assert {kw["tenant_id"] for _, kw in rows} == {world.tenants[k] for k in ("a", "b", "a1")}
    event, first = rows[0]
    assert (event, first["status"]) == ("records.list", "ok")
    assert first["details"]["home_tenant_id"] == world.tenants["parent"]
    assert "secret" not in str(rows)
    rows.clear()
    await test_client.get(
        "/api/people/page?includeBelow=true", headers=_headers(world, "b", "owner")
    )
    assert rows == []


async def test_a_record_is_read_and_changed_only_in_its_own_organization(
    test_client, world, db_conn
):
    """The parent's own token cannot touch it; one acting there can."""
    path = f"/api/people/{world.ids['people']['a']}"
    at_parent = _headers(world, "parent", "owner")
    there = _headers(world, "a", "owner", home="parent")
    assert (await test_client.get(path, headers=at_parent)).status_code == 404
    refused = await test_client.patch(path, headers=at_parent, json={"city": "Springfield"})
    assert refused.status_code == 404
    assert (await test_client.delete(path, headers=at_parent)).status_code == 404

    seen = await test_client.get(path, headers=there)
    assert seen.json()["organization"]["name"] == "Acme A"
    changed = await test_client.patch(path, headers=there, json={"city": "Springfield"})
    assert changed.status_code == 200, changed.text
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT tenant_id, city FROM crm_people WHERE id = %s", (world.ids["people"]["a"],)
        )
        assert cur.fetchone() == (world.tenants["a"], "Springfield")


async def test_creating_at_the_parent_stays_at_the_parent(test_client, world, db_conn):
    r = await test_client.post(
        "/api/companies", headers=_headers(world, "parent", "owner"), json={"name": "New Clinic"}
    )
    assert r.status_code == 201, r.text
    with db_conn.cursor() as cur:
        cur.execute("SELECT tenant_id FROM crm_companies WHERE id = %s", (r.json()["id"],))
        assert cur.fetchone() == (world.tenants["parent"],)


async def test_a_page_too_deep_is_refused_in_words(test_client, world):
    r = await test_client.get(
        "/api/people/page?includeBelow=true&offset=10000",
        headers=_headers(world, "parent", "owner"),
    )
    assert r.status_code == 422
    assert "cannot be paged that far" in r.json()["error"]
