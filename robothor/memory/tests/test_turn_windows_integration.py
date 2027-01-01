"""``memory_segment_windows`` on real Postgres: windows are stored with their segments.

Every test runs in a throwaway database migrated through the windows migration
(the ``scratch_db`` fixture). Embeddings are the deterministic bag-of-words
fake from ``test_segments``.
"""

from __future__ import annotations

import contextlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from robothor.memory import segments
from robothor.memory.tests.test_segments import BIKE, DENTIST, fake_embed

psycopg2 = pytest.importorskip("psycopg2")
from psycopg2.extras import RealDictCursor  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
MIGRATION = "194_memory_segment_windows"
SQL_FILE = REPO / "crm" / "migrations" / f"{MIGRATION}.sql"
MANIFEST = REPO / "robothor" / "migrations" / "manifest.txt"

A = "test-tenant-a"
B = "test-tenant-b"
MAIN = "agent:main:primary"


def test_the_migration_is_in_the_manifest() -> None:
    entries = [line.strip() for line in MANIFEST.read_text().splitlines()]
    assert f"crm/{MIGRATION}.sql" in entries


@pytest.fixture
def pg(scratch_db, monkeypatch):
    # Current indexing and backfill both exclude withdrawn chat.
    db, dsn = scratch_db(through="212_chat_memory_withdrawal")

    from robothor.db.connection import _apply_ann_scan_mode

    @contextlib.contextmanager
    def connect():
        conn = psycopg2.connect(dsn)
        _apply_ann_scan_mode(conn)
        try:
            yield conn
        finally:
            conn.close()

    from robothor.crm import dal

    monkeypatch.setattr(segments, "get_connection", connect)
    monkeypatch.setattr(dal, "get_connection", connect)
    cur = db.cursor(cursor_factory=RealDictCursor)
    owners: dict[str, str] = {}
    for tid in (A, B):
        cur.execute(
            "INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (tid, tid),
        )
        owners[tid] = _operator(cur, tid)
    monkeypatch.setattr(sys.modules[__name__], "OWNERS", owners)
    embedded: list[str] = []

    async def embed_batch(texts: list[str]) -> list[list[float] | None]:
        embedded.extend(texts)
        return [fake_embed(t) for t in texts]

    return SimpleNamespace(
        db=db, dsn=dsn, cur=cur, connect=connect, embed=embed_batch, seen=embedded, owner=owners
    )


OWNERS: dict[str, str] = {}


def _operator(cur: Any, tenant: str) -> str:
    cur.execute(
        "INSERT INTO crm_people (tenant_id, first_name, last_name) "
        "VALUES (%s, 'Olive', 'Operator') RETURNING id",
        (tenant,),
    )
    person = str(cur.fetchone()["id"])
    cur.execute(
        "INSERT INTO tenant_users (display_name, tenant_id, role, user_id, person_id) "
        "VALUES ('Olive', %s, 'owner', %s, %s)",
        (tenant, f"owner-{tenant}", person),
    )
    return person


def _person(cur: Any, first_name: str, tenant: str = A) -> str:
    cur.execute(
        "INSERT INTO crm_people (tenant_id, first_name, last_name) "
        "VALUES (%s, %s, 'Example') RETURNING id",
        (tenant, first_name),
    )
    return str(cur.fetchone()["id"])


def _session(cur: Any, tenant: str, key: str, person_id: str | None = None) -> int:
    cur.execute(
        "INSERT INTO chat_sessions (tenant_id, session_key, channel, person_id) "
        "VALUES (%s, %s, 'webchat', %s) RETURNING id",
        (tenant, key, person_id),
    )
    return int(cur.fetchone()["id"])


def _say(cur: Any, session_id: int, pairs, start_at: datetime) -> list[int]:
    ids = []
    for i, (role, text) in enumerate(pairs):
        cur.execute(
            "INSERT INTO chat_messages (session_id, message, created_at) "
            "VALUES (%s, %s::jsonb, %s) RETURNING id",
            (
                session_id,
                json.dumps({"role": role, "content": text}),
                start_at + timedelta(minutes=i),
            ),
        )
        ids.append(int(cur.fetchone()["id"]))
    return ids


def _recent() -> datetime:
    return datetime.now(UTC) - timedelta(hours=3)


def _windows(cur: Any, tenant: str = A) -> list[dict[str, Any]]:
    cur.execute(
        "SELECT w.*, w.embedding IS NOT NULL AS embedded, s.start_ref AS segment_start, "
        "s.part AS segment_part, s.source_ref "
        "FROM memory_segment_windows w JOIN memory_segments s ON s.id = w.segment_id "
        "WHERE s.tenant_id = %s ORDER BY w.conversation_seq",
        (tenant,),
    )
    return [dict(r) for r in cur.fetchall()]


