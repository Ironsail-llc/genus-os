"""CRM tools accept a unique short id; a garbled long id is refused, never replaced.

A model keeps the first 8 characters of a record id and drops or invents the
rest. Against the migrated test database (``ROBOTHOR_TEST_DB_DSN``), through
the real dispatch, effect journal and handlers:

- a prefix of 8 or more hex characters that matches exactly one live record of
  the tool's type in the tenant resolves to it, and the result names the full
  id used;
- several matches, or none, are refused with at most 5 candidates from the
  same tenant;
- a full-length id that does not exist, but whose first 8 characters match one
  record, is refused naming that record: nothing is written and nothing is
  fenced;
- delete and merge tools keep demanding the full id;
- a short and a full id for the same record are the same action to the
  effect journal.
"""

from __future__ import annotations

import os
from uuid import uuid4

import psycopg2
import pytest

from robothor.engine.runtime import ExecutionContext, effects
from robothor.engine.runtime.current import active_context
from robothor.engine.tools import dispatch

pytestmark = pytest.mark.integration


@pytest.fixture
def dsn(monkeypatch):
    value = os.environ.get("ROBOTHOR_TEST_DB_DSN", "")
    if not value:
        pytest.skip("requires the migrated test database (ROBOTHOR_TEST_DB_DSN)")
    from robothor.db.connection import get_connection

    monkeypatch.setattr(effects, "get_connection", get_connection)
    return value


def _tenant(dsn: str) -> str:
    name = "short-" + uuid4().hex
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants(id,display_name) VALUES (%s,%s)", (name, name))
    return name


@pytest.fixture
def tenant(dsn):
    return _tenant(dsn)


def _id(prefix: str) -> str:
    """A uuid that starts with ``prefix`` (8 hex) and is otherwise random."""
    rest = uuid4().hex[8:]
    raw = prefix + rest
    return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:32]}"


def _random_prefix() -> str:
    return uuid4().hex[:8]


def _insert(dsn: str, table: str, tenant: str, identifier: str, label: str, *, deleted=False):
    column = {
        "crm_tasks": "title",
        "crm_notes": "title",
        "crm_companies": "name",
        "crm_people": "first_name",
    }[table]
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(
            f"INSERT INTO {table}(id,tenant_id,{column},deleted_at) "  # noqa: S608
            "VALUES (%s,%s,%s,CASE WHEN %s THEN now() END)",
            (identifier, tenant, label, deleted),
        )


async def _call(tenant: str, tool: str, args: dict, *, request: str | None = None):
    ctx = ExecutionContext(tenant, "service:main", request or str(uuid4()))
    token = active_context.set(ctx)
    try:
        return await dispatch._execute_tool(
            tool,
            args,
            agent_id="main",
            run_id=str(uuid4()),
            tenant_id=tenant,
            user_id=ctx.principal_id,
            user_role="service",
        )
    finally:
        active_context.reset(token)


def _rows(dsn: str, sql: str, *params):
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


# ─── A unique prefix resolves ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("tool", "table"),
    [
        ("get_task", "crm_tasks"),
        ("get_note", "crm_notes"),
        ("get_person", "crm_people"),
        ("get_company", "crm_companies"),
    ],
)
async def test_a_unique_eight_character_prefix_names_the_record(dsn, tenant, tool, table):
    full = _id(_random_prefix())
    _insert(dsn, table, tenant, full, "Synthetic record")
    result = await _call(tenant, tool, {"id": full[:8]})
    assert not result.get("error"), result
    assert str(result.get("id")) == full
    assert result["resolved_ids"] == {"id": {"given": full[:8], "used": full}}


async def test_a_longer_prefix_with_its_dash_resolves(dsn, tenant):
    full = _id(_random_prefix())
    _insert(dsn, "crm_tasks", tenant, full, "Synthetic task")
    result = await _call(tenant, "get_task", {"id": full[:13]})
    assert str(result.get("id")) == full, result


