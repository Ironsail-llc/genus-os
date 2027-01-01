"""Withdraw proven chat turns from derived memory while retaining chat history."""

from __future__ import annotations

import json
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import groupby
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from robothor.memory.segments import Segment
    from robothor.memory.turn_windows import Window


def trusted_source_refs(
    source_type: str, source_content: str, metadata: dict[str, Any] | str
) -> tuple[str, list[int]] | None:
    """Accept only the exact provenance emitted by conversation ingest."""
    if source_type != "conversation":
        return None
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            return None
    if not isinstance(metadata, dict) or metadata.get("extraction") != "conversation":
        return None
    source = metadata.get("source")
    if not isinstance(source, dict) or source.get("kind") != "conversation":
        return None
    ref = source.get("ref")
    refs = source.get("turn_refs")
    if not isinstance(ref, str) or not ref or not isinstance(refs, list) or not refs:
        return None
    if len(refs) > 20 or any(type(value) is not int or value < 1 for value in refs):
        return None
    if len(set(refs)) != len(refs):
        return None
    start, end = min(refs), max(refs)
    if type(source.get("start_ref")) is not int or type(source.get("end_ref")) is not int:
        return None
    if source["start_ref"] != start or source["end_ref"] != end:
        return None
    if not isinstance(source_content, str):
        return None
    try:
        prefix, span = source_content.rsplit("#", 1)
        first, last = (int(value) for value in span.split("-", 1))
    except ValueError:
        return None
    if prefix != f"conversation:{ref}" or first > start or last < end or first < 1:
        return None
    return ref, sorted(refs)


def source_write_allowed(
    cur: Any,
    *,
    tenant_id: str,
    source_type: str,
    source_content: str,
    metadata: dict[str, Any],
) -> bool:
    """Lock and recheck every source turn until the enclosing fact write commits."""
    source = trusted_source_refs(source_type, source_content, metadata)
    if source is None:
        return not (
            source_type == "conversation"
            and (
                (isinstance(source_content, str) and source_content.startswith("conversation:"))
                or (isinstance(metadata, dict) and metadata.get("extraction") == "conversation")
            )
        )
    from robothor.memory.withdrawal import lock_source_write

    lock_source_write(cur, tenant_id)
    ref, refs = source
    cur.execute(
        "SELECT id FROM chat_sessions WHERE tenant_id = %s AND session_key = %s",
        (tenant_id, ref),
    )
    session = cur.fetchone()
    if session is None:
        return False
    cur.execute(
        "SELECT id, memory_withdrawn_at FROM chat_messages "
        "WHERE session_id = %s AND id = ANY(%s::bigint[]) "
        "FOR SHARE",
        (session[0], refs),
    )
    rows = cur.fetchall()
    return len(rows) == len(refs) and all(int(row[0]) in refs and row[1] is None for row in rows)