def _long_answer(n_chars: int, item: str, at_fraction: float) -> str:
    sentences: list[str] = []
    k = 0
    while sum(len(s) + 1 for s in sentences) < n_chars:
        sentences.append(f"Step {k} of the fit-out covers shelving bay {k} and its lighting.")
        k += 1
    sentences.insert(int(len(sentences) * at_fraction), f"The supplier for the counters is {item}.")
    return " ".join(sentences)


# ── the migration ──────────────────────────────────────────────────────────


@pytest.mark.integration
def test_the_migration_applies_twice(pg) -> None:
    cur = pg.db.cursor()
    cur.execute(SQL_FILE.read_text())
    cur.execute(SQL_FILE.read_text())
    cur.execute("SELECT to_regclass('public.memory_segment_windows') IS NOT NULL")
    assert cur.fetchone()[0]


@pytest.mark.integration
def test_the_table_is_tenant_policied_and_forced(pg) -> None:
    pg.cur.execute(
        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
        "WHERE relname = 'memory_segment_windows'"
    )
    row = pg.cur.fetchone()
    assert row["relrowsecurity"] and row["relforcerowsecurity"]
    pg.cur.execute(
        "SELECT 1 FROM pg_policies WHERE tablename = 'memory_segment_windows' "
        "AND policyname = 'tenant_isolation'"
    )
    assert pg.cur.fetchone()


@pytest.mark.integration
def test_a_window_has_no_tenant_of_its_own(pg) -> None:
    """Its tenant is its segment's: one source of truth, nothing to disagree,
    and a workload move re-tenants the segment alone (as chat messages follow
    their session)."""
    pg.cur.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'memory_segment_windows'"
    )
    columns = {r["column_name"] for r in pg.cur.fetchall()}
    assert "segment_id" in columns
    assert "tenant_id" not in columns
    pg.cur.execute(
        "SELECT confdeltype, cardinality(conkey) AS n FROM pg_constraint "
        "WHERE conrelid = 'memory_segment_windows'::regclass AND contype = 'f'"
    )
    [fk] = pg.cur.fetchall()
    assert (fk["confdeltype"], fk["n"]) == ("c", 1)  # ON DELETE CASCADE, one column


@pytest.mark.integration
async def test_under_rls_a_window_is_seen_only_through_its_tenants_segment(pg) -> None:
    for tenant in (A, B):
        sid = _session(pg.cur, tenant, MAIN)
        _say(pg.cur, sid, BIKE, _recent())
        await segments.index_conversation(MAIN, tenant_id=tenant, embed_batch=pg.embed)
    role = "window_reader_test"
    pg.cur.execute(f"DROP ROLE IF EXISTS {role}")
    pg.cur.execute(f"CREATE ROLE {role} NOSUPERUSER NOBYPASSRLS")
    pg.cur.execute(f"GRANT SELECT ON memory_segment_windows, memory_segments TO {role}")

    conn = psycopg2.connect(pg.dsn)
    try:
        cur = conn.cursor()
        cur.execute(f"SET ROLE {role}")
        seen = {}
        for tenant in (A, B):
            cur.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant,))
            cur.execute(
                "SELECT s.tenant_id, count(*) FROM memory_segment_windows w "
                "LEFT JOIN memory_segments s ON s.id = w.segment_id GROUP BY 1"
            )
            seen[tenant] = dict(cur.fetchall())
    finally:
        conn.close()
        pg.cur.execute(f"REVOKE ALL ON memory_segment_windows, memory_segments FROM {role}")
        pg.cur.execute(f"DROP ROLE {role}")

    assert set(seen[A]) == {A} and set(seen[B]) == {B}


# ── indexing ───────────────────────────────────────────────────────────────


@pytest.mark.integration
async def test_indexing_stores_one_window_per_exchange_with_its_place(pg) -> None:
    sid = _session(pg.cur, A, MAIN)
    ids = _say(pg.cur, sid, BIKE + DENTIST, _recent())

    await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)

    rows = _windows(pg.cur)
    assert [(w["exchange_ref"], w["start_ref"], w["end_ref"]) for w in rows] == [
        (ids[0], ids[0], ids[1]),
        (ids[2], ids[2], ids[3]),
        (ids[4], ids[4], ids[5]),
        (ids[6], ids[6], ids[7]),
    ]
    assert [w["conversation_seq"] for w in rows] == [0, 1, 2, 3]
    assert rows[0]["text"] == f"User: {BIKE[0][1]}\nAssistant: {BIKE[1][1]}"
    for w in rows:
        assert w["embedded"]
        assert w["source_ref"] == MAIN
        assert list(w["speakers"]) == ["user", "assistant"]
        assert w["started_at"] <= w["ended_at"]
        # Each window hangs off the segment that holds its exchange's first turn.
        assert w["segment_start"] <= w["exchange_ref"]
    assert {w["segment_start"] for w in rows} == {ids[0], ids[4]}


