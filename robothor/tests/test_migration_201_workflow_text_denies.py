"""201: whose role reaches the tools that change a workflow's text.

``read_workflow``, ``edit_workflow`` and ``restore_workflow`` are for an owner or
admin in the chat, like the instruction tools of migration 199. Everybody else is
denied them by role, before the tool's own check of who is asking.
"""

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
MIGRATION = "201_workflow_text_tool_denies"
TOOLS = ("read_workflow", "edit_workflow", "restore_workflow")
DENIED = ("service", "user", "member")


def test_the_migration_is_in_the_manifest() -> None:
    assert (REPO / "crm" / "migrations" / f"{MIGRATION}.sql").exists()
    manifest = (REPO / "robothor" / "migrations" / "manifest.txt").read_text()
    assert f"crm/{MIGRATION}.sql" in manifest.splitlines()


@pytest.mark.integration
def test_only_an_owner_or_admin_gets_past_the_role_check(scratch_db, monkeypatch) -> None:
    import psycopg2

    from robothor.engine import permissions

    db, dsn = scratch_db(through=MIGRATION)

    @contextlib.contextmanager
    def connect(**_kw):
        with contextlib.closing(psycopg2.connect(dsn)) as conn:
            yield conn

    def denied(role: str) -> set[str]:
        permissions.invalidate_permission_cache()
        said = {t: permissions.check_tool_permission(role, "test-tenant", t) for t in TOOLS}
        return {tool for tool, why in said.items() if why is not None}

    monkeypatch.setattr("robothor.db.connection.get_connection", connect)
    try:
        for role in DENIED:
            assert denied(role) == set(TOOLS), role
        for role in ("owner", "admin"):
            assert denied(role) == set(), role
        # A rule somebody wrote by hand before is kept.
        with db.cursor() as cur:
            cur.execute(
                "UPDATE role_permissions SET access = 'allow' WHERE tenant_id = '__default__' "
                "AND role = 'member' AND tool_pattern = 'read_workflow'"
            )
            cur.execute((REPO / "crm" / "migrations" / f"{MIGRATION}.sql").read_text())
        assert denied("member") == {"edit_workflow", "restore_workflow"}
    finally:
        permissions.invalidate_permission_cache()
