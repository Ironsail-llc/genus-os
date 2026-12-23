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
BEFORE = "199_agent_instructions_tool_denies"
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
def migrate(scratch_db, monkeypatch) -> Any:
    """``migrate(name)``: a database that has taken the migrations up to ``name``,
    which the engine's own functions connect to."""
    import psycopg2

    def through(migration: str) -> Any:
        db, dsn = scratch_db(through=migration)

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

    return through


@pytest.fixture
def migrated(migrate) -> Any:
    return migrate(MIGRATION)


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


@pytest.mark.integration
async def test_an_engine_may_run_on_a_database_that_has_not_taken_it(migrate, tmp_path) -> None:
    """It starts before the migration, or the database went back to an older copy."""
    from robothor.engine import workflow_control
    from robothor.engine.config import EngineConfig
    from robothor.engine.manifest_store import ManifestError
    from robothor.engine.tests.test_workflow_burst_drain import _definition, _expected, virtual_time
    from robothor.engine.tests.test_workflow_pause import ALICE, WF, Instance

    migrate(BEFORE)
    config = EngineConfig(
        workspace=tmp_path, manifest_dir=tmp_path / "docs" / "agents", tenant_id="test-tenant"
    )
    with virtual_time() as vt:
        b = Instance(config, vt, _definition())
        await b.publish(1)
        await vt.run_until()
        assert b.handled() == _expected(1)
        with pytest.raises(ManifestError, match="not paused"):
            await workflow_control.pause(b.engine, WF, ALICE)
        [listed] = await workflow_control.overview(b.engine)
        assert (listed["paused"], listed["waiting"]) == (None, None)

        await b.pause()  # as an admin did before the database went back
        await b.publish(2, start=1)
        await vt.settle()
        assert len(b.redis.acked) == 3, "safe in Redis"
        migrate(MIGRATION)
        await b.publish(1, start=3)
        await vt.settle()
        await b.resume()
        await vt.run_until()
        assert b.handled() == _expected(4)
