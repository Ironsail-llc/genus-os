"""The Helm's Memory page — read what the instance believes, correct one fact, forget one.

Four routes, all operator-only:

``GET   /api/memory/facts``                    what is believed, newest first.
``POST  /api/memory/facts/{id}/forget/preview``  what a forget would do. Writes nothing.
``POST  /api/memory/facts/{id}/forget``          bound the fact, with a reason.
``PATCH /api/memory/facts/{id}``                 correct the text or entities, with a reason.

Separate from ``routers/memory.py`` because the two answer different questions.
That module is the memory SUBSYSTEM's proxy — search, ingest, blocks, the
pipeline — and every route on it is a thin pass-through to
:mod:`robothor.memory`. These four are an operator surface over the
``memory_facts`` TABLE, with their own gate, their own pagination and their own
audit row, and folding them in would have meant one module where half the
routes are agent-reachable under ``_memory_admin_scope`` and half are not.

Rules for the Memory page

1. **Forget BOUNDS a fact; it does not delete one.** ``is_active = false`` and
   ``valid_to = now()`` — the migration-095 shape, the same one supersession
   uses. The row, its text and its provenance stay, because "the operator
   forgot this on the 3rd" is itself a thing the appliance has to be able to
   say afterwards. Nothing here issues a DELETE.
2. **Only proven generated descendants.** A forget bounds the named row and
   retires active consolidation summaries linked by exact source IDs or a
   predecessor pointer. It also retires linked episodes and insights,
   including insights with a recorded but uncited draft input. Independent
   facts and historical rows remain unchanged.
3. **Another tenant's fact is a 404.** Never a 403 — a 403 confirms the id
   names a real fact, which is the whole of what an enumeration needs.
4. **The audit row carries the id and the reason. Never the text.** The text is
   the content being forgotten, often the most sensitive line in the table, and
   the audit log is exported to a SIEM (``robothor.audit.siem``). An edit's
   audit row carries neither the old text nor the new one.
5. **An edit keeps the original on record.** Before the row changes, its text,
   entities and the editing operator go into ``memory_facts_audit`` with
   ``reason = 'operator_edit'`` (the drift table's append-only history, which
   is retained indefinitely and is not exported). The row then carries
   ``metadata.operator_confirmed = {"at", "by"}``, which the Helm shows as a
   badge. The edit recomputes ``content_hash``, so editing a fact into the text
   of another ACTIVE fact hits migration 078's unique index and is a 409.

   A text edit re-embeds the fact in the same request, so vector search ranks
   it by its new wording at once. Nothing in ``robothor.memory`` backfills a
   NULL embedding, so the vector is never nulled: if the embedding provider is
   unreachable the edit still saves, keeps the old vector and records
   ``metadata.embedding_stale = true`` until a later text edit refreshes it.
   The embedding call has a budget of :data:`EDIT_EMBED_TIMEOUT_S` and ONE
   attempt — the provider's own retries and back-off take about a minute to
   give up, and the dashboard's proxy abandons the request at 30 s, so a
   longer wait would tell the operator the save failed and then commit it.
   It is only made for an edit that can use it: not for another tenant's id,
   an inactive fact, or the same words saved again.

   A corrected text under :data:`PRUNE_MIN_CHARS` characters is refused unless
   the fact's category is one the nightly prune protects: otherwise it would
   carry the Operator-confirmed badge today and be retired tonight.

6. **The dashboard sends the revision it displayed.** A stale decision
   returns 412 before changing the fact, withdrawing linked recall or
   recording an audit event. Older API clients can omit the revision.

Handlers are plain ``def`` (not ``async def``) on purpose: psycopg2 is
synchronous, so FastAPI must run them in its worker threadpool rather than on
the event loop (see ``crm/bridge/tests/test_route_concurrency.py``).

**This disagrees with ``POST /api/memory/search`` and that is deliberate.**
``routers/memory.py``'s search route is ``async def`` and awaits ``search_facts``
ON the event loop, where its synchronous psycopg2 calls block every other
request in the process. The route here does the same work in a worker thread.
Do not "fix" this one to match the older one — the difference is the point, and
the older one is the one that is wrong.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

import psycopg2.errors
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from robothor.db.connection import get_connection
from robothor.llm import ollama as llm_client
from robothor.memory.importance import edit_assignments
from robothor.memory.withdrawal import (
    archived_sibling_impact,
    invalidate_fact_evidence,
    lock_fact_changes,
    recall_impact,
)
from robothor.sanitize import sanitize_log
from routers._audit import audited
from routers._operator import check_editor_assignment_sync, require_tenant_admin
from routers._params import positive_int

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/memory", tags=["memory"])

#: How many facts one page may carry. The Helm's table paginates; a caller
#: asking for the whole 150k-row table over one request would hold a threadpool
#: worker for the duration of the transfer.
MAX_LIMIT = 200
DEFAULT_LIMIT = 50

#: An operator's reason is a sentence, not a payload. Three characters is the
#: floor because "no" and "x" are not reasons; 500 is the ceiling the settings
#: API and ``feature_flag_audit.reason`` already use for the same kind of note.
MIN_REASON = 3
MAX_REASON = 500

#: An edited fact is one claim, not a document. The ceiling keeps a pasted
#: paragraph out of a table every agent's context is built from.
MAX_FACT_TEXT = 2000
#: Entities are tags. Fifty of them, each a name, is already more than any
#: extracted fact carries.
MAX_ENTITIES = 50
MAX_ENTITY_CHARS = 200

#: The embedding call's whole budget, in seconds, for one attempt: well inside
#: the dashboard proxy's 30 s abort (``app/src/app/api/bridge/[...path]/route.ts``).
EDIT_EMBED_TIMEOUT_S = 8

#: ``prune_low_quality_facts`` (``robothor/memory/lifecycle.py``) deactivates
#: active facts shorter than this outside these categories. Duplicated, not
#: imported, because the prune spells the rule in SQL; keep the two in step.
PRUNE_MIN_CHARS = 15
PRUNE_PROTECTED_CATEGORIES = frozenset({"decision", "preference", "resolution"})

#: ``memory_facts_audit.reason`` for an operator's correction — the same column
#: the drift writer fills with ``pre_update_drift_detected``.
EDIT_SNAPSHOT_REASON = "operator_edit"

#: Below this many characters, "which memory blocks quote this fact" stops
#: being a question a substring test can answer. ``strpos(content, '')`` is 1
#: for every row, so an empty fact reported EVERY block as citing it, and a
#: two-word fact matched any block containing those two words anywhere. Twelve
#: characters is about three words — short enough to still cover a real claim
#: ("tea at 4pm"), long enough that a match means something.
MIN_BLOCK_SCAN_CHARS = 12

#: The three populations the page offers. Spelled as words rather than a
#: boolean so ``all`` has a name — a tri-state squeezed into ``?active=`` with
#: an empty string meaning "both" is the kind of contract a UI gets wrong once.
ACTIVE_FILTERS = ("true", "false", "all")

#: Use one row shape for list, search and locked reads. The last two values
#: feed the revision and eligibility calculation only. Do not serialize them.
_COLUMNS = (
    "id",
    "fact_text",
    "entities",
    "is_active",
    "valid_from",
    "valid_to",
    "confidence",
    "source_type",
    "created_at",
    "superseded_by",
    "operator_confirmed",
    "embedding_stale",
    "forgotten",
    "decision_context",
)
#: Read only the metadata values the page needs.
_EXPRESSIONS = {
    "operator_confirmed": "metadata -> 'operator_confirmed'",
    "embedding_stale": "COALESCE((metadata ->> 'embedding_stale')::boolean, false)",
    "forgotten": "COALESCE(metadata->'forgotten', 'null'::jsonb) <> 'null'::jsonb",
    "decision_context": "jsonb_build_array(category, scope_kind, scope_id, person_id)",
}
_SELECT = ", ".join(_EXPRESSIONS.get(column, column) for column in _COLUMNS)


class ForgetRequest(BaseModel):
    """Why the operator is forgetting this.

    Deliberately UNCONSTRAINED here and bounded in the handler: a pydantic
    ``Field`` cap is enforced by FastAPI before the route runs, and its
    rejection is ``{"detail": [ ... ]}`` — a second 422 body shape for a route
    whose contract says every refusal is a flat ``{"detail": "<sentence>"}``.

    The TYPE is unconstrained for the same reason, and that is not pedantry:
    ``reason: str | None`` made ``{"reason": 12345}`` a pydantic type error and
    therefore the nested body, so the flat contract held for four spellings of
    "no reason" and broke on the fifth. ``Any`` puts every one of them through
    ``_reason``, which is where the sentence the operator reads is written.
    """

    reason: Any = None
    read_stamp: Any = None


def _fact_id(value: str, *, field: str = "fact id") -> int:
    """A ``memory_facts.id`` in its canonical form, or 422.

    The SHAPE check is ``routers._params.positive_int`` and it comes first,
    because ``int`` is not a shape check: ``int("1_0")`` is 10, so
    ``POST /api/memory/facts/1_0/forget`` deactivated fact **ten** and wrote an
    audit row whose ``fact_id`` and whose ``path`` named different facts.

    The upper bound is then the column's: ``memory_facts.id`` is ``SERIAL``, a
    32-bit signed integer, and a value above it is a psycopg2 ``DataError`` —
    a 500, which reads to an operator as an appliance that has broken.
    """
    return positive_int(value, field=field, maximum=2147483647)


class EditRequest(BaseModel):
    """What the operator is changing, and why.

    Every field is ``Any`` for the reason :class:`ForgetRequest` gives: the
    handler bounds them, so every refusal is the same flat 422.
    """

    fact_text: Any = None
    entities: Any = None
    reason: Any = None
    read_stamp: Any = None


def _reason(body: ForgetRequest | EditRequest | None, *, verb: str = "forget") -> str:
    """The operator's sentence, or a flat 422.

    The type is checked HERE rather than by the annotation, because
    ``ForgetRequest.reason`` is ``Any``: a ``str | None`` annotation made
    ``{"reason": 12345}`` a pydantic error and therefore the nested
    ``{"detail": [ ... ]}`` body, so the flat contract held for four spellings
    of a bad reason and broke on the fifth. Rejected rather than coerced — a
    reason is a sentence a person will read back, and ``str(["a", "b"])`` in
    the audit trail is not one.
    """
    raw = body.reason if body is not None else None
    if raw is not None and not isinstance(raw, str):
        raise HTTPException(status_code=422, detail="a reason must be text")
    text = (raw or "").strip()
    if len(text) < MIN_REASON:
        raise HTTPException(
            status_code=422,
            detail=f"a reason of at least {MIN_REASON} characters is required to {verb} a fact",
        )
    if len(text) > MAX_REASON:
        raise HTTPException(
            status_code=422, detail=f"a reason must be under {MAX_REASON} characters"
        )
    return sanitize_log(text)


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _payload(row: tuple[Any, ...]) -> dict[str, Any]:
    """One database row as the Helm's fact object.

    ``source`` rather than ``source_type``: the page shows one provenance
    string and the column name is an implementation detail of the ingestion
    pipeline, which has already renamed it once.
    """
    record = dict(zip(_COLUMNS, row, strict=True))
    confirmed = record["operator_confirmed"]
    fact = {
        "id": int(record["id"]),
        "fact_text": record["fact_text"],
        "entities": list(record["entities"] or []),
        "is_active": bool(record["is_active"]),
        "valid_from": _iso(record["valid_from"]),
        "valid_to": _iso(record["valid_to"]),
        "confidence": record["confidence"],
        "source": record["source_type"],
        "created_at": _iso(record["created_at"]),
        "superseded_by": record["superseded_by"],
        "can_forget_replaced": (
            not record["is_active"]
            and record["superseded_by"] is not None
            and not record["forgotten"]
        ),
        "operator_confirmed": confirmed if isinstance(confirmed, dict) else None,
        # An edit the embedding provider could not embed: vector search still
        # ranks this fact by its previous wording (rule 5 in the header).
        "embedding_stale": bool(record["embedding_stale"]),
    }
    # Reconfirming the same words is a new decision. An access, a new
    # importance score or a repaired embedding is not.
    revision = [
        fact[key]
        for key in (
            "id",
            "fact_text",
            "entities",
            "is_active",
            "valid_from",
            "valid_to",
            "superseded_by",
            "source",
            "operator_confirmed",
            "can_forget_replaced",
        )
    ]
    # A reclassification or ownership move is a new decision even if the
    # wording is unchanged. Only the resulting stamp crosses the API.
    revision.append(record["decision_context"])
    fact["read_stamp"] = hashlib.sha256(json.dumps(revision, sort_keys=True).encode()).hexdigest()
    return fact


def _active_predicate(active: str) -> tuple[str, list[Any]]:
    if active == "all":
        return "", []
    return " AND is_active = %s", [active == "true"]


def _ranked_by_search(query: str, tenant_id: str, active: str, limit: int) -> list[int]:
    """The ids ``/api/memory/search`` would return, in its order.

    Through ``robothor.memory.facts.search_facts`` and nothing else. A keyword
    or vector ranking written here would be a SECOND answer to "what does this
    instance consider relevant", and the two would drift the first time either
    was tuned — which is the failure this repo has paid for in three other
    places (see ``routers/settings.py``'s header).

    ``asyncio.run`` is safe and deliberate: this handler is a plain ``def``, so
    FastAPI runs it in a worker thread that has no event loop of its own. It is
    the same call ``robothor.memory.facts.search_facts_compat`` makes for the
    same reason. Imported inside the function so the symbol resolves per
    request rather than being bound at module import.
    """
    import asyncio

    from robothor.memory.facts import search_facts

    # Facts only: this page edits and forgets memory_facts rows, and a
    # conversation segment's id belongs to another table. The erasure view
    # reads every owner scope, as the browse arm does: the admin must be able
    # to find a private fact to forget it. Every route here is behind
    # ``require_tenant_admin``.
    results = asyncio.run(
        search_facts(
            query,
            limit=limit,
            active_only=(active == "true"),
            tenant_id=tenant_id,
            include_segments=False,
            admin_erasure_view=True,
        )
    )
    return [
        int(r["id"]) for r in results if r.get("id") is not None and r.get("kind", "fact") == "fact"
    ]


def _entity_predicate(entity: str | None) -> tuple[str, list[Any]]:
    """The entity filter, in the one spelling BOTH arms of the list route use.

    ``lower_entities()`` is the expression migration 109 indexed, so this is the
    case-insensitive form that uses the index rather than the one that reads the
    table.

    A function rather than a line inside the browse arm, because that is exactly
    how it got lost: the search arm was written second, did not have it, and the
    page went on rendering an entity chip over results from every entity. A
    filter the UI is still showing must never be one an arm can forget.
    """
    if not entity:
        return "", []
    return " AND lower_entities(entities) @> ARRAY[lower(%s)]", [entity]


def _facts_by_id(
    cur: Any, ids: list[int], tenant_id: str, active: str, entity: str | None
) -> list[dict[str, Any]]:
    """The named facts, in the order named, scoped to the caller's tenant.

    The re-read is not redundant. ``search_facts`` selects the columns ITS
    ranking needs, which do not include ``is_active``, ``valid_from`` or
    ``valid_to`` — so a page built from its rows would be missing exactly the
    fields the forget button depends on. The tenant predicate is repeated here
    too: defence in depth is cheap, and this is the query whose result is
    rendered.

    It is also where ``entity`` is applied in search mode. ``search_facts``
    takes no entity argument, so the filter has to be a predicate on the
    re-read; the consequence, and it is the honest one, is that a
    ``q``+``entity`` page can come back SHORTER than ``limit`` — the ranking
    picks ``limit`` candidates and the filter then removes some of them.
    """
    if not ids:
        return []
    active_clause, active_params = _active_predicate(active)
    entity_clause, entity_params = _entity_predicate(entity)
    cur.execute(
        f"SELECT {_SELECT} FROM memory_facts "  # noqa: S608 -- _SELECT is a module constant
        f"WHERE id = ANY(%s) AND tenant_id = %s{active_clause}{entity_clause}",
        [ids, tenant_id, *active_params, *entity_params],
    )
    found = {int(row[0]): _payload(row) for row in cur.fetchall()}
    return [found[fact_id] for fact_id in ids if fact_id in found]


@router.get("/facts")
def list_facts(
    request: Request,
    q: str | None = Query(None, description="Free-text query; ranked by the memory search path"),
    entity: str | None = Query(None, description="Only facts tagged with this entity"),
    active: str = Query("true", description="true | false | all"),
    limit: str = Query(str(DEFAULT_LIMIT)),
    cursor: str | None = Query(None, description="Keyset cursor: the last id of the page before"),
) -> dict[str, Any]:
    """One page of what this tenant believes.

    Newest first, and paginated by KEYSET rather than OFFSET. ``memory_facts.id``
    is a ``SERIAL``, so descending id is insertion order exactly; an offset page
    over a table the ingestion pipeline is writing to would skip and repeat rows
    while the operator read it.

    With ``q``, the order is the search path's and the page is a single one.
    ``cursor`` is REFUSED rather than ignored in that mode: there is no keyset
    over a relevance ranking (the next request can recompute the order), and a
    page that sent one anyway would be handed page one believing it had asked
    for page two, forever. ``entity`` still applies — a filter the UI is
    rendering is never one this route silently drops.
    """
    require_tenant_admin(request)
    check_editor_assignment_sync(request)
    from deps import get_tenant_id

    tenant_id = get_tenant_id(request)
    page = positive_int(limit, field="limit", maximum=MAX_LIMIT)
    if active not in ACTIVE_FILTERS:
        raise HTTPException(status_code=422, detail="active must be true, false or all")
    if q and cursor is not None:
        raise HTTPException(
            status_code=422,
            detail="cursor cannot be combined with q; a relevance ranking has no keyset",
        )
    after = _fact_id(cursor, field="cursor") if cursor is not None else None

    # BEFORE the connection below, deliberately: ``search_facts`` takes its own
    # connection out of the same pool (and an embedding call besides), so
    # ranking inside a held one would be two pool slots per request and a
    # deadlock the moment the pool is the narrower of the two.
    ranked = _ranked_by_search(q, tenant_id, active, page) if q else None

    with get_connection() as conn:
        cur = conn.cursor()
        if ranked is not None:
            return {
                "facts": _facts_by_id(cur, ranked, tenant_id, active, entity),
                "next_cursor": None,
            }

        clause, params = _active_predicate(active)
        entity_clause, entity_params = _entity_predicate(entity)
        sql = f"SELECT {_SELECT} FROM memory_facts WHERE tenant_id = %s{clause}{entity_clause}"  # noqa: S608 -- _SELECT is a module constant
        args: list[Any] = [tenant_id, *params, *entity_params]
        if after is not None:
            sql += " AND id < %s"
            args.append(after)
        sql += " ORDER BY id DESC LIMIT %s"
        args.append(page)
        cur.execute(sql, args)
        facts = [_payload(row) for row in cur.fetchall()]

    next_cursor = str(facts[-1]["id"]) if len(facts) == page else None
    return {"facts": facts, "next_cursor": next_cursor}


def _load(cur: Any, fact_id: int, tenant_id: str) -> dict[str, Any]:
    """One fact in the caller's tenant, or 404 — never 403, never the text."""
    cur.execute(
        f"SELECT {_SELECT} FROM memory_facts WHERE id = %s AND tenant_id = %s",  # noqa: S608 -- _SELECT is a module constant
        (fact_id, tenant_id),
    )
    row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="no fact with that id")
    return _payload(row)


