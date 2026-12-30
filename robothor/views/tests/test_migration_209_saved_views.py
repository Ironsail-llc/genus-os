"""209: the saved views table and its role seed apply twice without change."""

from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
MIGRATION = "209_saved_views"
SQL = REPO / "crm" / "migrations" / f"{MIGRATION}.sql"


def test_the_migration_is_in_the_manifest() -> None:
    manifest = (REPO / "robothor" / "migrations" / "manifest.txt").read_text().split()
    assert f"crm/{MIGRATION}.sql" in manifest


@pytest.mark.integration
def test_it_applies_twice(scratch_db) -> None:
    db, _ = scratch_db(through=MIGRATION)
    with db.cursor() as cur:
        cur.execute(SQL.read_text())
        cur.execute(
            "SELECT role, tool_pattern, access FROM role_permissions "
            "WHERE tenant_id = '__default__' AND tool_pattern LIKE 'view\\_%' ORDER BY 1, 2"
        )
        assert cur.fetchall() == [
            ("member", "view_list", "allow"),
            ("member", "view_read", "allow"),
            ("member", "view_save", "allow"),
            ("member", "view_show", "allow"),
            ("member", "view_update", "allow"),
            ("viewer", "view_list", "allow"),
            ("viewer", "view_read", "allow"),
            ("viewer", "view_show", "allow"),
            ("viewer", "view_update", "allow"),
        ]
        # A pattern would also have opened the older ``view_image`` to a member.
        cur.execute(
            "SELECT tool_pattern FROM role_permissions "
            "WHERE tenant_id = '__default__' AND role = 'member' AND access = 'allow'"
        )
        assert not [p for (p,) in cur.fetchall() if fnmatch("view_image", p)]
