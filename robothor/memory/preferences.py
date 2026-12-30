"""
Preference Tracking with Drift Detection.

The `preferences` block contains a JSON list of structured operator preferences,
each with confidence, last-confirmed timestamp, supporting evidence fact ids,
and a `stale` flag. The list is maintained by two nightly passes:

  1. `extract_preferences_from_facts` — LLM scans high-importance recent facts
     tagged as opinion/choice/preference and proposes new preferences or
     reinforces existing ones.
  2. `detect_drift` — for each known preference, scan the last 30 days for
     contradictory evidence. If contradiction confidence > 0.6, mark it stale
     so warmup can surface a gentle re-confirmation prompt.

The `preferences` block is human-readable JSON plus a short summary line so
agent warmup can inject it directly.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg2.extras import RealDictCursor

from robothor.constants import DEFAULT_TENANT
from robothor.db.connection import get_connection
from robothor.engine.json_utils import parse_llm_json
from robothor.memory import generation
from robothor.memory.blocks import read_block

logger = logging.getLogger(__name__)

_PREFERENCE_BLOCK = "preferences"
_STALE_CONTRADICTION_THRESHOLD = 0.6
_DRIFT_WINDOW_DAYS = 30


def _preference_payload(content: str) -> dict[str, Any] | None:
    """Return only blocks in a recognized writer format. Leave free text alone."""
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        data = _parse_legacy_block(content) if isinstance(content, str) else None
    if isinstance(data, dict) and isinstance(data.get("preferences"), list):
        return data
    return None


def _citations(pref: Any, key: str) -> list[int]:
    values = pref.get(key) if isinstance(pref, dict) else None
    return [i for i in values if type(i) is int and i > 0] if isinstance(values, list) else []


def _cited_ids(pref: Any) -> set[int]:
    return set(_citations(pref, "evidence_fact_ids") + _citations(pref, "stale_evidence_fact_ids"))


def _bare_opener(text: Any) -> bool:
    # A model can echo just the requested opener without its object.
    return isinstance(text, str) and text.strip().rstrip(" .:!…").casefold() in {
        "prefers",
        "avoids",
        "always",
    }


def _complete_preferences(prefs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # A cited opener from an earlier scan must not block a better extraction.
    # Handwritten entries have no support IDs and keep their original wording.
    return [
        p
        for p in prefs
        if not (_citations(p, "evidence_fact_ids") and _bare_opener(p.get("preference")))
    ]


def _credited_ids(prefs: list[dict[str, Any]]) -> set[int]:
    return {fid for pref in prefs for fid in _citations(pref, "evidence_fact_ids")}


def _current_support(cur: Any, tenant_id: str, ids: set[int]) -> dict[int, int]:
    """Map each still-backed citation to its active source or summary."""
    if not ids:
        return {}
    from robothor.memory.withdrawal import _SUMMARY_SOURCE

    # Keep the original citation. Automatic consolidation archives that
    # fact without withdrawing it. Follow only the exact summary chain, so
    # an ordinary replacement cannot lend its support to the old words.
    # UNION also terminates if historical pointers form a cycle.
    eligible = """
        f.tenant_id = %(tenant)s AND f.scope_kind = 'shared' AND f.scope_id IS NULL
        AND (f.valid_from IS NULL OR f.valid_from <= NOW())
        AND (f.valid_to IS NULL OR f.valid_to > NOW())
        AND COALESCE(f.metadata->'forgotten', 'null'::jsonb) = 'null'::jsonb
    """
    cur.execute(
        f"""
        WITH RECURSIVE support(original, id, active, successor) AS (
            SELECT f.id, f.id, f.is_active, f.superseded_by FROM memory_facts f
            WHERE f.id = ANY(%(ids)s::bigint[]) AND {eligible}
            UNION
            SELECT s.original, f.id, f.is_active, f.superseded_by
            FROM support s JOIN memory_facts f ON f.id = s.successor
            WHERE NOT s.active AND {eligible}
              AND f.source_type = 'consolidation' AND f.source_content = %(source)s
              AND (f.metadata->'source_fact_ids' IS NULL
                   OR f.metadata->'source_fact_ids' @> jsonb_build_array(s.id))
        )
        SELECT original, id FROM support WHERE active AND successor IS NULL
        """,
        {"tenant": tenant_id, "ids": sorted(ids), "source": _SUMMARY_SOURCE},
    )
    return {int(original): int(head) for original, head in cur.fetchall()}


def _independent_warnings(
    cur: Any,
    tenant_id: str,
    current: dict[int, int],
    evidence: tuple[int, ...],
    warnings: list[int],
) -> list[int]:
    """A summary is new evidence only if it brings an uncited input."""
    from robothor.memory.withdrawal import _archived_sources

    heads = {current[i] for i in evidence if i in current}
    return [
        fid
        for fid in warnings
        if fid not in heads
        or (fid not in evidence and _archived_sources(cur, tenant_id, fid, uncited_by=evidence))
    ]


def _filter_evidence(
    cur: Any,
    tenant_id: str,
    prefs: list[dict[str, Any]],
    valid: dict[int, int],
    *,
    touched: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Support determines visibility. Contradictions control only the advisory warning."""
    kept = []
    for index, pref in enumerate(prefs):
        if not isinstance(pref, dict) or (touched is not None and index not in touched):
            kept.append(pref)
            continue
        revised = dict(pref)
        if isinstance(pref.get("evidence_fact_ids"), list) and pref["evidence_fact_ids"]:
            support = [i for i in _citations(pref, "evidence_fact_ids") if i in valid]
            if not support:
                continue
            revised["evidence_fact_ids"] = support
        if isinstance(pref.get("stale_evidence_fact_ids"), list):
            warnings = [i for i in _citations(pref, "stale_evidence_fact_ids") if i in valid]
            if warnings:
                warnings = _independent_warnings(
                    cur, tenant_id, valid, tuple(_citations(revised, "evidence_fact_ids")), warnings
                )
            if warnings:
                revised["stale_evidence_fact_ids"] = warnings
            else:
                revised.pop("stale_evidence_fact_ids", None)
                revised.pop("stale", None)
        kept.append(revised)
    return kept


