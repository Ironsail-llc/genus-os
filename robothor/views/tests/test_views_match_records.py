"""A list saved from Records shows the rows Records showed: the same total and
the same people, for every filter, as the same role. On real Postgres.
"""

from __future__ import annotations

import uuid

import pytest

from robothor.crm.records import list_companies_page, list_people_page
from robothor.views.query import run_query

pytestmark = pytest.mark.integration


@pytest.fixture
def book(ours, firms, db_conn):
    """People linked in each way a person can be, some of them only just."""
    tenant = ours.tenant
    with db_conn.cursor() as cur:

        def add(table, **values):
            row_id = str(uuid.uuid4())
            values = {"id": row_id, "tenant_id": tenant, **values}
            cur.execute(
                f"INSERT INTO {table} ({', '.join(values)}) "
                f"VALUES ({', '.join(['%s'] * len(values))})",
                tuple(values.values()),
            )
            return row_id

        def link(person, company, role, active=True, tenant_id=tenant):
            cur.execute(
                "INSERT INTO crm_affiliations (tenant_id, person_id, company_id, role, is_active) "
                "VALUES (%s, %s, %s, %s, %s)",
                (tenant_id, person, company, role, active),
            )

        def activity(person, kind, days_ago, tenant_id=tenant):
            cur.execute(
                "INSERT INTO timeline_activity (tenant_id, person_id, occurred_at, activity_type, "
                "source_table, source_id, title) "
                "VALUES (%s, %s, now() - make_interval(days => %s), %s, 'message', %s, 't')",
                (tenant_id, person, days_ago, kind, uuid.uuid4().hex),
            )

        group = add("crm_companies", name="Example Group")
        studio = add("crm_companies", name="Studio 100%", parent_company_id=group)
        empty = add("crm_companies", name="Empty Rooms", domain_name="empty.example.com")
        closed = add("crm_companies", name="Closed Shop", deleted_at="2026-01-01")

        cara = add("crm_people", first_name="Cara", last_name="Creator", job_title="Editor")
        link(cara, studio, "creator")
        link(cara, ours.firm, "advisor")
        dan = add("crm_people", first_name="Dan", last_name="Both", company_id=studio)
        link(dan, ours.firm, "creator")
        eve = add("crm_people", first_name="Eve", last_name="Former", job_title="Creator")
        link(eve, studio, "creator", active=False)
        finn = add("crm_people", first_name="Finn", last_name="Closed", company_id=closed)
        link(finn, closed, "creator")
        gone = add("crm_people", first_name="Gone", last_name="Creator", deleted_at="2026-01-01")
        link(gone, empty, "creator")

        activity(cara, "email", 3)
        activity(dan, "email", 45)
        activity(dan, "agent_run", 1)
        activity(eve, "webchat_message", 2)
        activity(finn, "calendar_event", -5)
        activity(ours.alice, "sms", 20)
        link(firms.theirs.alice, firms.theirs.firm, "creator", tenant_id=firms.theirs.tenant)
        activity(firms.theirs.alice, "email", 1, tenant_id=firms.theirs.tenant)
    ours.studio, ours.empty, ours.group, ours.closed = studio, empty, group, closed
    return ours


def _is(field, value, op="eq"):
    return {"field": field, "op": op, "value": value}


def _since(days):
    return _is("last_activity_at", f"now-{days}d", "gte")


PEOPLE = {
    "none": ({}, []),
    "role": ({"role": "creator"}, [_is("role", "creator")]),
    "role in capitals": ({"role": "Creator"}, [_is("role", "Creator")]),
    "role nobody has": ({"role": "pilot"}, [_is("role", "pilot")]),
    "company, by link and by row": ({"company_id": "firm"}, [_is("company_id", "firm")]),
    "another company": ({"company_id": "studio"}, [_is("company_id", "studio")]),
    "a company nobody is linked to": ({"company_id": "empty"}, [_is("company_id", "empty")]),
    "role at that company": (
        {"role": "creator", "company_id": "firm"},
        [_is("role", "creator"), _is("company_id", "firm")],
    ),
    "role at that company, the other way round": (
        {"role": "creator", "company_id": "studio"},
        [_is("company_id", "studio"), _is("role", "creator")],
    ),
    "no company": ({"unaffiliated": True}, [_is("company_id", True, "is_null")]),
    "active in 7 days": ({"active_within_days": 7}, [_since(7)]),
    "active in 30 days": ({"active_within_days": 30}, [_since(30)]),
    "active in 90 days": ({"active_within_days": 90}, [_since(90)]),
    "all together": (
        {"role": "creator", "company_id": "studio", "active_within_days": 30, "search": "cara"},
        [_is("role", "creator"), _is("company_id", "studio"), _since(30)],
    ),
}
SEARCHES = (
    "cara", "creator cara", "editor", "studio", "clinic creator", "100%", "%", "closed",
    "alice oslo", "example.com", "north", "a b c d e f g h nothing",
)  # fmt: skip


