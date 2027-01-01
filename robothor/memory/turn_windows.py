"""Turn windows — conversation recalled by the exchange that holds the answer.

A conversation segment (``robothor.memory.segments``) embeds up to ~4,000
characters as one vector, so a detail deep in a long answer is diluted in it,
and a segment too long for the context is cut. A *window* is the unit
conversation recall searches, scores and returns instead: one exchange (a user
turn and the assistant's reply), and a long exchange split into small,
overlapping windows. Each window is short enough for the reranker to read
whole and for the recall context to hold whole, so the text the reranker
scored is the text the agent reads.

:func:`turn_windows` is the pure rule. No LLM call, no database.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from robothor.memory.segments import _ROLE_LABELS, Turn, _cut, _line

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from datetime import datetime

#: Most characters of one window's text, its opening line included. Short
#: enough that the reranker reads it whole and several fit one recall context
#: (``ROBOTHOR_MEMORY_RECALL_CONTEXT_CHARS``, 4,000 by default).
WINDOW_MAX_CHARS = 1200
#: Characters a window repeats from the end of the one before it in the same
#: exchange, so a sentence on the boundary is whole in one of them.
WINDOW_OVERLAP_CHARS = 200
#: Characters of the exchange's first line a continuation window opens with,
#: so the part of a long answer it holds still says what was asked.
WINDOW_OPENING_CHARS = 160
#: Ends the opening a continuation window repeats.
WINDOW_CONTINUED = " […]\n"


@dataclass(frozen=True)
class Window:
    """One window of one exchange.

    ``text`` is ``prefix`` (empty for an exchange's first window; else the
    exchange's opening line, clipped, then :data:`WINDOW_CONTINUED`) followed
    by the exchange text from ``start_char`` to ``end_char``. The exchange
    text is its turns, one per line, labelled as a segment labels them.
    ``exchange_ref`` is the message id of the exchange's first turn;
    ``start_ref`` / ``end_ref`` the first and last turn the body covers.
    """

    exchange_ref: int
    exchange_part: int
    start_ref: int
    end_ref: int
    start_char: int
    end_char: int
    prefix: str
    body: str
    speakers: tuple[str, ...]
    started_at: datetime | None
    ended_at: datetime | None

    @property
    def text(self) -> str:
        return self.prefix + self.body

    @property
    def prefix_chars(self) -> int:
        return len(self.prefix)


def _exchanges(turns: Sequence[Turn]) -> list[list[Turn]]:
    """Turns grouped into exchanges: each user turn opens one; turns before
    the first user turn are an exchange of their own."""
    out: list[list[Turn]] = []
    for turn in turns:
        if turn.role == "user" or not out:
            out.append([turn])
        else:
            out[-1].append(turn)
    return out


def _opening(first_line: str) -> str:
    """The exchange's first line, clipped at a word to the opening's size."""
    line = " ".join(first_line.split())
    if len(line) <= WINDOW_OPENING_CHARS:
        return line
    cut = line[: WINDOW_OPENING_CHARS - 1]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,.;:") + "…"


def _next_start(text: str, end: int) -> int:
    """Where the next window starts: up to the overlap before ``end``, after a space."""
    lo = max(0, end - WINDOW_OVERLAP_CHARS)
    for i in range(lo, end):
        if i > 0 and text[i - 1].isspace() and not text[i].isspace():
            return i
    return end


def _spans(text: str, prefix_room: int) -> list[tuple[int, int]]:
    """``(start, end)`` of each window body over ``text``."""
    if len(text) <= WINDOW_MAX_CHARS:
        return [(0, len(text))]
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        limit = WINDOW_MAX_CHARS - (prefix_room if spans else 0)
        if len(text) - start <= limit:
            spans.append((start, len(text)))
            return spans
        end = _cut(text, start + limit // 2, start + limit)
        spans.append((start, end))
        nxt = _next_start(text, end)
        start = nxt if nxt > start else end


def _exchange_windows(turns: list[Turn]) -> list[Window]:
    lines = [_line(t) for t in turns]
    text = "\n".join(lines)
    # Where each turn's line starts in the exchange text.
    starts: list[int] = []
    pos = 0
    for line in lines:
        starts.append(pos)
        pos += len(line) + 1
    prefix = _opening(lines[0]) + WINDOW_CONTINUED
    out: list[Window] = []
    for part, (lo, hi) in enumerate(_spans(text, len(prefix))):
        covered = [
            t
            for t, s, line in zip(turns, starts, lines, strict=True)
            if s < hi and s + len(line) > lo
        ]
        speakers = tuple(dict.fromkeys(t.role for t in covered))
        out.append(
            Window(
                exchange_ref=turns[0].ref,
                exchange_part=part,
                start_ref=covered[0].ref,
                end_ref=covered[-1].ref,
                start_char=lo,
                end_char=hi,
                prefix=prefix if part else "",
                body=text[lo:hi],
                speakers=speakers,
                started_at=covered[0].at,
                ended_at=covered[-1].at,
            )
        )
    return out


def turn_windows(turns: Sequence[Turn]) -> list[Window]:
    """The windows of a run of conversation turns, in conversation order.

    Only ``user`` and ``assistant`` turns with text count, as for segments.
    Each user turn starts an exchange, which runs to the next user turn;
    turns before the first user turn are an exchange of their own. An
    exchange of at most :data:`WINDOW_MAX_CHARS` is one window. A longer one
    is split into windows of at most that many characters, each cut after a
    paragraph break, else a sentence end, else a space in its second half,
    each starting up to :data:`WINDOW_OVERLAP_CHARS` before the last one
    ended (at a word), and every one after the first opening with the
    exchange's first line, clipped to :data:`WINDOW_OPENING_CHARS`.
    """
    kept = [t for t in turns if t.role in _ROLE_LABELS and t.text and t.text.strip()]
    return [w for exchange in _exchanges(kept) for w in _exchange_windows(exchange)]


# ── Storage ─────────────────────────────────────────────────────────────────

#: A window's segment: the one holding its exchange's first turn (the last
#: segment starting at or before it; part 0 of a long turn split in parts).
_INSERT_WINDOW = """
    INSERT INTO memory_segment_windows (
        segment_id, conversation_seq, exchange_ref, exchange_part,
        start_ref, end_ref, start_char, end_char, prefix_chars, speakers,
        started_at, ended_at, text, embedding
    )
    SELECT s.id, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector
    FROM memory_segments s
    WHERE s.tenant_id = %s AND s.source_kind = 'conversation' AND s.source_ref = %s
      AND s.start_ref <= %s
    ORDER BY s.start_ref DESC, s.part ASC
    LIMIT 1
"""

_OF_CONVERSATION = """
    memory_segments s
    WHERE w.segment_id = s.id
      AND s.tenant_id = %s AND s.source_kind = 'conversation' AND s.source_ref = %s
"""


def restore_window_order(cur: Any, tenant_id: str, session_key: str) -> None:
    """Reserve a gap where a removed turn used to separate two exchanges.

    A repair can replace an earlier span without rewriting later segments.
    Reorder the retained windows under the conversation lock. A later append
    respects the same gaps without resequencing this entire conversation.
    """
    cur.execute(
        """
        WITH gaps AS MATERIALIZED (
            SELECT m.id FROM chat_sessions c JOIN chat_messages m ON m.session_id=c.id
            WHERE c.tenant_id=%s AND c.session_key=%s AND m.memory_withdrawn_at IS NOT NULL
        ), timeline AS (
            SELECT w.id, w.exchange_ref, w.exchange_part
            FROM memory_segment_windows w JOIN memory_segments s ON w.segment_id=s.id
            WHERE EXISTS (SELECT FROM gaps) AND s.tenant_id=%s
              AND s.source_kind='conversation' AND s.source_ref=%s
            UNION ALL SELECT NULL, id, -1 FROM gaps
        ), marked AS (
            SELECT *, lead(id) OVER (ORDER BY exchange_ref, exchange_part, id) AS next_id
            FROM timeline
        ), positions AS (
            -- Keep one empty position per break, even if both question and reply went.
            SELECT id, row_number() OVER (ORDER BY exchange_ref, exchange_part, id) - 1 AS seq
            FROM marked WHERE id IS NOT NULL OR next_id IS NOT NULL
        )
        UPDATE memory_segment_windows w SET conversation_seq=p.seq
        FROM positions p WHERE w.id=p.id AND w.conversation_seq<>p.seq
        """,
        (tenant_id, session_key, tenant_id, session_key),
    )


def write_windows(
    cur: Any,
    tenant_id: str,
    session_key: str,
    exchange_start: int | None,
    windows: Sequence[Window],
    vectors: Sequence[Sequence[float] | None],
) -> int:
    """Replace a conversation's windows from ``exchange_start`` on (None: all).

    Runs on the caller's cursor, inside its transaction and under its
    per-conversation lock (``segments._write_segments``, the backfill).
    The windows before ``exchange_start`` keep their positions; the new ones
    take the positions after them, in order. A window with no segment at or
    before its exchange (a turn no segment covers) is not stored. Returns the
    windows stored.
    """
    if exchange_start is None:
        cur.execute(
            f"DELETE FROM memory_segment_windows w USING {_OF_CONVERSATION}",  # noqa: S608
            (tenant_id, session_key),
        )
    else:
        cur.execute(
            f"DELETE FROM memory_segment_windows w USING {_OF_CONVERSATION} "  # noqa: S608
            "AND w.exchange_ref >= %s",
            (tenant_id, session_key, exchange_start),
        )
    # When rewriting a tail only the gaps after the retained prefix matter.
    # Global message ids include other chats. Consult this session alone.
    cur.execute(
        """
        WITH prior AS (
            SELECT COALESCE(MAX(w.conversation_seq) + 1, 0) AS seq, MAX(w.end_ref) AS last_ref
            FROM memory_segment_windows w JOIN memory_segments s ON s.id = w.segment_id
            WHERE s.tenant_id = %s AND s.source_kind = 'conversation' AND s.source_ref = %s
        )
        SELECT prior.seq, ARRAY(
            SELECT m.id FROM chat_sessions c JOIN chat_messages m ON m.session_id = c.id
            WHERE c.tenant_id = %s AND c.session_key = %s AND m.memory_withdrawn_at IS NOT NULL
              AND m.id > COALESCE(prior.last_ref, %s) AND m.id < %s ORDER BY m.id
        ) AS gaps FROM prior
        """,
        (
            tenant_id,
            session_key,
            tenant_id,
            session_key,
            windows[0].exchange_ref if windows else 0,
            windows[-1].exchange_ref if windows else 0,
        ),
    )
    row = cur.fetchone()
    seq, gaps = (row["seq"], row["gaps"]) if isinstance(row, dict) else row
    stored = 0
    crossed = 0
    for w, vec in zip(windows, vectors, strict=True):
        prior_gaps = bisect_left(gaps, w.exchange_ref)
        if prior_gaps > crossed:
            seq += 1
            crossed = prior_gaps
        cur.execute(
            _INSERT_WINDOW,
            (
                seq,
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
                w.text,
                list(vec) if vec is not None else None,
                tenant_id,
                session_key,
                w.exchange_ref,
            ),
        )
        if cur.rowcount:
            seq += 1
            stored += 1
    return stored


# ── Search ──────────────────────────────────────────────────────────────────

#: Candidates fetched per search leg before fusion (at least 3x the limit).
#: Wider than the segment store's 30: one long exchange has several windows.
WINDOW_SEARCH_CANDIDATES = 60

_WINDOW_COLUMNS = (
    "w.id, w.segment_id, w.text, w.conversation_seq, w.exchange_ref, w.exchange_part, "
    "w.start_ref, w.end_ref, w.start_char, w.end_char, w.prefix_chars, w.speakers, "
    "w.started_at, w.ended_at, s.topic, s.source_kind, s.source_ref, s.part, s.scope_kind"
)
#: Every window read joins its segment: the tenant and the reader rule are
#: the segment's (a window has neither of its own).
_JOINED = "memory_segment_windows w JOIN memory_segments s ON s.id = w.segment_id"


def _query_windows(
    query: str,
    embedding: Sequence[float] | None,
    *,
    tenant_id: str,
    fetch: int,
    where: str,
    params: list[Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Run both legs (sync; worker thread). Returns (dense rows, keyword rows)."""
    from psycopg2.extras import RealDictCursor

    from robothor.memory import segments
    from robothor.memory.vector_tuning import apply_hnsw_session

    dense: list[dict[str, Any]] = []
    with segments.get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        apply_hnsw_session(cur)
        if embedding is not None:
            vec = list(embedding)
            cur.execute(
                f"""
                SELECT {_WINDOW_COLUMNS}, 1 - (w.embedding <=> %s::vector) AS similarity
                FROM {_JOINED}
                WHERE s.tenant_id = %s AND w.embedding IS NOT NULL {where}
                ORDER BY w.embedding <=> %s::vector
                LIMIT %s
                """,  # noqa: S608 - fixed fragments; values are parameters
                (vec, tenant_id, *params, vec, fetch),
            )
            dense = sorted(
                (dict(r) for r in cur.fetchall()),
                key=lambda r: (-float(r["similarity"]), r["id"]),
            )
        cur.execute(
            f"""
            SELECT {_WINDOW_COLUMNS}, ts_rank_cd(w.tsv, q.q, 1 | 32) AS keyword_rank
            FROM {_JOINED}, (SELECT {segments._OR_TSQUERY} AS q) q
            WHERE s.tenant_id = %s AND q.q IS NOT NULL
              AND w.tsv @@ q.q {where}
            ORDER BY keyword_rank DESC, w.id
            LIMIT %s
            """,  # noqa: S608 - fixed fragments; values are parameters
            (query, tenant_id, *params, fetch),
        )
        keyword = [dict(r) for r in cur.fetchall()]
        conn.commit()
    return dense, keyword


def _hit(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "kind": "segment",
        "source": "segment",
        "text": row["text"],
        "topic": row["topic"],
        "source_kind": row["source_kind"],
        "source_ref": row["source_ref"],
        "start_ref": int(row["start_ref"]),
        "end_ref": int(row["end_ref"]),
        "part": int(row["part"]),
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "scope_kind": row["scope_kind"],
        "segment_id": int(row["segment_id"]),
        "conversation_seq": int(row["conversation_seq"]),
        "exchange_ref": int(row["exchange_ref"]),
        "exchange_part": int(row["exchange_part"]),
        "start_char": int(row["start_char"]),
        "end_char": int(row["end_char"]),
        "prefix_chars": int(row["prefix_chars"]),
        "speakers": list(row["speakers"] or []),
        "similarity": None,
        "keyword_rank": None,
        "rrf_score": 0.0,
    }


def _fuse(
    dense: list[dict[str, Any]], keyword: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    from robothor.memory.fusion import rrf_fuse

    hits: dict[int, dict[str, Any]] = {}
    for row in dense:
        hit = hits.setdefault(int(row["id"]), _hit(row))
        hit["similarity"] = round(float(row["similarity"]), 6)
    for row in keyword:
        hit = hits.setdefault(int(row["id"]), _hit(row))
        hit["keyword_rank"] = round(float(row["keyword_rank"]), 6)
    ranked = [
        [hits[int(r["id"])] for r in dense],
        [hits[int(r["id"])] for r in keyword],
    ]
    return rrf_fuse(ranked, key=lambda h: h["id"])[:limit]


async def search_windows(
    query: str,
    *,
    tenant_id: str,
    limit: int = 10,
    reader_person_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    query_embedding: Sequence[float] | None = None,
    room_ids: Iterable[str] | None = None,
    embed_missing: bool = True,
    reader_user_id: str | None = None,
) -> list[dict[str, Any]]:
    """Search one tenant's conversation windows: dense + keyword, fused by RRF.

    The arguments and the reader rule are ``segments.search_segments``'s: the
    rule is applied to each window's segment, joined on every read, so a
    window is returned to exactly the readers its segment is returned to.
    ``since`` / ``until`` bound the window's own event time.

    Each hit has a segment hit's keys (``id`` is the window's, ``kind`` and
    ``source`` "segment", ``text`` the window's whole text, ``start_ref`` /
    ``end_ref`` / ``started_at`` / ``ended_at`` the window's, ``topic`` /
    ``part`` / ``scope_kind`` its segment's), plus ``segment_id``,
    ``conversation_seq``, ``exchange_ref``, ``exchange_part``, ``start_char``,
    ``end_char``, ``prefix_chars`` and ``speakers``. Best first.
    """
    import asyncio

    import httpx

    from robothor.memory import segments

    if not tenant_id:
        raise ValueError("search_windows needs a tenant_id")
    if limit <= 0:
        return []
    embedding = query_embedding
    if embedding is None and embed_missing:
        try:
            embedding = await segments._embed_query(query)
        except httpx.HTTPError as e:
            segments.logger.warning(
                "search_windows: embedding failed (%s); keyword leg only", type(e).__name__
            )
            embedding = None
    where, params = segments._filters(
        reader_person_id=reader_person_id,
        reader_user_id=reader_user_id,
        since=since,
        until=until,
        room_ids=room_ids,
        segment="s.",
        timed="w.",
    )
    dense, keyword = await asyncio.to_thread(
        _query_windows,
        query,
        embedding,
        tenant_id=tenant_id,
        fetch=max(WINDOW_SEARCH_CANDIDATES, limit * 3),
        where=where,
        params=params,
    )
    return _fuse(dense, keyword, limit)


# ── Neighbours ──────────────────────────────────────────────────────────────


def _is_window(row: dict[str, Any]) -> bool:
    # A window the packer cut no longer holds its whole body: it stays apart.
    return (
        row.get("kind") == "segment"
        and row.get("conversation_seq") is not None
        and not row.get("truncated")
    )


def _text_of(row: dict[str, Any]) -> str:
    """A row's text, under whichever key its surface uses (``recall.row_chars``)."""
    return str(row.get("fact_text") or row.get("text") or "")


def _joined(text: str, prev: dict[str, Any], nxt: dict[str, Any]) -> str:
    """``text`` (which ends with window ``prev``) followed by its next window
    ``nxt``: within one exchange, ``nxt``'s body past the overlap; across two,
    a new line and ``nxt``'s whole text."""
    text_n = _text_of(nxt)
    if prev.get("exchange_ref") == nxt.get("exchange_ref"):
        body = text_n[int(nxt.get("prefix_chars") or 0) :]
        overlap = max(0, int(prev["end_char"]) - int(nxt["start_char"]))
        return text + body[overlap:]
    return f"{text}\n{text_n}"


def merge_neighbours(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` with each run of neighbouring windows of one conversation joined.

    Two window rows are neighbours when they come from the same conversation
    (``source_kind`` / ``source_ref``) and their ``conversation_seq`` differ
    by one. A run of neighbours becomes one row in the place of its
    best-ranked member (the first of them in ``rows``), keeping that member's
    identity and scores. Its text is the members' texts in conversation order,
    each overlap once (:func:`_joined`): it holds every word each member was
    scored on, and nothing else. ``window_ids`` lists the members;
    ``start_ref`` / ``started_at`` are the first's, ``end_ref`` /
    ``ended_at`` the last's. Every other row passes through in its place.
    """
    place = {id(r): i for i, r in enumerate(rows)}
    by_conv: dict[tuple[Any, Any], dict[int, dict[str, Any]]] = {}
    for row in rows:
        if _is_window(row):
            key = (row.get("source_kind"), row.get("source_ref"))
            by_conv.setdefault(key, {}).setdefault(int(row["conversation_seq"]), row)
    replace: dict[int, dict[str, Any] | None] = {}
    for members in by_conv.values():
        runs: list[list[int]] = []
        for seq in sorted(members):
            if runs and seq == runs[-1][-1] + 1:
                runs[-1].append(seq)
            else:
                runs.append([seq])
        for run in runs:
            if len(run) < 2:
                continue
            ordered = [members[s] for s in run]
            best = min(ordered, key=lambda r: place[id(r)])
            text = _text_of(ordered[0])
            for prev, nxt in zip(ordered, ordered[1:], strict=False):
                text = _joined(text, prev, nxt)
            merged = dict(best)
            for field in ("fact_text", "text", "content"):
                if field in merged:
                    merged[field] = text
            merged.update(
                window_ids=[r["id"] for r in ordered],
                start_ref=ordered[0].get("start_ref"),
                end_ref=ordered[-1].get("end_ref"),
                started_at=ordered[0].get("started_at"),
                ended_at=ordered[-1].get("ended_at"),
            )
            for r in ordered:
                replace[id(r)] = merged if r is best else None
    out: list[dict[str, Any]] = []
    for row in rows:
        if id(row) not in replace:
            out.append(row)
        elif (merged_row := replace[id(row)]) is not None:
            out.append(merged_row)
    return out
