"""Database-level Row-Level Security tests for chat_messages, channel_message_map,
and untenanted child run tables under ``robothor_app``.

Reproduces and guards against cross-tenant disclosure on child tables that
inherit tenancy from a parent table (``chat_sessions``, ``agent_runs``,
``workflow_runs``) and cross-tenant ``channel_message_map.chat_message_id``
references.
"""

from __future__ import annotations

import uuid
from typing import Any

import psycopg2
import pytest

from tests.rls_app_role import AppRoleConn, rls_tenants  # noqa: F401 - pytest fixture

pytestmark = pytest.mark.integration


def _as_tenant(db_conn: Any, tenant_id: str) -> AppRoleConn:
    conn = AppRoleConn(db_conn)
    with conn.cursor() as cur:
        cur.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
    return conn


def _seed_chat_message(
    db_conn: Any, tenant_id: str, session_key: str, text: str
) -> tuple[int, int]:
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO chat_sessions (tenant_id, session_key, channel) "
            "VALUES (%s, %s, 'webchat') RETURNING id",
            (tenant_id, session_key),
        )
        session_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO chat_messages (session_id, message) VALUES (%s, %s::jsonb) RETURNING id",
            (session_id, f'{{"role": "user", "content": "{text}"}}'),
        )
        message_id = cur.fetchone()[0]
    return session_id, message_id


def test_foreign_chat_message_is_invisible_and_unmodifiable_by_id(db_conn, rls_tenants):  # noqa: F811
    ids = rls_tenants
    session_id, msg_id = _seed_chat_message(
        db_conn, ids["a"], f"agent:main:c31-{uuid.uuid4().hex[:8]}", "tenant-a private note"
    )

    conn_b = _as_tenant(db_conn, ids["b"])
    try:
        with conn_b.cursor() as cur:
            cur.execute("SELECT id FROM chat_messages WHERE id = %s", (msg_id,))
            assert cur.fetchall() == []

            cur.execute("SELECT id FROM chat_messages WHERE session_id = %s", (session_id,))
            assert cur.fetchall() == []

            cur.execute(
                'UPDATE chat_messages SET message = \'{"role":"user","content":"tampered"}\'::jsonb '
                "WHERE id = %s RETURNING id",
                (msg_id,),
            )
            assert cur.fetchall() == []

            cur.execute("DELETE FROM chat_messages WHERE id = %s RETURNING id", (msg_id,))
            assert cur.fetchall() == []

            cur.execute("SAVEPOINT sp_foreign_insert")
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    "INSERT INTO chat_messages (session_id, message) "
                    'VALUES (%s, \'{"role":"user","content":"injected"}\'::jsonb)',
                    (session_id,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_foreign_insert")
    finally:
        conn_b.close()


def test_session_tenant_move_revokes_former_tenants_chat_and_channel_map_access(
    db_conn,
    rls_tenants,  # noqa: F811
):
    ids = rls_tenants
    skey = f"agent:main:move-{uuid.uuid4().hex[:8]}"
    session_id, msg_id = _seed_chat_message(db_conn, ids["a"], skey, "moved conversation")
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO channel_message_map "
            "(tenant_id, channel, chat_id, platform_message_id, session_key, "
            " chat_message_id, author_agent_id, direction) "
            "VALUES (%s, 'telegram', 'chat-1', %s, %s, %s, 'main', 'outbound') RETURNING id",
            (ids["a"], f"pm-{uuid.uuid4().hex[:8]}", skey, msg_id),
        )
        map_id = cur.fetchone()[0]

    # Session changes tenant without yet cleaning up stale references.
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE chat_sessions SET tenant_id = %s WHERE id = %s",
            (ids["b"], session_id),
        )

    conn_a = _as_tenant(db_conn, ids["a"])
    try:
        with conn_a.cursor() as cur:
            cur.execute("SELECT id FROM chat_messages WHERE id = %s", (msg_id,))
            assert cur.fetchall() == []

            cur.execute("SELECT id FROM channel_message_map WHERE id = %s", (map_id,))
            assert cur.fetchall() == []
    finally:
        conn_a.close()


