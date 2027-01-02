"""A private chat is kept until its person deletes it, and nothing shared learns from it.

Real Postgres, as the application role. An ordinary session beside it gets the
ordinary treatment in every test, so a check that stopped working would show.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from robothor.assistant import store
from robothor.assistant.keys import assistant_session_key
from robothor.engine import buddy_critic, chat_store, judge
from robothor.memory import conversation_ingest, replay, segments
from robothor.tenancy import move_workload

pytestmark = pytest.mark.integration

VECTOR = "[" + ",".join(["0.1"] * 1024) + "]"


@pytest.fixture
def chats(ours, db_conn):
    """Alice's private chat and her ordinary one, each with a question and an answer."""
    alice = ours.actor("member")
    chat = store.create_chat(alice)
    private = assistant_session_key(chat["id"])
    ordinary = f"agent:assistant:user:{alice.user_id}"
    for key in (private, ordinary):
        for role, text in (("user", f"where is {key}"), ("assistant", "over there, on the shelf")):
            chat_store.save_message(key, role, text, channel="webchat", tenant_id=ours.tenant)

    def age(days: int) -> None:
        with db_conn.cursor() as cur:
            cur.execute(
                "UPDATE chat_sessions SET last_active_at = now() - make_interval(days => %s) "
                "WHERE tenant_id = %s",
                (days, ours.tenant),
            )
            cur.execute(
                "UPDATE chat_messages SET created_at = now() - make_interval(days => %s) "
                "WHERE session_id IN (SELECT id FROM chat_sessions WHERE tenant_id = %s)",
                (days, ours.tenant),
            )

    def words(key: str) -> int:
        page = chat_store.load_history_page(key, limit=10, tenant_id=ours.tenant)
        return len(page["messages"]) if page else 0

    return SimpleNamespace(
        alice=alice, id=chat["id"], private=private, ordinary=ordinary, age=age, words=words
    )


def test_an_eight_day_old_private_chat_stays_and_an_ordinary_session_goes(chats) -> None:
    chats.age(8)
    assert chat_store.cleanup_stale_sessions() == 1
    assert (chats.words(chats.private), chats.words(chats.ordinary)) == (2, 0)
    assert store.list_messages(chats.alice, chats.id)["messages"]


@pytest.mark.parametrize("one_tenant", [True, False])
def test_a_91_day_old_private_chat_keeps_its_words(chats, ours, one_tenant) -> None:
    chats.age(91)
    chat_store.cleanup_stale_chat_turns(90, ours.tenant if one_tenant else None)
    assert (chats.words(chats.private), chats.words(chats.ordinary)) == (2, 0)


def test_the_engine_does_not_load_private_chats_at_start(chats, ours) -> None:
    assert list(chat_store.load_all_sessions(tenant_id=ours.tenant)) == [chats.ordinary]


async def test_private_words_are_never_embedded(chats, db_conn, monkeypatch) -> None:
    sent: list[str] = []

    @contextmanager
    def every_tenant():
        """The daemon's sweep, which row security does not narrow to one tenant."""
        with db_conn.cursor() as cur:
            cur.execute("RESET ROLE")
        yield SimpleNamespace(cursor=db_conn.cursor, commit=lambda: None)

    monkeypatch.setattr(chat_store, "get_connection", every_tenant)

    async def embed(texts):
        sent.extend(texts)
        return [None for _ in texts]

    monkeypatch.setattr("robothor.llm.ollama.get_embeddings_batch_async", embed)
    await chat_store.backfill_chat_embeddings(limit=1000)
    assert any(chats.ordinary in t for t in sent)
    assert not any(chats.private in t for t in sent)


def test_raw_turn_search_leaves_private_chats_out(chats, ours, db_conn) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE chat_messages SET embedding = %s::vector, embedded_at = now() "
            "WHERE session_id IN (SELECT id FROM chat_sessions WHERE tenant_id = %s)",
            (VECTOR, ours.tenant),
        )
    found = chat_store.search_chat_turns(json.loads(VECTOR), limit=20, tenant_id=ours.tenant)
    assert {row["session_key"] for row in found} == {chats.ordinary}


async def test_a_private_chat_makes_no_segments_and_no_facts(chats, ours, monkeypatch) -> None:
    read: list[str] = []

    async def ingest(run):
        read.append(run.session_key)

    monkeypatch.setattr(conversation_ingest, "_ingest", ingest)

    async def index(key, *_):
        read.append(f"segments:{key}")
        return 0

    monkeypatch.setattr(segments, "_index_conversation", index)
    for key in (chats.private, chats.ordinary):
        await segments.index_conversation(key, tenant_id=ours.tenant)
        await conversation_ingest.ingest_conversation_session(
            key, [], "assistant", "webchat", "run", ours.tenant
        )
    assert read == [f"segments:{chats.ordinary}", chats.ordinary]


def test_memory_replay_asks_nothing_a_person_asked_privately(chats, ours) -> None:
    asked = [q.text for q in replay.questions_from_chat(ours.tenant, limit=50)]
    assert not any(chats.private in text for text in asked)
    assert any(chats.ordinary in text for text in asked)


def _run(db_conn, tenant: str, detail: str) -> str:
    run = str(uuid.uuid4())
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO agent_runs (id, tenant_id, agent_id, trigger_type, trigger_detail, "
            "status, started_at, duration_ms) "
            "VALUES (%s, %s, 'assistant', 'webchat', %s, 'completed', now(), 5)",
            (run, tenant, detail),
        )
    return run


def test_the_nightly_judge_reads_no_private_chat(chats, ours, db_conn) -> None:
    _run(db_conn, ours.tenant, f"webchat:{chats.private}")
    ordinary = _run(db_conn, ours.tenant, f"webchat:{chats.ordinary}")
    now = datetime.now(UTC)
    window = (now - timedelta(days=1), now + timedelta(hours=1))
    with db_conn.cursor() as cur:
        assert judge._fetch_unjudged_runs(cur, "assistant", ours.tenant, *window, 10) == [ordinary]
        context = judge._fetch_agent_context(cur, "assistant", ours.tenant, *window)
    said = context["operator_messages"]
    assert any(chats.ordinary in text for text in said)
    assert not any(chats.private in text for text in said)
    picked = buddy_critic.sample_runs_to_review("assistant", tenant_id=ours.tenant)
    assert [str(p) for p in picked] == [ordinary]


async def test_nothing_writes_memory_from_a_private_chat(monkeypatch) -> None:
    from robothor.assistant.privacy import private_chat
    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.tools.handlers import memory

    wrote = []

    async def enqueue(content, **_):
        wrote.append(content)
        return

    monkeypatch.setattr("robothor.memory.write_jobs.enqueue_write", enqueue)
    monkeypatch.setattr("robothor.memory.write_jobs.async_write_enabled", lambda: True)
    call = memory.HANDLERS["store_memory"]
    with private_chat():
        refused = await asyncio.create_task(call({"content": "a secret"}, ToolContext()))
        block = await memory.HANDLERS["append_to_block"]({"block_name": "b"}, ToolContext())
    assert refused["guard"] == block["guard"] == "private_chat"
    assert wrote == []
    await call({"content": "ordinary"}, ToolContext())
    assert wrote == ["ordinary"]


def test_a_workload_move_leaves_private_sessions_behind(chats, ours, firms, db_conn) -> None:
    with db_conn.cursor() as cur:
        move_workload._select(
            cur,
            {"source": ours.tenant, "agents": ["assistant"], "workflows": []},
        )
        cur.execute("SELECT session_key FROM _mw_sessions")
        assert [k for (k,) in cur.fetchall()] == [chats.ordinary]