def _check_read_stamp(
    cur: Any, fact_id: int, tenant_id: str, body: EditRequest | ForgetRequest | None
) -> None:
    """Compare the displayed decision under the writer's existing row lock."""
    if body is None or "read_stamp" not in body.model_fields_set:
        return  # Older clients issue unconditional writes.
    stamp = body.read_stamp
    if not isinstance(stamp, str) or not re.fullmatch(r"[0-9a-f]{64}", stamp):
        raise HTTPException(status_code=422, detail="Invalid fact revision. Refresh and try again.")
    if stamp != _load(cur, fact_id, tenant_id)["read_stamp"]:
        raise HTTPException(
            status_code=412,
            detail="This fact changed after you read it. Review the current fact before trying again.",
        )


@router.post("/facts/{fact_id}/forget/preview")
def preview_forget(fact_id: str, request: Request) -> dict[str, Any]:
    """What forgetting this fact would do. Writes nothing.

    ``references`` is what the operator needs to know BEFORE the click, and
    each field answers a different question:

    * ``entities``  — which names this claim is filed under;
    * ``episodes`` and ``insights`` — active generated rows linked to the
      evidence by citation or recorded draft input;
    * archived_inputs counts other direct inputs that stay archived
      when a linked summary is withdrawn.
    * blocks lists blocks quoting the text. Generated working context can
      refresh automatically. Manual notes may still repeat the old wording.

    ``blocks_scanned`` says whether that last question was asked at all. Below
    :data:`MIN_BLOCK_SCAN_CHARS` the substring test stops meaning anything —
    ``strpos(content, '')`` is 1 for EVERY row, so an empty fact reported every
    block on the instance, and a two-word fact matched any block containing
    those two words. A warning that cries wolf is the one that gets ignored, so
    the short case returns an empty list and says it did not look.
    """
    require_tenant_admin(request)
    check_editor_assignment_sync(request)
    from deps import get_tenant_id

    tenant_id = get_tenant_id(request)
    identifier = _fact_id(fact_id)

    with get_connection() as conn:
        cur = conn.cursor()
        fact = _load(cur, identifier, tenant_id)
        linked, episodes, insights = recall_impact(
            cur, tenant_id=tenant_id, fact_id=identifier, previous_text=fact["fact_text"]
        )
        needle = (fact["fact_text"] or "").strip()
        blocks_scanned = len(needle) >= MIN_BLOCK_SCAN_CHARS
        blocks: list[str] = []
        if blocks_scanned:
            # strpos() rather than LIKE: the fact text is operator-visible
            # content that routinely contains % and _, and escaping a LIKE
            # pattern is a step somebody forgets.
            cur.execute(
                "SELECT block_name FROM agent_memory_blocks "
                "WHERE tenant_id = %s AND strpos(content, %s) > 0 ORDER BY block_name",
                (tenant_id, needle),
            )
            blocks = [row[0] for row in cur.fetchall()]
        # A previously replaced original remains actionable once.
        replaced = fact["can_forget_replaced"]
        already_inactive = not fact["is_active"] and not replaced
        archived_inputs = (
            0
            if already_inactive
            else archived_sibling_impact(
                cur, tenant_id=tenant_id, fact_id=identifier, active_summaries=linked
            )
        )

    return {
        "fact": fact,
        # The named row and active copies or summaries with matching evidence.
        "would_deactivate": [] if already_inactive else [fact["id"], *linked],
        "replaced": replaced,
        "references": {
            "entities": fact["entities"],
            "episodes": episodes,
            "insights": insights,
            "archived_inputs": archived_inputs,
            "blocks": blocks,
            "blocks_scanned": blocks_scanned,
        },
        "already_inactive": already_inactive,
    }