def current_preference_content(content: str, tenant_id: str) -> str:
    """Render cited preferences against current shared facts without rewriting the block."""
    payload = _preference_payload(content)
    if payload is None:
        return content
    prefs = payload["preferences"]
    ids = {fid for pref in prefs for fid in _cited_ids(pref)}
    if not ids:
        return content
    with get_connection() as conn, conn.cursor() as cur:
        current = _current_support(cur, tenant_id, ids)
        visible = _filter_evidence(cur, tenant_id, _complete_preferences(prefs), current)
    if visible == prefs:
        return content
    return json.dumps(dict(payload, preferences=visible, summary=_format_summary(visible)))


def _load_preferences(tenant_id: str) -> list[dict[str, Any]]:
    """Load the preferences list from the block. Returns [] if missing/corrupt."""
    block = read_block(_PREFERENCE_BLOCK, tenant_id=tenant_id)
    content = (block or {}).get("content") or ""
    if not content.strip():
        return []
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        # Legacy blocks written before 2026-08-22 carry a plain-text summary
        # ahead of the JSON. Recover them in place rather than discarding the
        # operator's preferences and waiting for the next write to heal it.
        data = _parse_legacy_block(content)
        if data is None:
            logger.warning("preferences block is not valid JSON; starting fresh")
            return []
    try:
        if isinstance(data, dict):
            data = data.get("preferences", [])
        return [p for p in data if isinstance(p, dict) and p.get("preference")]
    except TypeError:
        logger.warning("preferences block has an unexpected shape; starting fresh")
        return []


