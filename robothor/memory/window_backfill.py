"""Give conversations indexed before windows existed their windows.

Indexing writes a conversation's windows beside its segments
(``segments.index_conversation``), but only from the exchange its last
segment holds: a conversation whose segments were written before windows
existed has no windows for its earlier exchanges, and conversation recall,
which searches windows, does not reach them. This job rebuilds them.

A conversation needs it when its first segment has no window: indexing
always writes one there, for whichever exchange the conversation's first
indexed turn opens. For each such conversation of the tenant, one at a
time: its turns within retention (up to the last one its segments cover)
are read and redacted, cut into windows (``turn_windows.turn_windows``), the
windows whose text is already stored keep their vectors, the rest are
embedded, and the conversation's windows are replaced in one transaction
under the indexer's per-conversation lock. If the indexer covered more of the
conversation meanwhile, that conversation is left for the next run.

After withdrawal, the retained windows already have safe boundaries. For
these repairs fill only missing vectors on unchanged, existing rows.

Resumable with no cursor of its own: a rebuilt conversation no longer
matches, so an interrupted run's successor starts where it stopped. Dry run
by default: it reads and cuts, embeds and writes nothing, and reports what
applying would do.

    python -m robothor.memory.window_backfill --tenant <id>            # dry run
    python -m robothor.memory.window_backfill --tenant <id> --apply
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from psycopg2.extras import RealDictCursor

from robothor.memory import segments
from robothor.memory.turn_windows import Window, turn_windows, write_windows

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

#: Conversations one batch rebuilds.
DEFAULT_BATCH = 50


@dataclass
class _Plan:
    session_key: str
    covered_through: int
    windows: list[Window]
    known: dict[str, list[float]]
    source_refs: list[int]


def _pending(tenant_id: str, after: int, batch: int) -> list[tuple[int, str, bool]]:
    """Select missing windows and passages needing vectors after a withdrawal."""
    with segments.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            WITH first AS (
                SELECT DISTINCT ON (source_ref) id, source_ref
                FROM memory_segments
                WHERE tenant_id = %s AND source_kind = 'conversation'
                ORDER BY source_ref, start_ref, part
            ), repairs AS (
                SELECT DISTINCT s.source_ref FROM memory_segments s
                WHERE s.tenant_id = %s AND s.source_kind = 'conversation'
                  AND (s.embedding IS NULL OR EXISTS (
                      SELECT 1 FROM memory_segment_windows w
                      WHERE w.segment_id=s.id AND w.embedding IS NULL))
                  AND EXISTS (SELECT 1 FROM chat_messages m
                      WHERE m.session_id=s.chat_session_id AND m.memory_withdrawn_at IS NOT NULL)
            )
            SELECT first.id, first.source_ref, repairs.source_ref IS NOT NULL
            FROM first LEFT JOIN repairs USING (source_ref)
            WHERE first.id > %s
              AND (repairs.source_ref IS NOT NULL OR NOT EXISTS (
                  SELECT 1 FROM memory_segment_windows w WHERE w.segment_id = first.id))
            ORDER BY first.id
            LIMIT %s
            """,
            (tenant_id, tenant_id, after, batch + 1),
        )
        return [(int(i), str(k), bool(repair)) for i, k, repair in cur.fetchall()]