@dataclass(frozen=True)
class TurnEvidence:
    """The exact cited conversation and the adjacent replies that can repeat it."""

    ref: str
    session_id: int
    ids: list[int]
    user_words: dict[int, str]
    previously_withheld: tuple[int, ...] = ()

    @property
    def linked_ids(self) -> list[int]:
        """All proven links for matching copies. Only ids need source repair."""
        return sorted(set(self.ids).union(self.previously_withheld))

    def separate_statement(self, refs: list[int], original: str, candidate: str) -> bool:
        """Prove distinct complete user sentences without guessing at paraphrases."""
        if len(refs) != 1 or candidate.strip().casefold() == original.strip().casefold():
            return False
        words = self.user_words.get(refs[0], "")
        sentences = {s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", words)}
        return original.strip() in sentences and candidate.strip() in sentences


def fact_source_turns(cur: Any, *, tenant_id: str, fact_id: int, lock: bool) -> TurnEvidence | None:
    """Use identical provenance checks for preview and for locked withdrawal."""
    suffix = " FOR UPDATE" if lock else ""
    cur.execute(
        "SELECT source_type, source_content, metadata FROM memory_facts "
        "WHERE tenant_id = %s AND id = %s" + suffix,
        (tenant_id, fact_id),
    )
    row = cur.fetchone()
    if row is None:
        return None
    source = trusted_source_refs(*row)
    if source is None:
        return None
    ref, refs = source
    if lock:
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"memory_segments:{tenant_id}:conversation:{ref}",),
        )
    cur.execute(
        "SELECT id FROM chat_sessions WHERE tenant_id = %s AND session_key = %s",
        (tenant_id, ref),
    )
    session = cur.fetchone()
    if session is None:
        return None
    session_id = int(session[0])
    cur.execute(
        "SELECT id, message, memory_withdrawn_at FROM chat_messages "
        "WHERE session_id = %s AND id = ANY(%s::bigint[])" + suffix,
        (session_id, refs),
    )
    rows = cur.fetchall()
    if {int(item[0]) for item in rows} != set(refs):
        return None
    # Other statements can survive a first withdrawal on this message.
    # Keep its provenance for matching copies without withdrawing it twice.
    user_words: dict[int, str] = {}
    prior = {int(mid) for mid, _, withdrawn in rows if withdrawn is not None}
    withheld = set(refs) - prior
    for turn_id, message, withdrawn in rows:
        message = json.loads(message) if isinstance(message, str) else message
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        if isinstance(message.get("content"), str):
            user_words[int(turn_id)] = message["content"]
        cur.execute(
            "SELECT id, message, memory_withdrawn_at FROM chat_messages "
            "WHERE session_id = %s AND id > %s "
            "ORDER BY id LIMIT 1" + suffix,
            (session_id, turn_id),
        )
        next_row = cur.fetchone()
        # Never attach a new live reply to a previously withdrawn message.
        if next_row is None or (withdrawn is not None and next_row[2] is None):
            continue
        following = next_row[1]
        following = json.loads(following) if isinstance(following, str) else following
        if (
            isinstance(following, dict)
            and following.get("role") == "assistant"
            and following.get("origin") != "channel_bus"
        ):
            if next_row[2] is None:
                withheld.add(int(next_row[0]))
            else:
                prior.add(int(next_row[0]))
    return TurnEvidence(ref, session_id, sorted(withheld), user_words, tuple(sorted(prior)))


def withdraw_fact_turns(cur: Any, *, tenant_id: str, fact_id: int) -> int:
    """Mark proven turns while retaining chat for display and audit."""
    turns = fact_source_turns(cur, tenant_id=tenant_id, fact_id=fact_id, lock=True)
    return withdraw_turns(cur, tenant_id, turns) if turns else 0