def _ids(view):
    return {row["ref"]["id"] for row in view["rows"]}


@pytest.mark.parametrize("role", ["member", "viewer", "admin"])
@pytest.mark.parametrize("case", sorted(PEOPLE))
def test_people(book, case, role):
    asked, filters = PEOPLE[case]
    asked = {k: getattr(book, v) if k == "company_id" else v for k, v in asked.items()}
    filters = [
        {**f, "value": getattr(book, f["value"])}
        if f["field"] == "company_id" and f["op"] == "eq"
        else f
        for f in filters
    ]
    records = list_people_page(**asked, contact_only=role != "admin", tenant_id=book.tenant)
    view = run_query(
        book.actor(role), "people", {"filters": filters, "search": asked.get("search", "")}
    )
    assert view["total"] == records["total"]
    assert _ids(view) == {p["id"] for p in records["people"]}


def test_the_filters_do_tell_people_apart(book):
    """The cases above would also agree if both sides found everyone, or no one."""

    def found(role, *filters):
        rows = run_query(book.actor(role), "people", {"filters": list(filters)})["rows"]
        return sorted(r["cells"]["first_name"] for r in rows)

    creator = _is("role", "creator")
    assert found("member", creator) == ["Cara", "Dan"]
    assert found("member", creator, _is("company_id", book.firm)) == ["Dan"]
    assert found("member", _is("company_id", book.firm)) == ["Alice", "Cara", "Dan"]
    assert found("member", _is("company_id", True, "is_null")) == ["Bob", "Eve", "Finn"]
    assert found("member", _is("company_id", False, "is_null")) == ["Alice", "Cara", "Dan"]
    assert found("member", _is("role", "creator", "neq")) == ["Alice", "Bob", "Eve", "Finn"]
    assert found("member", _is("company", "clinic", "contains")) == ["Alice", "Cara", "Dan"]
    # An assistant chat is no contact, and a member is not told of it.
    assert found("member", _since(7)) == ["Cara"]
    assert found("admin", _since(7)) == ["Cara", "Eve"]


def test_a_member_is_not_shown_when_an_assistant_chat_took_place(book):
    eve = {"search": "eve former"}
    seen = lambda role: run_query(book.actor(role), "people", eve)["rows"][0]["cells"]  # noqa: E731
    assert seen("member")["last_activity_at"] is None
    assert seen("admin")["last_activity_at"] is not None


@pytest.mark.parametrize("search", SEARCHES)
def test_searches(book, search):
    who = book.actor("member")
    people = list_people_page(search, contact_only=True, tenant_id=book.tenant)
    view = run_query(who, "people", {"search": search})
    assert (view["total"], _ids(view)) == (people["total"], {p["id"] for p in people["people"]})
    firms = list_companies_page(search, tenant_id=book.tenant)
    view = run_query(who, "companies", {"search": search})
    assert (view["total"], _ids(view)) == (firms["total"], {c["id"] for c in firms["companies"]})


def test_a_company_is_found_by_its_parent(book):
    view = run_query(book.actor("member"), "companies", {"search": "example group"})
    assert _ids(view) == {book.group, book.studio}


def test_companies_without_people(book):
    records = list_companies_page(without_people=True, tenant_id=book.tenant)
    view = run_query(book.actor("member"), "companies", {"filters": [_is("people", 0)]})
    assert view["total"] == records["total"] == 2
    assert _ids(view) == {c["id"] for c in records["companies"]} == {book.empty, book.group}
    everyone = list_companies_page(tenant_id=book.tenant)["companies"]
    counted = run_query(book.actor("member"), "companies", {})["rows"]
    assert {r["ref"]["id"]: r["cells"]["people"] for r in counted} == {
        c["id"]: c["peopleCount"] for c in everyone
    }


@pytest.mark.parametrize("direction", ["asc", "desc"])
@pytest.mark.parametrize(
    ("source", "sort", "field"),
    [
        ("people", "name", "name"),
        ("people", "company", "company"),
        ("people", "lastActivity", "last_activity_at"),
        ("people", "created", "created_at"),
        ("companies", "name", "name"),
        ("companies", "people", "people"),
    ],
)
def test_the_order_is_the_same(book, source, sort, field, direction):
    page = (list_people_page if source == "people" else list_companies_page)(
        sort=sort,
        direction=direction,
        tenant_id=book.tenant,
        **({"contact_only": True} if source == "people" else {}),
    )
    view = run_query(book.actor("member"), source, {"sort": [{"field": field, "dir": direction}]})
    assert [r["ref"]["id"] for r in view["rows"]] == [r["id"] for r in page[source]]


def test_roles_can_be_counted(book):
    view = run_query(book.actor("member"), "people", {"group": {"field": "role"}})
    counts = {r["cells"]["role"]: r["cells"]["value"] for r in view["rows"]}
    assert counts == {"advisor, creator": 1, "creator": 1, None: 4}
