"""
Fact Extraction Layer for Genus OS Memory System.

Extracts structured facts from unstructured content using a local LLM,
then stores them with vector embeddings in PostgreSQL for semantic search.

Architecture:
    Content -> LLM extraction -> Parse JSON -> Store with embedding -> pgvector search

Dependencies:
    - robothor.memory.generation for LLM generation (local ollama by default,
      remote via ROBOTHOR_MEMORY_GENERATION_PROVIDER)
    - robothor.llm.ollama for embeddings (always local)
    - PostgreSQL with pgvector for storage and search
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from robothor.identity.scope import DataScope

import httpx
from psycopg2.extras import RealDictCursor

from robothor.constants import DEFAULT_TENANT
from robothor.db.connection import get_connection
from robothor.llm import ollama as llm_client
from robothor.memory import generation
from robothor.memory.confirmed import is_retirement_protected
from robothor.memory.drift import (
    audit_snapshot,
    compute_fact_hash,
    evaluate_drift,
)
from robothor.memory.importance import edit_assignments
from robothor.memory.recall import (
    Candidate,
    apply_reserved,
    corrections_first,
    fuse,
    graph_only,
    relevance_from_rank,
)
from robothor.memory.vector_tuning import apply_hnsw_session
from robothor.memory.visibility import (
    fact_visibility_sql,
    graph_reader,
    readers_for,
    served_reader,
)
from robothor.memory.withdrawal import (
    invalidate_fact_evidence,
    lock_fact_changes,
    lock_source_write,
)

logger = logging.getLogger(__name__)

VALID_CATEGORIES = [
    "personal",
    "project",
    "decision",
    "preference",
    "event",
    "contact",
    "technical",
    "resolution",
]

#: The six entity types a mention may carry (``entities.VALID_ENTITY_TYPES``;
#: ``entities`` cannot be imported here without a cycle, and a test keeps the
#: two lists equal).
MENTION_TYPES = ["person", "project", "organization", "technology", "location", "event"]

# JSON schema for structured output: one extraction returns, per fact, its
# text, category and confidence, the names it mentions with their type, the
# relations it states between those names, and when the thing happened (only
# when the text says or clearly implies it). Strict: every field is required
# and nothing else is allowed, so constrained decoding (Ollama's grammar, the
# remote provider's strict json_schema) produces exactly this shape.
FACT_EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["facts"],
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "fact_text",
                    "category",
                    "confidence",
                    "event_time",
                    "mentions",
                    "relations",
                ],
                "properties": {
                    "fact_text": {"type": "string"},
                    "category": {"type": "string", "enum": VALID_CATEGORIES},
                    "confidence": {"type": "number"},
                    "event_time": {"type": ["string", "null"]},
                    "mentions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["surface_form", "entity_type"],
                            "properties": {
                                "surface_form": {"type": "string"},
                                "entity_type": {"type": "string", "enum": MENTION_TYPES},
                            },
                        },
                    },
                    "relations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["source", "relation", "target"],
                            "properties": {
                                "source": {"type": "string"},
                                "relation": {"type": "string"},
                                "target": {"type": "string"},
                            },
                        },
                    },
                },
            },
        }
    },
}


#: The date relative dates are read against, when the content was not written
#: today. Unset, the extraction prompt uses the wall clock.
_REFERENCE_DATE: ContextVar[str | None] = ContextVar("extraction_reference_date", default=None)


@contextlib.contextmanager
def extraction_reference_date(date: str) -> Iterator[None]:
    """Extract as if today were ``date`` (ISO), for back-dated history.

    Only a loader of history recorded on another day sets this (the memory
    evaluation's public benchmarks); every production path keeps the clock.
    """
    token = _REFERENCE_DATE.set(date)
    try:
        yield
    finally:
        _REFERENCE_DATE.reset(token)


def build_extraction_prompt(
    content: str, *, context: str | None = None, reference_date: str | None = None
) -> str:
    """Build the LLM prompt for fact extraction.

    ``context`` is shown to the model, clearly delimited, as read-only
    background (the other side of a conversation, say): facts come only from
    the content. The content is always last, after a ``Content:`` line.
    """
    from datetime import UTC, datetime

    today = reference_date or _REFERENCE_DATE.get() or datetime.now(UTC).date().isoformat()
    background = ""
    if context and context.strip():
        background = f"""
Read-only context (background only: do not extract facts from it; use it only to
understand the content):
<<<CONTEXT
{context.strip()}
CONTEXT>>>
"""
    return f"""Extract specific, memorable facts from the content below.

Rules:
- Each fact MUST be a complete sentence with a subject and predicate
- Each fact MUST reference at least one specific named entity (person, organization, place, project, technology)
- Each fact MUST be specific to this content — NOT generic knowledge anyone would know
- Include temporal context when present (dates, "yesterday", "next week", etc.)
- Categorize each fact: decision (someone decided X), preference (someone prefers X), event (X happened), resolution (someone resolved/closed/confirmed an open item, alert, or question), contact (relationship info), project (work/technical), personal (personal life), technical (system/code)
- mentions: every specific name the fact mentions, written exactly as it appears in the fact, with its type (person, project, organization, technology, location, event)
- relations: relationships the fact itself states between two of its mentions, as source, a short verb phrase (works at, manages, uses, ...), target. Use only names listed in that fact's mentions. Leave it empty when the fact states none.
- event_time: when the thing the fact describes happened or will happen, as an ISO date (YYYY-MM-DD) or date-time, ONLY when the content states it or clearly implies it (relative dates are relative to {today}). Otherwise null. Never guess.

Skip:
- Greetings, filler, partial sentences
- Generic statements ("X is a company", "X is available", "meetings are important")
- Single words or numbers without context
- Facts that don't mention any specific person, organization, or project by name
{background}
Content:
{content}"""


def _event_time(value: Any) -> str | None:
    """An ISO date or date-time the model gave, or None. Anything else is dropped."""
    from datetime import date, datetime

    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        if len(text) == 10:
            date.fromisoformat(text)
        else:
            datetime.fromisoformat(text)
    except ValueError:
        return None
    return text


def _mentions(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Typed mentions of one extracted fact, de-duplicated, in order.

    An item in the older joint shape (``entity_details`` of ``name`` and
    ``type``, no ``mentions``) yields the same typed mentions. A legacy item
    (``entities`` names only) yields untyped mentions. An unknown type is kept
    as ``None`` rather than guessed.
    """
    raw = item.get("mentions")
    details = item.get("entity_details")
    pairs: list[tuple[Any, Any]]
    if isinstance(raw, list):
        pairs = [(m.get("surface_form"), m.get("entity_type")) for m in raw if isinstance(m, dict)]
    elif isinstance(details, list):
        pairs = [(d.get("name"), d.get("type")) for d in details if isinstance(d, dict)]
    else:
        names = item.get("entities")
        pairs = [(str(n), None) for n in names if n] if isinstance(names, list) else []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for surface, etype in pairs:
        if not isinstance(surface, str) or not surface.strip():
            continue
        name = surface.strip()
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        t = etype.strip().lower() if isinstance(etype, str) else None
        out.append({"surface_form": name, "entity_type": t if t in MENTION_TYPES else None})
    return out


def _relations(item: dict[str, Any]) -> list[dict[str, str]]:
    raw = item.get("relations")
    out: list[dict[str, str]] = []
    if not isinstance(raw, list):
        return out
    for r in raw:
        if not isinstance(r, dict):
            continue
        # ``relation_type`` is the older joint shape's name for the phrase.
        parts = [r.get("source"), r.get("relation") or r.get("relation_type"), r.get("target")]
        if all(isinstance(p, str) and p.strip() for p in parts):
            source, relation, target = (str(p).strip() for p in parts)
            out.append({"source": source, "relation": relation, "target": target})
    return out


def _parse(raw: str) -> list[dict[str, Any]] | None:
    """Parsed items, or None when the response is not the JSON asked for."""
    if not raw or not raw.strip():
        return None
    from robothor.engine.json_utils import parse_llm_json

    try:
        parsed = parse_llm_json(raw)
    except json.JSONDecodeError:
        return None
    if isinstance(parsed, dict):
        parsed = parsed["facts"] if isinstance(parsed.get("facts"), list) else [parsed]
    if not isinstance(parsed, list):
        return None
    return [p for p in parsed if isinstance(p, dict)]


def parse_extraction_response(raw: str) -> list[dict[str, Any]]:
    """Parse the LLM's extraction response into structured facts.

    Accepts the current shape (``{"facts": [...]}`` with typed mentions,
    relations and event time per fact) and the older one (a bare array with
    ``entities`` names). Handles markdown fences, single objects, missing
    fields, and out-of-range confidence values. Every fact carries
    ``mentions``, ``relations``, ``event_time`` and ``entities`` (the mention
    names, for the ``memory_facts.entities`` column).

    Args:
        raw: Raw LLM response text.

    Returns:
        List of validated fact dictionaries.
    """
    valid_facts: list[dict[str, Any]] = []
    for item in _parse(raw) or []:
        fact_text = item.get("fact_text", "")
        if not isinstance(fact_text, str) or not fact_text.strip():
            continue

        category = str(item.get("category", "personal")).lower().strip()
        if category not in VALID_CATEGORIES:
            category = "personal"

        confidence = item.get("confidence", 0.8)
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = 0.8
        confidence = max(0.0, min(1.0, confidence))

        mentions = _mentions(item)
        valid_facts.append(
            {
                "fact_text": fact_text.strip(),
                "category": category,
                "entities": [m["surface_form"] for m in mentions],
                "confidence": confidence,
                "mentions": mentions,
                "relations": _relations(item),
                "event_time": _event_time(item.get("event_time")),
            }
        )

    filtered = [f for f in valid_facts if passes_quality_filter(f)]
    if len(filtered) < len(valid_facts):
        logger.info("Quality filter: %d/%d facts passed", len(filtered), len(valid_facts))

    return filtered


_GENERIC_PATTERNS = (
    r"^.{1,30}\s+is\s+a\s+(company|person|tool|platform|service|technology)\b",
    r"^.{1,30}\s+is\s+available\b",
    r"^(Hello|Hi|Hey|Thanks|Thank you|Bye|Goodbye)\b",
)


def passes_quality_filter(fact: dict[str, Any], *, require_entities: bool = True) -> bool:
    """The hard filters that reject garbage before it enters the database.

    ``require_entities=False`` is the conversation mode
    (``robothor.memory.conversation_facts``): a fact about the person speaking
    ("The user prefers dark roast") names no entity and is still worth keeping.
    """
    text = fact["fact_text"]
    # Too short to be meaningful (resolutions may be terse but high-value).
    if len(text) < 15 and fact["category"] != "resolution":
        logger.debug("Rejected (too short): %s", text[:50])
        return False
    if require_entities and not fact["entities"]:
        logger.debug("Rejected (no entities): %s", text[:50])
        return False
    if fact["confidence"] < 0.3:
        logger.debug("Rejected (low confidence %.2f): %s", fact["confidence"], text[:50])
        return False
    if re.match(r"^\s*\w+\s*$", text):
        logger.debug("Rejected (single word): %s", text[:50])
        return False
    for pattern in _GENERIC_PATTERNS:
        if re.match(pattern, text, re.IGNORECASE):
            logger.debug("Rejected (generic pattern): %s", text[:50])
            return False
    return True


@dataclass
class Extraction:
    """What one extraction produced.

    ``error`` is ``None`` when the model answered in the shape asked for (an
    empty ``facts`` then means there was nothing worth remembering), else why it
    did not: ``timeout``, ``empty``, ``unparseable`` or the exception's type.
    """

    facts: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


async def extract_facts(
    content: str,
    max_retries: int = 3,
    *,
    timeout: float = 180.0,
    context: str | None = None,
) -> list[dict[str, Any]]:
    """Extract facts from content using the local LLM.

    Retries on empty results because thinking models sometimes exhaust
    their token budget on reasoning before producing content.

    ``timeout`` defaults to 180s, which suits off-request-path callers
    (ingestion, the eval) where nothing is waiting on the result. The request
    path must pass something smaller than its own wall: ``store_memory`` runs
    inside a 120s tool timeout, so the previous unconditional 180s meant the
    inner budget exceeded the outer one and a slow extraction was guaranteed to
    be killed before it could return — 15 of 121 calls over 30 days sat at
    exactly 120,003 ms.

    Measured with the model warm, extraction is ~23s and embedding ~0.12s, so
    this budget governs essentially the whole call; the remaining gap to the
    63.5s production p50 is cold model loading.

    :func:`extract_facts_detailed` also says whether the extraction failed;
    this returns the facts only.

    Args:
        content: Unstructured text content.
        max_retries: Number of attempts before giving up.
        timeout: Hard cap in seconds for all attempts combined.
        context: Read-only background shown to the model, never extracted from.

    Returns:
        List of extracted fact dictionaries, or empty list on failure.
    """
    out = await extract_facts_detailed(content, max_retries, timeout=timeout, context=context)
    return out.facts


async def extract_facts_detailed(
    content: str,
    max_retries: int = 3,
    *,
    timeout: float = 180.0,
    context: str | None = None,
) -> Extraction:
    """:func:`extract_facts`, saying whether it failed and why.

    One model call per attempt returns the facts with their typed mentions,
    relations and event time (:data:`FACT_EXTRACTION_SCHEMA`). There is no
    second entity-extraction call.
    """
    try:
        return await asyncio.wait_for(
            _extract_facts_inner(content, max_retries, context=context), timeout=timeout
        )
    except TimeoutError:
        logger.warning("extract_facts hard timeout (%.0fs) — returning empty", timeout)
        return Extraction([], "timeout")


async def _extract_facts_inner(
    content: str,
    max_retries: int,
    *,
    context: str | None = None,
) -> Extraction:
    """Inner implementation of extract_facts (no timeout wrapper)."""
    prompt = build_extraction_prompt(content, context=context)
    error: str | None = "empty"
    for attempt in range(max_retries):
        try:
            logger.info("extract_facts attempt %d/%d", attempt + 1, max_retries)
            raw = await generation.generate(
                prompt=prompt,
                system="Extract facts from the content as JSON.",
                # Named constant, not a literal: 1024 truncated 59% of
                # production extractions mid-JSON, and the caller scored the
                # unparseable body as "no facts in this conversation".
                max_tokens=generation.EXTRACTION_MAX_TOKENS,
                format=FACT_EXTRACTION_SCHEMA,
                think=False,
            )
            logger.info("LLM returned %d chars", len(raw) if raw else 0)
            if not raw or not raw.strip():
                logger.warning("Empty response from LLM on attempt %d", attempt + 1)
                error = "empty"
                continue
            if _parse(raw) is None:
                logger.warning("Unparseable extraction on attempt %d", attempt + 1)
                error = "unparseable"
                continue
            error = None
            facts = parse_extraction_response(raw)
            if facts:
                logger.info("Parsed %d facts on attempt %d", len(facts), attempt + 1)
                return Extraction(facts)
            logger.warning("Parsed 0 facts from %d chars on attempt %d", len(raw), attempt + 1)
        except Exception as e:
            logger.warning("extract_facts attempt %d failed: %s", attempt + 1, e)
            error = type(e).__name__
    if error is not None:
        logger.error("extract_facts failed after %d attempts: %s", max_retries, error)
    return Extraction([], error)


_dedup_flag_warned = False


def _write_dedup_enabled() -> bool:
    """Write-time dedup is always on. The MEMORY_WRITE_DEDUP flag is retired.

    Migration 078's partial unique index on active (tenant_id, content_hash)
    is global, so gating dedup per-process turned duplicate stores from any
    writer launched without the flag (e.g. cron-launched ingest) into hard
    duplicate-key ERRORs. The env var is read only to warn that it no longer
    does anything.
    """
    global _dedup_flag_warned  # noqa: PLW0603
    if os.environ.get("MEMORY_WRITE_DEDUP") is not None and not _dedup_flag_warned:
        logger.warning(
            "MEMORY_WRITE_DEDUP is deprecated and ignored — "
            "write-time dedup is always enabled (migration 078 index is global)"
        )
        _dedup_flag_warned = True
    return True


_INSERT_FACT_SQL = """
    INSERT INTO memory_facts
    (fact_text, category, entities, confidence, source_content, source_type,
     embedding, metadata, tenant_id, content_hash)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""
_INSERT_FACT_ON_CONFLICT = (
    " ON CONFLICT (tenant_id, content_hash) "
    "WHERE is_active = TRUE AND content_hash IS NOT NULL DO NOTHING"
)


#: ``store_fact``'s insert: origin, event time, scope and source channel are
#: written with the row (they decide its hash and who reads it), and
#: ``person_id`` only when it is a CRM person of the tenant (its foreign key).
_INSERT_FACT_FULL_SQL = """
    INSERT INTO memory_facts
    (fact_text, category, entities, confidence, source_content, source_type,
     embedding, metadata, tenant_id, content_hash,
     origin, event_time, scope_kind, scope_id, source_channel, person_id)
    SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::timestamptz, %s, %s, %s,
           (SELECT p.id FROM crm_people p WHERE p.id = %s::uuid AND p.tenant_id = %s)
"""


def _is_uuid(value: Any) -> bool:
    import uuid

    try:
        uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return False
    return True


def _strip_nul(value: Any) -> tuple[Any, int]:
    """Return ``value`` with every NUL (0x00) removed, and how many were removed.

    Postgres text columns reject NUL, and jsonb rejects the ``\\u0000`` escape
    ``json.dumps`` writes for it, so one NUL in extracted text used to fail the
    whole insert. Only NUL is touched; every other character is kept. Strings
    inside lists, tuples and dicts (keys and values) are cleaned too.
    """
    if isinstance(value, str):
        removed = value.count("\x00")
        return (value.replace("\x00", ""), removed) if removed else (value, 0)
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        total = 0
        for k, v in value.items():
            clean_k, nk = _strip_nul(k)
            clean_v, nv = _strip_nul(v)
            out[clean_k] = clean_v
            total += nk + nv
        return out, total
    if isinstance(value, list | tuple):
        items = [_strip_nul(v) for v in value]
        cleaned = [v for v, _ in items]
        return (tuple(cleaned) if isinstance(value, tuple) else cleaned), sum(n for _, n in items)
    return value, 0


def _strip_nul_for_write(
    what: str,
    facts_in: list[dict[str, Any]],
    source_content: str,
    source_type: str,
    metadata: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], str, str, dict[str, Any] | None]:
    """Strip NUL from every string a fact insert writes, before it is hashed.

    Called at the top of ``store_fact`` and ``store_facts_batch`` (the only
    callers of ``_insert_fact``) rather than inside ``_insert_fact``, because
    the content hash and the embedding are computed first and must describe
    the text actually stored. Logs one content-free line with the count.
    """
    (clean_facts, clean_source, clean_type, clean_meta), removed = _strip_nul(
        (facts_in, source_content, source_type, metadata)
    )
    if removed:
        logger.warning("%s: stripped %d NUL character(s) before write", what, removed)
    return clean_facts, clean_source, clean_type, clean_meta


def _insert_fact(
    cur: Any,
    params: tuple[Any, ...],
    *,
    tenant_id: str,
    content_hash: str,
    sql: str = _INSERT_FACT_SQL,
    require_new: bool = False,
) -> int:
    """Insert one memory_facts row and return its id.

    Dedup is unconditional: a byte-identical active fact short-circuits to
    the existing row's id (no new row, no duplicate-key error) via the 078
    partial unique index. A derived write can require a new row so it never
    attaches source evidence to an independent fact.
    """
    _write_dedup_enabled()  # emits the deprecation warning if the retired flag is set
    cur.execute(sql + _INSERT_FACT_ON_CONFLICT + " RETURNING id", params)
    row = cur.fetchone()
    if row is not None:
        return int(row[0])
    if require_new:
        return 0
    cur.execute(
        "SELECT id FROM memory_facts "
        "WHERE tenant_id = %s AND content_hash = %s AND is_active = TRUE "
        "ORDER BY id DESC LIMIT 1",
        (tenant_id, content_hash),
    )
    existing = cur.fetchone()
    return int(existing[0]) if existing else 0


async def store_fact(
    fact: dict[str, Any],
    source_content: str,
    source_type: str,
    metadata: dict[str, Any] | None = None,
    *,
    tenant_id: str = "",
    origin: str | None = None,
    event_time: str | None = None,
    scope_kind: str = "shared",
    scope_id: str | None = None,
    source_channel: str | None = None,
    embedding: list[float] | None = None,
    after_insert: Callable[[Any, int], None] | None = None,
    require_new: bool = False,
) -> int:
    """Store a fact with its embedding in the database.

    Args:
        fact: Fact dictionary with fact_text, category, entities, confidence.
        source_content: Original content the fact was extracted from.
        source_type: Type of source (conversation, email, etc.).
        metadata: Optional additional metadata.
        tenant_id: Tenant scope for data isolation.
        origin: Who asserted it (``graph_schema.Origin``); None for a caller
            that predates origins (the row is then ranked as agent-generated).
        event_time: When the thing happened, ISO, if the source said so.
        scope_kind / scope_id: Who may read it; shared unless a caller asks.
            A ``user`` scope's ``scope_id`` is its owner (``person:{id}`` or
            ``user:{uid}``); a ``person:`` owner also sets ``person_id`` (when it
            is a CRM person of the tenant), which today's readers filter on. A
            non-shared scope enters the content hash, so a private fact never
            deduplicates into anyone else's.
        source_channel: Where the content came from.
        embedding: A vector already computed for ``fact_text``, to save a call.
        require_new: Refuse duplicates instead of applying the callback to an existing row.
        after_insert: Called with the insert's cursor and the row's id inside
            the insert's transaction, before it commits (conflict resolution
            closes the values a fact replaces there, so the two never part).
            If it raises, the insert is rolled back and the error propagates.

    Returns:
        The database ID of the stored fact, or 0 if the quality gate refused it
        in enforce mode.
    """
    from robothor.engine.run_context import benchmark_write_refused
    from robothor.memory.quality import quality_mode, record_shadow_rejection, score_fact
    from robothor.memory.source_guard import SourceChangedError
    from robothor.memory.source_withdrawal import source_write_allowed

    # A benchmark run may only write the sandbox tenant (incident 2026-09-12).
    # Checked before the quality gate and the embedding: a fact we will not keep
    # should cost neither.
    if benchmark_write_refused(tenant_id or DEFAULT_TENANT, what="store_fact"):
        return 0

    [fact], source_content, source_type, metadata = _strip_nul_for_write(
        "store_fact", [fact], source_content, source_type, metadata
    )

    _mode = quality_mode()
    _verdict = None
    if _mode != "off":
        _verdict = score_fact(fact["fact_text"], confidence=fact.get("confidence"))
        if not _verdict.accept and _mode == "enforce":
            # Refused BEFORE the embedding call: a fact we will not keep should
            # not cost an embedding. Measured on a live corpus, this gate
            # refuses under 1%.
            # The reason only: a fact's text is remembered content and does
            # not belong in a log line.
            logger.info(
                "store_fact refused by quality gate: %s (%d characters)",
                _verdict.reason,
                len(fact["fact_text"]),
            )
            return 0

    if embedding is None:
        embedding = await llm_client.get_embedding_async(fact["fact_text"])
    resolved_tenant = tenant_id or DEFAULT_TENANT
    kind = scope_kind or "shared"
    sid = None if kind == "shared" else (str(scope_id) if scope_id else None)
    if kind != "shared" and sid is None:
        raise ValueError(f"store_fact: a {kind!r} fact needs a scope_id")
    content_hash = compute_fact_hash(
        fact["fact_text"],
        tenant_id=resolved_tenant,
        category=fact["category"],
        scope_kind=kind,
        scope_id=sid,
    )
    # memory_facts.person_id references crm_people, so a private fact names its
    # owner only when the owner is a person of this tenant.
    owner = (sid.split(":", 1)[1] if sid.startswith("person:") else sid) if sid else None
    person = owner if kind == "user" and _is_uuid(owner) else None

    def _insert() -> int:
        with get_connection() as conn:
            cur = conn.cursor()
            if source_type == "conversation":
                lock_source_write(cur, resolved_tenant)
                if not source_write_allowed(
                    cur,
                    tenant_id=resolved_tenant,
                    source_type=source_type,
                    source_content=source_content,
                    metadata=metadata or {},
                ):
                    raise SourceChangedError
            fid = _insert_fact(
                cur,
                (
                    fact["fact_text"],
                    fact["category"],
                    fact.get("entities", []),
                    fact.get("confidence", 1.0),
                    source_content,
                    (source_type or "")[:50] or None,
                    embedding,
                    json.dumps(metadata or {}),
                    resolved_tenant,
                    content_hash,
                    origin,
                    event_time,
                    kind,
                    sid,
                    (source_channel or "")[:50] or None,
                    person,
                    resolved_tenant,
                ),
                tenant_id=resolved_tenant,
                content_hash=content_hash,
                sql=_INSERT_FACT_FULL_SQL,
                require_new=require_new,
            )
            if after_insert is not None and fid:
                after_insert(cur, fid)
            return fid

    # Off the event loop: the write path reaches this from the engine's loop.
    try:
        fact_id = await asyncio.to_thread(_insert)
    except SourceChangedError:
        logger.info("Skipped memory write because its source changed")
        return 0

    # Shadow leaves a trace or it proves nothing. This repo already has one flag
    # whose "zero events" evidence was vacuous because observe wrote nothing.
    if fact_id and _verdict is not None and not _verdict.accept and _mode == "shadow":
        record_shadow_rejection(fact_id, resolved_tenant, _verdict)

    return fact_id


async def store_facts_batch(
    facts: list[dict[str, Any]],
    source_content: str,
    source_type: str,
    metadata: dict[str, Any] | None = None,
    *,
    tenant_id: str = "",
) -> list[int]:
    """Store multiple facts with batch-embedded vectors.

    Embeds all fact texts in a single Ollama call, then inserts each fact
    with its pre-computed embedding.

    Args:
        facts: List of fact dicts with fact_text, category, entities, confidence.
        source_content: Original content the facts were extracted from.
        source_type: Type of source (conversation, email, etc.).
        metadata: Optional additional metadata.
        tenant_id: Tenant scope for data isolation.

    Returns:
        List of database IDs for the stored facts.
    """
    if not facts:
        return []

    from robothor.engine.run_context import benchmark_write_refused

    # The boundary, not a call site. ``MEMORY_ASYNC_WRITE`` is off by default,
    # so ``store_memory`` reaches the database through here rather than through
    # the write-job queue — guarding only the queue would have left the path
    # that caused incident 2026-09-12 open.
    if benchmark_write_refused(tenant_id or DEFAULT_TENANT, what="store_facts_batch"):
        return []

    facts, source_content, source_type, metadata = _strip_nul_for_write(
        "store_facts_batch", facts, source_content, source_type, metadata
    )

    texts = [f["fact_text"] for f in facts]
    embeddings = await llm_client.get_embeddings_batch_async(texts)
    resolved_tenant = tenant_id or DEFAULT_TENANT

    with get_connection() as conn:
        cur = conn.cursor()
        ids = []

        for fact, embedding in zip(facts, embeddings, strict=True):
            content_hash = compute_fact_hash(
                fact["fact_text"], tenant_id=resolved_tenant, category=fact["category"]
            )
            ids.append(
                _insert_fact(
                    cur,
                    (
                        fact["fact_text"],
                        fact["category"],
                        fact.get("entities", []),
                        fact.get("confidence", 1.0),
                        source_content,
                        source_type,
                        embedding,
                        json.dumps(metadata or {}),
                        resolved_tenant,
                        content_hash,
                    ),
                    tenant_id=resolved_tenant,
                    content_hash=content_hash,
                )
            )

    logger.info("store_facts_batch: stored %d facts with batch embeddings", len(ids))
    return ids


async def update_fact(
    fact_id: int,
    *,
    fact_text: str,
    tenant_id: str = "",
    category: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Update a `memory_facts` row with Rip 7 external-drift detection.

    Reads the active row, recomputes the canonical content_hash from
    the stored fields, and compares it to the persisted hash. If the
    two disagree, another writer has touched the row out of band — we
    snapshot the stored state into `memory_facts_audit` and (in
    enforce mode) refuse the update.

    Returns one of::

        {"ok": True, "fact_id": int}
        {"error": "not_found", "fact_id": int}
        {"error": "concurrent_change", "fact_id": int}
        {"error": "drift_refused", "fact_id": int, "audit_snapshot_id": int|None}

    The drift check is fully bypassed when Rip 7 is off (default).

    A changed ``fact_text`` is re-embedded between the read and the write. That
    call is not bounded here (it has the provider client's own timeout and
    retries), so a slow provider delays the write and widens the unlocked gap
    after the drift check. A caller that needs a bound sets its own, as the
    bridge's edit route does.

    The write requires an active row with the same text and category. This
    also applies to a metadata-only update so a delayed note cannot restore
    an old statement under the priority assigned to a newer one.
    A change to the wording or category also retires linked generated
    recall in this transaction.
    """
    resolved_tenant = tenant_id or DEFAULT_TENANT

    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT fact_text, tenant_id, category, person_id, content_hash,
                   scope_kind, scope_id
              FROM memory_facts
             WHERE id = %s AND tenant_id = %s AND is_active
            """,
            (fact_id, resolved_tenant),
        )
        row = cur.fetchone()
        if row is None:
            return {"error": "not_found", "fact_id": fact_id}

        (
            current_text,
            current_tenant,
            current_category,
            current_person,
            stored_hash,
            scope_kind,
            scope_id,
        ) = row

        decision = evaluate_drift(
            stored_hash,
            fact_text=current_text or "",
            tenant_id=current_tenant or resolved_tenant,
            category=current_category or "",
            person_id=str(current_person) if current_person else None,
            scope_kind=scope_kind,
            scope_id=scope_id,
        )

        if decision.drift_detected:
            recomputed = compute_fact_hash(
                current_text or "",
                tenant_id=current_tenant or resolved_tenant,
                category=current_category or "",
                person_id=str(current_person) if current_person else None,
                scope_kind=scope_kind,
                scope_id=scope_id,
            )
            snap_id = audit_snapshot(
                cur,
                fact_id=fact_id,
                tenant_id=current_tenant or resolved_tenant,
                fact_text=current_text,
                hash_at_snapshot=stored_hash,
                hash_expected=recomputed,
                reason="pre_update_drift_detected",
            )
            logger.warning(
                "Memory drift detected on fact %d (tenant=%s, mode=%s, snapshot=%s)",
                fact_id,
                current_tenant,
                decision.mode,
                snap_id,
            )
            if decision.action == "refuse":
                return {
                    "error": "drift_refused",
                    "fact_id": fact_id,
                    "audit_snapshot_id": snap_id,
                }

    # Apply the update with a fresh hash over the new state.
    new_category = category if category is not None else current_category
    new_person = str(current_person) if current_person else None
    new_hash = compute_fact_hash(
        fact_text,
        tenant_id=current_tenant or resolved_tenant,
        category=new_category or "",
        person_id=new_person,
        scope_kind=scope_kind,
        scope_id=scope_id,
    )

    # A changed text gets a fresh vector, the way store_fact embeds a new
    # fact, so search ranks it by its new words. Embedded between the two
    # connections: the call must not hold a pool slot. On failure the old
    # vector stays (nothing backfills a missing one) and the row says it is
    # stale; a fresh vector clears that flag.
    vector: list[float] | None = None
    merged: dict[str, Any] = dict(metadata or {})
    if fact_text != (current_text or ""):
        try:
            vector = await llm_client.get_embedding_async(fact_text)
        except Exception as exc:  # noqa: BLE001 -- any provider failure degrades the same way
            logger.warning(
                "update_fact: fact %d saved without a fresh embedding: %s",
                fact_id,
                type(exc).__name__,
            )
            merged["embedding_stale"] = True
    cleared = ["embedding_stale"] if vector is not None else []

    with get_connection() as conn:
        cur = conn.cursor()
        lock_fact_changes(cur, resolved_tenant)
        # Metadata is merged onto the stored object, never replaced, so keys the
        # caller did not send (operator_confirmed among them) survive.
        cur.execute(
            f"""
            UPDATE memory_facts
               SET fact_text = %s,
                   category = COALESCE(%s, category),
                   embedding = COALESCE(%s::vector, embedding),
                   {edit_assignments(text_changed=fact_text != current_text)},
                   content_hash = %s,
                   consolidated_at = CASE
                       WHEN fact_text IS DISTINCT FROM %s
                         OR category IS DISTINCT FROM COALESCE(%s, category)
                       THEN NULL
                       ELSE consolidated_at
                   END,
                   updated_at = NOW()
             WHERE id = %s AND tenant_id = %s AND is_active
               AND fact_text IS NOT DISTINCT FROM %s
               AND category IS NOT DISTINCT FROM %s
            """,
            (
                fact_text,
                category,
                vector,
                cleared,
                json.dumps(merged),
                new_hash,
                fact_text,
                category,
                fact_id,
                resolved_tenant,
                current_text,
                current_category,
            ),
        )
        if cur.rowcount == 0:
            return {"error": "concurrent_change", "fact_id": fact_id}
        if fact_text != current_text or new_category != current_category:
            invalidate_fact_evidence(
                conn,
                tenant_id=resolved_tenant,
                fact_id=fact_id,
                tags_only=fact_text == current_text,
                previous_text=current_text,
            )

    return {"ok": True, "fact_id": fact_id}


async def search_insights(
    query: str,
    limit: int = 5,
    *,
    tenant_id: str = "",
) -> list[dict[str, Any]]:
    """Search cross-domain insights by vector similarity.

    Args:
        query: Search query text.
        limit: Maximum number of results.
        tenant_id: Tenant scope for data isolation.

    Returns:
        List of matching insight dictionaries sorted by similarity.
    """
    try:
        embedding = await _embed_query(query)
    except httpx.HTTPError as e:
        # Insight search is vector-only: without an embedding there is no
        # keyword leg to fall back to. Degrade to no insights rather than
        # killing the caller's whole search with a transport error.
        logger.warning(
            "search_insights: embedding fetch failed (%s) — returning no insights",
            type(e).__name__,
        )
        return []

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        apply_hnsw_session(cur)
        cur.execute(
            """
            SELECT id, insight_text, source_fact_ids, categories, entities,
                   created_at, metadata,
                   1 - (embedding <=> %s::vector) as similarity
            FROM memory_insights
            WHERE is_active = TRUE AND embedding IS NOT NULL
              AND tenant_id = %s
            ORDER BY embedding <=> %s::vector
            LIMIT %s
            """,
            (embedding, tenant_id or DEFAULT_TENANT, embedding, limit),
        )
        results = [dict(r) for r in cur.fetchall()]

    for r in results:
        r["source"] = "insight"

    return results


def _reranker_enabled_default() -> bool:
    """Feature flag for reranker. Default on; kill-switch via env."""
    raw = os.environ.get("MEMORY_RERANK_ENABLED", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _rank_blend_enabled() -> bool:
    """Blend importance/recency/access into final ranking. Default on."""
    raw = os.environ.get("MEMORY_RANK_BLEND", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _dedup_enabled() -> bool:
    """Suppress near-duplicate hits in results. Default on."""
    raw = os.environ.get("MEMORY_DEDUP", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _temporal_coherence_enabled() -> bool:
    """Supersession-aware temporal ranking (R1). Default OFF (observe first).

    When on, a `decision` fact that has been superseded — either explicitly
    (`superseded_by` set by conflict resolution) or by inference (a later
    decision sharing the same topic) — is demoted, and a fresh decision is
    boosted. Fixes "agent acts on a stale decision": the latest decision wins
    even when an older one is a closer lexical match. Gated so it can be
    measured on the memory-eval suite before flipping on.
    """
    raw = os.environ.get("MEMORY_TEMPORAL_COHERENCE", "0").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _rerank_wide_enabled() -> bool:
    """Rerank a WIDE survivor pool, then let `_blend_rank` cut to `limit` (WS-1).

    Default OFF (observe). When off, the cross-encoder truncates to `limit`
    *before* the recency/importance blend runs, so a fresh, high-importance,
    on-topic fact the 0.6B reranker drops can never be rescued. When on, rerank
    keeps ``max(limit*4, 24)`` survivors (bounded by the reranker's candidate
    cap) and the blend does the final cut, with a small bonus for
    ``rerank_relevant=yes`` (a graded score of at least 0.5). It also widens
    each fact leg's fetch to ``LEG_FETCH_MIN_WIDE``.
    """
    raw = os.environ.get("MEMORY_RERANK_WIDE", "0").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _episode_merge_enabled() -> bool:
    """Merge episodes/insights/chat-turns on the RERANKED path too (WS-1.3).

    Default OFF. The reranker branch used to return before the
    include_episodes / second include_insights append, so the (only populated)
    episode store was invisible whenever the reranker was on (the prod default).

    ``search_facts`` no longer reads this flag: the auxiliary stores are fusion
    legs (``_auxiliary_legs``) on the single ranking path, so ``include_*``
    alone decides whether they take part, reranked or not. The reader stays
    until the flag's removal story retires it with the other memory flags.
    """
    raw = os.environ.get("MEMORY_EPISODE_MERGE", "0").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _recency_key(r: dict[str, Any]) -> tuple[float, int]:
    """Sortable "how recent" key: (created_at epoch, id).

    For co-ingested facts (same batch → identical created_at), `id` (serial,
    monotonic with insertion order) is the only signal of which came later —
    so it is the tie-breaker for both the deterministic sort and supersession
    inference.
    """
    ca = r.get("created_at")
    ts = ca.timestamp() if ca is not None and hasattr(ca, "timestamp") else 0.0
    return (ts, int(r.get("id") or 0))


# Recency half-life: a 7-day half-life keeps a usable gradient across the
# week+ window where most queries live (a 72h half-life flattened everything
# older than a few days to ~0, so recency stopped differentiating).
_RECENCY_HALFLIFE_HOURS = 168.0


def _norm_tokens(text: str) -> frozenset[str]:
    return frozenset(re.sub(r"[^a-z0-9 ]", " ", (text or "").lower()).split())


def _dedupe(results: list[dict[str, Any]], threshold: float = 0.75) -> list[dict[str, Any]]:
    """Drop near-duplicate rows, keeping one of each pair in the better place.

    Catches exact dups, subsets, and lexical near-dups (Jaccard token overlap
    >= threshold) — e.g. the camera-detection spam and reworded restatements
    that otherwise fill the top of a result set. Conservative: only suppresses
    clear textual overlap, not merely topically-related facts.

    Which row survives: the higher-ranked one, except between a fact and a
    conversation row, where it is :func:`_survivor`'s (the fact, unless the
    conversation row is newer and names a value the fact lacks), in the
    higher-ranked place.
    """
    kept: list[dict[str, Any]] = []
    kept_tokens: list[frozenset[str]] = []
    for r in results:
        toks = _row_tokens(r)
        j = _near_duplicate_index(toks, kept_tokens, threshold)
        if j is None:
            kept.append(r)
            kept_tokens.append(toks)
        elif _survivor(kept[j], kept_tokens[j], r, toks) is r:
            kept[j], kept_tokens[j] = r, toks
    return kept


def _is_conversation(row: dict[str, Any]) -> bool:
    return row.get("kind") == "segment"


def _is_fact(row: dict[str, Any]) -> bool:
    return bool(row.get("kind", "fact") == "fact")


#: Words of a conversation row's format, not of what was said.
_ROLE_TOKENS = frozenset({"user", "assistant"})


def _survivor(
    first: dict[str, Any],
    first_tokens: frozenset[str],
    later: dict[str, Any],
    later_tokens: frozenset[str],
) -> dict[str, Any]:
    """Which of two near-duplicate rows to keep; ``first`` is the higher-ranked.

    Between a fact and a conversation row the fact survives: it is the
    curated, trust-labelled form, and a one-line window that restates it and
    scores a little higher used to remove it. The conversation row survives
    instead only when it is newer than the fact (the day it was said against
    the day the fact was recorded) and names a value the fact lacks, a number
    or a name (:func:`_value_tokens`): the update shape, the old value
    restated beside a new one, where the fact is the older value. Wording
    alone (a lead-in, an acknowledgement) is not saying more: a restatement
    told again later keeps the fact, not a dated copy of it. Keeping both would bring back the very pair this rule
    removes. A date missing on either side keeps the fact. Any other pair
    keeps ``first``.
    """
    pair = (first, later)
    fact = next((r for r in pair if _is_fact(r)), None)
    conv = next((r for r in pair if _is_conversation(r)), None)
    if fact is None or conv is None:
        return first
    fact_tokens = first_tokens if fact is first else later_tokens
    conv_tokens = first_tokens if conv is first else later_tokens
    said, recorded = conv.get("ended_at"), fact.get("created_at")
    newer = said is not None and recorded is not None and _as_time(said) > _as_time(recorded)
    if newer and conv_tokens - fact_tokens & _value_tokens(_row_text_of(conv)):
        return conv
    return fact


#: Where a sentence starts: a capital there is grammar, not a name.
_SENTENCE_BREAK = re.compile(r"(?<=[.!?:;])\s+|\n+")
_SPEAKER_LABEL = re.compile(r"^(?:user|assistant)\s*:\s*", re.IGNORECASE)


def _value_tokens(text: str) -> frozenset[str]:
    """The words of ``text`` that name a value: a number, or a name.

    A word holding a digit is a number; a capitalised word of two or more
    letters that does not open a sentence (nor follow a speaker label) is a
    name. What is left is wording: a lead-in ("For the record:"), an
    acknowledgement ("Thanks, got it."), connectives.
    """
    out: set[str] = set()
    for sentence in _SENTENCE_BREAK.split(text or ""):
        words = _SPEAKER_LABEL.sub("", sentence.strip()).split()
        for n, word in enumerate(words):
            core = word.strip("\"'()[],.;:!?")
            if any(ch.isdigit() for ch in core) or (n > 0 and len(core) > 1 and core[0].isupper()):
                out |= _norm_tokens(core)
    return frozenset(out)


def _row_text_of(row: dict[str, Any]) -> str:
    return str(row.get("fact_text") or row.get("insight_text") or row.get("content") or "")


#: A conversation row restates a superseded fact when it holds at least this
#: share of the fact's words ...
RESTATES_FACT_SHARE = 0.75
#: ... and those words are at least this share of its own: the rest is framing
#: ("Quick update", "Noted"), not something else it says.
RESTATES_ROW_SHARE = 0.5
#: How far back a supersession chain is walked from a current fact.
SUPERSEDED_WALK_DEPTH = 8


def mark_restatements(rows: list[dict[str, Any]], predecessors: list[tuple[str, int]]) -> None:
    """Mark each conversation row that restates a superseded fact.

    ``predecessors`` pairs a superseded fact's text with the id of the current
    fact that replaced it. A row that restates one (:data:`RESTATES_FACT_SHARE`,
    :data:`RESTATES_ROW_SHARE`) gets ``restates_superseded``: the sorted ids of
    those current facts, which ``recall.pack_rows`` reads.
    """
    known = [(_norm_tokens(text), int(current)) for text, current in predecessors]
    for row in rows:
        if not _is_conversation(row):
            continue
        toks = _row_tokens(row) - _ROLE_TOKENS
        if not toks:
            continue
        hits = set()
        for fact_toks, current in known:
            shared = len(fact_toks & toks)
            if (
                fact_toks
                and shared >= RESTATES_FACT_SHARE * len(fact_toks)
                and shared >= RESTATES_ROW_SHARE * len(toks)
            ):
                hits.add(current)
        if hits:
            row["restates_superseded"] = sorted(hits)


def _superseded_predecessors(fact_ids: list[int], tenant_id: str) -> list[tuple[str, int]]:
    """(text, current fact id) for every fact the given facts replaced, transitively.

    Only ``tenant_id``'s facts are read, at every step of the walk.
    """
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            WITH RECURSIVE walk(id, fact_text, current_id, depth) AS (
                SELECT f.id, f.fact_text, f.superseded_by, 1
                  FROM memory_facts f
                 WHERE f.tenant_id = %(tenant)s AND f.superseded_by = ANY(%(ids)s)
                UNION ALL
                SELECT f.id, f.fact_text, w.current_id, w.depth + 1
                  FROM memory_facts f JOIN walk w ON f.superseded_by = w.id
                 WHERE f.tenant_id = %(tenant)s AND w.depth < %(depth)s
            )
            SELECT fact_text, current_id FROM walk
            """,
            {"tenant": tenant_id, "ids": fact_ids, "depth": SUPERSEDED_WALK_DEPTH},
        )
        return [(str(text or ""), int(current)) for text, current in cur.fetchall()]