async def test_a_full_id_that_exists_behaves_as_before(dsn, tenant):
    full = _id(_random_prefix())
    _insert(dsn, "crm_tasks", tenant, full, "Synthetic task")
    result = await _call(tenant, "get_task", {"id": full})
    assert str(result.get("id")) == full
    assert "resolved_ids" not in result


async def test_a_prefix_resolves_for_a_write_and_its_reference_arguments(dsn, tenant):
    task = _id(_random_prefix())
    parent = _id(_random_prefix())
    _insert(dsn, "crm_tasks", tenant, task, "Synthetic task")
    _insert(dsn, "crm_tasks", tenant, parent, "Synthetic parent")
    updated = await _call(tenant, "update_task", {"id": task[:8], "title": "Renamed"})
    assert not updated.get("error"), updated
    assert _rows(dsn, "SELECT title FROM crm_tasks WHERE id=%s", task) == [("Renamed",)]
    child = await _call(tenant, "create_task", {"title": "Child", "parentTaskId": parent[:8]})
    assert not child.get("error"), child
    assert _rows(dsn, "SELECT parent_task_id::text FROM crm_tasks WHERE id=%s", child["id"]) == [
        (parent,)
    ]


async def test_a_deleted_record_is_not_a_match(dsn, tenant):
    prefix = _random_prefix()
    live, gone = _id(prefix), _id(prefix)
    _insert(dsn, "crm_tasks", tenant, live, "Live task")
    _insert(dsn, "crm_tasks", tenant, gone, "Deleted task", deleted=True)
    result = await _call(tenant, "get_task", {"id": prefix})
    assert str(result.get("id")) == live, result


# ─── Several or none: refused ─────────────────────────────────────────


async def test_a_prefix_matching_two_records_is_refused_listing_both(dsn, tenant):
    prefix = _random_prefix()
    first, second = _id(prefix), _id(prefix)
    _insert(dsn, "crm_tasks", tenant, first, "First task")
    _insert(dsn, "crm_tasks", tenant, second, "Second task")
    result = await _call(tenant, "get_task", {"id": prefix})
    assert result["error"] and result["applied"] is False and result["outcome_unknown"] is False
    candidates = {c["id"]: c for c in result["candidates"]}
    assert set(candidates) == {first, second}
    assert {c["title"] for c in candidates.values()} == {"First task", "Second task"}
    for full, candidate in candidates.items():
        short = candidate["short_id"]
        assert full.replace("-", "").startswith(short.replace("-", ""))
        assert len(short.replace("-", "")) > 8  # distinguishes the two


async def test_more_than_five_matches_lists_five(dsn, tenant):
    prefix = _random_prefix()
    for index in range(7):
        _insert(dsn, "crm_tasks", tenant, _id(prefix), f"Task {index}")
    result = await _call(tenant, "get_task", {"id": prefix})
    assert result["error"] and len(result["candidates"]) == 5


async def test_a_prefix_matching_nothing_is_refused(dsn, tenant):
    result = await _call(tenant, "get_task", {"id": _random_prefix()})
    assert result["error"] and result["candidates"] == []
    assert result["applied"] is False


async def test_a_prefix_shorter_than_eight_is_not_an_id(dsn, tenant):
    full = _id(_random_prefix())
    _insert(dsn, "crm_tasks", tenant, full, "Synthetic task")
    result = await _call(tenant, "get_task", {"id": full[:7]})
    assert "not a valid id" in result["error"]


async def test_another_tenants_records_are_never_matched_or_listed(dsn, tenant):
    other = _tenant(dsn)
    prefix = _random_prefix()
    theirs, ours = _id(prefix), _id(prefix)
    _insert(dsn, "crm_tasks", other, theirs, "Their task")
    _insert(dsn, "crm_tasks", tenant, ours, "Our task")
    result = await _call(tenant, "get_task", {"id": prefix})
    assert str(result.get("id")) == ours, result

    only_theirs = _random_prefix()
    _insert(dsn, "crm_tasks", other, _id(only_theirs), "Their only task")
    refused = await _call(tenant, "get_task", {"id": only_theirs})
    assert refused["error"] and refused["candidates"] == []
    assert "Their" not in str(refused)


