"""214: the private chat tables, and run records that hold no private text."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import psycopg2
import pytest

from robothor.tenancy.move_workload import UNTOUCHED_TABLES

REPO = Path(__file__).resolve().parents[3]
MIGRATION = "214_assistant_chats"
SQL = REPO / "crm" / "migrations" / f"{MIGRATION}.sql"
TABLES = ("assistant_projects", "assistant_chats", "assistant_prompts", "assistant_preferences")
SECRET = "the private words"
TENANT = "test-tenant"


def test_the_migration_is_in_the_manifest() -> None:
    manifest = (REPO / "robothor" / "migrations" / "manifest.txt").read_text().split()
    assert f"crm/{MIGRATION}.sql" in manifest


@pytest.mark.parametrize("table", TABLES)
def test_a_workload_move_leaves_a_persons_chats_behind(table: str) -> None:
    assert "person" in UNTOUCHED_TABLES[table]


@pytest.fixture
def db(scratch_db):
    conn, _ = scratch_db(through=MIGRATION)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Test')", (TENANT,))
        yield cur


def _run(cur, detail: str | None, parent: str | None = None) -> str:
    run_id = str(uuid.uuid4())
    cur.execute(
        "INSERT INTO agent_runs (id, tenant_id, agent_id, trigger_type, trigger_detail, status, "
        "parent_run_id, task_text) VALUES (%s, %s, 'helper', 'webchat', %s, 'running', %s, %s)",
        (run_id, TENANT, detail, parent, SECRET),
    )
    return run_id


def _fill(cur, run_id: str) -> str:
    """Every row a run leaves behind, each with the words in it. Returns them as stored."""
    words = json.dumps({"q": SECRET})
    cur.execute(
        "UPDATE agent_runs SET output_text = %s, error_message = %s, error_traceback = %s, "
        "outcome_notes = %s, verification = %s WHERE id = %s",
        (SECRET, f"ValueError: {SECRET}", SECRET, SECRET, words, run_id),
    )
    cur.execute(
        "INSERT INTO agent_run_steps (run_id, step_number, step_type, tool_name, tool_input, "
        "tool_output, error_message) VALUES (%s, 1, 'tool_call', 'search_records', %s, %s, %s)",
        (run_id, words, words, SECRET),
    )
    cur.execute(
        "INSERT INTO agent_run_checkpoints (run_id, step_number, messages) VALUES (%s, 1, %s)",
        (run_id, words),
    )
    cur.execute(
        "INSERT INTO agent_run_evidence (run_id, kind, reference, detail) "
        "VALUES (%s, 'command', %s, %s)",
        (run_id, SECRET, SECRET),
    )
    cur.execute(
        "INSERT INTO agent_tool_events (run_id, tool_name, duration_ms, success, error_message) "
        "VALUES (%s, 'search_records', 1, false, %s)",
        (run_id, SECRET),
    )
    cur.execute(
        "INSERT INTO agent_guardrail_events (run_id, step_number, guardrail_name, action, reason) "
        "VALUES (%s, 1, 'example', 'allowed', %s)",
        (run_id, SECRET),
    )
    cur.execute(
        "INSERT INTO run_interventions (tenant_id, run_id, agent_id, kind, detail) "
        "VALUES (%s, %s, 'helper', 'steer', %s)",
        (TENANT, run_id, SECRET),
    )
    kept = []
    for table, key in (
        ("agent_runs", "id"),
        ("agent_run_steps", "run_id"),
        ("agent_run_checkpoints", "run_id"),
        ("agent_run_evidence", "run_id"),
        ("agent_tool_events", "run_id"),
        ("agent_guardrail_events", "run_id"),
        ("run_interventions", "run_id"),
    ):
        cur.execute(f"SELECT to_jsonb(t)::text FROM {table} t WHERE {key} = %s", (run_id,))
        kept += [row[0] for row in cur.fetchall()]
    return "\n".join(kept)


@pytest.mark.integration
def test_it_applies_twice_and_every_table_has_tenant_security(db) -> None:
    db.execute(SQL.read_text())
    db.execute(
        "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
        "WHERE relname = ANY(%s) ORDER BY 1",
        (list(TABLES),),
    )
    assert db.fetchall() == [(t, True, True) for t in sorted(TABLES)]


@pytest.mark.integration
def test_a_chat_cannot_sit_in_another_persons_project(db) -> None:
    alice, bob, project = (str(uuid.uuid4()) for _ in range(3))
    db.execute(
        "INSERT INTO assistant_projects (tenant_id, id, user_id, name) VALUES (%s, %s, %s, 'P')",
        (TENANT, project, alice),
    )
    put = "INSERT INTO assistant_chats (tenant_id, user_id, project_id) VALUES (%s, %s, %s)"
    db.execute(put, (TENANT, alice, project))
    with pytest.raises(psycopg2.errors.ForeignKeyViolation):
        db.execute(put, (TENANT, bob, project))


@pytest.mark.integration
def test_a_private_run_and_its_children_store_no_words(db) -> None:
    run = _run(db, f"webchat:agent:assistant:chat:{uuid.uuid4()}")
    kept = _fill(db, run)
    assert SECRET not in kept
    assert "search_records" in kept, "which tool ran, and how long, stays"
    assert "ValueError (private chat" in kept, "the kind of failure stays"

    child = _run(db, "spawned", parent=run)
    assert SECRET not in _fill(db, child)
    db.execute("SELECT bool_and(private) FROM agent_runs WHERE id IN (%s, %s)", (run, child))
    assert db.fetchone() == (True,)


@pytest.mark.integration
@pytest.mark.parametrize(
    "detail", [None, "webchat:agent:helper:primary", "webchat:agent:assistant:user:x"]
)
def test_an_ordinary_run_keeps_everything(db, detail) -> None:
    run = _run(db, detail)
    assert _fill(db, run).count(SECRET) >= 13
    db.execute("SELECT private FROM agent_runs WHERE id = %s", (run,))
    assert db.fetchone() == (False,)