@pytest.mark.integration
async def test_reindexing_writes_and_embeds_nothing_new(pg) -> None:
    sid = _session(pg.cur, A, MAIN)
    _say(pg.cur, sid, BIKE + DENTIST, _recent())
    await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)
    before = _windows(pg.cur)
    pg.seen.clear()

    await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)

    assert _windows(pg.cur) == before
    assert pg.seen == []


@pytest.mark.integration
async def test_a_new_exchange_embeds_only_its_own_window(pg) -> None:
    sid = _session(pg.cur, A, MAIN)
    start = _recent()
    _say(pg.cur, sid, BIKE, start)
    await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)
    first = [w["text"] for w in _windows(pg.cur)]
    pg.seen.clear()

    _say(pg.cur, sid, DENTIST[:2], start + timedelta(minutes=10))
    await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)

    texts = [w["text"] for w in _windows(pg.cur)]
    assert texts[: len(first)] == first
    assert len(texts) == len(first) + 1
    assert texts[-1] in pg.seen
    assert not set(first) & set(pg.seen)


@pytest.mark.integration
async def test_a_reply_that_opens_a_new_segment_stays_with_its_question(pg) -> None:
    # A segment already near its size budget: the question still fits in it,
    # its long answer does not, so the answer opens the next segment.
    sid = _session(pg.cur, A, MAIN)
    # Same words as the answer, so no change of subject breaks before the question.
    steps = " ".join(
        f"Step {k} of the fit-out covers shelving bay {k} and its lighting." for k in range(40)
    )
    filler = [
        ("user", "Walk me through the fit-out for the shop: each shelving bay and its lighting."),
        ("assistant", steps),
    ]
    question = "Who supplies the counters for the shop fit-out?"
    answer = _long_answer(3000, "Brelford Joinery", 0.85)
    ids = _say(pg.cur, sid, [*filler, ("user", question), ("assistant", answer)], _recent())

    await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)

    pg.cur.execute(
        "SELECT start_ref FROM memory_segments WHERE tenant_id = %s ORDER BY start_ref", (A,)
    )
    starts = [r["start_ref"] for r in pg.cur.fetchall()]
    assert ids[3] in starts and ids[2] not in starts  # the premise: the reply opens a segment
    exchange = [w for w in _windows(pg.cur) if w["exchange_ref"] == ids[2]]
    assert exchange[0]["text"].startswith(f"User: {question}\nAssistant: ")
    assert any("Brelford Joinery" in w["text"] for w in exchange)
    assert all(w["text"].startswith(f"User: {question}") for w in exchange)


# ── retention ──────────────────────────────────────────────────────────────


@pytest.mark.integration
async def test_deleting_the_conversation_deletes_its_windows(pg) -> None:
    sid = _session(pg.cur, A, MAIN)
    _say(pg.cur, sid, BIKE, _recent())
    await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)
    assert _windows(pg.cur)

    pg.cur.execute("DELETE FROM chat_sessions WHERE id = %s", (sid,))

    assert _windows(pg.cur) == []


@pytest.mark.integration
async def test_windows_go_with_segments_past_retention(pg) -> None:
    old = datetime.now(UTC) - timedelta(days=200)
    for tenant in (A, B):
        sid = _session(pg.cur, tenant, MAIN)
        _say(pg.cur, sid, BIKE, old)
        await segments.index_conversation(
            MAIN, tenant_id=tenant, embed_batch=pg.embed, retention_days=400
        )
    assert _windows(pg.cur, A) and _windows(pg.cur, B)

    segments.cleanup_stale_segments(tenant_id=A)

    assert _windows(pg.cur, A) == []
    assert _windows(pg.cur, B)


