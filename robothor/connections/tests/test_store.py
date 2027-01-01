"""Where a person's sign-ins are kept: sealed, theirs only, and theirs to lose."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg2
import pytest

from robothor.autonomy.store import AutonomyStore
from robothor.connections import store
from robothor.connections.errors import AccountInactive, CannotOpen
from robothor.connections.store import Owner, Tokens
from robothor.db.connection import tenant_scope

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[3]


def tokens(access: str = "access-alice", refresh: str | None = "refresh-alice") -> Tokens:
    return Tokens(
        access=access,
        refresh=refresh,
        mcp_url="https://notes.example.com/mcp",
        resource="https://notes.example.com/mcp",
        issuer="https://login.example.com",
        client_id="genus",
    )


def save(owner: Owner, held: Tokens | None = None) -> None:
    store.save(
        owner,
        held or tokens(),
        label="alice@example.com",
        scopes=["notes.read"],
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def test_what_was_saved_opens_again_for_the_same_person(world):
    alice = Owner(world.ours, world.alice, "notes")
    save(alice)
    row = store.load(alice)
    assert row is not None
    assert store.open_tokens(alice, row) == tokens()
    assert (row.label, row.scopes, row.state) == (
        "alice@example.com",
        ["notes.read"],
        "connected",
    )


def test_the_database_never_holds_a_readable_token(world):
    save(Owner(world.ours, world.alice, "notes"))
    ((dump,),) = world.sql(
        "SELECT user_connections::text || encode(sealed_tokens, 'escape') "
        "FROM user_connections WHERE user_id = %s",
        (world.alice,),
    )
    assert "access-alice" not in dump
    assert "refresh-alice" not in dump


def test_nobody_else_finds_it(world):
    save(Owner(world.ours, world.alice, "notes"))
    assert store.load(Owner(world.ours, world.bob, "notes")) is None
    assert store.load(Owner(world.theirs, world.alice, "notes")) is None
    assert store.load(Owner(world.theirs, world.carol, "notes")) is None


@pytest.mark.parametrize(
    ("tenant", "user", "connector"),
    [("ours", "bob", "notes"), ("theirs", "carol", "notes"), ("ours", "alice", "calendar")],
)
def test_a_row_copied_to_someone_else_does_not_open(world, tenant, user, connector):
    save(Owner(world.ours, world.alice, "notes"))
    target = Owner(getattr(world, tenant), getattr(world, user), connector)
    world.sql(
        "INSERT INTO user_connections (tenant_id, user_id, connector, state, sealed_tokens) "
        "SELECT %s, %s, %s, state, sealed_tokens FROM user_connections WHERE user_id = %s",
        (target.tenant_id, target.user_id, target.connector, world.alice),
    )
    row = store.load(target)
    assert row is not None
    with pytest.raises(CannotOpen) as refused:
        store.open_tokens(target, row)
    assert "alice" not in str(refused.value)


def test_the_database_refuses_another_companys_rows(world):
    save(Owner(world.ours, world.alice, "notes"))
    from robothor.db import connection

    with tenant_scope(world.theirs), connection.get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM user_connections WHERE tenant_id = %s", (world.ours,))
        assert cur.fetchone()[0] == 0
    with (
        pytest.raises(psycopg2.errors.InsufficientPrivilege),
        tenant_scope(world.theirs),
        connection.get_connection() as conn,
        conn.cursor() as cur,
    ):
        cur.execute(
            "INSERT INTO user_connections (tenant_id, user_id, connector, state) "
            "VALUES (%s, %s, 'notes', 'needs_sign_in')",
            (world.ours, world.alice),
        )


def test_an_account_of_another_company_or_a_disabled_one_cannot_be_given_tokens(world):
    with pytest.raises(AccountInactive):
        save(Owner(world.theirs, world.alice, "notes"))
    world.sql("UPDATE user_accounts SET status = 'disabled' WHERE id = %s", (world.alice,))
    with pytest.raises(AccountInactive):
        save(Owner(world.ours, world.alice, "notes"))
    assert world.sql("SELECT 1 FROM user_connections WHERE user_id = %s", (world.alice,)) == []


def test_a_persons_list_is_theirs_and_holds_no_token(world):
    save(Owner(world.ours, world.alice, "notes"))
    save(Owner(world.ours, world.bob, "calendar"), tokens("access-bob", "refresh-bob"))
    listed = store.for_person(world.ours, world.alice)
    assert [row.connector for row in listed] == ["notes"]
    assert "access-alice" not in repr(listed) + repr(tokens())


def test_deleting_returns_what_must_be_revoked_and_keeps_nothing(world):
    alice = Owner(world.ours, world.alice, "notes")
    save(alice)
    save(Owner(world.ours, world.bob, "notes"))
    assert store.delete(alice) == (True, tokens())
    assert store.delete(alice) == (False, None)
    assert store.load(alice) is None
    assert store.load(Owner(world.ours, world.bob, "notes")) is not None


def test_removing_an_account_removes_its_tokens(world):
    save(Owner(world.ours, world.alice, "notes"))
    world.sql("DELETE FROM user_accounts WHERE id = %s", (world.alice,))
    assert world.sql("SELECT 1 FROM user_connections WHERE user_id = %s", (world.alice,)) == []


def test_rotation_seals_connections_again_and_they_still_open(world, caplog):
    alice, bob = Owner(world.ours, world.alice, "notes"), Owner(world.ours, world.bob, "notes")
    save(alice)
    save(bob, tokens("access-bob", "refresh-bob"))
    # Bob's row is damaged. It must not stop everyone else's rotation.
    world.sql(
        "UPDATE user_connections SET sealed_tokens = '\\x00'::bytea WHERE user_id = %s",
        (world.bob,),
    )
    before = store.load(alice)
    with caplog.at_level(logging.DEBUG):
        AutonomyStore(world.admin).rotate_resource_keyring()
    after = store.load(alice)
    assert after.sealed != before.sealed
    assert store.open_tokens(alice, after) == tokens()
    key_id = after.sealed[4 : 4 + after.sealed[3]].decode()
    assert key_id.startswith("resource-")
    assert "access-alice" not in caplog.text


def test_moving_an_account_to_another_company_leaves_no_tokens_behind(world, monkeypatch):
    from robothor.auth import accounts

    save(Owner(world.ours, world.alice, "notes"))
    monkeypatch.setattr("robothor.tenancy.root_shell.root_shell_refusal", lambda *_: None)
    accounts.move_account(world.alice, world.theirs, actor="test")
    assert world.sql("SELECT 1 FROM user_connections WHERE user_id = %s", (world.alice,)) == []


def test_the_tables_stay_put_when_a_workload_moves():
    from robothor.tenancy.move_workload import MOVED_TABLES, UNTOUCHED_TABLES

    for table in ("user_connections", "connection_sign_ins", "connector_catalog"):
        assert table in UNTOUCHED_TABLES
        assert table not in MOVED_TABLES


def test_the_migration_is_in_the_manifest_and_applies_twice(world):
    manifest = (REPO / "robothor" / "migrations" / "manifest.txt").read_text().split()
    assert "crm/216_user_connections.sql" in manifest
    world.sql((REPO / "crm" / "migrations" / "216_user_connections.sql").read_text())
