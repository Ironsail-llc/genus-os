"""200: the events a paused workflow keeps, and who may pause one from a chat.

``workflow_waiting_events`` holds one row per workflow and source event, oldest
first by id, until the workflow is resumed. Tenant-keyed with forced row-level
security, like every sibling tenant table.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
MIGRATION = "200_workflow_pause"
SQL_FILE = REPO / "crm" / "migrations" / f"{MIGRATION}.sql"
MANIFEST = REPO / "robothor" / "migrations" / "manifest.txt"
TOOLS = ["pause_workflow", "resume_workflow", "reschedule_workflow"]


def test_the_migration_is_in_the_manifest() -> None:
    assert SQL_FILE.exists()
    entries = [line.strip() for line in MANIFEST.read_text().splitlines()]
    assert f"crm/{MIGRATION}.sql" in entries


def test_the_table_is_classified_for_workload_moves() -> None:
    from robothor.tenancy.move_workload import MOVED_TABLES, REFUSED_IF_PRESENT, UNTOUCHED_TABLES

    known = set(MOVED_TABLES) | set(UNTOUCHED_TABLES) | set(REFUSED_IF_PRESENT)
    assert "workflow_waiting_events" in known


@pytest.fixture
def migrated(scratch_db, monkeypatch) -> Any:
    """A database at this migration, which the engine's own functions connect to."""
    import psycopg2

    db, dsn = scratch_db(through=MIGRATION)

    @contextlib.contextmanager
    def connect(**_kw: Any) -> Any:
        conn = psycopg2.connect(dsn)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    monkeypatch.setattr("robothor.db.connection.get_connection", connect)
    return db


@pytest.mark.integration
def test_it_applies_twice_with_forced_row_level_security(migrated) -> None:
    with migrated.cursor() as cur:
        cur.execute(SQL_FILE.read_text())
        cur.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE oid = 'workflow_waiting_events'::regclass"
        )
        assert cur.fetchone() == (True, True)


@pytest.mark.integration
def test_events_are_kept_once_each_and_read_back_oldest_first(migrated) -> None:
    from robothor.engine import workflow_waiting
    from robothor.engine.workflow_waiting import Waiting

    def event(n: int, workflow: str = "order-flow") -> Waiting:
        fields = {"id": f"evt-{n}", "payload": '{"note": "caf\u00e9 \\u0000"}', "raw": "a\x00b"}
        return Waiting(workflow, f"example:{n}-0", fields, at=1_700_000_000.0 + n)

    workflow_waiting.keep("test-tenant", [event(0)])
    workflow_waiting.keep("test-tenant", [event(n) for n in range(1, 12)])
    workflow_waiting.keep("test-tenant", [event(3)])  # read off the stream a second time
    workflow_waiting.keep("test-tenant", [event(3, "another-flow")])
    workflow_waiting.keep("test-tenant-other", [event(3)])

    first = workflow_waiting.oldest("test-tenant", "order-flow", 10)
    assert [(w.source, w.fields, w.at) for w in first] == [
        (event(n).source, event(n).fields, event(n).at) for n in range(10)
    ]
    assert workflow_waiting.counts("test-tenant") == {
        "order-flow": (12, 1_700_000_000.0),
        "another-flow": (1, 1_700_000_003.0),
    }

    workflow_waiting.remove("test-tenant-other", [w.id for w in first])  # not its rows
    assert workflow_waiting.counts("test-tenant")["order-flow"][0] == 12
    workflow_waiting.remove("test-tenant", [w.id for w in first])
    rest = workflow_waiting.oldest("test-tenant", "order-flow", 10)
    assert [w.source for w in rest] == ["example:10-0", "example:11-0"]
    workflow_waiting.remove("test-tenant", [])
    assert workflow_waiting.counts("test-tenant-other") == {"order-flow": (1, 1_700_000_003.0)}


def _decision(role: str, tool: str) -> str | None:
    from robothor.engine import permissions

    permissions.invalidate_permission_cache()
    return permissions.check_tool_permission(role, "test-tenant", tool)


@pytest.mark.integration
@pytest.mark.parametrize("role", ["user", "member", "service"])
def test_only_an_owner_or_admin_may_change_a_workflow(migrated, role) -> None:
    assert [t for t in TOOLS if _decision(role, t) is None] == []


@pytest.mark.integration
@pytest.mark.parametrize("role", ["owner", "admin"])
def test_the_operator_may(migrated, role) -> None:
    assert [t for t in TOOLS if _decision(role, t) is not None] == []