_MONTH_NAMES = (
    # "may" only as a month: "in May", "May 2021", "4 May" (not "may I").
    r"january|february|march|april|june|july|august|september|october|november|december"
    r"|(?<=in )may|(?<=\d )may|may(?= \d)"
)
#: A question naming a point or span in the past: a year, a month, or words
#: that ask about an earlier state.
_PAST_TIME = re.compile(
    rf"\b(?:(?:19|20)\d\d|(?:{_MONTH_NAMES})|used to|did\s+\w+(?:\s+\w+)?\s+use to|previously|formerly|originally"
    r"|before|ago|back then|at the time|in the past|last (?:year|month|week))\b",
    re.IGNORECASE,
)


def asks_about_a_past_time(query: str) -> bool:
    """Whether ``query`` asks about a past time (a year, a month, "used to", "before" ...).

    Such a question wants the value as it was then, so a conversation row
    restating a value that was later replaced is its evidence, not stale.
    """
    return bool(_PAST_TIME.search(query or ""))


async def _mark_superseded_restatements(
    rows: list[dict[str, Any]], tenant_id: str, query: str
) -> None:
    """:func:`mark_restatements` against what the returned facts replaced,
    unless the question asks about a past time (:func:`asks_about_a_past_time`)."""
    if asks_about_a_past_time(query) or not any(_is_conversation(r) for r in rows):
        return
    ids = [int(r["id"]) for r in rows if r.get("kind") == "fact" and r.get("id") is not None]
    if not ids:
        return
    try:
        replaced = await asyncio.to_thread(_superseded_predecessors, ids, tenant_id)
    except Exception as exc:  # noqa: BLE001 - the rule is lost, the recall is not
        logger.warning("superseded-value lookup failed, no row is left out: %s", exc)
        return
    mark_restatements(rows, replaced)


