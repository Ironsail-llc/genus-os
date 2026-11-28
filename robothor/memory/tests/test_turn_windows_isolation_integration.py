# ruff: noqa: F811 - pytest fixtures are imported and requested by name
"""Who may read a window: exactly who may read its segment, never anyone else.

A window is a verbatim copy of conversation turns, as a segment is. It has no
scope of its own: every search joins the window's segment and applies the
segment's reader rule (``segments._filters``) to it. These tests build one
tenant with every kind of conversation (the operator's, a person's, a
member's webchat, one with no known owner, two workspaces), a second tenant
with the same words, and check, for every reader, that the conversations
``search_windows`` returns are exactly those ``search_segments`` returns, and
that a window follows its segment when the conversation is re-scoped, moved
or pruned.

Scratch database migrated through the windows migration; embeddings are the
deterministic bag-of-words fake.
"""

from __future__ import annotations

import asyncio
import itertools
import uuid
from typing import Any

import pytest

from robothor.memory import segments, turn_windows
from robothor.memory.tests.test_segments import BIKE, fake_embed
from robothor.memory.tests.test_turn_windows_integration import (  # noqa: F401 - fixture
    MAIN,
    A,
    B,
    _person,
    _recent,
    _say,
    _session,
    _windows,
    pg,
)

QUERY = "bike locker code garage"
ROOM_1 = str(uuid.uuid4())
ROOM_2 = str(uuid.uuid4())
MEMBER_UID = str(uuid.uuid4())


async def _index(pg, tenant: str, key: str, person: str | None = None) -> None:
    sid = _session(pg.cur, tenant, key, person)
    _say(pg.cur, sid, BIKE, _recent())
    await segments.index_conversation(key, tenant_id=tenant, embed_batch=pg.embed)


async def _world(pg) -> dict[str, str]:
    """Every kind of conversation in tenant A, the same words in tenant B."""
    alice = _person(pg.cur, "Alice")
    bob = _person(pg.cur, "Bob")
    keys = {
        "operator": MAIN,
        "alice": "telegram:1001",
        "member": f"agent:main:user:{MEMBER_UID}",
        "nobody": "telegram:4242",
        "room_1": f"agent:main:room:{ROOM_1}",
        "room_2": f"agent:main:room:{ROOM_2}",
    }
    for name, key in keys.items():
        await _index(pg, A, key, alice if name == "alice" else None)
    await _index(pg, B, MAIN)
    await _index(pg, B, f"agent:main:room:{ROOM_1}")
    return {"alice": alice, "bob": bob, "owner": pg.owner[A], "owner_b": pg.owner[B]}


async def _refs(search, tenant: str, **reader: Any) -> set[str]:
    hits = await search(
        QUERY, tenant_id=tenant, limit=50, query_embedding=fake_embed(QUERY), **reader
    )
    return {h["source_ref"] for h in hits}


def _readers(people: dict[str, str]) -> list[dict[str, Any]]:
    persons = [None, people["owner"], people["alice"], people["bob"], people["owner_b"]]
    users = [None, MEMBER_UID, "owner-test-tenant-a", str(uuid.uuid4())]
    rooms = [None, [ROOM_1], [ROOM_1, ROOM_2], [str(uuid.uuid4())]]
    out = []
    for person, user, room in itertools.product(persons, users, rooms):
        reader: dict[str, Any] = {}
        if person:
            reader["reader_person_id"] = person
        if user:
            reader["reader_user_id"] = user
        if room:
            reader["room_ids"] = room
        out.append(reader)
    return out


@pytest.mark.integration
async def test_a_window_hit_names_its_segment_and_place(pg) -> None:
    await _index(pg, A, MAIN)
    stored = {w["id"]: w for w in _windows(pg.cur)}

    hits = await turn_windows.search_windows(
        QUERY,
        tenant_id=A,
        limit=5,
        reader_person_id=pg.owner[A],
        query_embedding=fake_embed(QUERY),
    )

    assert hits
    for h in hits:
        w = stored[h["id"]]
        assert h["kind"] == "segment" and h["source"] == "segment"
        assert h["text"] == w["text"]
        assert h["segment_id"] == w["segment_id"]
        assert h["source_ref"] == MAIN
        for key in ("exchange_ref", "exchange_part", "conversation_seq", "start_ref", "end_ref"):
            assert h[key] == w[key]


@pytest.mark.integration
async def test_every_reader_sees_exactly_the_conversations_their_segments_show(pg) -> None:
    people = await _world(pg)

    seen_any = 0
    for reader in _readers(people):
        for tenant in (A, B):
            by_window = await _refs(turn_windows.search_windows, tenant, **reader)
            by_segment = await _refs(segments.search_segments, tenant, **reader)
            assert by_window == by_segment, (tenant, reader)
            seen_any += bool(by_window)
    assert seen_any  # the matrix is not trivially empty


@pytest.mark.integration
async def test_a_search_never_returns_another_tenants_window(pg) -> None:
    people = await _world(pg)

    for reader in _readers(people):
        hits = await turn_windows.search_windows(
            QUERY, tenant_id=B, limit=50, query_embedding=fake_embed(QUERY), **reader
        )
        ids = [h["id"] for h in hits]
        if ids:
            pg.cur.execute(
                "SELECT DISTINCT s.tenant_id FROM memory_segment_windows w "
                "JOIN memory_segments s ON s.id = w.segment_id WHERE w.id = ANY(%s)",
                (ids,),
            )
            assert {r["tenant_id"] for r in pg.cur.fetchall()} == {B}


