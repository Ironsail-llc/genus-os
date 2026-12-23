"""199: whose role reaches the tools that change how an agent behaves.

``read_agent_instructions``, ``update_agent_instructions`` and
``restore_agent_instructions`` are for an owner or admin in the chat. An
unattended run (``service``) and every other person (``user``, ``member``) are
denied them by role, before the tool's own check of who is asking
(``robothor/engine/operator_access.py``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "crm" / "migrations"
MIGRATION = "199_agent_instructions_tool_denies"

TOOLS = ("read_agent_instructions", "update_agent_instructions", "restore_agent_instructions")
DENIED = ("service", "user", "member")


def test_migration_file_exists_and_is_in_the_manifest():
    assert (MIGRATIONS_DIR / f"{MIGRATION}.sql").exists()
    manifest = (Path(__file__).resolve().parents[1] / "migrations" / "manifest.txt").read_text()
    assert f"crm/{MIGRATION}.sql" in manifest.splitlines()


def test_the_migration_denies_the_three_tools_to_everybody_else():
    sql = (MIGRATIONS_DIR / f"{MIGRATION}.sql").read_text()
    assert all(f"'{name}'" in sql for name in (*TOOLS, *DENIED))
    assert "'deny'" in sql
    assert "'__default__'" in sql


@pytest.fixture
def decision(scratch_db, monkeypatch):
    import contextlib

    import psycopg2

    from robothor.engine import permissions

    db, dsn = scratch_db(through=MIGRATION)

    @contextlib.contextmanager
    def connect(**_kw):
        conn = psycopg2.connect(dsn)
        try:
            yield conn
        finally:
            conn.close()

    monkeypatch.setattr("robothor.db.connection.get_connection", connect)
    permissions.invalidate_permission_cache()

    def _decide(role: str, tool: str) -> str | None:
        return permissions.check_tool_permission(role, "tenant-under-test", tool)

    _decide.db = db
    yield _decide
    permissions.invalidate_permission_cache()


@pytest.mark.integration
def test_only_an_owner_or_admin_gets_past_the_role_check(decision):
    allowed = {
        role
        for role in ("owner", "admin", *DENIED)
        if all(decision(role, tool) is None for tool in TOOLS)
    }
    denied = {role for role in DENIED if all(decision(role, tool) for tool in TOOLS)}
    assert allowed == {"owner", "admin"}
    assert denied == set(DENIED)


@pytest.mark.integration
def test_the_other_tools_of_those_roles_are_untouched(decision):
    assert decision("service", "list_agent_runs") is None
    assert decision("user", "list_agent_runs") is None


@pytest.mark.integration
def test_a_rule_an_operator_already_wrote_is_kept(decision):
    from robothor.engine import permissions

    with decision.db.cursor() as cur:
        cur.execute(
            "UPDATE role_permissions SET access = 'allow' WHERE tenant_id = '__default__' "
            "AND role = 'service' AND tool_pattern = %s",
            (TOOLS[0],),
        )
        cur.execute((MIGRATIONS_DIR / f"{MIGRATION}.sql").read_text())
    permissions.invalidate_permission_cache()
    assert decision("service", TOOLS[0]) is None
    assert decision("service", TOOLS[1]) is not None