def _parse_legacy_block(content: str) -> Any | None:
    """Recover a pre-2026-08-22 block: summary text, blank line, then JSON."""
    start = content.find("\n{")
    if start == -1:
        return None
    try:
        data = json.loads(content[start + 1 :])
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(data, dict) and isinstance(data.get("preferences"), list):
        # The old writer prepended the generated rollup. Preserve any other
        # prose as a note when a later write converts the block to JSON.
        prefix = content[:start].rstrip("\r\n")
        entries = data["preferences"]
        # Before summaries moved inside JSON, the writer rendered missing
        # confidence as 0.00. Remove only an exact generated suffix on its
        # own line, never the staff note that may precede it.
        historical = [
            {"confidence": 0.0, **entry} if isinstance(entry, dict) else entry for entry in entries
        ]
        for summary in (_format_summary(entries), _format_summary(historical)):
            if prefix == summary or prefix.endswith("\n" + summary):
                prefix = prefix.removesuffix(summary).rstrip("\r\n")
                break
        if prefix:
            data["legacy_note"] = [prefix, data["legacy_note"]] if "legacy_note" in data else prefix
    return data


def _encode_block(payload: dict[str, Any]) -> str:
    # Keep the summary inside the JSON so the reader accepts the entire block.
    payload["updated_at"] = datetime.now(UTC).isoformat()
    payload["summary"] = _format_summary(payload["preferences"])
    return json.dumps(payload, indent=2, default=str)


def _save_preferences(
    cur: Any, tenant_id: str, payload: dict[str, Any], row: tuple[Any, ...] | None
) -> bool:
    """Publish a generated update from the locked block, respecting its budget."""
    from robothor.memory.block_budget import budget_mode, check_budget

    content = _encode_block(payload)
    mode = budget_mode()
    if mode != "off":
        verdict = check_budget(content, max_chars=row[1] if row else None)
        if verdict.over:
            logger.warning("preferences block over budget: %s", verdict.reason)
            if mode == "enforce":
                return False
    if row is None:
        # A staff writer can still create a block after an empty lookup.
        cur.execute(
            "INSERT INTO agent_memory_blocks "
            "(tenant_id, block_name, content, last_written_at, write_count) "
            "VALUES (%s, %s, %s, NOW(), 1) "
            "ON CONFLICT (tenant_id, block_name) DO NOTHING",
            (tenant_id, _PREFERENCE_BLOCK, content),
        )
        return bool(cur.rowcount)
    cur.execute(
        "UPDATE agent_memory_blocks SET content = %s, last_written_at = NOW(), "
        "write_count = write_count + 1 WHERE tenant_id = %s AND block_name = %s",
        (content, tenant_id, _PREFERENCE_BLOCK),
    )
    return True


def _format_summary(prefs: list[dict[str, Any]]) -> str:
    """Plain-text rollup for quick scanning by agents."""
    if not prefs:
        return "No tracked preferences yet."

    def confidence(pref: dict[str, Any]) -> float | None:
        value = pref.get("confidence")
        if value is None or isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if math.isfinite(number) else None

    named = [p for p in prefs if isinstance(p, dict) and isinstance(p.get("preference"), str)]
    lines = [f"# Preferences ({len(named)} tracked)"]
    for p in sorted(named, key=lambda x: confidence(x) or 0.0, reverse=True):
        marker = " [STALE]" if p.get("stale") else ""
        score = confidence(p)
        display = f"{score:.2f}" if score is not None else "?"
        lines.append(f"- {p.get('preference', '?')}{marker} (conf={display})")
    return "\n".join(lines[:25])