@router.post("/facts/{fact_id}/forget")
def forget_fact(
    fact_id: str, request: Request, body: ForgetRequest | None = None
) -> dict[str, Any]:
    """Stop believing one fact, with a reason, on the record.

    409 rather than a silent second success: a forget is not idempotent in the
    way a PUT is, because the interesting output is the AUDIT ROW, and a second
    one saying the operator forgot an already-forgotten fact is a trail that
    disagrees with the table. The conflict says which it is.
    """
    require_tenant_admin(request)
    check_editor_assignment_sync(request)
    from deps import get_tenant_id

    tenant_id = get_tenant_id(request)
    identifier = _fact_id(fact_id)
    reason = _reason(body)

    with get_connection() as conn:
        cur = conn.cursor()
        lock_fact_changes(cur, tenant_id)
        # FOR UPDATE, so "is it already inactive" and "make it inactive" are one
        # decision. Two concurrent clicks would otherwise both read active, both
        # write, and both report success — with two audit rows for one act.
        cur.execute(
            "SELECT is_active, superseded_by IS NOT NULL, "
            "COALESCE(metadata->'forgotten', 'null'::jsonb) <> 'null'::jsonb, fact_text "
            "FROM memory_facts WHERE id = %s AND tenant_id = %s FOR UPDATE",
            (identifier, tenant_id),
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="no fact with that id")
        is_active, replaced, forgotten = row[0], bool(row[1]), bool(row[2])
        old_text = row[3]
        # A value since replaced is inactive but still shown, after the value
        # that replaced it, so it can still be forgotten, once. Its validity
        # bound (when it stopped being true) stays as it was.
        if forgotten or (not is_active and not replaced):
            raise HTTPException(
                status_code=409,
                detail="that fact is already inactive; there is nothing left to forget.",
            )
        _check_read_stamp(cur, identifier, tenant_id, body)
        cur.execute(
            "UPDATE memory_facts SET is_active = false, valid_to = COALESCE(valid_to, now()), "
            "metadata = COALESCE(metadata, '{}'::jsonb) "
            "|| jsonb_build_object('forgotten', jsonb_build_object('at', now())), "
            "updated_at = now() WHERE id = %s AND tenant_id = %s",
            (identifier, tenant_id),
        )
        copies: list[int] = []
        withdrawn_summary_ids = invalidate_fact_evidence(
            conn,
            tenant_id=tenant_id,
            fact_id=identifier,
            previous_text=old_text,
            withdrawn_copy_ids=copies,
        )
        fact = _load(cur, identifier, tenant_id)

    audited(
        request,
        "memory.forget",
        action=str(identifier),
        # Identifiers and the operator's own sentence. Never fact_text — see
        # rule 4 in this module's header.
        fact_id=identifier,
        reason=reason,
    )
    return {
        "fact": fact,
        "forgotten": True,
        "withdrawn_summary_ids": withdrawn_summary_ids,
        "withdrawn_copy_ids": copies,
    }