def withdraw_turns(cur: Any, tenant_id: str, turns: TurnEvidence) -> int:
    """Consume the locked evidence in the same transaction as the fact change."""
    ref, session_id, ids = turns.ref, turns.session_id, turns.ids
    if not ids:
        return 0
    withheld = set(ids)
    cur.execute(
        "SELECT start_ref, end_ref, person_id, scope_kind, scope_id "
        "FROM memory_segments s WHERE s.tenant_id = %s "
        "AND s.source_kind = 'conversation' AND s.source_ref = %s "
        "AND EXISTS (SELECT 1 FROM unnest(%s::bigint[]) AS r(id) "
        "WHERE r.id BETWEEN s.start_ref AND s.end_ref) FOR UPDATE",
        (tenant_id, ref, ids),
    )
    affected = cur.fetchall()
    # Only text-identical surviving windows can reuse an old vector. The
    # parent segment vector also described the removed text and must go.
    known: dict[str, str] = {}
    if affected:
        cur.execute(
            "SELECT w.text, w.embedding::text FROM memory_segment_windows w "
            "JOIN memory_segments s ON s.id = w.segment_id "
            "WHERE s.tenant_id = %s AND s.source_kind = 'conversation' AND s.source_ref = %s "
            "AND w.embedding IS NOT NULL AND EXISTS (SELECT 1 FROM unnest(%s::bigint[]) r(id) "
            "WHERE r.id BETWEEN s.start_ref AND s.end_ref) "
            "AND NOT EXISTS (SELECT 1 FROM unnest(%s::bigint[]) r(id) "
            "WHERE r.id BETWEEN w.start_ref AND w.end_ref)",
            (tenant_id, ref, ids, ids),
        )
        known = dict(cur.fetchall())
    cur.execute(
        "UPDATE chat_messages SET memory_withdrawn_at = COALESCE(memory_withdrawn_at, NOW()), "
        "embedding = NULL WHERE session_id = %s AND id = ANY(%s::bigint[])",
        (session_id, ids),
    )
    cur.execute(
        "DELETE FROM memory_segment_windows w USING memory_segments s "
        "WHERE w.segment_id = s.id AND s.tenant_id = %s AND s.source_kind = 'conversation' "
        "AND s.source_ref = %s AND EXISTS (SELECT 1 FROM unnest(%s::bigint[]) AS r(id) "
        "WHERE r.id BETWEEN w.start_ref AND w.end_ref)",
        (tenant_id, ref, ids),
    )
    cur.execute(
        "DELETE FROM memory_segments s WHERE s.tenant_id = %s "
        "AND s.source_kind = 'conversation' AND s.source_ref = %s "
        "AND EXISTS (SELECT 1 FROM unnest(%s::bigint[]) AS r(id) "
        "WHERE r.id BETWEEN s.start_ref AND s.end_ref)",
        (tenant_id, ref, ids),
    )
    _repair_affected(cur, tenant_id, ref, session_id, affected, withheld, known)
    if affected:
        from robothor.memory.turn_windows import restore_window_order

        restore_window_order(cur, tenant_id, ref)
    return len(ids)


def _repair_ranges(affected: list[Any]) -> list[tuple[int, int, tuple[Any, ...]]]:
    """Partition by ownership. Do not guess a reader on conflicting overlaps."""
    events: dict[int, Counter[tuple[Any, ...]]] = defaultdict(Counter)
    for start, end, *owner in affected:
        events[int(start)][tuple(owner)] += 1
        events[int(end) + 1][tuple(owner)] -= 1
    ranges = []
    active: Counter[tuple[Any, ...]] = Counter()
    previous = 0
    for point, changes in sorted(events.items()):
        if len(active) == 1:
            ranges.append((previous, point - 1, next(iter(active))))
        # Counter addition drops zero counts, including a split turn's last part.
        active += changes
        previous = point
    return ranges


def _repair_affected(
    cur: Any,
    tenant_id: str,
    ref: str,
    session_id: int,
    affected: list[Any],
    withheld: set[int],
    known: dict[str, str],
) -> None:
    """Repair bounded pages under the same transaction and conversation lock."""
    if not affected:
        return
    from robothor.memory import segments, turn_windows

    ranges = _repair_ranges(affected)
    removed = sorted(withheld)
    cur.execute(
        "SELECT COALESCE(MAX(w.conversation_seq) + 1, 0) "
        "FROM memory_segment_windows w JOIN memory_segments s ON s.id = w.segment_id "
        "WHERE s.tenant_id = %s AND s.source_kind = 'conversation' AND s.source_ref = %s",
        (tenant_id, ref),
    )
    sequence = int(cur.fetchone()[0])
    for offset in range(0, len(ranges), 128):
        page = ranges[offset : offset + 128]
        cur.execute(
            """
            SELECT r.n, m.id, m.message, m.created_at, m.embedding
            FROM unnest(%s::bigint[], %s::bigint[]) WITH ORDINALITY AS r(lo, hi, n)
            CROSS JOIN LATERAL (
                SELECT id, message, created_at, embedding::text AS embedding
                FROM chat_messages WHERE session_id = %s AND id BETWEEN r.lo AND r.hi
                AND memory_withdrawn_at IS NULL
            ) m ORDER BY r.n, m.id
            """,
            ([lo for lo, _, _ in page], [hi for _, hi, _ in page], session_id),
        )
        rows = cur.fetchall()
        pieces: list[tuple[Segment, tuple[Any, ...]]] = []
        windows = []
        # No segment or window may bridge a withdrawn row or a scope boundary.
        for (number, _), group in groupby(rows, key=lambda r: (r[0], bisect_left(removed, r[1]))):
            owner = page[number - 1][2]
            turns = segments._turns_of(
                dict(zip(("id", "message", "created_at", "embedding"), row[1:], strict=True))
                for row in group
            )
            if not turns:
                continue
            rebuilt = segments.segment_turns(turns) or [segments.Segment(tuple(turns))]
            pieces.extend((segment, owner) for segment in rebuilt)
            windows.extend(turn_windows.turn_windows(turns))
        sequence += _store_repair(cur, tenant_id, ref, session_id, pieces, windows, sequence, known)