@pytest.mark.integration
@pytest.mark.parametrize("append", [False, True])
async def test_search_keeps_a_gap_when_a_middle_exchange_is_withdrawn(pg, append) -> None:
    from robothor.memory import turn_windows
    from robothor.memory.recall import pack_rows
    from robothor.memory.source_withdrawal import TurnEvidence, withdraw_turns

    start = _recent()
    before = [
        ("user", "Which amber folder holds the draft?"),
        ("assistant", "The amber folder on the shelf."),
        ("user", "Which amber folder holds the copy?"),
        ("assistant", "The amber folder in the drawer."),
    ]
    after = [
        ("user", "Which amber folder holds the notes?"),
        ("assistant", "The amber folder on the desk."),
    ]
    for tenant in (A, B):
        session = _session(pg.cur, tenant, MAIN)
        first = _say(pg.cur, session, before, start)
        last = _say(pg.cur, session, after, start + timedelta(hours=1))
        await segments.index_conversation(MAIN, tenant_id=tenant, embed_batch=pg.embed)
        if tenant == A:
            sid, older, newer = session, first, last

    untouched = _windows(pg.cur, B)
    retained = [w["text"] for w in _windows(pg.cur) if w["exchange_ref"] != older[2]]
    later_position = _windows(pg.cur)[-1]["conversation_seq"]
    pg.seen.clear()
    assert [w["segment_start"] for w in _windows(pg.cur)] == [older[0], older[0], newer[0]]
    with pg.connect() as conn, conn.cursor() as cur:
        withdraw_turns(cur, A, TurnEvidence(MAIN, sid, older[2:], {}))
        conn.commit()

    expected = [older[0], newer[0]]
    if append:
        extra = [("user", "And the amber folder for maps?"), ("assistant", "By the amber binder.")]
        expected.extend(_say(pg.cur, sid, extra, start + timedelta(hours=1, minutes=2))[:1])
        await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)

    hits = await turn_windows.search_windows(
        "amber", tenant_id=A, reader_person_id=pg.owner[A], embed_missing=False
    )
    ordered = sorted(hits, key=lambda r: r["conversation_seq"])
    assert [r["exchange_ref"] for r in ordered] == expected
    assert [r["text"] for r in ordered[:2]] == retained
    # One removed exchange leaves one free position. Do not shift the intact tail.
    assert ordered[1]["conversation_seq"] == later_position
    packed = pack_rows(hits, None)
    assert len(packed) == 2
    assert retained[0] in {r["text"] for r in packed}
    assert not set(retained).intersection(pg.seen)
    assert _windows(pg.cur, B) == untouched


@pytest.mark.integration
@pytest.mark.parametrize("backfill", [False, True])
async def test_notice_after_withdrawal_does_not_answer_an_earlier_question(pg, backfill) -> None:
    from robothor.memory.source_withdrawal import TurnEvidence, withdraw_turns
    from robothor.memory.window_backfill import backfill_windows

    start = _recent()
    sid = _session(pg.cur, A, MAIN)
    ids = _say(
        pg.cur,
        sid,
        [
            ("user", "Where is the draft?"),
            ("assistant", "On the shelf."),
            ("user", "Where is the copy?"),
            ("assistant", "In the drawer."),
        ],
        start,
    )
    await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)
    with pg.connect() as conn, conn.cursor() as cur:
        withdraw_turns(cur, A, TurnEvidence(MAIN, sid, ids[2:], {}))
        conn.commit()

    # An independent channel message has no preceding question of its own.
    notice, later, _ = _say(
        pg.cur,
        sid,
        [
            ("assistant", "Pickup confirmed."),
            ("user", "When is pickup?"),
            ("assistant", "Friday."),
        ],
        start + timedelta(minutes=5),
    )
    pg.cur.execute(
        "UPDATE chat_messages SET message=message||%s::jsonb WHERE id=%s",
        (json.dumps({"origin": "channel_bus", "author_agent_id": "helper"}), notice),
    )
    pg.seen.clear()
    await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)
    if backfill:
        pg.cur.execute(
            "DELETE FROM memory_segment_windows WHERE segment_id IN "
            "(SELECT id FROM memory_segments WHERE tenant_id=%s)",
            (A,),
        )
        pg.seen.clear()
        result = await backfill_windows(A, apply=True, embed_batch=pg.embed)
        assert result["windows"] > 0

    windows = _windows(pg.cur)
    assert [w["exchange_ref"] for w in windows] == [ids[0], notice, later]
    assert windows[1]["conversation_seq"] > windows[0]["conversation_seq"] + 1
    assert "Pickup confirmed." in windows[1]["text"]
    assert not any("drawer" in text or ("shelf" in text and "Pickup" in text) for text in pg.seen)
    pg.cur.execute(
        "SELECT 1 FROM memory_segments WHERE tenant_id=%s AND start_ref<%s AND end_ref>%s",
        (A, ids[2], ids[2]),
    )
    assert not pg.cur.fetchone()