def _missing(tenant_id: str, key: str, days: int) -> list[tuple[int, int | None, str]]:
    """Embed only retained text, without joining across a withdrawal or a scope."""
    with segments.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            WITH kept AS (
                SELECT id, text, embedding IS NULL AS missing FROM memory_segments
                WHERE tenant_id=%s AND source_kind='conversation' AND source_ref=%s
                  AND (ended_at IS NULL OR ended_at >= now() - make_interval(days => %s))
            )
            SELECT id, NULL::bigint, text FROM kept WHERE missing
            UNION ALL
            SELECT s.id, w.id, w.text FROM kept s
            JOIN memory_segment_windows w ON w.segment_id=s.id
            WHERE w.embedding IS NULL
            """,
            (tenant_id, key, days),
        )
        return list(cur.fetchall())


def _fill_missing(
    tenant_id: str,
    key: str,
    rows: list[tuple[int, int | None, str]],
    vectors: dict[str, list[float] | None],
) -> int:
    """An edit in flight can remove or replace rows. Never recreate them here."""
    saved: set[str] = set()
    with segments.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"memory_segments:{tenant_id}:conversation:{key}",),
        )
        for sid, wid, text in rows:
            vector = vectors.get(text)
            if not vector:
                continue
            if wid is None:
                cur.execute(
                    "UPDATE memory_segments SET embedding=%s::vector "
                    "WHERE tenant_id=%s AND source_kind='conversation' AND source_ref=%s "
                    "AND id=%s AND text=%s AND embedding IS NULL",
                    (vector, tenant_id, key, sid, text),
                )
            else:
                cur.execute(
                    "UPDATE memory_segment_windows w SET embedding=%s::vector "
                    "FROM memory_segments s WHERE s.tenant_id=%s AND s.source_kind='conversation' "
                    "AND s.source_ref=%s AND s.id=%s AND s.id=w.segment_id AND w.id=%s "
                    "AND w.text=%s AND w.embedding IS NULL",
                    (vector, tenant_id, key, sid, wid, text),
                )
            if cur.rowcount:
                saved.add(text)
        conn.commit()
    return len(saved)


def _plan(tenant_id: str, session_key: str, retention_days: int) -> _Plan | None:
    """The windows one conversation should have (sync; worker thread)."""
    with segments.get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT MAX(s.end_ref) AS covered, MAX(c.id) AS session_id "
            "FROM memory_segments s JOIN chat_sessions c ON c.id = s.chat_session_id "
            "WHERE s.tenant_id = %s AND s.source_kind = 'conversation' AND s.source_ref = %s",
            (tenant_id, session_key),
        )
        row = cur.fetchone() or {}
        if row.get("covered") is None or row.get("session_id") is None:
            return None
        cur.execute(
            """
            SELECT id, message, created_at, embedding::text AS embedding
            FROM chat_messages
            WHERE session_id = %s AND memory_withdrawn_at IS NULL AND id <= %s
              AND created_at >= NOW() - make_interval(days => %s)
            ORDER BY id
            """,
            (row["session_id"], row["covered"], retention_days),
        )
        turns = segments._turns_of(cur.fetchall())
        withdrawn = segments._withdrawn_between(cur, int(row["session_id"]), turns)
        cur.execute(
            """
            SELECT w.text, w.embedding::text AS embedding
            FROM memory_segment_windows w
            JOIN memory_segments s ON s.id = w.segment_id
            WHERE s.tenant_id = %s AND s.source_kind = 'conversation' AND s.source_ref = %s
              AND w.embedding IS NOT NULL
            """,
            (tenant_id, session_key),
        )
        known = {
            r["text"]: v for r in cur.fetchall() if (v := segments._parse_vector(r["embedding"]))
        }
        conn.commit()
    windows = [w for run in segments._retained_runs(turns, withdrawn) for w in turn_windows(run)]
    return _Plan(session_key, int(row["covered"]), windows, known, [t.ref for t in turns])


def _write(tenant_id: str, plan: _Plan, vectors: list[list[float] | None]) -> bool:
    """Replace the conversation's windows, unless the indexer moved on (sync)."""
    with segments.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"memory_segments:{tenant_id}:conversation:{plan.session_key}",),
        )
        cur.execute(
            "SELECT MAX(end_ref) FROM memory_segments "
            "WHERE tenant_id = %s AND source_kind = 'conversation' AND source_ref = %s",
            (tenant_id, plan.session_key),
        )
        if cur.fetchone()[0] != plan.covered_through:
            conn.rollback()
            return False
        from robothor.memory.source_withdrawal import source_turns_available

        cur.execute(
            "SELECT id FROM chat_sessions WHERE tenant_id = %s AND session_key = %s",
            (tenant_id, plan.session_key),
        )
        session = cur.fetchone()
        if session is None or not source_turns_available(cur, int(session[0]), plan.source_refs):
            conn.rollback()
            return False
        write_windows(cur, tenant_id, plan.session_key, None, plan.windows, vectors)
        conn.commit()
        return True