def _edited_text(raw: Any) -> str | None:
    """The corrected text, ``None`` when it is not being changed, or a flat 422."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise HTTPException(status_code=422, detail="fact_text must be text")
    text = raw.strip()
    if not text:
        raise HTTPException(
            status_code=422,
            detail="a fact cannot be edited into nothing; forget it instead",
        )
    if len(text) > MAX_FACT_TEXT:
        raise HTTPException(
            status_code=422, detail=f"fact_text may be at most {MAX_FACT_TEXT} characters"
        )
    return text


def _edited_entities(raw: Any) -> list[str] | None:
    """The corrected entity list, ``None`` when it is not being changed, or a flat 422.

    Blank names are dropped and repeats collapsed, in the order given. An empty
    list is a real edit: it files the fact under no entity.
    """
    if raw is None:
        return None
    if not isinstance(raw, list) or not all(isinstance(name, str) for name in raw):
        raise HTTPException(status_code=422, detail="entities must be a list of names")
    names: list[str] = []
    seen: set[str] = set()
    for name in (entry.strip() for entry in raw):
        # Case-insensitively, like the entity filter (``lower_entities``): "Alice"
        # and "alice" are one tag, and the first spelling given is the one kept.
        if not name or name.casefold() in seen:
            continue
        if len(name) > MAX_ENTITY_CHARS:
            raise HTTPException(
                status_code=422,
                detail=f"an entity name may be at most {MAX_ENTITY_CHARS} characters",
            )
        names.append(name)
        seen.add(name.casefold())
    if len(names) > MAX_ENTITIES:
        raise HTTPException(
            status_code=422, detail=f"a fact may carry at most {MAX_ENTITIES} entities"
        )
    return names


def _prunable(text: str, category: str | None) -> bool:
    """Whether the nightly prune would retire an active fact with this text."""
    return len(text) < PRUNE_MIN_CHARS and (category or "") not in PRUNE_PROTECTED_CATEGORIES


def _embedding(text: str, fact_id: int) -> list[float] | None:
    """The vector for an edited text, or ``None`` when the provider fails.

    ``asyncio.run`` is safe here for the reason ``_ranked_by_search`` gives: a
    plain ``def`` handler runs in a worker thread with no event loop. A failure
    is not a refused edit — the operator's correction is saved and the row says
    its vector is stale — and the warning names the fact, never its text.
    """
    import asyncio

    try:
        return asyncio.run(
            asyncio.wait_for(
                llm_client.get_embedding_async(text, max_retries=1),
                timeout=EDIT_EMBED_TIMEOUT_S,
            )
        )
    except Exception as exc:  # noqa: BLE001 -- a timeout or any provider failure degrades the same way
        logger.warning(
            "memory fact %d edited without a fresh embedding: %s", fact_id, type(exc).__name__
        )
        return None


@router.patch("/facts/{fact_id}")
def edit_fact(fact_id: str, request: Request, body: EditRequest | None = None) -> dict[str, Any]:
    """Correct one fact's text or entities, keeping the original on record.

    Rule 5 in the module header: the original goes into ``memory_facts_audit``
    first, in the same transaction, so there is no committed edit without its
    history row. The lock is the forget route's, for the same reason — two
    concurrent saves must not both snapshot the same "original".

    An inactive fact is a 422, not an edit: it is no longer believed, and
    rewriting it would change the record of what WAS believed.
    """
    actor = require_tenant_admin(request)
    check_editor_assignment_sync(request)
    from deps import get_tenant_id

    from robothor.memory.drift import compute_fact_hash

    tenant_id = get_tenant_id(request)
    identifier = _fact_id(fact_id)
    new_text = _edited_text(body.fact_text if body is not None else None)
    new_entities = _edited_entities(body.entities if body is not None else None)
    if new_text is None and new_entities is None:
        raise HTTPException(status_code=422, detail="an edit needs fact_text, entities or both")
    reason = _reason(body, verb="edit")

    # BEFORE the locking connection, for the reason ``_ranked_by_search``
    # gives: the embedding call must not run while this request holds a pool
    # slot. An unlocked look first, released before the call, so an edit that
    # will be refused below — or that keeps the same words — costs no
    # embedding. The decision is re-made under the lock.
    vector = None
    if new_text is not None:
        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT fact_text, is_active, category FROM memory_facts "
                "WHERE id = %s AND tenant_id = %s",
                (identifier, tenant_id),
            )
            seen = cur.fetchone()
        if (
            seen is not None
            and seen[1]
            and new_text != (seen[0] or "").strip()
            and not _prunable(new_text, seen[2])
        ):
            vector = _embedding(new_text, identifier)

    with get_connection() as conn:
        cur = conn.cursor()
        lock_fact_changes(cur, tenant_id)
        cur.execute(
            "SELECT fact_text, entities, is_active, category, person_id, content_hash, "
            "scope_kind, scope_id FROM memory_facts WHERE id = %s AND tenant_id = %s FOR UPDATE",
            (identifier, tenant_id),
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="no fact with that id")
        (
            old_text,
            old_entities,
            is_active,
            category,
            person_id,
            stored_hash,
            scope_kind,
            scope_id,
        ) = row
        if not is_active:
            # 409, as Forget answers the same staleness: the page's copy of the
            # row is what is wrong, not the request.
            raise HTTPException(
                status_code=409,
                detail="that fact is inactive; only a fact still believed can be edited.",
            )

        _check_read_stamp(cur, identifier, tenant_id, body)
        old_entities = list(old_entities or [])
        # Compared trimmed, as the new text was: saving the same words is not
        # a text edit, keeps the stored text byte for byte, and keeps its vector.
        text_changed = new_text is not None and new_text != (old_text or "").strip()
        text = new_text if text_changed and new_text is not None else (old_text or "")
        if text_changed and _prunable(text, category):
            raise HTTPException(
                status_code=422,
                detail=(
                    f"text under {PRUNE_MIN_CHARS} characters would be retired by the "
                    "nightly prune; say more or forget the fact"
                ),
            )
        refreshed = vector if text_changed else None
        entities = new_entities if new_entities is not None else old_entities
        person = str(person_id) if person_id else None
        # The row's scope is part of its hash: a private fact stays private.
        new_hash = compute_fact_hash(
            text,
            tenant_id=tenant_id,
            category=category or "",
            person_id=person,
            scope_kind=scope_kind,
            scope_id=scope_id,
        )
        metadata: dict[str, Any] = {
            "operator_confirmed": {"at": datetime.now(UTC).isoformat(), "by": actor}
        }
        if text_changed and refreshed is None:
            metadata["embedding_stale"] = True
        # A fresh vector clears an earlier flag; anything else leaves it alone.
        cleared = ["embedding_stale"] if refreshed is not None else []

        # A savepoint, so a collision with another active fact undoes the
        # history row too and leaves the transaction usable for the refusal.
        cur.execute("SAVEPOINT memory_fact_edit")
        try:
            cur.execute(
                "INSERT INTO memory_facts_audit (fact_id, tenant_id, fact_text, "
                "content_hash_at_snapshot, content_hash_expected, reason, snapshot) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb) RETURNING snapshot_id",
                (
                    identifier,
                    tenant_id,
                    old_text,
                    stored_hash,
                    compute_fact_hash(
                        old_text or "",
                        tenant_id=tenant_id,
                        category=category or "",
                        person_id=person,
                        scope_kind=scope_kind,
                        scope_id=scope_id,
                    ),
                    EDIT_SNAPSHOT_REASON,
                    json.dumps({"fact_text": old_text, "entities": old_entities, "actor": actor}),
                ),
            )
            snapshot_id = int(cur.fetchone()[0])
            cur.execute(
                "UPDATE memory_facts SET fact_text = %s, entities = %s, content_hash = %s, "
                "embedding = COALESCE(%s::vector, embedding), "
                f"{edit_assignments(text_changed=text_changed)}, "
                "updated_at = now() WHERE id = %s AND tenant_id = %s",
                (
                    text,
                    entities,
                    new_hash,
                    refreshed,
                    cleared,
                    json.dumps(metadata),
                    identifier,
                    tenant_id,
                ),
            )
        except psycopg2.errors.UniqueViolation:
            cur.execute("ROLLBACK TO SAVEPOINT memory_fact_edit")
            raise HTTPException(
                status_code=409, detail="an active fact with this text already exists"
            ) from None
        copies: list[int] = []
        withdrawn_summary_ids = (
            invalidate_fact_evidence(
                conn,
                tenant_id=tenant_id,
                fact_id=identifier,
                tags_only=not text_changed,
                withdrawn_copy_ids=copies,
                previous_text=old_text,
            )
            if text_changed or entities != old_entities
            else []
        )
        fact = _load(cur, identifier, tenant_id)

    audited(
        request,
        "memory.edit",
        action=str(identifier),
        # Rule 4: identifiers and the operator's sentence — neither the text
        # being replaced nor its replacement.
        fact_id=identifier,
        reason=reason,
    )
    return {
        "fact": fact,
        "snapshot_id": snapshot_id,
        "withdrawn_copy_ids": copies,
        "withdrawn_summary_ids": withdrawn_summary_ids,
    }