def withdraw_preferences(cur: Any, *, tenant_id: str, fact_ids: list[int]) -> int:
    """Remove withdrawn fact evidence from the generated block in this transaction.

    Entries without evidence are operator-authored and are left as they are.
    The caller holds the fact mutation locks; this function then locks only the
    tenant's preference block, so concurrent generated writes serialize here.
    """
    withdrawn = {fact_id for fact_id in fact_ids if type(fact_id) is int and fact_id > 0}
    if not withdrawn:
        return 0
    cur.execute(
        "SELECT content FROM agent_memory_blocks WHERE tenant_id = %s "
        "AND block_name = %s AND pruned_at IS NULL FOR UPDATE",
        (tenant_id, _PREFERENCE_BLOCK),
    )
    row = cur.fetchone()
    if row is None:
        return 0
    payload = _preference_payload(row[0])
    if payload is None:
        return 0
    prefs = payload["preferences"]
    touched = {i for i, pref in enumerate(prefs) if withdrawn.intersection(_cited_ids(pref))}
    if not touched:
        return 0
    remaining = {fid for index in touched for fid in _cited_ids(prefs[index])} - withdrawn
    valid = _current_support(cur, tenant_id, remaining)
    kept = _filter_evidence(cur, tenant_id, prefs, valid, touched=touched)
    payload["preferences"] = kept
    cur.execute(
        "UPDATE agent_memory_blocks SET content = %s, last_written_at = NOW(), "
        "write_count = write_count + 1 WHERE tenant_id = %s AND block_name = %s",
        (_encode_block(payload), tenant_id, _PREFERENCE_BLOCK),
    )
    return len(prefs) - len(kept)


def _match_existing(prefs: list[dict[str, Any]], text: str) -> dict[str, Any] | None:
    """Simple substring/normalized match to detect duplicates."""
    norm = text.strip().casefold()
    overlap = None
    for p in prefs:
        if not isinstance(p, dict) or not isinstance(p.get("preference"), str):
            continue
        existing = p["preference"].strip().casefold()
        if existing == norm:
            return p
        if existing and (existing in norm or norm in existing):
            overlap = p
    return overlap