def _store_repair(
    cur: Any,
    tenant_id: str,
    ref: str,
    session_id: int,
    pieces: list[tuple[Segment, tuple[Any, ...]]],
    windows: list[Window],
    sequence: int,
    known: dict[str, str],
) -> int:
    """Attach windows to their exact new parent. Combined vectors are obsolete."""
    from psycopg2.extras import execute_values

    if not pieces:
        return 0
    inserted = execute_values(
        cur,
        "INSERT INTO memory_segments (tenant_id, source_kind, source_ref, "
        "start_ref, end_ref, part, started_at, ended_at, topic, text, "
        "person_id, scope_kind, scope_id, chat_session_id) VALUES %s "
        "ON CONFLICT DO NOTHING RETURNING start_ref, part, id",
        [
            (
                tenant_id,
                "conversation",
                ref,
                s.start_ref,
                s.end_ref,
                s.part,
                s.started_at,
                s.ended_at,
                s.topic,
                s.text,
                *owner,
                session_id,
            )
            for s, owner in pieces
        ],
        fetch=True,
    )
    parents = {(start, part): sid for start, part, sid in inserted}
    exchanges: dict[int, int] = {}
    for segment, _ in pieces:
        parent = parents.get((segment.start_ref, segment.part))
        if parent is not None:
            for turn in segment.turns:
                exchanges.setdefault(turn.ref, parent)
    rows: list[tuple[Any, ...]] = []
    for w in windows:
        if w.exchange_ref in exchanges:
            rows.append(
                (
                    exchanges[w.exchange_ref],
                    sequence + len(rows),
                    w.exchange_ref,
                    w.exchange_part,
                    w.start_ref,
                    w.end_ref,
                    w.start_char,
                    w.end_char,
                    w.prefix_chars,
                    list(w.speakers),
                    w.started_at,
                    w.ended_at,
                    known.get(w.text),
                    w.text,
                )
            )
    if rows:
        execute_values(
            cur,
            "INSERT INTO memory_segment_windows (segment_id, conversation_seq, "
            "exchange_ref, exchange_part, start_ref, end_ref, start_char, end_char, "
            "prefix_chars, speakers, started_at, ended_at, embedding, text) VALUES %s",
            rows,
        )
    return len(rows)


def source_turns_available(cur: Any, session_id: int, refs: list[int]) -> bool:
    """Revalidate an indexer's source IDs after taking its advisory lock."""
    if not refs:
        return True
    cur.execute(
        "SELECT count(*) FROM chat_messages WHERE session_id = %s "
        "AND id = ANY(%s::bigint[]) AND memory_withdrawn_at IS NULL",
        (session_id, refs),
    )
    return int(cur.fetchone()[0]) == len(set(refs))
