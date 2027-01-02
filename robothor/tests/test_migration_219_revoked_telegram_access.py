"""219: a Telegram pairing revoked before revoking ended access now ends it.

Revoking used to leave the ``tenant_users`` row the bot reads active, and a
binding already revoked cannot be revoked again.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
MIGRATION = "219_revoked_telegram_access"
SQL = REPO / "crm" / "migrations" / f"{MIGRATION}.sql"
BEFORE, REVOKED, AFTER = "2026-01-01", "2026-02-01", "2026-03-01"


def test_the_migration_is_in_the_manifest() -> None:
    manifest = (REPO / "robothor" / "migrations" / "manifest.txt").read_text().split()
    assert f"crm/{MIGRATION}.sql" in manifest


@pytest.fixture
def db(scratch_db: Any) -> Any:
    conn, _ = scratch_db(through=MIGRATION)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO crm_tenants (id, display_name) VALUES ('acme-a', 'A'), ('acme-b', 'B')"
        )
    return conn


def user(db: Any, native: str, who: str, tenant: str = "acme-a", added: str = BEFORE) -> None:
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_users (telegram_user_id, user_id, display_name, tenant_id, "
            "created_at) VALUES (%s, %s, 'Alice', %s, %s)",
            (native, who, tenant, added),
        )


def pairing(
    db: Any,
    native: str,
    who: str,
    tenant: str = "acme-a",
    revoked: str | None = REVOKED,
    channel: str = "telegram",
) -> None:
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO user_channel_identities (tenant_id, user_id, channel, native_id, "
            "paired_by, revoked_at) VALUES (%s, %s, %s, %s, 'cli:test', %s)",
            (tenant, who, channel, native, revoked),
        )


def rows(db: Any) -> dict[str, tuple[bool, Any]]:
    with db.cursor() as cur:
        cur.execute("SELECT user_id, is_active, updated_at FROM tenant_users")
        return {who: (active, updated) for who, active, updated in cur.fetchall()}


def active(db: Any) -> set[str]:
    return {who for who, (is_active, _) in rows(db).items() if is_active}


def apply(db: Any) -> None:
    with db.cursor() as cur:
        cur.execute(SQL.read_text())


@pytest.mark.integration
def test_only_access_that_was_revoked_ends(db: Any) -> None:
    user(db, "1", "revoked")
    pairing(db, "1", "revoked")
    user(db, "2", "paired-again")
    pairing(db, "2", "paired-again")
    pairing(db, "2", "paired-again", revoked=None)
    user(db, "3", "given-to-somebody-else")
    pairing(db, "3", "the-one-before")
    user(db, "4", "never-paired")
    user(db, "5", "revoked-on-slack")
    pairing(db, "5", "revoked-on-slack", channel="slack")
    user(db, "6", "revoked-in-another-company")
    pairing(db, "6", "revoked-in-another-company", tenant="acme-b")
    user(db, "7", "added-again-afterwards", added=AFTER)
    pairing(db, "7", "added-again-afterwards")
    before = active(db)
    apply(db)
    assert before - active(db) == {"revoked"}


@pytest.mark.integration
def test_it_applies_twice(db: Any) -> None:
    user(db, "1", "revoked")
    pairing(db, "1", "revoked")
    apply(db)
    once = rows(db)
    assert active(db) == set()
    apply(db)
    assert rows(db) == once


@pytest.mark.integration
def test_every_company_is_reached_from_a_connection_bound_to_one(db: Any) -> None:
    """With row-level security enforcing, ``migrate`` runs bound to one company."""
    for tenant, native in (("acme-a", "1"), ("acme-b", "2")):
        user(db, native, f"revoked-{tenant}", tenant)
        pairing(db, native, f"revoked-{tenant}", tenant)
    with db.cursor() as cur:
        cur.execute("SET ROLE robothor_app")
        cur.execute("SELECT set_config('app.tenant_id', 'acme-a', false)")
        cur.execute("SELECT count(*) FROM tenant_users")
        assert cur.fetchone() == (1,), "row-level security is not in force here"
    apply(db)
    with db.cursor() as cur:
        cur.execute("SELECT current_setting('app.tenant_id')")
        assert cur.fetchone() == ("acme-a",)
        cur.execute("RESET ROLE")
    assert active(db) == set()