async def extract_preferences_from_facts(
    hours_back: int = 72,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """LLM pass: mine recent high-importance facts for preferences.

    Candidate facts are limited to those with category in (preference, opinion,
    decision, personal) and importance_score >= 0.5. For each candidate, we
    ask the LLM for a normalized one-line preference statement or "none".
    Matches merge into existing entries (bump confidence), misses create new.
    """
    tid = tenant_id or DEFAULT_TENANT
    cutoff = datetime.now(UTC) - timedelta(hours=hours_back)

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        # Save inference on evidence we have already used. A correction
        # withdraws its citation, making an edited fact eligible again.
        # Publication still rechecks both the facts and the locked block.
        cur.execute(
            "SELECT content FROM agent_memory_blocks WHERE tenant_id = %s "
            "AND block_name = %s AND pruned_at IS NULL",
            (tid, _PREFERENCE_BLOCK),
        )
        block = cur.fetchone()
        payload = _preference_payload(block["content"]) if block else None
        prefs = _complete_preferences(payload["preferences"]) if payload else []
        credited = _credited_ids(prefs)
        # Consolidation is another representation of existing evidence.
        # Its new ID cannot independently confirm the same preference.
        if credited:
            with conn.cursor() as sources:
                credited.update(_current_support(sources, tid, credited).values())
        cur.execute(
            """
            SELECT id, fact_text, category, confidence, importance_score,
                   source_type, source_content, metadata, entities, origin
            FROM memory_facts
            WHERE is_active = TRUE
              AND tenant_id = %s
              AND scope_kind = 'shared'  -- derived for every reader: shared facts only (memory/visibility.py)
              AND scope_id IS NULL AND superseded_by IS NULL
              AND (valid_from IS NULL OR valid_from <= NOW())
              AND (valid_to IS NULL OR valid_to > NOW())
              AND created_at >= %s
              AND (category IN ('preference', 'opinion', 'decision', 'personal')
                   OR metadata->>'type' IN ('preference', 'choice'))
              AND importance_score >= 0.5
              -- Exclude vision/camera analysis miscategorized as preference/personal
              -- ("the woman in the image is a cleaner"); it floods the candidate
              -- pool and the LLM correctly rejects it, starving real preferences.
              AND COALESCE(source_channel, '') <> 'camera'
              AND fact_text NOT ILIKE '%%camera%%'
              AND fact_text NOT ILIKE '%%in the image%%'
              AND fact_text NOT ILIKE '%%the woman %%'
              AND fact_text NOT ILIKE '%%the man %%'
            ORDER BY (id = ANY(%s::bigint[])), importance_score DESC, created_at DESC, id
            LIMIT 80
            """,
            (tid, cutoff, sorted(credited)),
        )
        candidates = [dict(r) for r in cur.fetchall()]

    stats = {"candidates": len(candidates), "new": 0, "reinforced": 0, "skipped": 0}
    if not candidates:
        return stats

    proposals: list[tuple[dict[str, Any], str]] = []
    schema = {
        "type": "object",
        "properties": {
            "preference": {"type": "string"},
            "applies": {"type": "boolean"},
        },
        "required": ["preference", "applies"],
    }

    for fact in candidates:
        if fact["id"] in credited:
            stats["skipped"] += 1
            continue
        try:
            raw = await generation.generate(
                prompt=(
                    "Below is a fact from memory. If it expresses a durable "
                    "preference of the user (e.g., 'prefers X over Y', 'dislikes Z', "
                    "'always does A'), restate it as one short line starting with "
                    "'Prefers', 'Avoids', or 'Always'. If it is NOT a preference, "
                    "set applies=false and return an empty preference.\n\n"
                    f"Fact: {fact['fact_text']}"
                ),
                system="Return strict JSON.",
                max_tokens=150,
                format=schema,
                think=False,
            )
            data = parse_llm_json(raw, expect=dict) if raw else {}
        except Exception as e:
            logger.debug("preference extract failed for fact %s: %s", fact["id"], e)
            stats["skipped"] += 1
            continue

        if data.get("applies") is not True or not isinstance(data.get("preference"), str):
            stats["skipped"] += 1
            continue

        text = (data.get("preference") or "").strip()
        if len(text) < 5 or _bare_opener(text):
            stats["skipped"] += 1
            continue

        proposals.append((fact, text))

    if proposals:
        new, reinforced, rejected = await asyncio.to_thread(
            _publish_extracted_preferences, tid, proposals
        )
        stats["new"] = new
        stats["reinforced"] = reinforced
        stats["skipped"] += rejected
    return stats


def _publish_extracted_preferences(
    tenant_id: str, proposals: list[tuple[dict[str, Any], str]]
) -> tuple[int, int, int]:
    """Recheck model inputs under fact locks, then update the locked block."""
    from robothor.engine.run_context import benchmark_write_refused

    if benchmark_write_refused(tenant_id, what="write_block"):
        return 0, 0, len(proposals)
    expected = {int(fact["id"]): fact for fact, _ in proposals}
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, fact_text, category, confidence, importance_score, "
            "source_type, source_content, metadata, entities, origin "
            "FROM memory_facts WHERE tenant_id = %s AND id = ANY(%s::bigint[]) "
            "AND is_active = TRUE AND superseded_by IS NULL "
            "AND scope_kind = 'shared' AND scope_id IS NULL "
            "AND (valid_from IS NULL OR valid_from <= NOW()) "
            "AND (valid_to IS NULL OR valid_to > NOW()) "
            "ORDER BY id FOR SHARE",
            (tenant_id, sorted(expected)),
        )
        columns = (
            "id",
            "fact_text",
            "category",
            "confidence",
            "importance_score",
            "source_type",
            "source_content",
            "metadata",
            "entities",
            "origin",
        )
        current = {int(row[0]): dict(zip(columns, row, strict=True)) for row in cur.fetchall()}
        stable = [
            (fact, text)
            for fact, text in proposals
            if int(fact["id"]) in current
            and all(current[int(fact["id"])][key] == fact.get(key) for key in columns[1:])
        ]
        rejected = len(proposals) - len(stable)
        if not stable:
            return 0, 0, rejected
        cur.execute(
            "SELECT content, max_chars, pruned_at FROM agent_memory_blocks WHERE tenant_id = %s "
            "AND block_name = %s FOR UPDATE",
            (tenant_id, _PREFERENCE_BLOCK),
        )
        row = cur.fetchone()
        if row is not None and row[2] is not None:
            return 0, 0, len(proposals)
        if row is None or row[0] == "":
            # The normal seed is an empty text block, not a JSON document.
            payload: dict[str, Any] = {"preferences": []}
        else:
            parsed = _preference_payload(row[0])
            if parsed is None:
                return 0, 0, len(proposals)
            payload = parsed
        prefs = payload["preferences"] = _complete_preferences(payload["preferences"])
        new = reinforced = 0
        now = datetime.now(UTC).isoformat()
        # Reading the same evidence on the next nightly pass cannot
        # confirm itself or clear an outstanding warning, even if the
        # generator restates a preference differently on the second pass.
        credited = _credited_ids(prefs)
        if any(fact.get("source_type") == "consolidation" for fact, _ in stable):
            credited.update(_current_support(cur, tenant_id, credited).values())
        for fact, text in stable:
            if fact["id"] in credited:
                rejected += 1
                continue
            existing = _match_existing(prefs, text)
            if existing is not None:
                refs = existing.get("evidence_fact_ids")
                if not isinstance(refs, list) or not any(
                    type(ref) is int and ref > 0 for ref in refs
                ):
                    # Never adopt a handwritten preference as generated.
                    rejected += 1
                    continue
                if existing["preference"].strip().casefold() != text.casefold():
                    # A shorter statement does not support the extra details.
                    existing = None
            credited.add(fact["id"])
            if existing is not None:
                try:
                    prior = float(existing.get("confidence", 0.5))
                except (TypeError, ValueError, OverflowError):
                    prior = 0.5
                existing["confidence"] = min(
                    1.0, max(0.0, prior if math.isfinite(prior) else 0.5) + 0.05
                )
                existing["last_confirmed"] = now
                existing["stale"] = False
                existing.pop("stale_evidence_fact_ids", None)
                existing["evidence_fact_ids"].append(fact["id"])
                reinforced += 1
            else:
                prefs.append(
                    {
                        "preference": text,
                        "confidence": float(fact.get("importance_score", 0.6)),
                        "last_confirmed": now,
                        "evidence_fact_ids": [fact["id"]],
                        "stale": False,
                    }
                )
                new += 1
        if not new and not reinforced:
            return 0, 0, rejected
        if not _save_preferences(cur, tenant_id, payload, row):
            return 0, 0, len(proposals)
        return new, reinforced, rejected


