"""217: what was done as a person, one row an action."""

from __future__ import annotations

from pathlib import Path

import pytest

from robothor.tenancy.move_workload import UNTOUCHED_TABLES

REPO = Path(__file__).resolve().parents[3]
MIGRATION = "217_assistant_actions"


def test_it_is_in_the_manifest_and_stays_when_a_workload_moves() -> None:
    manifest = (REPO / "robothor" / "migrations" / "manifest.txt").read_text().split()
    assert f"crm/{MIGRATION}.sql" in manifest
    assert "person" in UNTOUCHED_TABLES["assistant_actions"]


@pytest.mark.integration
def test_it_runs_twice_keeps_companies_apart_and_lets_members_ask(scratch_db) -> None:
    conn, _ = scratch_db(through=MIGRATION)
    with conn.cursor() as cur:
        cur.execute((REPO / "crm" / "migrations" / f"{MIGRATION}.sql").read_text())
        cur.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE relname = 'assistant_actions'"
        )
        assert cur.fetchone() == (True, True)
        cur.execute(
            "SELECT access FROM role_permissions WHERE tenant_id = '__default__' "
            "AND role = 'member' AND tool_pattern = 'use_my_app'"
        )
        assert cur.fetchall() == [("allow",)]
