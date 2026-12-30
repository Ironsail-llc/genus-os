"""The recall-leg contract: named legs in, one fused candidate list out.

A **leg** is anything that turns a query into a ranked list of
:class:`Candidate` objects, best first: the vector and keyword legs over
``memory_facts``, conversation segments (``segment``, which the segment store
fuses from its own dense and keyword legs), graph activation, entity-graph
expansion, insights, episodes and chat turns. A leg must return:

- ``id`` and ``kind`` — together the identity of the item. The same fact found
  by two legs is merged; a fact and an episode that share an integer id are not.
- ``text`` — what the reranker reads.
- ``similarity`` if the leg has a cosine similarity (``None`` otherwise — the
  ranking never uses it, it is passed through for callers and logs).
- ``leg_scores[<leg name>]`` — the leg's own score on its own scale. Used only
  to choose which of that leg's candidates take a reserved place.
- ``payload`` — the row the caller will receive (``fact_text``, ``category``,
  ``created_at`` …), passed through untouched.

The leg does not set ``leg_ranks``: :func:`fuse` records each candidate's
position in every leg that returned it.

Ranking after fusion, in ``search_facts``:

1. :func:`fuse` — reciprocal rank fusion over every leg (``k`` = :data:`RRF_K`).
2. The reranker scores the head of the fused list on 0..1 (``rerank_score``).
3. The blend uses one relevance scale (``relevance``): the rerank score when
   there is one, else :func:`relevance_from_rank` of the fused rank.
4. :func:`apply_reserved` — a leg named in ``reserved`` keeps at least that
   many places in the final top-k whenever it returned anything, chosen by its
   own ``leg_scores`` (the graph leg, :data:`BEST_ROW_LEGS`, keeps its best
   that many rows), capped at :func:`max_reserved_picks` (``(limit-1)//2``)
   in total so the reranked head is never displaced. A multi-hop fact is by
   definition not similar to the query, so a query-document reranker would
   otherwise always discard it. To
   request places for a new leg, add it to ``RESERVED_PLACES`` in
   ``robothor/memory/facts.py`` (or pass ``reserved=`` when calling
   :func:`apply_reserved` directly).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

from robothor.memory.fusion import RRF_K

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

# Fused rank at which the rank-derived relevance falls to 0.5. Ten keeps the
# first page of a fused list clearly separated while the tail flattens out.
RANK_RELEVANCE_HALF = 10

_T = TypeVar("_T")

# The recall context cap's default: characters of memory text one recall
# returns. Recall fills it, reranked head first, then the remaining fused
# candidates in fused order; the reranker scores only its head
# (RERANK_MAX_CANDIDATES), so its cost does not grow. It was the router's
# DEFAULT_BUDGET_CHARS and keeps its value. The setting
# ROBOTHOR_MEMORY_RECALL_CONTEXT_CHARS (recall_context_chars) sets the cap.
RECALL_CONTEXT_CHARS = 4000


def recall_context_chars() -> int:
    """The recall context cap in characters, from the settings (read once per process)."""
    from robothor.settings import get_settings

    return int(get_settings().engine.recall_context_chars)


# The most rows a recall asks for when the caller names no limit; the
# character cap above normally binds first.
RECALL_FILL_ROWS = 50


def recall_limit(named: Any) -> int:
    """Rows to ask recall for: the caller's limit, else enough to fill the cap.

    A caller that names a limit gets at most that many rows; one that names
    none gets up to ``RECALL_FILL_ROWS``, cut by ``within_context_cap``. A named
    limit is bounded by ``RECALL_FILL_ROWS`` too: the cap holds no more than
    that, and the fill's work grows with the limit.
    """
    return min(int(named), RECALL_FILL_ROWS) if named else RECALL_FILL_ROWS


#: Ends a row cut to fit the cap, so a reader can see it was cut.
TRUNCATION_MARKER = " [truncated]"


#: Least room, in characters, worth filling with a cut row. About 75 tokens:
#: two or three sentences, room for a fact with its context or one short
#: exchange of a conversation. Less than that rarely holds a whole statement,
#: and the 12-character marker would be a large share of it.
RECALL_MIN_CUT_CHARS = 300


def pack_within(
    items: Sequence[_T],
    cap: int | None,
    size: Callable[[_T], int],
    truncate: Callable[[_T, int], _T] | None = None,
    min_cut: int = RECALL_MIN_CUT_CHARS,
    cut_now: Callable[[_T], bool] | None = None,
) -> list[_T]:
    """The one packing rule: ``items`` in order, each kept while it still fits.

    An item that does not fit in what is left of ``cap`` is skipped and a
    later, smaller one may still go in, so the cap is never exceeded and the
    kept items stay in rank order. ``cap`` None keeps everything. Skipping,
    not stopping: one long conversation segment early in the head must not end
    a context that has room for the rows after it.

    Then, if at least ``min_cut`` (in ``size``'s units) of the cap is still
    empty, the best-ranked item that was skipped is cut to exactly that room
    by ``truncate`` (which marks the cut) and kept in its rank position. Every
    item the skipping kept stays, whole; at most one item is cut. The first,
    top-ranked item is never skipped: if it alone is larger than the cap it is
    kept cut to the cap, so a result is never empty because its best row was
    long. Without ``truncate`` nothing is cut.

    An item for which ``cut_now`` is true (a segment judged in beside a head of
    facts, :func:`is_judged_in`) that does not fit whole is cut to the room
    left at the point it is reached, when at least ``min_cut`` remains, rather
    than skipped: skipped, the short rows after it filled the room and a
    segment judged relevant never reached the context. The recall tool, the
    routed path and the eval all pack with this function, so the measured
    context is the shipped one.
    """
    if cap is None:
        return list(items)
    kept: list[tuple[int, _T]] = []
    used = 0
    skipped: int | None = None
    for index, item in enumerate(items):
        n = size(item)
        if used + n > cap:
            room = cap - used
            if index == 0 and truncate is not None and cap > 0:
                cut = truncate(item, cap)
                if 0 < size(cut) <= cap:
                    kept.append((index, cut))
                    used += size(cut)
            elif (
                cut_now is not None
                and truncate is not None
                and cut_now(item)
                and room >= max(1, min_cut)
            ):
                cut = truncate(item, room)
                if 0 < size(cut) <= room:
                    kept.append((index, cut))
                    used += size(cut)
                elif skipped is None:
                    skipped = index
            elif skipped is None:
                skipped = index
            continue
        kept.append((index, item))
        used += n
    room = cap - used
    if truncate is not None and skipped is not None and room >= max(1, min_cut):
        cut = truncate(items[skipped], room)
        if 0 < size(cut) <= room:
            kept.append((skipped, cut))
            kept.sort(key=lambda pair: pair[0])
    return [item for _, item in kept]


_DISPUTE_LABELS = {
    "staff": "Staff confirmed",
    "personal": "Personal correction",
    "extraction": "Chat extraction",
}


def _dispute_prefix(row: Mapping[str, Any]) -> str:
    if not row.get("conflict_open") or row.get("superseded"):
        return ""
    label = (
        None if row.get("keep_dispute_text") else _DISPUTE_LABELS.get(row.get("dispute_source", ""))
    )
    return "Conflicting value, unresolved: " + (f"{label} — " if label else "")


def row_chars(row: Mapping[str, Any]) -> int:
    """Characters of a recall row's text, as the context counts them: with the
    day a conversation row was said (:func:`said_label`)."""
    text = row.get("fact_text") or row.get("insight_text") or row.get("text") or ""
    return len(_dispute_prefix(row)) + len(said_label(row)) + len(text)


def _day(value: Any) -> str | None:
    """``YYYY-MM-DD`` of a datetime or an ISO 8601 string; None otherwise."""
    if value is None:
        return None
    if hasattr(value, "strftime"):
        return str(value.strftime("%Y-%m-%d"))
    text = str(value)
    return text[:10] if len(text) >= 10 and text[4] == "-" and text[7] == "-" else None


def said_label(row: Mapping[str, Any]) -> str:
    """``(said 2024-08-12) `` for a conversation row, the day or days it was
    said; empty for every other row.

    Conversation only: two windows of one subject said on different days
    then show which is the later. Fact rows are not dated here: a date on
    fact rows made the answer model prefer the latest-dated row, whatever it
    was about.
    """
    if row.get("kind") != "segment":
        return ""
    first, last = _day(row.get("started_at")), _day(row.get("ended_at"))
    if first is None:
        return ""
    if last is None or last == first:
        return f"(said {first}) "
    return f"(said {first} to {last}) "


def truncate_text(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, ending in ``TRUNCATION_MARKER``.

    A limit too small to hold the marker gets the cut text alone.
    """
    if len(text) <= limit:
        return text
    if limit <= len(TRUNCATION_MARKER):
        return text[: max(0, limit)]
    return text[: limit - len(TRUNCATION_MARKER)] + TRUNCATION_MARKER


def truncate_row(row: dict[str, Any], limit: int) -> dict[str, Any]:
    """A copy of ``row`` cut to ``limit`` characters as the context counts
    them (:func:`row_chars`, the said-day label included), marked."""
    out = dict(row)
    room = max(0, limit - len(said_label(row)) - len(_dispute_prefix(row)))
    for key in ("fact_text", "insight_text", "text"):
        if out.get(key):
            out[key] = truncate_text(str(out[key]), room)
            break
    out["truncated"] = True
    return out


#: Row sources that are not ``memory_facts`` rows (their ids are another table's).
_NOT_FACT_SOURCES = frozenset({"vault", "intent", "procedure", "insight", "episode", "chat_turn"})


def split_earlier(
    rows: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(ranked, earlier)``: earlier values (``earlier_of`` set) apart from the rest."""
    ranked = [r for r in rows if r.get("earlier_of") is None]
    earlier = [r for r in rows if r.get("earlier_of") is not None]
    return ranked, earlier


def attach_earlier(
    kept: Sequence[dict[str, Any]],
    earlier: Sequence[dict[str, Any]],
    *,
    room: int | None = None,
    size: Callable[[dict[str, Any]], int] | None = None,
) -> list[dict[str, Any]]:
    """``kept`` with each earlier value directly after its current row.

    An earlier value whose current row is not in ``kept`` is dropped, and one
    that does not fit in ``room`` (characters, or what ``size`` counts) is
    dropped: an earlier value is an extra row after selection and never takes
    a ranked row's place.
    """
    under: dict[Any, list[dict[str, Any]]] = {}
    for e in earlier:
        under.setdefault(e.get("earlier_of"), []).append(e)
    out: list[dict[str, Any]] = []
    left = room
    for row in kept:
        out.append(row)
        if row.get("kind", "fact") != "fact" or row.get("source") in _NOT_FACT_SOURCES:
            continue
        for e in under.get(row.get("id"), []):
            n = (size or row_chars)(e)
            if left is not None and n > left:
                continue
            out.append(e)
            if left is not None:
                left -= n
    return out


def is_judged_in(row: Mapping[str, Any]) -> bool:
    """Whether ``row`` is a segment judged in beside a head of facts
    (``facts._last_in_head``); packing cuts it to fit where it is reached."""
    return bool(row.get("judged_in"))


def superseded_restatements(rows: Sequence[dict[str, Any]]) -> set[tuple[Any, Any]]:
    """(kind, id) of each conversation row restating a value a fact in ``rows`` replaced.

    ``restates_superseded`` (set by ``search_facts``) names the current facts
    that replaced what the row restates; the row is stale here when one of
    them is in ``rows``.
    """
    facts = {r.get("id") for r in rows if r.get("kind") == "fact"}
    return {
        (r.get("kind"), r.get("id"))
        for r in rows
        if r.get("kind") == "segment" and facts.intersection(r.get("restates_superseded") or ())
    }


def corrections_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A later recency sort must not reverse a verified dispute pair."""
    edits = {
        r["id"]: i for i, r in enumerate(rows) if r.get("dispute_source") in ("staff", "personal")
    }
    if not edits:
        return rows
    ordered = list(rows)
    for i, row in enumerate(rows):
        if row.get("dispute_source") == "extraction":
            other = edits.get(row.get("conflict_with"))
            if other is not None and i < other:
                ordered[i], ordered[other] = rows[other], row
    return ordered


def _without_support(rows: Sequence[dict[str, Any]]) -> set[tuple[Any, Any]]:
    """If a long correction was skipped, do not show its shorter rival alone."""
    stale = superseded_restatements(rows)
    edits = {r["id"] for r in rows if r.get("dispute_source") in ("staff", "personal")}
    stale.update(
        (r.get("kind"), r.get("id"))
        for r in rows
        if r.get("dispute_source") == "extraction" and r.get("conflict_with") not in edits
    )
    return stale


def pack_rows(rows: Sequence[dict[str, Any]], cap: int | None) -> list[dict[str, Any]]:
    """Recall rows packed into ``cap`` characters, then neighbours joined.

    :func:`pack_within` chooses the rows (a judged-in row is cut where it is
    reached, :func:`is_judged_in`). A conversation row that restates a value
    a packed fact replaced (:func:`superseded_restatements`) is then left
    out and the rows packed again, so the room goes to the next row: the
    user's own dated words read as current beside the fact that replaced
    them, and the answer took the old value. Then two conversation windows the context
    holds whole that are neighbours in one conversation become one row
    (``turn_windows.merge_neighbours``). Joining after packing, not before,
    keeps a long exchange in the small windows the packer can fit, and the
    joined row is no longer than the two it replaces, except for the line
    break between two exchanges: if that one character would take a full
    context over ``cap``, the rows stay apart. Earlier values
    (:func:`split_earlier`) are packed last, into what room is left, each
    directly after its current row (:func:`attach_earlier`).
    """
    from robothor.memory.turn_windows import merge_neighbours

    rows, earlier = split_earlier(rows)
    rows = corrections_first(rows)
    packed = pack_within(rows, cap, row_chars, truncate_row, cut_now=is_judged_in)
    stale = _without_support(packed)
    while stale:
        rows = [r for r in rows if (r.get("kind"), r.get("id")) not in stale]
        packed = pack_within(rows, cap, row_chars, truncate_row, cut_now=is_judged_in)
        stale = _without_support(packed)
    joined = merge_neighbours(packed)
    if cap is not None and sum(row_chars(r) for r in joined) > cap:
        joined = packed
    room = None if cap is None else max(0, cap - sum(row_chars(r) for r in joined))
    return attach_earlier(joined, earlier, room=room)


def within_context_cap(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows in order packed into :func:`recall_context_chars` by :func:`pack_rows`."""
    return pack_rows(rows, recall_context_chars())


@dataclass
class Candidate:
    """One recall candidate. See the module docstring for what a leg must set."""

    id: Any
    kind: str
    text: str
    similarity: float | None = None
    leg_ranks: dict[str, int] = field(default_factory=dict)
    leg_scores: dict[str, float] = field(default_factory=dict)
    rrf_score: float = 0.0
    fused_rank: int | None = None
    rerank_score: float | None = None
    relevance: float | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, Any]:
        return (self.kind, self.id)

    def to_row(self) -> dict[str, Any]:
        """The caller-facing row: the payload plus every contract field."""
        row = dict(self.payload)
        row.setdefault("content", self.text)
        if self.similarity is not None:
            row["similarity"] = self.similarity
        row.update(
            id=self.id,
            kind=self.kind,
            leg_ranks=dict(self.leg_ranks),
            leg_scores=dict(self.leg_scores),
            rrf_score=round(self.rrf_score, 6),
            fused_rank=self.fused_rank,
            rerank_score=self.rerank_score,
        )
        if self.relevance is not None:
            row["relevance"] = self.relevance
        return row


def fuse(
    legs: Mapping[str, Sequence[Candidate]],
    k: int = RRF_K,
    weights: Mapping[str, float] | None = None,
) -> list[Candidate]:
    """Reciprocal rank fusion over any number of named legs.

    ``score = sum(weight[leg] / (k + rank))`` over the legs that returned the
    candidate, ``rank`` 0-based within the leg; a leg missing from ``weights``
    counts 1.0. Candidates with the same ``(kind, id)`` merge: the first one
    seen keeps its text and payload, ``leg_ranks``/``leg_scores`` are unioned
    and the first non-null ``similarity`` is kept. The result is ordered by
    fused score (ties keep first-seen order) and carries ``fused_rank``.
    """
    weights = weights or {}
    merged: dict[tuple[str, Any], Candidate] = {}
    for leg, ranked in legs.items():
        weight = float(weights.get(leg, 1.0))
        for rank, cand in enumerate(ranked):
            into = merged.get(cand.key)
            if into is None:
                into = Candidate(
                    id=cand.id,
                    kind=cand.kind,
                    text=cand.text,
                    similarity=cand.similarity,
                    leg_scores=dict(cand.leg_scores),
                    payload=dict(cand.payload),
                )
                merged[cand.key] = into
            else:
                if into.similarity is None:
                    into.similarity = cand.similarity
                for name, score in cand.leg_scores.items():
                    into.leg_scores.setdefault(name, score)
            if leg not in into.leg_ranks:
                into.leg_ranks[leg] = rank
                into.rrf_score += weight / (k + rank)
    ordered = sorted(merged.values(), key=lambda c: c.rrf_score, reverse=True)
    for pos, cand in enumerate(ordered):
        cand.fused_rank = pos
    return ordered


def relevance_from_rank(rank: int, half: int = RANK_RELEVANCE_HALF) -> float:
    """Relevance (0..1] for a candidate known only by its fused rank.

    ``half / (half + rank)``: 1.0 at rank 0, 0.5 at rank ``half``, never 0.
    The fallback when no rerank score exists, on the same scale as one.
    """
    return half / (half + max(0, int(rank)))


def graph_only(row: Mapping[str, Any]) -> bool:
    """Whether the graph leg alone found this row.

    Such a row is related to what was asked, not a match for it: it is
    labelled with its path (:func:`row_text`) and follows the ranked head
    wherever rows are re-ordered.
    """
    return set(row.get("leg_ranks") or {}) == {"graph"}


def row_text(row: Mapping[str, Any]) -> str:
    """The text a model reads for a recall row: the one formatter every
    surface that renders rows uses (the engine's ``search_memory`` tool, MCP,
    deep reason, the memory evaluation's context).

    A row only the graph leg found is about an entity *related* to the one
    asked about, so it is shown with the walk's path to it: ``Related via
    Alice Smith → Example Co: Example Co is headquartered in Brelford.`` (the
    answer model otherwise took an employer's address for the person's). The
    path is the walk's first-reach path, every node of it visible to the
    reader. Any row another leg also found keeps its plain text.

    A value since replaced (``superseded``) reads ``Earlier value, replaced
    2026-05-01: Alice lives in Boston.``
    """
    text = str(row.get("fact_text") or row.get("insight_text") or row.get("text") or "")
    text = said_label(row) + text
    if row.get("conflict_open") and not row.get("superseded"):
        # Another current value of the same slot disagrees and nothing has
        # decided between them (conflicts._mark_conflicts): said so.
        return _dispute_prefix(row) + text
    if row.get("superseded"):
        # A value since replaced (bitemporal.place_superseded): said so, with
        # when, so it is never read as the current one.
        when = str(row.get("superseded_at") or "")[:10]
        return f"Earlier value, replaced {when}: {text}" if when else f"Earlier value: {text}"
    path = [str(n) for n in (row.get("graph_path") or []) if n]
    if path and graph_only(row):
        return f"Related via {' → '.join(path)}: {text}"
    return text


def superseded_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    """A replaced value's label fields for an output row (or, for a value in an
    open conflict, ``conflict_open`` and ``conflict_with``); empty otherwise.

    ``superseded`` (True), ``superseded_at`` (ISO), ``superseded_reason``
    (``changed``, ``contradicted``, ``earlier`` or None) and ``superseded_by``
    (the row that replaced it).
    """
    if row.get("conflict_open") and not row.get("superseded"):
        return {"conflict_open": True, "conflict_with": row.get("conflict_with")}
    if not row.get("superseded"):
        return {}
    at = row.get("superseded_at")
    iso = getattr(at, "isoformat", None)
    return {
        "superseded": True,
        "superseded_at": iso() if callable(iso) else at,
        "superseded_reason": row.get("superseded_reason"),
        "superseded_by": row.get("superseded_by"),
    }


def _row_key(row: Mapping[str, Any]) -> tuple[Any, Any]:
    return (row.get("kind"), row.get("id"))


def _leg_order(leg: str) -> Callable[[Mapping[str, Any]], tuple[float, int]]:
    def key(row: Mapping[str, Any]) -> tuple[float, int]:
        score = (row.get("leg_scores") or {}).get(leg)
        rank = (row.get("leg_ranks") or {}).get(leg, 1 << 30)
        return (-(float(score) if score is not None else float("-inf")), int(rank))

    return key


#: Legs whose reserved places hold their best rows by their own score: a
#: weaker row of the leg that the head holds anyway does not use a place, a
#: best row the head holds counts, and the rest are added after the head
#: without evicting any of it. Only the graph leg; every other reserved leg
#: keeps the earlier rule (its picks take the head's last places).
BEST_ROW_LEGS: frozenset[str] = frozenset({"graph"})


def _best_rows_held(
    leg: str,
    want: int,
    out: Sequence[dict[str, Any]],
    pool: Sequence[dict[str, Any]],
    exclude: Callable[[dict[str, Any]], bool] | None,
) -> tuple[list[dict[str, Any]], int]:
    """The rows of ``out`` among the leg's best ``want`` and how many best rows
    there are. ``exclude`` keeps out only rows that would come in from outside
    the head."""
    in_head = {_row_key(r) for r in out}
    best = {
        _row_key(r)
        for r in sorted(
            (
                r
                for r in pool
                if leg in (r.get("leg_ranks") or {})
                and (_row_key(r) in in_head or not (exclude is not None and exclude(r)))
            ),
            key=_leg_order(leg),
        )[:want]
    }
    return [r for r in out if _row_key(r) in best], len(best)


def max_reserved_picks(limit: int) -> int:
    """Most places reserved picks may take in a result of ``limit``: (limit-1)//2.

    Strictly fewer than half, so the reranked head — rank 0 included — is never
    displaced by rows chosen on another leg's own score.
    """
    return max(0, (int(limit) - 1) // 2)


def apply_reserved(
    ranked: Sequence[dict[str, Any]],
    pool: Sequence[dict[str, Any]],
    limit: int,
    reserved: Mapping[str, int],
    exclude: Callable[[dict[str, Any]], bool] | None = None,
) -> list[dict[str, Any]]:
    """Cut ``ranked`` to ``limit`` while honouring each leg's reserved places.

    ``ranked`` is the final order (reranked and blended); ``pool`` is every
    fused candidate as a row (``Candidate.to_row``), including those the
    reranker never saw. For each ``leg -> n`` in ``reserved``: if fewer than
    ``n`` rows in the top ``limit`` came from that leg, the missing ones are
    taken from ``pool`` in the order of that leg's own ``leg_scores`` (then its
    rank), and they replace the lowest-ranked rows that do not themselves hold
    a reserved place and are not marked ``judged_in``. A leg in :data:`BEST_ROW_LEGS` (the graph) keeps its
    best ``n`` rows instead: another of its rows that the head holds anyway
    uses up no place, and the missing ones are added *after* the head,
    evicting nothing. The result is then up to ``limit`` + that leg's ``n``
    rows long, and its first ``limit`` rows are ``ranked[:limit]`` exactly. Reserved picks go at the end of the list — they are
    guaranteed a place, not a position. A leg with no candidates reserves
    nothing, and a pool row for which ``exclude(row)`` is true is never picked
    (``search_facts`` uses it to keep out near-duplicates of ranked rows).

    Picks of the other legs take at most :func:`max_reserved_picks` places in
    total, so the ranked head always keeps the majority: no such picks at
    ``limit`` 1 or 2.
    """
    out = list(ranked[:limit])
    # A row the reranker judged in beside the head (``judged_in``) sits last
    # by rule, not by score, so it is never the row a pick replaces.
    protected: set[tuple[Any, Any]] = {_row_key(r) for r in out if r.get("judged_in")}
    picks: list[dict[str, Any]] = []
    # The graph's rows (BEST_ROW_LEGS) go after the head and evict nothing.
    appended: list[dict[str, Any]] = []
    budget = max_reserved_picks(limit)
    for leg, want in reserved.items():
        if want <= 0:
            continue
        if leg in BEST_ROW_LEGS:
            have, need_total = _best_rows_held(leg, want, out, pool, exclude)
        else:
            # Every other leg: any of its rows in the head holds a place.
            have = [r for r in out if leg in (r.get("leg_ranks") or {})][:want]
            need_total = want
        protected.update(_row_key(r) for r in have)
        if leg in BEST_ROW_LEGS:
            need = need_total - len(have)
        else:
            need = min(need_total - len(have), budget - len(picks))
        if need <= 0:
            continue
        taken = {_row_key(r) for r in (*out, *picks, *appended)}
        extra = sorted(
            (
                r
                for r in pool
                if leg in (r.get("leg_ranks") or {})
                and _row_key(r) not in taken
                and not (exclude is not None and exclude(r))
            ),
            key=_leg_order(leg),
        )[:need]
        for r in extra:
            r["reserved_leg"] = leg
            protected.add(_row_key(r))
        (appended if leg in BEST_ROW_LEGS else picks).extend(extra)

    for pick in picks:
        while len(out) + 1 > limit:
            victim = next(
                # Stops at index 1: the top ranked row is never a victim, by
                # construction rather than by the budget arithmetic.
                (i for i in range(len(out) - 1, 0, -1) if _row_key(out[i]) not in protected),
                None,
            )
            if victim is None:
                break
            out.pop(victim)
        if len(out) < limit:
            out.append(pick)
    return [*out, *appended]