def _as_time(value: Any) -> Any:
    """A datetime from a datetime or an ISO 8601 string (UTC when naive)."""
    from datetime import UTC, datetime

    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if isinstance(value, datetime) and value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value


def _row_tokens(r: dict[str, Any]) -> frozenset[str]:
    return _norm_tokens(_row_text_of(r))


def _is_near_duplicate(
    toks: frozenset[str], kept_tokens: list[frozenset[str]], threshold: float = 0.75
) -> bool:
    """``_dedupe``'s test of one row against rows already kept."""
    return _near_duplicate_index(toks, kept_tokens, threshold) is not None


def _near_duplicate_index(
    toks: frozenset[str], kept_tokens: list[frozenset[str]], threshold: float = 0.75
) -> int | None:
    """The first kept row ``toks`` near-duplicates, or None."""
    for i, kt in enumerate(kept_tokens):
        if not toks or not kt:
            continue
        union = len(toks | kt)
        jac = len(toks & kt) / union if union else 0.0
        if jac >= threshold or toks <= kt or kt <= toks:
            return i
    return None


def _assign_relevance(results: list[dict[str, Any]]) -> None:
    """Set ``relevance`` (0..1) on every row: one scale for every leg.

    The reranker's graded score when the row has one, else a function of its
    fused rank (``fused_rank``, or its position when absent). Cosine
    similarity is never used: only the dense leg has it, so mixing it in put
    dense and keyword-only hits on two different scales.
    """
    for i, r in enumerate(results):
        score = r.get("rerank_score")
        if score is None:
            rank = r.get("fused_rank")
            score = relevance_from_rank(i if rank is None else int(rank))
        r["relevance"] = float(score)