# ─── A full id with a made-up tail ────────────────────────────────────


async def test_a_full_id_with_a_made_up_tail_is_refused_naming_the_record(dsn, tenant):
    real = _id(_random_prefix())
    _insert(dsn, "crm_tasks", tenant, real, "Real task")
    garbled = _id(real[:8])
    result = await _call(tenant, "get_task", {"id": garbled})
    assert result["error"] and real in str(result)
    assert result["candidates"] == [{"id": real, "short_id": real[:8], "title": "Real task"}]


async def test_a_write_with_a_made_up_tail_writes_nothing_and_fences_nothing(dsn, tenant):
    real = _id(_random_prefix())
    _insert(dsn, "crm_tasks", tenant, real, "Real task")
    garbled = _id(real[:8])
    refused = await _call(tenant, "update_task", {"id": garbled, "title": "Changed"})
    assert refused["error"] and real in str(refused)
    assert refused["applied"] is False and refused["outcome_unknown"] is False
    assert _rows(dsn, "SELECT title FROM crm_tasks WHERE id=%s", real) == [("Real task",)]
    assert _rows(
        dsn,
        "SELECT state FROM agent_runtime_effects WHERE tenant_id=%s AND tool_name='update_task'",
        tenant,
    ) == [("not_applied",)]
    again = await _call(tenant, "update_task", {"id": real, "title": "Changed"})
    assert not again.get("error"), again


async def test_a_made_up_parent_is_refused_naming_the_record(dsn, tenant):
    parent = _id(_random_prefix())
    _insert(dsn, "crm_tasks", tenant, parent, "Real parent")
    refused = await _call(
        tenant, "create_task", {"title": "Child", "parentTaskId": _id(parent[:8])}
    )
    assert refused["error"] and parent in str(refused)
    assert refused["applied"] is False and refused["outcome_unknown"] is False
    assert _rows(dsn, "SELECT count(*) FROM crm_tasks WHERE tenant_id=%s", tenant) == [(1,)]


# ─── Delete and merge keep demanding the full id ──────────────────────


async def test_delete_never_takes_a_short_id(dsn, tenant):
    full = _id(_random_prefix())
    _insert(dsn, "crm_tasks", tenant, full, "Keep me")
    result = await _call(tenant, "delete_task", {"id": full[:8]})
    assert result["error"]
    assert _rows(dsn, "SELECT deleted_at FROM crm_tasks WHERE id=%s", full) == [(None,)]


async def test_merge_never_takes_a_short_id(dsn, tenant):
    keeper, loser = _id(_random_prefix()), _id(_random_prefix())
    _insert(dsn, "crm_people", tenant, keeper, "Alice")
    _insert(dsn, "crm_people", tenant, loser, "Bob")
    result = await _call(tenant, "merge_people", {"keeperId": keeper[:8], "loserId": loser[:8]})
    assert result["error"]
    assert _rows(dsn, "SELECT deleted_at FROM crm_people WHERE id=%s", loser) == [(None,)]


# ─── One action, however it is named ──────────────────────────────────


async def test_a_short_and_a_full_id_are_the_same_action(dsn, tenant):
    full = _id(_random_prefix())
    _insert(dsn, "crm_tasks", tenant, full, "Synthetic task")
    request = str(uuid4())
    await _call(tenant, "update_task", {"id": full[:8], "title": "Renamed"}, request=request)
    (fingerprint,) = _rows(
        dsn,
        "SELECT fingerprint FROM agent_runtime_effects WHERE tenant_id=%s AND tool_name='update_task'",
        tenant,
    )[0]
    assert fingerprint == effects.fingerprint("update_task", {"id": full, "title": "Renamed"})