@pytest.mark.integration
async def test_a_window_with_no_known_owner_is_readable_by_no_one(pg) -> None:
    people = await _world(pg)

    for reader in _readers(people):
        assert "telegram:4242" not in await _refs(turn_windows.search_windows, A, **reader)


@pytest.mark.integration
async def test_a_workspace_window_reaches_only_that_workspaces_readers(pg) -> None:
    await _world(pg)
    key = f"agent:main:room:{ROOM_2}"

    assert key not in await _refs(turn_windows.search_windows, A)
    assert key not in await _refs(turn_windows.search_windows, A, room_ids=[ROOM_1])
    assert key in await _refs(turn_windows.search_windows, A, room_ids=[ROOM_2])


@pytest.mark.integration
async def test_a_window_is_rescoped_with_its_conversation(pg) -> None:
    alice = _person(pg.cur, "Alice")
    key = "telegram:2002"
    sid = _session(pg.cur, A, key)
    _say(pg.cur, sid, BIKE[:2], _recent())
    await segments.index_conversation(key, tenant_id=A, embed_batch=pg.embed)
    assert key not in await _refs(turn_windows.search_windows, A, reader_person_id=alice)

    pg.cur.execute("UPDATE chat_sessions SET person_id = %s WHERE id = %s", (alice, sid))
    _say(pg.cur, sid, BIKE[2:], _recent())
    await segments.index_conversation(key, tenant_id=A, embed_batch=pg.embed)

    assert key in await _refs(turn_windows.search_windows, A, reader_person_id=alice)
    assert key not in await _refs(turn_windows.search_windows, A, reader_person_id=pg.owner[A])


@pytest.mark.integration
async def test_windows_move_with_their_conversation(pg, monkeypatch) -> None:
    from robothor.tenancy import move_workload as mw

    child = "test-tenant-a-child"
    pg.cur.execute(
        "INSERT INTO crm_tenants (id, display_name, parent_tenant_id) VALUES (%s, %s, %s)",
        (child, child, A),
    )
    monkeypatch.setenv("ROBOTHOR_TENANT_ID", A)
    monkeypatch.setattr(mw, "get_connection", pg.connect)
    await _index(pg, A, "agent:alice-agent:primary")
    await _index(pg, A, "agent:bob-agent:primary")
    moving = len([w for w in _windows(pg.cur) if w["source_ref"] == "agent:alice-agent:primary"])

    report = await asyncio.to_thread(
        mw.move_workload,
        from_tenant=A,
        to_tenant=child,
        agents=["alice-agent"],
        workflows=[],
        actor="test",
    )

    # They follow their segments, which the move re-tenants, and are counted.
    assert report.followed["memory_segment_windows"] == moving > 0
    assert {w["source_ref"] for w in _windows(pg.cur, child)} == {"agent:alice-agent:primary"}
    assert {w["source_ref"] for w in _windows(pg.cur, A)} == {"agent:bob-agent:primary"}


@pytest.mark.integration
async def test_a_window_is_found_only_in_its_segments_tenant(pg) -> None:
    """A window has no tenant to fall out of step: re-tenant the segment and
    its windows are found in the new tenant only."""
    await _index(pg, A, MAIN)
    pg.cur.execute("SELECT id FROM memory_segments WHERE tenant_id = %s", (A,))
    seg_ids = [r["id"] for r in pg.cur.fetchall()]
    pg.cur.execute("UPDATE memory_segments SET tenant_id = %s WHERE id = ANY(%s)", (B, seg_ids))

    assert await _refs(turn_windows.search_windows, A, reader_person_id=pg.owner[A]) == set()
    assert MAIN not in await _refs(turn_windows.search_windows, B, reader_person_id=pg.owner[B])
    pg.cur.execute(
        "UPDATE memory_segments SET scope_id = %s WHERE id = ANY(%s)",
        (f"person:{pg.owner[B]}", seg_ids),
    )
    assert MAIN in await _refs(turn_windows.search_windows, B, reader_person_id=pg.owner[B])


@pytest.mark.integration
async def test_since_and_until_bound_a_windows_own_time(pg) -> None:
    from datetime import timedelta

    await _index(pg, A, MAIN)
    [first, *_rest] = _windows(pg.cur)
    owner = {"reader_person_id": pg.owner[A]}

    later = await turn_windows.search_windows(
        QUERY,
        tenant_id=A,
        limit=10,
        query_embedding=fake_embed(QUERY),
        since=first["ended_at"] + timedelta(seconds=1),
        **owner,
    )
    assert first["id"] not in {h["id"] for h in later}
    assert later


@pytest.mark.integration
async def test_without_an_embedding_the_keyword_leg_answers_alone(pg) -> None:
    await _index(pg, A, MAIN)

    hits = await turn_windows.search_windows(
        QUERY, tenant_id=A, limit=5, reader_person_id=pg.owner[A], embed_missing=False
    )

    assert hits
    assert all(h["similarity"] is None for h in hits)


@pytest.mark.integration
async def test_a_search_needs_a_tenant() -> None:
    with pytest.raises(ValueError):
        await turn_windows.search_windows(QUERY, tenant_id="", limit=5)