def test_channel_message_map_rejects_foreign_chat_message_id(db_conn, rls_tenants):  # noqa: F811
    ids = rls_tenants
    _, foreign_msg_id = _seed_chat_message(
        db_conn, ids["a"], f"agent:main:for-{uuid.uuid4().hex[:8]}", "tenant-a secret"
    )
    skey_b = f"agent:main:own-{uuid.uuid4().hex[:8]}"
    _, own_msg_id = _seed_chat_message(db_conn, ids["b"], skey_b, "tenant-b own message")

    conn_b = _as_tenant(db_conn, ids["b"])
    try:
        with conn_b.cursor() as cur:
            # Creating a mapping pointing to Tenant A's chat_message_id must fail.
            cur.execute("SAVEPOINT sp_foreign_map_insert")
            with pytest.raises(
                (psycopg2.errors.InsufficientPrivilege, psycopg2.errors.CheckViolation)
            ):
                cur.execute(
                    "INSERT INTO channel_message_map "
                    "(tenant_id, channel, chat_id, platform_message_id, session_key, "
                    " chat_message_id, author_agent_id, direction) "
                    "VALUES (%s, 'telegram', 'chat-b', %s, %s, %s, 'main', 'outbound')",
                    (ids["b"], f"pm-{uuid.uuid4().hex[:8]}", skey_b, foreign_msg_id),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_foreign_map_insert")

            # Same-tenant mapping succeeds.
            cur.execute(
                "INSERT INTO channel_message_map "
                "(tenant_id, channel, chat_id, platform_message_id, session_key, "
                " chat_message_id, author_agent_id, direction) "
                "VALUES (%s, 'telegram', 'chat-b', %s, %s, %s, 'main', 'outbound') RETURNING id",
                (ids["b"], f"pm-{uuid.uuid4().hex[:8]}", skey_b, own_msg_id),
            )
            own_map_id = cur.fetchone()[0]

            # Updating a same-tenant mapping to point at a foreign message must fail.
            cur.execute("SAVEPOINT sp_foreign_map_update")
            with pytest.raises(
                (psycopg2.errors.InsufficientPrivilege, psycopg2.errors.CheckViolation)
            ):
                cur.execute(
                    "UPDATE channel_message_map SET chat_message_id = %s WHERE id = %s",
                    (foreign_msg_id, own_map_id),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_foreign_map_update")
    finally:
        conn_b.close()

    # Even on an unscoped connection, the trigger refuses cross-tenant mapping.
    with db_conn.cursor() as cur:
        cur.execute("SAVEPOINT sp_unscoped_foreign_map")
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute(
                "INSERT INTO channel_message_map "
                "(tenant_id, channel, chat_id, platform_message_id, session_key, "
                " chat_message_id, author_agent_id, direction) "
                "VALUES (%s, 'telegram', 'chat-b', %s, %s, %s, 'main', 'outbound')",
                (ids["b"], f"pm-{uuid.uuid4().hex[:8]}", skey_b, foreign_msg_id),
            )
        cur.execute("ROLLBACK TO SAVEPOINT sp_unscoped_foreign_map")


def test_child_run_step_tables_enforce_parent_tenant_rls(db_conn, rls_tenants):  # noqa: F811
    ids = rls_tenants
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO agent_runs (tenant_id, agent_id, trigger_type, status) "
            "VALUES (%s, 'main', 'manual', 'completed') RETURNING id",
            (ids["a"],),
        )
        run_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO agent_run_steps (run_id, step_number, step_type) "
            "VALUES (%s, 1, 'tool_call') RETURNING id",
            (run_id,),
        )
        step_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO workflow_runs (tenant_id, workflow_id, trigger_type, status) "
            "VALUES (%s, 'wf-rls-test', 'manual', 'completed') RETURNING id",
            (ids["a"],),
        )
        wf_run_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO workflow_run_steps (run_id, step_id, step_type, status) "
            "VALUES (%s, 's1', 'tool', 'completed') RETURNING id",
            (wf_run_id,),
        )
        wf_step_id = cur.fetchone()[0]

    conn_b = _as_tenant(db_conn, ids["b"])
    try:
        with conn_b.cursor() as cur:
            cur.execute("SELECT id FROM agent_run_steps WHERE id = %s", (step_id,))
            assert cur.fetchall() == []
            cur.execute("SELECT id FROM workflow_run_steps WHERE id = %s", (wf_step_id,))
            assert cur.fetchall() == []

            cur.execute("SAVEPOINT sp_foreign_run_step")
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    "INSERT INTO agent_run_steps (run_id, step_number, step_type) "
                    "VALUES (%s, 2, 'error')",
                    (run_id,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_foreign_run_step")
    finally:
        conn_b.close()
