"""PostgreSQL regression checks for withdrawn chat history generations."""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from psycopg2.extras import RealDictCursor

from robothor.engine import chat_history, chat_store

pytestmark = pytest.mark.integration


@pytest.fixture
def migrated_chat(scratch_db, monkeypatch):
    """Migrate a disposable database across 213 with a preexisting withdrawal."""
    db, _dsn = scratch_db(through="212_chat_memory_withdrawal")
    tenant = "test-chat-revision"
    key = "agent:test:user:reader"
    with db.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants(id, display_name) VALUES (%s, %s)", (tenant, tenant))
        cur.execute(
            "INSERT INTO chat_sessions(tenant_id, session_key, channel) "
            "VALUES (%s, %s, 'webchat') RETURNING id",
            (tenant, key),
        )
        session_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO chat_messages(session_id, message, memory_withdrawn_at) "
            "VALUES (%s, %s::jsonb, now()) RETURNING id",
            (session_id, '{"role":"assistant","content":"withdrawn before migration"}'),
        )
        old_id = cur.fetchone()[0]

    db, _dsn = scratch_db(through="213_chat_history_revision")
    db.autocommit = False

    @contextmanager
    def connection():
        yield db

    monkeypatch.setattr(chat_store, "get_connection", connection)
    yield db, tenant, key, session_id, old_id


def _revision(db, session_id):
    with db.cursor() as cur:
        cur.execute("SELECT memory_revision FROM chat_sessions WHERE id = %s", (session_id,))
        return cur.fetchone()[0]


def test_migration_backfill_and_null_to_withdrawn_trigger(migrated_chat):
    db, _tenant, _key, session_id, old_id = migrated_chat
    assert _revision(db, session_id) == 1  # historical withdrawal was backfilled

    with db.cursor() as cur:
        cur.execute("UPDATE chat_messages SET memory_withdrawn_at = now() WHERE id = %s", (old_id,))
    assert _revision(db, session_id) == 1  # non-NULL -> non-NULL is not another event

    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO chat_messages(session_id, message) VALUES (%s, %s::jsonb) RETURNING id",
            (session_id, '{"role":"assistant","content":"current"}'),
        )
        current_id = cur.fetchone()[0]
        cur.execute("UPDATE chat_messages SET message = message WHERE id = %s", (current_id,))
    assert _revision(db, session_id) == 1  # unrelated updates do not advance it

    with db.cursor() as cur:
        cur.execute(
            "UPDATE chat_messages SET memory_withdrawn_at = now() WHERE id = %s",
            (current_id,),
        )
    assert _revision(db, session_id) == 2


def test_stale_reply_is_recorded_but_ineligible_and_recreate_cannot_replay(migrated_chat):
    db, tenant, key, session_id, _old_id = migrated_chat
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO chat_messages(session_id, message) VALUES (%s, %s::jsonb) RETURNING id",
            (session_id, '{"role":"user","content":"original request"}'),
        )
        withdrawn_id = cur.fetchone()[0]

    read = chat_history.HistoryRead(tenant, key, session_id, _revision(db, session_id))
    token = chat_history._history_read.set(read)
    try:
        with db.cursor() as cur:
            cur.execute(
                "UPDATE chat_messages SET memory_withdrawn_at = now() WHERE id = %s",
                (withdrawn_id,),
            )
        assert _revision(db, session_id) == read.revision + 1

        user_id, reply_id = chat_store.save_exchange(
            key, "retry request", "stale answer", channel="webchat", tenant_id=tenant
        )
        with db.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, memory_withdrawn_at FROM chat_messages WHERE id IN (%s, %s) ORDER BY id",
                (user_id, reply_id),
            )
            rows = cur.fetchall()
        assert rows[0]["memory_withdrawn_at"] is None
        assert rows[1]["memory_withdrawn_at"] is not None

        transcript = chat_store.load_session(key, tenant_id=tenant)["history"]
        model = chat_store.load_model_history_if_withdrawn(key, limit=20, tenant_id=tenant)[1]
        assert "stale answer" in [item["content"] for item in transcript]
        assert "stale answer" not in [item["content"] for item in model]
        assert "withdrawn before migration" not in [item["content"] for item in model]

        with db.cursor() as cur:
            cur.execute("DELETE FROM chat_sessions WHERE id = %s", (session_id,))
            cur.execute(
                "INSERT INTO chat_sessions(tenant_id, session_key, channel) "
                "VALUES (%s, %s, 'webchat') RETURNING id",
                (tenant, key),
            )
            replacement_id = cur.fetchone()[0]
        db.commit()
        assert replacement_id != session_id
        assert (
            chat_store.save_exchange(
                key, "old run", "must not appear", channel="webchat", tenant_id=tenant
            )
            == []
        )
        with db.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM chat_messages WHERE session_id = %s", (replacement_id,)
            )
            assert cur.fetchone()[0] == 0
    finally:
        chat_history._history_read.reset(token)


@pytest.mark.asyncio
async def test_unsaved_attempt_uses_the_allocated_session_and_stays_out_of_storage(migrated_chat):
    db, tenant, other, prior_id, _old_id = migrated_chat
    key = other + ":retry"
    history = chat_history.ChatHistory()
    assert await chat_history.model_history(key, history, tenant_id=tenant) == []
    history.extend(
        [
            {"role": "user", "content": "Check the count"},
            {"role": "assistant", "content": "Count unavailable"},
        ]
    )
    await chat_history.retain_local(history, 2, key, tenant, first_channel="telegram")
    assert await chat_history.model_history(key, history, tenant_id=tenant) == list(history)
    read = chat_history.history_read(tenant, key)
    assert read is not None and read.session_id != prior_id

    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM chat_messages WHERE session_id = %s", (read.session_id,))
        assert cur.fetchone()[0] == 0
        cur.execute("DELETE FROM chat_sessions WHERE id = %s", (read.session_id,))
    db.commit()
    new_id = chat_store.upsert_session(key, tenant_id=tenant)
    assert new_id != read.session_id
    assert await chat_history.model_history(key, history, tenant_id=tenant) == []
