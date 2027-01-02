"""218: the files of private chats, bytes included, and the tool a member needs."""

from __future__ import annotations

from pathlib import Path

import pytest

from robothor.tenancy.move_workload import UNTOUCHED_TABLES

REPO = Path(__file__).resolve().parents[3]
MIGRATION = "218_assistant_files"
SQL = REPO / "crm" / "migrations" / f"{MIGRATION}.sql"


def test_the_migration_is_in_the_manifest() -> None:
    manifest = (REPO / "robothor" / "migrations" / "manifest.txt").read_text().split()
    assert f"crm/{MIGRATION}.sql" in manifest


def test_a_workload_move_leaves_a_persons_files_behind() -> None:
    assert "person" in UNTOUCHED_TABLES["assistant_files"]


@pytest.mark.integration
def test_the_table_is_forced_to_one_tenant_and_the_file_can_run_twice(scratch_db) -> None:
    conn, _ = scratch_db(through=MIGRATION)
    with conn.cursor() as cur:
        cur.execute(SQL.read_text())
        cur.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE relname = 'assistant_files'"
        )
        assert cur.fetchone() == (True, True)
        cur.execute("SELECT count(*) FROM pg_policies WHERE tablename = 'assistant_files'")
        assert cur.fetchone() == (1,)
        cur.execute(
            "SELECT role, access FROM role_permissions "
            "WHERE tenant_id = '__default__' AND tool_pattern = 'create_chat_document'"
        )
        assert cur.fetchall() == [("member", "allow")]
