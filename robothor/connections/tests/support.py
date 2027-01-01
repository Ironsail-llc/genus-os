"""A migrated throwaway database for the connections tests, with real commits.

A refresh is decided between separate transactions, so the usual rolled-back
``db_conn`` cannot show whether it is right. Every connection the code opens
here is its own, runs as ``robothor_app`` (not a superuser, so row-level
security applies) and is bound to the tenant in scope, as in production.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import psycopg2
import pytest

MASTER_KEY = b"k" * 32


@pytest.fixture(scope="session")
def connections_dsn():
    from tests.conftest_integration import scratch_database

    with scratch_database() as migrate:
        _, dsn = migrate(through="217_assistant_actions")
        yield dsn


@pytest.fixture
def world(connections_dsn, monkeypatch) -> SimpleNamespace:
    """Two companies: Alice and Bob in ours, Carol in theirs."""
    from robothor.autonomy.store import AutonomyStore
    from robothor.connections import store
    from robothor.db import connection

    monkeypatch.setenv("ROBOTHOR_RLS_ENABLED", "1")
    monkeypatch.setattr("robothor.vault.crypto.get_master_key", lambda: MASTER_KEY)

    def admin() -> Any:
        return psycopg2.connect(connections_dsn)

    @contextmanager
    def as_app(autocommit: bool = False, read_only: bool = False):
        conn = admin()
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SET ROLE robothor_app")
            connection._apply_tenant_scope(conn)
            conn.autocommit = autocommit or read_only
            yield conn
            if not conn.autocommit:
                conn.commit()
        finally:
            conn.close()

    monkeypatch.setattr(connection, "get_connection", as_app)
    monkeypatch.setattr("robothor.auth.accounts.get_connection", as_app)
    monkeypatch.setattr(store, "AutonomyStore", lambda: AutonomyStore(admin))

    suffix = uuid.uuid4().hex[:8]
    ours, theirs = f"test-tenant-{suffix}", f"test-tenant-other-{suffix}"
    people = {"alice": ours, "bob": ours, "carol": theirs}
    ids = {name: str(uuid.uuid4()) for name in people}

    def sql(statement: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        """As the superuser: what the database really holds."""
        conn = admin()
        try:
            with conn, conn.cursor() as cur:
                cur.execute(statement, params or None)
                return cur.fetchall() if cur.description else []
        finally:
            conn.close()

    for tenant in (ours, theirs):
        sql("INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s)", (tenant, tenant))
    for name, tenant in people.items():
        sql(
            "INSERT INTO user_accounts (id, tenant_id, email, display_name, role, status) "
            "VALUES (%s, %s, %s, %s, 'member', 'active')",
            (ids[name], tenant, f"{name}-{suffix}@example.com", name),
        )
    return SimpleNamespace(
        ours=ours, theirs=theirs, sql=sql, admin=admin, dsn=connections_dsn, **ids
    )
