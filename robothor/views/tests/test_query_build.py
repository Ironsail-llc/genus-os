"""Filters, sort, search and paging become SQL only through the field list:
an identifier is never taken from the request, a value is always a parameter."""

from __future__ import annotations

import pytest

from robothor.rooms.access import Actor
from robothor.views.errors import InvalidView, ViewForbidden
from robothor.views.query import build, validate_params
from robothor.views.sources import SOURCES, get_source, source_for

USER = "11111111-1111-4111-8111-111111111111"
MEMBER = Actor(USER, "member", "acme")
VIEWER = Actor(USER, "viewer", "acme")
ADMIN = Actor(USER, "admin", "acme")
HOSTILE = "x'; DROP TABLE crm_people; --"


def test_every_filter_value_is_a_parameter():
    params = validate_params(
        "people",
        {
            "filters": [
                {"field": "name", "op": "eq", "value": HOSTILE},
                {"field": "email", "op": "contains", "value": HOSTILE},
                {"field": "city", "op": "in", "value": [HOSTILE, "Oslo"]},
            ],
            "search": HOSTILE,
        },
    )
    rows, count = build(MEMBER, "people", params)
    for statement in (rows, count):
        assert "DROP TABLE" not in statement.sql
        assert any("DROP TABLE" in str(v) for v in statement.values)
        assert "acme" in statement.values


@pytest.mark.parametrize(
    "params",
    [
        {"filters": [{"field": "tenant_id", "op": "eq", "value": "other"}]},
        {"filters": [{"field": "name) OR (1=1", "op": "eq", "value": "x"}]},
        {"filters": [{"field": "name", "op": "= '' OR 1=1 --", "value": "x"}]},
        {"filters": [{"field": "name", "op": "regex", "value": "x"}]},
        {"filters": [{"field": "name", "op": "eq", "value": {"$ne": 1}}]},
        {"filters": [{"field": "name", "op": "eq", "value": "a\x00b"}]},
        {"filters": [{"field": "name", "op": "eq", "value": "\ud800"}]},
        {"filters": [{"field": "name", "op": "eq", "value": "x", "raw": "1"}]},
        {"filters": [{"field": "name", "op": "gt", "value": "x"}]},
        {"filters": [{"field": "created_at", "op": "gt", "value": "yesterday; --"}]},
        {"filters": [{"field": "created_at", "op": "lte", "value": "9999-12-31"}]},
        {"filters": [{"field": "do_not_contact", "op": "eq", "value": "true"}]},
        {"filters": [{"field": "id", "op": "eq", "value": "not-an-id"}]},
        {"filters": [{"field": "name", "op": "in", "value": []}]},
        {"filters": [{"field": "name", "op": "in", "value": ["x"] * 201}]},
        {"filters": "name = 1"},
        {"sort": [{"field": "tenant_id", "dir": "asc"}]},
        {"sort": [{"field": "name", "dir": "asc; DROP"}]},
        {"limit": 10_000},
        {"limit": "50"},
        {"limit": True},
        {"offset": -1},
        {"search": 5},
        {"search": "x" * 300},
        {"group": {"field": "tenant_id"}},
        {"group": {"field": "city", "measure": "sum", "of": "email"}},
        {"group": {"field": "city", "measure": "pg_sleep"}},
        {"group": {"field": "city", "bucket": "day"}},
        [],
    ],
)
def test_anything_off_the_list_is_refused(params):
    with pytest.raises(InvalidView):
        validate_params("people", params)


def test_wildcards_in_a_search_are_literal():
    rows, _ = build(MEMBER, "people", validate_params("people", {"search": "100%_\\"}))
    assert "%100\\%\\_\\\\%" in rows.values


def test_the_order_is_total_and_nulls_are_last():
    rows, _ = build(
        MEMBER, "tasks", validate_params("tasks", {"sort": [{"field": "due_at", "dir": "desc"}]})
    )
    order = rows.sql.split("ORDER BY")[-1]
    assert "DESC NULLS LAST" in order
    assert '"id"' in order


def test_an_unknown_source_is_refused():
    with pytest.raises(InvalidView):
        get_source("user_accounts")


@pytest.mark.parametrize("name", ["runs", "agents"])
def test_system_sources_are_for_admins(name):
    for actor in (MEMBER, VIEWER, Actor(USER, "user", "acme"), Actor(USER, "auditor", "acme")):
        with pytest.raises(ViewForbidden):
            source_for(actor, name)
    assert source_for(ADMIN, name)


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_no_service_identity_reads_any_source(name):
    with pytest.raises(ViewForbidden):
        source_for(Actor(USER, "admin", "acme", is_service=True), name)
    with pytest.raises(ViewForbidden):
        source_for(Actor("engine", "service", "acme"), name)


def test_a_workspace_query_names_the_caller_unless_they_are_an_admin():
    member, _ = build(MEMBER, "workspaces", validate_params("workspaces", {}))
    admin, _ = build(ADMIN, "workspaces", validate_params("workspaces", {}))
    assert "room_members" in member.sql and USER in member.values
    assert "room_members" not in admin.sql


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_every_source_is_described_in_plain_words(name):
    source = SOURCES[name]
    assert source.fields["id"].hidden
    for field in source.fields.values():
        assert field.label and "_" not in field.label
    for column in source.default_columns:
        assert column in source.fields
    assert source.date_field in source.fields


def test_a_run_may_be_asked_for_by_every_status_and_start_the_engine_knows():
    from robothor.engine.models import RunStatus, TriggerType

    known = lambda source, key: {v for v, _ in SOURCES[source].fields[key].options}  # noqa: E731
    assert known("runs", "status") == known("agents", "last_status") == {s.value for s in RunStatus}
    assert known("runs", "trigger") == {t.value for t in TriggerType}
    with pytest.raises(InvalidView, match="failed"):
        validate_params("runs", {"filters": [{"field": "status", "op": "eq", "value": "broken"}]})