# Preference text, positive evidence, last confirmation, and the exact
# candidate fact IDs and words seen by the search.
_DriftUpdate = tuple[str, tuple[int, ...], str, list[tuple[int, str]]]


async def detect_drift(tenant_id: str | None = None) -> dict[str, Any]:
    """Scan last N days for evidence that contradicts each known preference.

    For each preference, run a semantic search for contradictions. If a
    contradiction with similarity > threshold appears, mark `stale=True` so
    warmup can prompt re-confirmation.
    """
    tid = tenant_id or DEFAULT_TENANT
    prefs = _load_preferences(tid)
    if not prefs:
        return {"checked": 0, "marked_stale": 0}

    from robothor.memory.facts import search_facts

    updates: list[_DriftUpdate] = []
    cutoff = datetime.now(UTC) - timedelta(days=_DRIFT_WINDOW_DAYS)

    for p in prefs:
        query = f"evidence against: {p['preference']}"
        try:
            results = await search_facts(
                query,
                limit=5,
                use_reranker=False,
                include_segments=False,
                tenant_id=tid,
            )
        except Exception as e:
            logger.debug("drift search failed for %s: %s", p["preference"], e)
            continue

        # Only consider facts newer than the drift window and newer than
        # `last_confirmed` — old facts don't invalidate recent confirmations.
        last_confirmed_str = p.get("last_confirmed") or ""
        try:
            last_confirmed = datetime.fromisoformat(last_confirmed_str)
        except (ValueError, TypeError):
            last_confirmed = cutoff
        # Postgres returns tz-aware timestamps; a naive ISO string from the
        # prefs store would raise on comparison. Coerce to UTC.
        if last_confirmed.tzinfo is None:
            last_confirmed = last_confirmed.replace(tzinfo=UTC)

        recent_contradictions = [
            r
            for r in results
            if r.get("kind") == "fact"
            and not r.get("superseded_by")
            and isinstance(r.get("fact_text"), str)
            and r.get("created_at") is not None
            and r["created_at"] > last_confirmed
            and r["created_at"] > cutoff
            and (r.get("similarity") or 0) > _STALE_CONTRADICTION_THRESHOLD
            and r.get("id") not in (p.get("evidence_fact_ids") or [])
        ]

        if recent_contradictions:
            updates.append(
                (
                    p["preference"],
                    tuple(p.get("evidence_fact_ids") or []),
                    last_confirmed_str,
                    [(r["id"], r["fact_text"]) for r in recent_contradictions],
                )
            )

    marked = await asyncio.to_thread(_publish_drift, tid, updates) if updates else 0
    return {"checked": len(prefs), "marked_stale": marked}