async def backfill_windows(
    tenant_id: str,
    *,
    apply: bool = False,
    batch: int = DEFAULT_BATCH,
    max_batches: int | None = None,
    embed_batch: Callable[[list[str]], Awaitable[list[list[float] | None]]] | None = None,
    retention_days: int = segments.SEGMENT_RETENTION_DAYS,
) -> dict[str, Any]:
    """Report (dry run) or rebuild the windows of one tenant's older conversations.

    Works through every batch of ``batch`` conversations until none is left
    (or ``max_batches`` have run). Applied, each conversation is rebuilt and
    committed on its own. A dry run reads and cuts the same conversations and
    reports ``windows`` (that applying would store) and ``would_embed`` (the
    embedding inputs it would send); it embeds and writes nothing.
    """
    if not tenant_id:
        raise ValueError("backfill_windows needs a tenant_id")
    embed = embed_batch or segments._default_embed_batch
    report: dict[str, Any] = {
        "tenant_id": tenant_id,
        "dry_run": not apply,
        "batches": 0,
        "conversations": 0,
        "windows": 0,
        "would_embed": 0,
        "embedded": 0,
        "no_turns": 0,
        "changed_meanwhile": 0,
        "more": False,
    }
    after = 0
    while True:
        pending = await asyncio.to_thread(_pending, tenant_id, after, batch)
        report["batches"] += 1
        report["more"] = len(pending) > batch
        for first_id, key, repair in pending[:batch]:
            after = first_id
            if repair:
                rows = await asyncio.to_thread(_missing, tenant_id, key, retention_days)
                texts = list(dict.fromkeys(text for _, _, text in rows))
                report["conversations"] += 1
                report["windows"] += sum(wid is not None for _, wid, _ in rows)
                report["would_embed"] += len(texts)
                if apply and texts:
                    replacements = dict(zip(texts, await embed(texts), strict=True))
                    report["embedded"] += await asyncio.to_thread(
                        _fill_missing, tenant_id, key, rows, replacements
                    )
                continue
            plan = await asyncio.to_thread(_plan, tenant_id, key, retention_days)
            if plan is None or not plan.windows:
                report["no_turns"] += 1
                continue
            fresh = list(dict.fromkeys(w.text for w in plan.windows if w.text not in plan.known))
            report["conversations"] += 1
            report["windows"] += len(plan.windows)
            report["would_embed"] += len(fresh)
            if not apply:
                continue
            got = dict(zip(fresh, await embed(fresh), strict=True)) if fresh else {}
            vectors = [plan.known.get(w.text) or got.get(w.text) for w in plan.windows]
            if await asyncio.to_thread(_write, tenant_id, plan, vectors):
                report["embedded"] += len(fresh)
            else:
                report["changed_meanwhile"] += 1
        if not report["more"] or (max_batches is not None and report["batches"] >= max_batches):
            break
    logger.info("window backfill for %s: %s", tenant_id, report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m robothor.memory.window_backfill",
        description="Give conversations indexed before windows existed their windows.",
    )
    parser.add_argument("--tenant", required=True, help="The tenant to backfill.")
    parser.add_argument("--apply", action="store_true", help="Write; without it, a dry run.")
    parser.add_argument("--batch", type=int, default=DEFAULT_BATCH, help="Conversations a batch.")
    args = parser.parse_args(argv)
    from robothor.db.connection import tenant_scope

    with tenant_scope(args.tenant):
        report = asyncio.run(backfill_windows(args.tenant, apply=args.apply, batch=args.batch))
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
