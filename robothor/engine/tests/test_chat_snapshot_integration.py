"""A local retry and the stored messages must describe the same chat revision."""

from contextlib import closing, contextmanager

import psycopg2
import pytest
from psycopg2.extras import Json, RealDictCursor

from robothor.engine import chat_history, chat_store

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("change", ["replace", "withdraw"])
async def test_local_retry_cannot_outlive_its_snapshot(scratch_db, monkeypatch, change):
    writer, dsn = scratch_db(through="213_chat_history_revision")
    tenant, key = "test-tenant", "web:snapshot"
    question = {"role": "user", "content": "Which shelf?"}
    retry = [
        {"role": "user", "content": "Please check again."},
        {"role": "assistant", "content": "The blue shelf."},
    ]
    with writer.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants(id, display_name) VALUES (%s,%s)", (tenant, tenant))
        cur.execute(
            "INSERT INTO chat_sessions(tenant_id, session_key, channel, memory_revision) "
            "VALUES (%s, %s, 'webchat', 1) RETURNING id",
            (tenant, key),
        )
        sid = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO chat_messages(session_id, message) VALUES (%s, %s)",
            (sid, Json(question)),
        )

    history = chat_history.ChatHistory([question, *retry])
    history.session_id = sid
    history.keep_local(chat_history.HistoryRead(tenant, key, sid, 1), len(retry))
    changed = False

    class InterleavedCursor(RealDictCursor):
        def execute(self, query, params=None):
            nonlocal changed
            result = super().execute(query, params)
            # Another worker commits immediately after PostgreSQL takes the
            # first snapshot. No timing assumptions or mocked query results.
            if not changed and "chat_sessions" in str(query):
                with writer, writer.cursor() as cur:
                    if change == "replace":
                        cur.execute("DELETE FROM chat_sessions WHERE id = %s", (sid,))
                        assert cur.rowcount == 1
                        cur.execute(
                            "INSERT INTO chat_sessions(tenant_id, session_key, channel) "
                            "VALUES (%s,%s,'webchat') RETURNING id",
                            (tenant, key),
                        )
                        assert cur.fetchone()[0] != sid
                    else:
                        cur.execute(
                            "UPDATE chat_messages SET memory_withdrawn_at = now() "
                            "WHERE session_id = %s",
                            (sid,),
                        )
                        assert cur.rowcount == 1
                changed = True
            return result

    @contextmanager
    def read_connection():
        with closing(psycopg2.connect(dsn)) as reader:
            yield reader

    monkeypatch.setattr(chat_store, "get_connection", read_connection)
    monkeypatch.setattr(chat_store, "RealDictCursor", InterleavedCursor)
    first = await chat_history.model_history(key, history, tenant_id=tenant)
    assert changed
    # Either snapshot is coherent. A detached retry without its question isn't.
    assert first in ([question, *retry], [])
    assert await chat_history.model_history(key, history, tenant_id=tenant) == []
