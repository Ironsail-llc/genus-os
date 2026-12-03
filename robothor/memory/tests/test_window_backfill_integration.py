# ruff: noqa: F811 - pytest fixtures are imported and requested by name
"""The window backfill: conversations indexed before windows existed get theirs.

Indexing writes windows only from the exchange a conversation's last segment
holds, so a conversation whose segments predate windows has none for its
earlier exchanges until this job runs. Dry run by default (it reports and
writes nothing); applied, it rebuilds one conversation at a time and an
interrupted run's successor carries on where it stopped.

Scratch database migrated through the windows migration; embeddings are the
deterministic bag-of-words fake.
"""

from __future__ import annotations

from typing import Any

import pytest

from robothor.memory import segments, window_backfill
from robothor.memory.tests.test_segments import BIKE, DENTIST
from robothor.memory.tests.test_turn_windows_integration import (  # noqa: F401 - fixture
    MAIN,
    A,
    B,
    _recent,
    _say,
    _session,
    _windows,
    pg,
)


async def _indexed_before_windows(pg, tenant: str, key: str, pairs=BIKE + DENTIST) -> None:
    """A conversation indexed, then its windows removed: what an upgrade finds."""
    sid = _session(pg.cur, tenant, key)
    _say(pg.cur, sid, pairs, _recent())
    await segments.index_conversation(key, tenant_id=tenant, embed_batch=pg.embed)
    pg.cur.execute(
        "DELETE FROM memory_segment_windows WHERE segment_id IN "
        "(SELECT id FROM memory_segments WHERE tenant_id = %s AND source_ref = %s)",
        (tenant, key),
    )


def _texts(pg, tenant: str = A) -> list[str]:
    return [w["text"] for w in _windows(pg.cur, tenant)]


@pytest.mark.integration
async def test_a_dry_run_reports_what_it_would_write_and_writes_nothing(pg) -> None:
    await _indexed_before_windows(pg, A, MAIN)
    await _indexed_before_windows(pg, A, "telegram:1001", BIKE)
    pg.seen.clear()

    report = await window_backfill.backfill_windows(A, embed_batch=pg.embed)

    assert report["dry_run"] is True
    assert report["conversations"] == 2
    assert report["windows"] == 6
    assert report["would_embed"] == 6
    assert report["embedded"] == 0
    assert report["more"] is False
    assert _windows(pg.cur) == []
    assert pg.seen == []


@pytest.mark.integration
async def test_applied_it_writes_the_windows_indexing_would_have(pg) -> None:
    sid = _session(pg.cur, A, MAIN)
    _say(pg.cur, sid, BIKE + DENTIST, _recent())
    await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)
    expected = [
        (w["exchange_ref"], w["segment_id"], w["conversation_seq"], w["text"])
        for w in _windows(pg.cur)
    ]
    pg.cur.execute("DELETE FROM memory_segment_windows")

    report = await window_backfill.backfill_windows(A, apply=True, embed_batch=pg.embed)

    assert report["conversations"] == 1 and report["embedded"] == len(expected)
    got = [
        (w["exchange_ref"], w["segment_id"], w["conversation_seq"], w["text"])
        for w in _windows(pg.cur)
    ]
    assert got == expected
    assert all(w["embedded"] for w in _windows(pg.cur))


@pytest.mark.integration
async def test_a_second_run_finds_nothing_left(pg) -> None:
    await _indexed_before_windows(pg, A, MAIN)
    await window_backfill.backfill_windows(A, apply=True, embed_batch=pg.embed)
    before = _windows(pg.cur)
    pg.seen.clear()

    again = await window_backfill.backfill_windows(A, apply=True, embed_batch=pg.embed)

    assert again["conversations"] == 0
    assert _windows(pg.cur) == before
    assert pg.seen == []


@pytest.mark.integration
async def test_an_interrupted_run_is_resumed_by_the_next(pg) -> None:
    keys = [MAIN, "telegram:1001", "telegram:1002"]
    for key in keys:
        await _indexed_before_windows(pg, A, key, BIKE)

    first = await window_backfill.backfill_windows(
        A, apply=True, batch=1, max_batches=1, embed_batch=pg.embed
    )
    assert first["conversations"] == 1 and first["more"] is True
    rest = await window_backfill.backfill_windows(A, apply=True, embed_batch=pg.embed)

    assert rest["conversations"] == 2 and rest["more"] is False
    assert {w["source_ref"] for w in _windows(pg.cur)} == set(keys)


@pytest.mark.integration
async def test_it_works_on_one_tenant_only(pg) -> None:
    await _indexed_before_windows(pg, A, MAIN)
    await _indexed_before_windows(pg, B, MAIN)

    await window_backfill.backfill_windows(A, apply=True, embed_batch=pg.embed)

    assert _windows(pg.cur, A)
    assert _windows(pg.cur, B) == []


@pytest.mark.integration
async def test_an_existing_window_keeps_its_vector(pg) -> None:
    # Indexed after the upgrade at its tail only: its last exchange has a window.
    sid = _session(pg.cur, A, MAIN)
    _say(pg.cur, sid, BIKE + DENTIST, _recent())
    await segments.index_conversation(MAIN, tenant_id=A, embed_batch=pg.embed)
    pg.cur.execute(
        "DELETE FROM memory_segment_windows WHERE conversation_seq < 3 AND segment_id IN "
        "(SELECT id FROM memory_segments WHERE tenant_id = %s)",
        (A,),
    )
    [kept] = _texts(pg)
    pg.seen.clear()

    report = await window_backfill.backfill_windows(A, apply=True, embed_batch=pg.embed)

    assert report["embedded"] == 3
    assert kept not in pg.seen
    assert len(_texts(pg)) == 4


def test_the_command_line_is_a_dry_run_unless_told_to_apply(monkeypatch) -> None:
    calls: list[dict[str, Any]] = []

    async def fake(tenant_id: str, **kw: Any) -> dict[str, Any]:
        calls.append({"tenant_id": tenant_id, **kw})
        return {"tenant_id": tenant_id, "dry_run": not kw.get("apply")}

    monkeypatch.setattr(window_backfill, "backfill_windows", fake)

    window_backfill.main(["--tenant", "test-tenant-a"])
    window_backfill.main(["--tenant", "test-tenant-a", "--apply"])

    assert [c.get("apply", False) for c in calls] == [False, True]
