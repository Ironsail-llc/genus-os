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

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from robothor.memory.segments import _ROLE_LABELS, Turn, _cut, _line

if TYPE_CHECKING:
    from collections.abc import Sequence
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
            t for t, s, line in zip(turns, starts, lines, strict=True) if s < hi and s + len(line) > lo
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
        tenant_id, segment_id, conversation_seq, exchange_ref, exchange_part,
        start_ref, end_ref, start_char, end_char, prefix_chars, speakers,
        started_at, ended_at, text, embedding
    )
    SELECT s.tenant_id, s.id, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector
    FROM memory_segments s
    WHERE s.tenant_id = %s AND s.source_kind = 'conversation' AND s.source_ref = %s
      AND s.start_ref <= %s
    ORDER BY s.start_ref DESC, s.part ASC
    LIMIT 1
"""

_OF_CONVERSATION = """
    memory_segments s
    WHERE w.segment_id = s.id AND s.tenant_id = w.tenant_id
      AND s.tenant_id = %s AND s.source_kind = 'conversation' AND s.source_ref = %s
"""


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
    cur.execute(
        "SELECT COALESCE(MAX(w.conversation_seq) + 1, 0) FROM memory_segment_windows w "
        "JOIN memory_segments s ON s.id = w.segment_id AND s.tenant_id = w.tenant_id "
        "WHERE s.tenant_id = %s AND s.source_kind = 'conversation' AND s.source_ref = %s",
        (tenant_id, session_key),
    )
    row = cur.fetchone()
    seq = int(row[0] if not isinstance(row, dict) else next(iter(row.values())))
    stored = 0
    for w, vec in zip(windows, vectors, strict=True):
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