def _publish_drift(tenant_id: str, updates: list[_DriftUpdate]) -> int:
    """Apply drift only to still-present preferences and shared active evidence."""
    from robothor.engine.run_context import benchmark_write_refused

    if benchmark_write_refused(tenant_id, what="write_block"):
        return 0
    ids = sorted({fact_id for _, _, _, evidence in updates for fact_id, _ in evidence})
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, fact_text FROM memory_facts WHERE tenant_id = %s AND id = ANY(%s::bigint[]) "
            "AND is_active = TRUE AND superseded_by IS NULL "
            "AND scope_kind = 'shared' AND scope_id IS NULL "
            "AND (valid_from IS NULL OR valid_from <= NOW()) "
            "AND (valid_to IS NULL OR valid_to > NOW()) "
            "ORDER BY id FOR SHARE",
            (tenant_id, ids),
        )
        valid = {(int(row[0]), row[1]) for row in cur.fetchall()}
        if not valid:
            return 0
        cur.execute(
            "SELECT content, max_chars, pruned_at FROM agent_memory_blocks WHERE tenant_id = %s "
            "AND block_name = %s FOR UPDATE",
            (tenant_id, _PREFERENCE_BLOCK),
        )
        row = cur.fetchone()
        if row is None or row[2] is not None:
            return 0
        parsed = _preference_payload(row[0])
        if parsed is None:
            return 0
        prefs = parsed["preferences"]
        # The reader projects expired support out of each entry. Match
        # that same projection under the lock, retaining the original
        # citation history in storage. A changed source set cannot match.
        current = _current_support(cur, tenant_id, _credited_ids(prefs))
        marked = 0
        for name, evidence, confirmed, contradictions in updates:
            eligible = [fid for fid, words in contradictions if (fid, words) in valid]
            if not eligible:
                continue
            match = next(
                (
                    p
                    for p in prefs
                    if isinstance(p, dict)
                    and p.get("preference") == name
                    and tuple(i for i in _citations(p, "evidence_fact_ids") if i in current)
                    == evidence
                    and (evidence or not p.get("evidence_fact_ids"))
                    and (p.get("last_confirmed") or "") == confirmed
                ),
                None,
            )
            if match is None:
                continue
            independent = _independent_warnings(cur, tenant_id, current, evidence, eligible)
            if not independent:
                continue
            match["stale"] = True
            match["stale_evidence_fact_ids"] = independent[:3]
            marked += 1
        if marked and not _save_preferences(cur, tenant_id, parsed, row):
            return 0
        return marked


def get_stale_preferences(tenant_id: str | None = None) -> list[dict[str, Any]]:
    """Return preferences flagged as stale so warmup can surface re-confirmation."""
    tid = tenant_id or DEFAULT_TENANT
    return [p for p in _load_preferences(tid) if p.get("stale")]