#: Weights of the unified blend. Utility took over the 0.05 that raw
#: ``access_count`` had: ranking by how often a fact was retrieved made it
#: retrieved more, whatever it was worth.
BLEND_WEIGHTS: dict[str, float] = {
    "relevance": 0.55,
    "recency": 0.25,
    "importance": 0.15,
    "utility": 0.05,
}

#: Largest relevance lead utility can overturn, other signals equal: utility
#: in [-1, 1] spans exactly ``BLEND_WEIGHTS["utility"]`` of blend, so a fact
#: more relevant by more than this ranks first whatever either's utility.
UTILITY_RANK_MARGIN = BLEND_WEIGHTS["utility"] / BLEND_WEIGHTS["relevance"]


def utility_rank_term(utility: float | None) -> float:
    """Blend contribution of a fact's utility: 0 when neutral or unknown."""
    if utility is None:
        return 0.0
    u = max(-1.0, min(1.0, float(utility)))
    return BLEND_WEIGHTS["utility"] * u / 2.0


def _blend_rank(results: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Unified-score re-rank (relevance + recency + importance + utility), then dedupe.

    Per live feedback, recency is weighted heavily (operator wants the freshest
    of several relevant hits surfaced first) while relevance stays the largest
    single signal so on-topic hits keep the top. Near-duplicates are then
    collapsed so the first few results are distinct. Relevance is the single
    scale set by ``_assign_relevance``.
    """
    coherence_on = _temporal_coherence_enabled()
    # When the wide-rerank pool is in use, the candidate list mixes cross-encoder
    # "yes" and "no" rows; fold the verdict in as a soft signal (not a hard gate)
    # so relevance stays authoritative but a confirmed-relevant hit is nudged up.
    wide_on = _rerank_wide_enabled()

    # R1: read-time supersession inference. Among `decision` facts, a decision
    # that shares a topic (>=2 entities) with a LATER decision is treated as
    # superseded — the freshest decision on a topic is the current one. >=2
    # shared entities avoids cross-linking unrelated decisions that merely
    # mention the same person.
    inferred_superseded: set[int] = set()
    if coherence_on:
        decisions = [r for r in results if (r.get("category") or "") == "decision"]
        for r in decisions:
            r_ents = set(r.get("entities") or [])
            if len(r_ents) < 2:
                continue
            r_key = _recency_key(r)
            for o in decisions:
                if o is r:
                    continue
                if len(r_ents & set(o.get("entities") or [])) >= 2 and _recency_key(o) > r_key:
                    inferred_superseded.add(id(r))
                    break

    _assign_relevance(results)
    for r in results:
        rel = float(r["relevance"])
        imp = r.get("importance_score")
        imp = 0.5 if imp is None else float(imp)
        age_s = r.get("age_seconds")
        recency = 0.3 if age_s is None else 0.5 ** (float(age_s) / 3600.0 / _RECENCY_HALFLIFE_HOURS)
        blend = (
            BLEND_WEIGHTS["relevance"] * rel
            + BLEND_WEIGHTS["recency"] * recency
            + BLEND_WEIGHTS["importance"] * imp
            + utility_rank_term(r.get("utility"))
        )
        if wide_on and r.get("rerank_relevant") == "yes":
            blend += 0.10  # cross-encoder confirmed relevance — soft boost, not a gate
        if coherence_on:
            if r.get("superseded_by") is not None or id(r) in inferred_superseded:
                blend *= 0.5  # demote known-stale / superseded decision
            elif (r.get("category") or "") == "decision":
                blend *= 1.0 + 0.30 * recency  # freshest decision floats up
        r["_blend"] = blend
    # Deterministic newest-wins tie-break: on equal _blend, prefer the later
    # fact (created_at, id). Safe unflagged — only matters on exact ties.
    ranked = sorted(results, key=lambda x: (x.get("_blend", 0.0), *_recency_key(x)), reverse=True)
    for r in ranked:
        r.pop("_blend", None)
    if _dedup_enabled():
        ranked = _dedupe(ranked)
    return ranked[:limit]


# ── Recall ranking ──────────────────────────────────────────────────────────
# Every leg returns Candidates (robothor/memory/recall.py); one fusion, one
# reranker pass, one relevance scale in the blend, then reserved places.

# Rows each fact leg fetches: max(LEG_FETCH_MIN, limit * 3).
LEG_FETCH_MIN = 30
LEG_FETCH_MIN_WIDE = 45

# RRF weight per leg (unlisted legs count 1.0). The fan-out legs enter at half
# weight: they still reach the reranker when their best rows are near the head,
# without displacing the primary legs' top ranks. The graph leg adds nothing to
# the fused order: it reaches through what the other legs found, and lifting
# those rows into the reranker's head pushed the right fact out on the memory
# evaluation's world (point in time 73 to 60 of 126). It contributes through
# its reserved places, which hold its best rows by its own score.
LEG_WEIGHTS: dict[str, float] = {"graph": 0.0, "entity_expansion": 0.5, "chat_turn": 0.5}

# Places in the final top-k a leg keeps whenever it returned anything (see
# recall.apply_reserved). Graph-derived facts are related to the query, not
# similar to it, so a query-document reranker would otherwise always drop
# them. "graph" is the graph-activation leg (robothor/memory/activation.py);
# "entity_expansion" the one-hop leg that answers when the graph leg is empty
# (the two never both return rows for one search).
RESERVED_PLACES: dict[str, int] = {"graph": 2, "entity_expansion": 1}

_AUX_LIMITS = {"insight": 3, "episode": 3, "chat_turn": 5}

# Conversation windows fetched for fusion: at least this many, else the limit.
SEGMENT_LEG_MIN = 5


async def _embed_query(query: str) -> list[float]:
    """Embed a retrieval query with the model's query instruction."""
    return await llm_client.get_embedding_async(llm_client.format_embedding_query(query))


def _fact_candidates(rows: list[dict[str, Any]], leg: str, score_key: str) -> list[Candidate]:
    out: list[Candidate] = []
    for r in rows:
        score = r.get(score_key)
        out.append(
            Candidate(
                id=r["id"],
                kind="fact",
                text=r.get("fact_text") or "",
                similarity=r.get("similarity"),
                leg_scores={leg: float(score)} if score is not None else {},
                payload=r,
            )
        )
    return out


_FACT_COLUMNS = """id, fact_text, category, entities, confidence, source_type,
                   metadata, created_at, importance_score, access_count, superseded_by,
                   person_id, utility,
                   EXTRACT(EPOCH FROM (now() - created_at)) as age_seconds"""


def _or_query(query: str) -> str:
    """The query's words joined with OR, in websearch_to_tsquery syntax.

    Empty for a single word: the OR form would be the AND form again.
    """
    words = [w for w in re.findall(r"\w+", query or "") if w.lower() != "or"]
    return " or ".join(words) if len(words) > 1 else ""


def _keyword_rows(
    cur: Any,
    query: str,
    tenant: str,
    filters: str,
    filter_params: tuple[Any, ...],
    fetch_limit: int,
) -> list[dict[str, Any]]:
    """Full-text leg: every term first, any term when that finds nothing.

    ``websearch_to_tsquery`` never raises on user text. Scored by
    ``ts_rank_cd`` with normalisation 1|32: divided by 1 + log(document
    length), then mapped into 0..1 by rank / (rank + 1).

    Equal scores need a stable order before LIMIT and rank fusion. Prefer
    the higher insertion ID on a tie. This never overrides a stronger score
    and is independent of the heap layout. Validity filters apply first.
    """
    sql = f"""
        SELECT {_FACT_COLUMNS},
               ts_rank_cd(tsv, websearch_to_tsquery('english', %s), 33) as keyword_score
        FROM memory_facts
        WHERE tsv @@ websearch_to_tsquery('english', %s) AND tenant_id = %s {filters}
        ORDER BY keyword_score DESC, id DESC
        LIMIT %s
        """
    for text in (query, _or_query(query)):
        if not text.strip():
            continue
        cur.execute(sql, (text, text, tenant, *filter_params, fetch_limit))
        rows = [dict(r) for r in cur.fetchall()]
        if rows:
            for r in rows:
                r.setdefault("bm25_score", r.get("keyword_score"))
            return rows
    return []


def _fact_legs(
    query: str,
    embedding: list[float] | None,
    tenant: str,
    filters: str,
    filter_params: tuple[Any, ...],
    fetch_limit: int,
) -> dict[str, list[Candidate]]:
    """The vector and keyword legs over memory_facts, in one transaction."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        # ef_search. The iterative scan that lets a narrow tenant/person
        # filter fill its LIMIT is set on the connection at checkout.
        apply_hnsw_session(cur)
        vector_rows: list[dict[str, Any]] = []
        if embedding is not None:
            cur.execute(
                f"""
                SELECT {_FACT_COLUMNS},
                       1 - (embedding <=> %s::vector) as similarity
                FROM memory_facts
                WHERE embedding IS NOT NULL AND tenant_id = %s {filters}
                ORDER BY embedding <=> %s::vector
                LIMIT %s
                """,
                (embedding, tenant, *filter_params, embedding, fetch_limit),
            )
            # relaxed_order iterative scan may return rows slightly out of
            # distance order; the leg's RRF rank must be its similarity order.
            # Keep the index-compatible SQL distance order. Resolve exact
            # ties inside the fetched set before assigning reciprocal ranks.
            vector_rows = sorted(
                (dict(r) for r in cur.fetchall()),
                key=lambda r: (-float(r.get("similarity") or 0.0), -int(r["id"])),
            )
        keyword_rows = _keyword_rows(cur, query, tenant, filters, filter_params, fetch_limit)
    return {
        "vector": _fact_candidates(vector_rows, "vector", "similarity"),
        "keyword": _fact_candidates(keyword_rows, "keyword", "keyword_score"),
    }


# Payload fields the graph leg adds to a row, also when another leg found it
# first (fusion keeps the first leg's payload).
_GRAPH_FIELDS = (
    "origin",
    "origin_recorded",
    "graph_score",
    "graph_hops",
    "graph_path",
    "graph_entity",
    "graph_entity_id",
    "graph_edge_id",
    "graph_relevance",
)


#: Time the graph leg of ``search_facts`` may take, enforced by Postgres on
#: the leg's own connection (``activation.graph_candidates_for_query``). On
#: timeout the leg returns nothing and the other legs' results stand. Warm-up
#: has its own, tighter budget (``warmup.GRAPH_WARMUP_BUDGET_SECONDS``).
GRAPH_LEG_BUDGET_SECONDS = 0.25

#: Whether search_facts runs the graph-activation leg unless told otherwise.
#: Off. Ranked by the meaning of the question, the leg met its retrieval gate
#: on the memory evaluation's world (dev split, top 5: reworded multi-hop
#: 21/126 off against 56/126 on, no stratum worse), and in the answer arm it
#: raised multi-hop answers (reworded 1/40 to 12/40). But it lowered
#: cross-tenant answers from 30/40 to 26/40 (4 worse, none better, p = 0.125):
#: for "which city is X based in?" a neighbour fact (an employer's
#: headquarters) drew the answer to the wrong city. A stratum worse at
#: p < 0.20 blocks a gate, so the leg runs on an explicit ``include_graph=True``.
GRAPH_LEG_DEFAULT = False


async def _graph_leg(
    query: str,
    legs: dict[str, list[Candidate]],
    tenant: str,
    *,
    reader_scope_id: str | None,
    scope: DataScope | None,
    limit: int,
    asked: str,
    asked_embedding: list[float],
) -> list[Candidate]:
    """Graph activation from the query's entities and the top hits' entities.

    Off the loop, read-only, best-effort: a failure is a WARNING and the other
    legs still rank. A deliberate search, so every origin is walked and each
    row is labelled with its origin (see robothor/memory/activation.py).
    ``asked`` is the query without its names and ``asked_embedding`` its
    embedding, made with the query's before the leg's budget starts: no model
    call happens inside the budget.
    """
    from robothor.memory import activation

    top = [c.id for c in fuse(legs, weights=LEG_WEIGHTS) if c.kind == "fact"]
    restricted = scope is not None and scope.restricted
    deadline = time.monotonic() + GRAPH_LEG_BUDGET_SECONDS

    def embed(text: str) -> list[float] | None:
        return asked_embedding if text == asked else None

    try:
        return await asyncio.to_thread(
            activation.graph_candidates_for_query,
            tenant,
            query,
            top[: activation.SEARCH_SEED_HITS],
            reader_scope_id=reader_scope_id,
            person_restricted=restricted,
            person_id=scope.person_id if restricted and scope is not None else None,
            limit=max(activation.LIMIT, limit),
            deadline=deadline,
            embed=embed,
            connect=get_connection,
        )
    except Exception as e:  # noqa: BLE001 - best-effort leg; the facts still return
        logger.warning("search_facts: graph leg failed: %s: %s", type(e).__name__, e)
        return []


async def _question_for_graph(tenant: str, query: str) -> str | None:
    """The query without the names it links, or None when nothing else is
    asked (or the lookup failed): best-effort, like the leg itself."""
    from robothor.memory import activation

    try:
        return await asyncio.to_thread(
            activation.question_for_graph, tenant, query, connect=get_connection
        )
    except Exception as e:  # noqa: BLE001 - best-effort leg; the facts still return
        logger.warning("search_facts: graph question failed: %s: %s", type(e).__name__, e)
        return None


def _label_graph_rows(pool: list[dict[str, Any]], graph: list[Candidate]) -> None:
    """Carry the graph leg's origin and path onto every pooled row it found."""
    by_id = {c.id: c.payload for c in graph}
    for row in pool:
        payload = by_id.get(row.get("id")) if row.get("kind") == "fact" else None
        if payload is None or "graph" not in (row.get("leg_ranks") or {}):
            continue
        for key in _GRAPH_FIELDS:
            if key in payload:
                row[key] = payload[key]


async def _entity_expansion_leg(
    seed: list[Candidate],
    tenant: str,
    scope_clause: str,
    scope_params: tuple[Any, ...],
) -> list[Candidate]:
    """Facts about entities related to the top hits' entities (best-effort)."""
    out: list[Candidate] = []
    try:
        from robothor.memory.entities import get_entity

        mentioned: set[str] = set()
        for c in seed[:5]:
            mentioned.update(c.payload.get("entities") or [])
        exclude = {c.id for c in seed if c.kind == "fact"}
        for entity_name in list(mentioned)[:3]:
            entity = await get_entity(entity_name, tenant_id=tenant)
            for rel in (entity or {}).get("relations", [])[:3]:
                # get_entity aliases the far end as target_name (outgoing) or
                # source_name (incoming); bare keys are a fallback for a flatter
                # shape. Reading only the bare keys once disabled this silently.
                related = (
                    rel.get("target_name")
                    or rel.get("source_name")
                    or rel.get("target")
                    or rel.get("source")
                    or ""
                )
                if not related:
                    continue
                with get_connection() as conn:
                    cur = conn.cursor(cursor_factory=RealDictCursor)
                    cur.execute(
                        f"""
                        SELECT id, fact_text, category, entities, confidence,
                               source_type, metadata, created_at, importance_score,
                               person_id
                        FROM memory_facts
                        WHERE is_active = TRUE AND tenant_id = %s
                          AND %s = ANY(entities)
                          AND importance_score > 0.5
                          AND id != ALL(%s)
                          {scope_clause}
                        ORDER BY importance_score DESC, created_at DESC
                        LIMIT 2
                        """,
                        (tenant, related, list(exclude), *scope_params),
                    )
                    rows = [dict(r) for r in cur.fetchall()]
                for r in rows:
                    r["source"] = "entity_expansion"
                    exclude.add(r["id"])
                out.extend(_fact_candidates(rows, "entity_expansion", "importance_score"))
    except Exception:
        # Best-effort by design — a graph miss must not fail the search. But it
        # stays *logged*: a bare `pass` here once hid a key-name mismatch that
        # disabled expansion entirely.
        logger.debug("entity expansion failed (best-effort)", exc_info=True)
    return out


def _aux_candidates(rows: list[dict[str, Any]], kind: str, text_key: str) -> list[Candidate]:
    return [
        Candidate(
            id=r.get("id"),
            kind=kind,
            text=r.get(text_key) or "",
            similarity=r.get("similarity"),
            leg_scores={kind: float(r["similarity"])} if r.get("similarity") is not None else {},
            payload=r,
        )
        for r in rows
    ]


def _segment_candidates(hits: list[dict[str, Any]]) -> list[Candidate]:
    """Conversation windows as candidates of kind ``segment``.

    The reranker reads the window's whole text (``Candidate.text`` becomes
    the row's ``content``) and the row returns that same text as
    ``fact_text``: what was scored is what the agent reads. ``age_seconds``
    is from the window's last turn, so the blend's recency treats it like a
    fact's.
    """
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    out: list[Candidate] = []
    for h in hits:
        ended = h.get("ended_at")
        # A keyword-only hit has no cosine. Leave the key out rather than send
        # None: callers format rows with round(r.get("similarity", 0), 4).
        hit = {k: v for k, v in h.items() if not (k == "similarity" and v is None)}
        payload = {
            **hit,
            "fact_text": h["text"],
            "category": "segment",
            "confidence": 0.5,
            "age_seconds": (now - ended).total_seconds() if ended is not None else None,
        }
        out.append(
            Candidate(
                id=h["id"],
                kind="segment",
                text=h["text"],
                similarity=h.get("similarity"),
                leg_scores={"segment": float(h.get("rrf_score") or 0.0)},
                payload=payload,
            )
        )
    return out


async def _auxiliary_legs(
    *,
    query: str,
    embedding: list[float] | None,
    tenant_id: str,
    _tenant: str,
    include_insights: bool,
    include_episodes: bool,
    include_chat_turns: bool,
    include_segments: bool = False,
    limit: int = 10,
    reader_person_id: str | None = None,
    room_ids: Iterable[str] | None = None,
    reader_user_id: str | None = None,
) -> dict[str, list[Candidate]]:
    """Insights, episode summaries, conversation segments and chat turns, as legs.

    Each leg is best-effort: a failure is a WARNING naming the leg, and the
    other legs still rank. They used to be appended after ranking (and the
    episode leg dropped whenever the reranker ran); they are now fused and
    reranked with the facts.

    The ``segment`` leg (dense + keyword over conversation windows,
    ``memory_segment_windows``, read by their segments' reader rule) supersedes
    the dense-only ``chat_turn`` leg: when segments are on, chat turns are not
    searched for the same query, so one conversation is not returned twice
    in two shapes. ``reader_person_id`` / ``room_ids`` decide which segments
    the reader may see (``robothor.memory.segments._filters``).
    """
    legs: dict[str, list[Candidate]] = {}
    if include_segments:
        try:
            from robothor.memory.turn_windows import search_windows

            hits = await search_windows(
                query,
                tenant_id=_tenant,
                limit=max(SEGMENT_LEG_MIN, limit),
                reader_person_id=reader_person_id,
                reader_user_id=reader_user_id,
                room_ids=room_ids,
                query_embedding=embedding,
                embed_missing=False,
            )
            legs["segment"] = _segment_candidates(hits)
        except Exception as e:  # noqa: BLE001 - best-effort leg; the facts still return
            logger.warning("search_facts: segment leg failed: %s: %s", type(e).__name__, e)
        include_chat_turns = False
    if include_insights:
        try:
            rows = await search_insights(query, limit=_AUX_LIMITS["insight"], tenant_id=tenant_id)
            legs["insight"] = _aux_candidates(rows, "insight", "insight_text")
        except Exception as e:  # noqa: BLE001 - best-effort leg; the facts still return
            logger.warning("search_facts: insight leg failed: %s: %s", type(e).__name__, e)
    if include_episodes:
        try:
            from robothor.memory.episodes import search_episodes

            rows = await search_episodes(query, limit=_AUX_LIMITS["episode"], tenant_id=tenant_id)
            legs["episode"] = _aux_candidates(rows, "episode", "fact_text")
        except Exception as e:  # noqa: BLE001 - best-effort leg; the facts still return
            logger.warning("search_facts: episode leg failed: %s: %s", type(e).__name__, e)
    if include_chat_turns and embedding is not None:
        try:
            from robothor.engine.chat_store import search_chat_turns

            turns = await asyncio.to_thread(
                search_chat_turns, embedding, limit=_AUX_LIMITS["chat_turn"], tenant_id=_tenant
            )
            for t in turns:
                t["fact_text"] = f"[{t['role']}] {t['content']}"
                t["category"] = "chat_turn"
                t["confidence"] = 0.5
                t.setdefault("source", "chat_turn")
            legs["chat_turn"] = _aux_candidates(turns, "chat_turn", "fact_text")
        except Exception as e:  # noqa: BLE001 - best-effort leg; the facts still return
            logger.warning("search_facts: chat turn leg failed: %s: %s", type(e).__name__, e)
    return legs


def _segment_to_judge(pool: list[dict[str, Any]], head: int) -> dict[str, Any] | None:
    """The best conversation segment, when the reranker's head holds none.

    The reranker scores only the first ``head`` rows of the fused pool. A
    question about a subject many extracted facts name fills that head with
    facts found by both fact legs, and the segment that holds the answer
    fuses below it and is never judged. Then the first conversation row of the
    pool that adds evidence (the one its own legs rank best) is judged beside
    the head; it is kept only when the reranker scores it relevant
    (``_rank_pool``). A row adds evidence when its words, less the pool's
    framing words (:func:`_framing_tokens`), are not all in the head's rows:
    one that only restates head facts would take a place and, through the
    near-duplicate rule, evict the very fact it restates. ``None`` when the
    head already holds a conversation row, or no row past it adds evidence.
    """
    if head <= 0 or len(pool) <= head:
        return None
    if any(r.get("kind") == "segment" for r in pool[:head]):
        return None
    picked = _segments_to_judge(pool, head, 1)
    return picked[0] if picked else None


#: Conversation rows judged beside a head of facts that holds none. A window
#: is a single exchange, and look-alike conversations (another company's note
#: of the same shape) rank beside the right one, so the first row past the
#: head is often the wrong one: the reranker judges the first three.
JUDGED_ROWS = 3


def _segments_to_judge(
    pool: list[dict[str, Any]], head: int, n: int = JUDGED_ROWS
) -> list[dict[str, Any]]:
    """The first ``n`` conversation rows past the head that add evidence
    (:func:`_segment_to_judge`'s rule); none when the head holds one."""
    if head <= 0 or len(pool) <= head:
        return []
    if any(r.get("kind") == "segment" for r in pool[:head]):
        return []
    conversation = [r for r in pool if r.get("kind") == "segment"]
    framing = _framing_tokens(conversation)
    known: set[str] = set().union(*(_row_tokens(r) for r in pool[:head]))
    return [
        r for r in pool[head:] if r.get("kind") == "segment" and _row_tokens(r) - framing - known
    ][:n]


#: Share of a pool's conversation rows a word must appear in to count as
#: framing (role labels, acknowledgements) rather than evidence.
FRAMING_SHARE = 0.25


def _framing_tokens(rows: list[dict[str, Any]]) -> frozenset[str]:
    """Words in at least :data:`FRAMING_SHARE` of ``rows`` (and in two of them).

    Found from the pool itself, so it holds the labels and the acknowledgements
    of whatever conversations the tenant has, with no word list to keep.
    """
    counts: dict[str, int] = {}
    for r in rows:
        for tok in _row_tokens(r):
            counts[tok] = counts.get(tok, 0) + 1
    need = max(2, math.ceil(FRAMING_SHARE * len(rows)))
    return frozenset(t for t, n in counts.items() if n >= need)


def _last_in_head(
    ranked: list[dict[str, Any]],
    key: tuple[str, Any] | list[tuple[str, Any]] | None,
) -> list[dict[str, Any]]:
    """``ranked`` with the judged segment ``key`` (or each of several keys,
    in their order in ``ranked``) moved to its last places.

    A segment judged in beside a head of facts takes the head's last place,
    whatever its score: read first, it made the answer model abstain on the
    memory evaluation's world. Its fused rank, the other place it has, is
    past every row the head holds (that is when it is judged) and so past
    what the context can hold. The row is marked ``judged_in`` so that
    ``apply_reserved`` does not hand its place to a reserved pick.
    """
    if not key:
        return ranked
    keys = {key} if isinstance(key, tuple) else set(key)
    rows = [r for r in ranked if (r.get("kind"), r.get("id")) not in keys]
    moved = [r for r in ranked if (r.get("kind"), r.get("id")) in keys]
    for r in moved:
        r["judged_in"] = True
    return [*rows, *moved]


def _judged_relevant(row: dict[str, Any]) -> bool:
    from robothor.rag.reranker import RELEVANT_SCORE

    score = row.get("rerank_score")
    return score is not None and float(score) >= RELEVANT_SCORE


async def _rank_pool(
    query: str, pool: list[dict[str, Any]], limit: int, use_reranker: bool
) -> list[dict[str, Any]]:
    """Rerank (graded) and blend the fused pool; fused order on reranker failure."""
    blend = _rank_blend_enabled()
    if use_reranker and pool:
        try:
            import time

            from robothor.rag.reranker import rerank_with_fallback, scored_head_size

            t0 = time.time()
            # WS-1: with MEMORY_RERANK_WIDE the reranker keeps a wider survivor
            # pool and the blend makes the final cut.
            rerank_topk = max(limit * 4, 24) if _rerank_wide_enabled() else limit
            head = scored_head_size()
            judges = _segments_to_judge(pool, head)
            kept: list[tuple[str, Any]] = []
            if not judges:
                reranked: list[dict[str, Any]] = await rerank_with_fallback(
                    query, pool, top_k=rerank_topk
                )
            else:
                # A few more pairs: the head as always, then the conversation
                # rows. Each judged relevant takes one of the head's places;
                # the others are dropped, and the result is what it is
                # without them.
                keys = [("segment", j.get("id")) for j in judges]
                ids = {id(j) for j in judges}
                ordered = [*pool[:head], *judges, *(r for r in pool[head:] if id(r) not in ids)]
                scored = await rerank_with_fallback(
                    query,
                    ordered,
                    top_k=rerank_topk + len(judges),
                    max_candidates=head + len(judges),
                )
                if not any(r.get("rerank_score") is not None for r in scored):
                    # Unavailable, or every pair failed: nothing was judged,
                    # so the fused order stands exactly as without the rule.
                    reranked = pool[:rerank_topk]
                else:
                    reranked = [
                        r
                        for r in scored
                        if (r.get("kind"), r.get("id")) not in keys or _judged_relevant(r)
                    ][:rerank_topk]
                    kept = [
                        ("segment", r.get("id"))
                        for r in reranked
                        if (r.get("kind"), r.get("id")) in keys
                    ]
            logger.info(
                "search_facts rerank: %d candidates → %d survivors (top_k=%d) in %dms",
                len(pool),
                len(reranked),
                rerank_topk,
                int((time.time() - t0) * 1000),
            )
            if blend:
                return _last_in_head(_blend_rank(reranked, limit), kept)
            _assign_relevance(reranked)
            return _last_in_head(reranked[:limit], kept)
        except Exception as e:
            logger.warning("search_facts rerank failed, falling back: %s", e)
    if blend:
        return _blend_rank(pool, limit)
    _assign_relevance(pool)
    return pool[:limit]


async def _confusable_tail(
    query: str,
    tenant_id: str,
    head: list[dict[str, Any]],
    pool: list[dict[str, Any]],
    limit: int,
) -> set[tuple[str, Any]]:
    """Unscored rows about a different person sharing a name with a named one.

    Every candidate outside the ranked ``head`` is checked: the tail the fill
    appends and the reserved picks ``apply_reserved`` adds (a graph row is
    unscored too). Only the ranked head is exempt. Off the loop. On a failure
    nothing is left out (every row already passed the reader's visibility),
    and the failure is logged.
    """
    held = {(r.get("kind", "fact"), r.get("id")) for r in head}
    tail = [r for r in pool if (r.get("kind", "fact"), r.get("id")) not in held]
    if not tail:
        return set()
    from robothor.memory.tail_entities import confusable_tail_keys

    try:
        return await asyncio.to_thread(confusable_tail_keys, tenant_id, query, tail)
    except Exception as e:  # noqa: BLE001 - the tail stays as filtered as the head
        logger.warning("search_facts: entity-aware tail failed: %s: %s", type(e).__name__, e)
        return set()


def _fill_from_pool(
    head: list[dict[str, Any]],
    pool: list[dict[str, Any]],
    limit: int,
    drop: set[tuple[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The reranked head, then the rest of the fused pool in fused order, to ``limit``.

    The reranker scores only the head of the fused list
    (``RERANK_MAX_CANDIDATES``) and returns what it scored, so a caller asking
    for more rows than that used to get the head alone. The rest of the pool
    follows in fused order, unscored (``rerank_score`` None, relevance from its
    fused rank), skipping a row already returned, a near-duplicate of one, or
    one in ``drop`` (``tail_entities.confusable_tail_keys``: a row about a
    different person sharing a name with one the question names). Every pool
    row came through the same filtered legs, so the tail obeys the same
    tenant, scope, trust and reader rules as the head.
    """
    if len(head) >= limit:
        return head
    out = list(head)
    seen = {(r.get("kind", "fact"), r.get("id")) for r in out}
    dedup = _dedup_enabled()
    # Incremental: each kept row is tokenized once (the head is already free
    # of near-duplicates), so a candidate costs one pass over the kept rows.
    kept_tokens = [_row_tokens(r) for r in out] if dedup else []
    for row in pool:
        if len(out) >= limit:
            break
        key = (row.get("kind", "fact"), row.get("id"))
        if key in seen or (drop and key in drop):
            continue
        if dedup:
            toks = _row_tokens(row)
            if _is_near_duplicate(toks, kept_tokens):
                continue
            kept_tokens.append(toks)
        seen.add(key)
        # Marked so a later re-sort (the routed path's recency order) keeps it
        # behind the head.
        row["budget_tail"] = True
        out.append(row)
    return out


#: Most links followed from a closed row to the value now current.
_CURRENT_HOPS = 3


def _open_dispute_ids(row: dict[str, Any]) -> list[int]:
    """Require an exact, unique list of positive integer IDs."""
    metadata = row.get("metadata")
    if not isinstance(metadata, dict) or metadata.get("forgotten") is not None:
        return []
    values = metadata.get("conflict_open")
    if (
        not isinstance(values, list)
        or any(type(value) is not int or value <= 0 for value in values)
        or len(values) != len(set(values))
    ):
        return []
    return values


def _current_dispute_row(row: dict[str, Any]) -> bool:
    metadata = row.get("metadata")
    return bool(
        isinstance(metadata, dict)
        and row.get("is_active")
        and row.get("superseded_by") is None
        and row.get("valid_to") is None
        and row.get("valid_now")
        and metadata.get("forgotten") is None
    )


def _unchanged_link(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Both current rows must still describe the same pair as at link time."""
    for row, other in ((a, b), (b, a)):
        edited = row["metadata"].get("conflict_edited", [])
        if not isinstance(edited, list) or other["id"] in edited:
            return False
    return True


def _dispute_source(row: dict[str, Any]) -> str | None:
    metadata = row.get("metadata")
    if not isinstance(metadata, dict):
        return None
    if is_retirement_protected(row):
        return "staff" if metadata.get("operator_confirmed") is not None else "personal"
    if row.get("source_type") == "conversation" and metadata.get("extraction") == "conversation":
        return "extraction"
    return None


def _paired_correction(
    row: dict[str, Any], live: dict[int, dict[str, Any]]
) -> dict[str, Any] | None:
    """Check both sides of a one-to-one link again against the scoped read."""
    if graph_only(row):
        return None
    old = live.get(row["id"])
    if old is None or not _current_dispute_row(old) or _dispute_source(old) != "extraction":
        return None
    links = _open_dispute_ids(old)
    if len(links) != 1:
        return None
    new = live.get(links[0])
    if (
        new is None
        or not _current_dispute_row(new)
        or _dispute_source(new) not in {"staff", "personal"}
        or _open_dispute_ids(new) != [old["id"]]
        or (old.get("scope_kind"), old.get("scope_id"))
        != (new.get("scope_kind"), new.get("scope_id"))
    ):
        return None
    return new


async def _place_missing_corrections(
    result: list[dict[str, Any]],
    live: dict[int, dict[str, Any]],
    pool: list[dict[str, Any]],
    query: str,
    tenant: str,
    limit: int,
    excluded: set[tuple[str, Any]],
) -> list[dict[str, Any]]:
    """Use the extraction's place for its correction. Never displace another match."""
    present_rows = {row["id"]: row for row in result if row.get("kind", "fact") == "fact"}
    pool_rows = {row["id"]: row for row in pool if row.get("kind", "fact") == "fact"}
    matches = {}
    for old_id, row in present_rows.items():
        new = _paired_correction(row, live)
        if new is None or ("fact", new["id"]) in excluded:
            continue
        if graph_only(present_rows.get(new["id"], pool_rows.get(new["id"], {}))):
            continue
        old = live[old_id]
        if _unchanged_link(old, new):
            matches[old_id] = new
        elif old["metadata"].get("conflict_edited", []) == [] and new["metadata"].get(
            "conflict_edited"
        ) == [old_id]:
            # The revised text may no longer describe this subject. Never
            # redirect to it, or present the old extraction as settled.
            row["previously_disputed"] = True
    if not matches:
        return result
    missing = [dict(row, kind="fact") for row in matches.values() if row["id"] not in present_rows]
    if missing:
        excluded = excluded | await _confusable_tail(query, tenant, result, missing, limit)
    room = max(0, limit - len(result))
    out: list[dict[str, Any]] = []
    for index, row in enumerate(result):
        correction = matches.get(row["id"]) if row.get("kind", "fact") == "fact" else None
        if correction is None or ("fact", correction["id"]) in excluded:
            out.append(row)
            continue
        original = present_rows.get(correction["id"])
        if original is not None:
            # Already ranked. Keep its evidence and scores. The final ordering
            # step below also applies after a later temporal sort.
            edit = original
            if any(kept is original for kept in out):
                # Preserve an already correctly ordered result byte for byte.
                # Pair metadata still protects it on later sorting or truncation.
                edit["keep_dispute_text"] = row["keep_dispute_text"] = True
        else:
            # Do not transfer the extraction's vector or reranker scores.
            edit = dict(pool_rows.get(correction["id"]) or correction)
            for field in ("is_active", "valid_now", "valid_to", "scope_kind", "scope_id"):
                edit.pop(field, None)
            edit["kind"] = "fact"
            edit.setdefault("relevance", relevance_from_rank(index))
            if row.get("budget_tail"):
                edit["budget_tail"] = True
            out.append(edit)
        edit.update(
            conflict_open=True, conflict_with=row["id"], dispute_source=_dispute_source(correction)
        )
        row.update(conflict_open=True, conflict_with=correction["id"], dispute_source="extraction")
        if original is not None or room:
            out.append(row)
            if original is None:
                room -= 1
    return corrections_first(out)


async def _with_earlier_values(
    result: list[dict[str, Any]],
    tenant: str,
    scope_clause: str,
    scope_params: tuple[Any, ...],
    *,
    query: str | None = None,
    limit: int = 0,
    excluded: set[tuple[str, Any]] | None = None,
    pool: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Recall rows with each changed value's earlier row after its current one.

    Reads only when a row carries supersession (``metadata.supersedes`` on a
    current row, ``superseded_by`` on a closed one), by primary key, in
    ``tenant`` and through the caller's ``scope_clause`` (the same reader and
    scope rules as the legs). At most ``bitemporal.MAX_EARLIER_ROWS`` earlier
    rows are added. See ``bitemporal.place_superseded`` for the order.
    """
    from robothor.memory.bitemporal import MAX_EARLIER_ROWS, earlier_ids, place_superseded

    facts = [r for r in result if r.get("kind", "fact") == "fact"]
    present = {r.get("id") for r in facts}
    wanted: list[int] = []
    for r in facts:
        if r.get("superseded_by") is None:
            wanted += [i for i in earlier_ids(r) if i not in present and i not in wanted]
    wanted = wanted[:MAX_EARLIER_ROWS]
    closed = [r for r in facts if r.get("superseded_by") is not None]
    missing = {int(r["id"]): int(r["superseded_by"]) for r in closed}
    missing = {k: v for k, v in missing.items() if v not in present}
    disputed = {
        int(r["id"]): links
        for r in facts
        if r.get("superseded_by") is None and (links := _open_dispute_ids(r))
    }
    if not wanted and not closed and not disputed:
        return result

    visible = (
        f"FROM memory_facts WHERE tenant_id = %s AND id = ANY(%s) {scope_clause} "
        # An operator's forget is final: a forgotten value is never shown again.
        "AND COALESCE(metadata->'forgotten', 'null'::jsonb) = 'null'::jsonb"
    )
    sql = f"SELECT {_FACT_COLUMNS}, valid_to, is_active {visible}"  # noqa: S608 - fixed
    dispute_sql = (
        f"SELECT {_FACT_COLUMNS}, valid_to, is_active, scope_kind, scope_id, "  # noqa: S608
        f"(valid_from IS NULL OR valid_from <= now()) AS valid_now {visible}"
    )
    closed_ids = [int(r["id"]) for r in closed]
    live: dict[int, dict[str, Any]] = {}

    def _fetch() -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
        with get_connection() as conn:
            cur = conn.cursor(cursor_factory=RealDictCursor)
            if closed_ids:
                # When each closed row was closed; the legs do not select it.
                cur.execute(
                    "SELECT id, valid_to FROM memory_facts WHERE tenant_id = %s AND id = ANY(%s)",
                    (tenant, closed_ids),
                )
                ends = {int(r["id"]): r["valid_to"] for r in cur.fetchall()}
                for r in closed:
                    r["valid_to"] = ends.get(int(r["id"]))
            old_rows: list[dict[str, Any]] = []
            if wanted:
                cur.execute(sql, (tenant, wanted, *scope_params))
                old_rows = [dict(r) for r in cur.fetchall() if r["superseded_by"] is not None]
            rivals = sorted({o for others in disputed.values() for o in others} | set(disputed))
            if rivals:
                # Which of the other sides of an open conflict are still current
                # and visible to this reader.
                cur.execute(dispute_sql, (tenant, rivals, *scope_params))
                live.update((int(r["id"]), dict(r)) for r in cur.fetchall())
                for r in facts:
                    marked = live.get(int(r["id"]))
                    if marked is None or not _current_dispute_row(marked):
                        continue
                    others = [
                        o
                        for o in disputed.get(int(r["id"]), [])
                        if o in live
                        and _current_dispute_row(live[o])
                        and _unchanged_link(marked, live[o])
                    ]
                    if others:
                        r["conflict_open"] = True
                        r["conflict_with"] = others[0]
            heads: dict[int, dict[str, Any]] = {}
            pending = dict(missing)  # closed id -> the id to look at next
            for _ in range(_CURRENT_HOPS):
                if not pending:
                    break
                cur.execute(sql, (tenant, list(set(pending.values())), *scope_params))
                found = {int(r["id"]): dict(r) for r in cur.fetchall()}
                nxt: dict[int, int] = {}
                for old_id, look in pending.items():
                    row = found.get(look)
                    if row is None:
                        continue
                    if row["is_active"]:
                        heads[old_id] = row
                    elif row.get("superseded_by") is not None:
                        nxt[old_id] = int(row["superseded_by"])
                pending = nxt
            return old_rows, heads

    try:
        old_rows, heads = await asyncio.to_thread(_fetch)
    except Exception as e:  # noqa: BLE001 - the ranked rows still return
        logger.warning("search_facts: earlier values not read: %s: %s", type(e).__name__, e)
        return result
    if query is not None and live:
        result = await _place_missing_corrections(
            result, live, pool or [], query, tenant, limit, excluded or set()
        )
    by_id = {r.get("id"): r for r in result}
    earlier: dict[int, list[dict[str, Any]]] = {}
    for row in old_rows:
        row.pop("is_active", None)
        row["kind"] = "fact"
        earlier.setdefault(int(row["superseded_by"]), []).append(row)
    current: dict[int, dict[str, Any]] = {}
    for old_id, row in heads.items():
        row.pop("is_active", None)
        row["kind"] = "fact"
        row["relevance"] = by_id.get(old_id, {}).get("relevance")
        current[old_id] = row
    return place_superseded(result, earlier=earlier, current=current)


async def search_facts(
    query: str,
    limit: int = 10,
    active_only: bool = True,
    use_reranker: bool | None = None,
    expand_entities: bool = False,
    include_insights: bool = False,
    include_episodes: bool = False,
    include_chat_turns: bool = False,
    tenant_id: str = "",
    scope: DataScope | None = None,
    include_segments: bool = True,
    reader_person_id: str | None = None,
    room_ids: Iterable[str] | None = None,
    reader_user_id: str | None = None,
    include_graph: bool | None = None,
    reader_scope_id: str | None = None,
    *,
    admin_erasure_view: bool = False,
) -> list[dict[str, Any]]:
    """Hybrid recall: named legs fused by RRF, graded rerank, one relevance scale.

    Pipeline (contract in robothor/memory/recall.py):
        1. Legs: ``vector`` (HNSW cosine) and ``keyword`` (full text, every
           term, then any term) over memory_facts; ``graph`` (activation
           from the entities the query names and the top hits mention, see
           robothor/memory/activation.py) only when ``include_graph=True``
           (off by default, ``GRAPH_LEG_DEFAULT``); ``entity_expansion``
           when ``expand_entities`` and the graph leg found nothing;
           ``segment`` (raw conversation, on by default); ``insight`` /
           ``episode`` / ``chat_turn`` when asked for. Each fact leg fetches
           max(30, limit * 3).
        2. ``fuse`` — reciprocal rank fusion, k=60, ``LEG_WEIGHTS``.
        3. Reranker (on by default; ``MEMORY_RERANK_ENABLED``) scores the head
           of the fused list on 0..1 and orders by that score; when the head
           holds no segment, the best segment is scored as one more pair
           and, judged relevant, takes the head's last place. On any error
           the fused order stands.
        4. Blend — relevance (rerank score, else from fused rank) + recency +
           importance + utility; near-duplicates dropped. (Supersession
           demotion here is off by default and for decisions only.)
        5. ``RESERVED_PLACES`` — a leg keeps its reserved places; the graph's
           rows are added after the top-k, every other leg's take its last
           places.
        6. Changed values (``_with_earlier_values``): a closed row follows the
           row that replaced it, labelled ``superseded``.

    Args:
        query: Search query text.
        limit: Maximum number of results (all legs share it).
        active_only: If True, rank active facts only; a current row that
            replaced a value is still followed by that earlier row (labelled
            ``superseded``, at most ``bitemporal.MAX_EARLIER_ROWS``). If False,
            inactive rows rank too, and a closed one never ahead of its current.
        use_reranker: If True, run reranker on candidates. If None (default),
            honors MEMORY_RERANK_ENABLED env flag (on by default).
        expand_entities: Run the one-hop ``entity_expansion`` leg: facts
            about entities related to the top hits' entities. With
            ``include_graph`` it runs only when the graph leg returns nothing.
        include_graph: Run the graph-activation leg. ``None`` (the default)
            reads ``GRAPH_LEG_DEFAULT`` at call time: off, see its comment for
            why. Its rows
            carry ``origin`` (NULL reads as ``agent_generated``),
            ``graph_hops`` and ``graph_path``; a row found only by it has
            ``source="graph"``. It walks every origin: this is a deliberate
            search, not automatic recall. Read-only, like every leg.
        reader_scope_id: Another id of the reader (``person:{id}``,
            ``user:{uid}``, ``agent:{id}``, or a bare CRM person id), for a
            caller outside a run; the engine passes none (its reader is
            ``reader_person_id`` / ``reader_user_id``). Every fact leg returns
            shared rows plus rows owned by one of the reader's ids; the graph
            walk reads as the person, else the user (``visibility.graph_reader``).
            A restricted ``scope`` only narrows the reader
            (``visibility.served_reader``).
        scope: Optional "own data + shared" DataScope (Task 5, Unified
            Identity Context). ``None`` (the default — every pre-existing
            caller) is unrestricted. A restricted scope adds
            ``(person_id = %s OR person_id IS NULL)`` to both fact legs AND to
            the graph walk, both its edges' evidence and the facts it returns
            (it reads the same ``memory_facts`` table and must not pull in
            another person's facts through the fan-out). The insight, episode and chat-turn
            legs cannot filter by person, so a restricted scope leaves them
            out (the router's rule for unscopable stores) — see
            robothor/identity/scope.py. The segment leg can filter by person
            and stays on, read by the same reader as the fact legs, which the
            scope only narrows: the reader passed is kept only when it is the
            scope's person (and its user id only when it belongs to that
            person); a restricted scope never makes anyone a reader.
        include_segments: Fuse a ``segment`` leg of raw conversation
            (``robothor.memory.segments.search_segments``). On by default;
            when on, the ``chat_turn`` leg is not run even if asked for — the
            segment leg covers the same conversation with a keyword leg too.
        reader_person_id: The person the run serves (``ToolContext.private_reader``,
            never the run's identity alone). Facts and segments private to
            that person are returned with the shared ones; without it, shared
            only. Applied on every call; under a restricted ``scope`` it is
            kept only when it is the scope's person, and ``reader_user_id``
            only when that user provably is the same person
            (``segments.user_belongs_to_person``).
        room_ids: Workspaces the reader can access; a workspace conversation's
            segments are returned only for these.
        reader_user_id: The reader's own user id; a member's webchat
            conversation (``agent:{agent}:user:{uid}``) is theirs. Without a
            reader person or user, no private segment is returned at all.
        admin_erasure_view: The tenant admin's erasure view: the fact legs
            read every owner scope, private facts included, so the admin can
            find a fact to forget it. Keyword-only and off by default. Only the
            bridge's admin fact search (behind ``require_tenant_admin``) passes
            it; no agent tool, MCP tool or tool argument reaches it
            (``robothor/memory/tests/test_erasure_view_reach.py``). The reader
            arguments do not narrow the fact legs, the graph leg does not run
            (its walk reads as one reader), and a restricted ``scope`` is
            refused with ``ValueError``.

    Returns:
        Rows ordered best first: the ranked head, at most ``limit`` rows, then,
        with ``include_graph=True``, up to ``RESERVED_PLACES["graph"]`` (2)
        rows only the graph leg found, which never take a head row's place. So
        a call returns at most ``limit + 2`` rows; the head is the ranked top
        ``limit``, and graph rows never take one of its places (when it is
        shorter than ``limit``, the graph's rows follow it directly). The
        graph's candidates are in the pool the head is ranked from, so the head
        is not guaranteed identical to a call without the graph, though in
        measurement it almost always is. Each carries its payload (``fact_text``,
        ``category`` …) plus ``kind``, ``leg_ranks`` (rank per leg that found
        it), ``leg_scores``, ``rrf_score``, ``fused_rank``, ``rerank_score``
        (None when not reranked) and ``relevance`` (0..1). Read-only.
    """
    if admin_erasure_view and scope is not None and scope.restricted:
        raise ValueError("the admin erasure view is unrestricted; it takes no restricted scope")
    if use_reranker is None:
        use_reranker = _reranker_enabled_default()

    # Hybrid search treats the embedding as one leg, not a prerequisite: when
    # the embedding service is down (GPU wedge, post-boot model load), degrade
    # to the keyword leg instead of failing the whole memory read path.
    _tenant = tenant_id or DEFAULT_TENANT
    # The graph leg ranks what it reaches by the question without its names;
    # that is found now and embedded with the query, so the leg's own budget
    # never waits on the model. None: the graph leg will not run.
    if include_graph is None:
        include_graph = GRAPH_LEG_DEFAULT
    asked = (
        await _question_for_graph(_tenant, query)
        if include_graph and not admin_erasure_view
        else None
    )
    asked_embedding: list[float] | None = None
    degraded: str | None = None
    embedding: list[float] | None
    # The graph's question is embedded beside the query, and its failure costs
    # only the graph leg: the dense leg keeps its own embedding.
    asked_task = (
        asyncio.ensure_future(_embed_query(asked)) if asked is not None and asked != query else None
    )
    try:
        embedding = await _embed_query(query)
        if asked is not None and asked_task is None:
            asked_embedding = embedding
    except httpx.HTTPError as embed_exc:
        logger.warning(
            "search_facts: embedding fetch failed (%s) — degrading to keyword-only search",
            type(embed_exc).__name__,
        )
        embedding = None
        degraded = "keyword-only (embedding service unavailable)"
    except BaseException:
        if asked_task is not None:
            asked_task.cancel()
        raise
    if asked_task is not None:
        try:
            asked_embedding = await asked_task
        except Exception as e:  # noqa: BLE001 - best-effort leg; the facts still return
            logger.warning(
                "search_facts: graph question embedding failed: %s: %s", type(e).__name__, e
            )
            asked_embedding = None

    scope_clause = ""
    scope_params: tuple[Any, ...] = ()
    if scope is not None and scope.restricted:
        scope_clause = "AND (person_id = %s OR person_id IS NULL)"
        scope_params = (scope.person_id,)
    # One reader for every leg, facts, segments and the graph walk alike: the
    # person the run serves (reader_person_id / reader_user_id, from
    # ToolContext.private_reader). A restricted scope only NARROWS it, never
    # supplies one: the reader is kept only when its person is the scope's
    # person, and its user id only when that user provably is the same person;
    # anything else reads nothing private. See robothor/memory/visibility.py.
    reader_person, reader_user = served_reader(scope, reader_person_id, reader_user_id)
    if scope is not None and scope.restricted and reader_person and reader_user:
        from robothor.memory.segments import user_belongs_to_person

        if not await asyncio.to_thread(user_belongs_to_person, _tenant, reader_user, reader_person):
            reader_user = None
    # Who owns a row (scope_kind / scope_id, written by the write path) is
    # checked on every call, whatever the rollout mode: shared rows, plus rows
    # owned by one of the reader's ids. The one exception is the tenant admin's
    # erasure view, which must see a private fact to forget it.
    readers = readers_for(
        scope=scope, person_id=reader_person, user_id=reader_user, extra=reader_scope_id
    )
    unscopable_ok = scope_clause == ""
    if not admin_erasure_view:
        visible_sql, visible_params = fact_visibility_sql(readers)
        scope_clause = f"{scope_clause} AND {visible_sql}"
        scope_params = (*scope_params, *visible_params)
    filters = f"{'AND is_active = TRUE' if active_only else ''} {scope_clause}"
    fetch_min = LEG_FETCH_MIN_WIDE if _rerank_wide_enabled() else LEG_FETCH_MIN

    # Synchronous DB work inside this coroutine is the pre-existing pattern
    # (it blocks the loop for the two leg queries); it is not widened here.
    legs = _fact_legs(query, embedding, _tenant, filters, scope_params, max(fetch_min, limit * 3))
    graph: list[Candidate] = []
    if asked is not None and asked_embedding is not None:
        graph = await _graph_leg(
            query,
            legs,
            _tenant,
            reader_scope_id=graph_reader(readers),
            scope=scope,
            limit=limit,
            asked=asked,
            asked_embedding=asked_embedding,
        )
        if graph:
            legs["graph"] = graph
    # The one-hop expansion over memory_relations and the entity names on
    # facts; when the graph leg ran and found something, that replaces it.
    if expand_entities and not graph:
        seed = fuse(legs, weights=LEG_WEIGHTS)
        if seed:
            legs["entity_expansion"] = await _entity_expansion_leg(
                seed, _tenant, scope_clause, scope_params
            )
    # Insights, episodes and chat turns carry no person_id: a restricted caller
    # would read summaries built from other people's facts. As in the router,
    # a store that cannot express person scoping is left out, not unfiltered
    # (``unscopable_ok``, decided above before the owner predicate is added).
    # Segments filter by reader themselves, so they stay on, read by the same
    # reader as the fact legs (decided above).
    legs.update(
        await _auxiliary_legs(
            query=query,
            embedding=embedding,
            tenant_id=tenant_id,
            _tenant=_tenant,
            include_insights=include_insights and unscopable_ok,
            include_episodes=include_episodes and unscopable_ok,
            include_chat_turns=include_chat_turns and unscopable_ok,
            include_segments=include_segments,
            limit=limit,
            reader_person_id=reader_person,
            reader_user_id=reader_user,
            room_ids=room_ids,
        )
    )

    pool = [c.to_row() for c in fuse(legs, weights=LEG_WEIGHTS)]
    _label_graph_rows(pool, graph)
    ranked = await _rank_pool(query, pool, limit, use_reranker)
    # Deduped here, not assumed: with MEMORY_RANK_BLEND=0 the head never went
    # through the blend's dedupe and may hold a near-duplicate pair itself.
    unique_head = _dedupe(ranked[:limit])

    def _duplicates_head(row: dict[str, Any]) -> bool:
        # A reserved pick must not bring back a near-duplicate. _dedupe keeps
        # earlier rows, so a row it drops from the end duplicates the head.
        return _dedup_enabled() and len(_dedupe([*unique_head, row])) == len(unique_head)

    # One rule for every unscored row, reserved pick or tail: a row about a
    # different person who shares a name with one the question names is left
    # out (tail_entities); only the ranked head is exempt.
    confusable = await _confusable_tail(query, _tenant, ranked[:limit], pool, limit)

    def _excluded(row: dict[str, Any]) -> bool:
        return (row.get("kind", "fact"), row.get("id")) in confusable or _duplicates_head(row)

    result = apply_reserved(ranked, pool, limit, RESERVED_PLACES, exclude=_excluded)
    result = _fill_from_pool(result, pool, limit, confusable)
    for r in result:
        if "relevance" not in r:  # a reserved pick or a tail row the blend never saw
            _assign_relevance([r])
    # A changed value: the current row first, the one it replaced after it,
    # labelled; a closed row never outranks its current one.
    result = await _with_earlier_values(
        result,
        _tenant,
        scope_clause,
        scope_params,
        query=query
        if active_only and not admin_erasure_view and not asks_about_a_past_time(query)
        else None,
        limit=limit,
        excluded=confusable,
        pool=pool,
    )
    if degraded is not None:
        for r in result:
            r["degraded"] = degraded
    await _mark_superseded_restatements(result, _tenant, query)
    return result


def get_memory_stats(tenant_id: str = "") -> dict[str, Any]:
    """Get memory system statistics from the facts-based memory system.

    Args:
        tenant_id: Tenant scope for data isolation.

    Returns counts for total facts, active facts, superseded facts,
    scored facts, entities, and relations.
    """
    _tenant = tenant_id or DEFAULT_TENANT

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)

        cur.execute(
            "SELECT COUNT(*) as count FROM memory_facts WHERE tenant_id = %s",
            (_tenant,),
        )
        total_facts = cur.fetchone()["count"]

        cur.execute(
            "SELECT COUNT(*) as count FROM memory_facts WHERE is_active = TRUE AND tenant_id = %s",
            (_tenant,),
        )
        active_facts = cur.fetchone()["count"]

        cur.execute(
            "SELECT COUNT(*) as count FROM memory_facts "
            "WHERE is_active = FALSE AND superseded_by IS NOT NULL AND tenant_id = %s",
            (_tenant,),
        )
        superseded_count = cur.fetchone()["count"]

        cur.execute(
            "SELECT COUNT(*) as count FROM memory_facts "
            "WHERE importance_score != 0.5 AND is_active = TRUE AND tenant_id = %s",
            (_tenant,),
        )
        scored_count = cur.fetchone()["count"]

        cur.execute(
            "SELECT COUNT(*) as count FROM memory_entities WHERE tenant_id = %s",
            (_tenant,),
        )
        entity_count = cur.fetchone()["count"]

        cur.execute(
            "SELECT COUNT(*) as count FROM memory_relations WHERE tenant_id = %s",
            (_tenant,),
        )
        relation_count = cur.fetchone()["count"]

    return {
        "total_facts": total_facts,
        "active_facts": active_facts,
        "superseded_count": superseded_count,
        "scored_count": scored_count,
        "entity_count": entity_count,
        "relation_count": relation_count,
    }


def search_facts_compat(
    query: str,
    limit: int = 10,
    tenant_id: str = "",
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """Sync compatibility wrapper for search_facts, matching the old tiers API.

    Maps fact fields to the RAG pipeline's expected format:
        fact_text -> content, source_type -> content_type, adds tier: "facts"

    Args:
        query: Search query text.
        limit: Maximum number of results.
        tenant_id: Tenant scope for data isolation.

    Returns:
        List of result dicts with 'content', 'content_type', 'tier' keys.
    """
    import asyncio

    from robothor.memory.recall import row_text

    results = asyncio.run(search_facts(query, limit=limit, tenant_id=tenant_id))
    compat_results = [
        {
            **r,
            # As the model reads it: an earlier value or an open conflict is
            # labelled, never shown as a plain current memory.
            "content": row_text(r) if r.get("fact_text") else "",
            "content_type": r.get("source_type", "unknown"),
            "tier": "facts",
            "similarity": r.get("rrf_score") or 0.0,
        }
        for r in results
    ]
    return compat_results
