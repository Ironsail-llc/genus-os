"""Retire generated recall with an exact link to a reviewed fact.

The caller changes the fact and calls this helper in the same transaction.
Independent facts and historical rows remain available.
"""

from __future__ import annotations

import re
import time
from typing import Any

from robothor.memory.confirmed import (
    NOT_AUTOMATIC_RETIRE_PROTECTED_SQL,
    is_retirement_protected,
)
from robothor.memory.source_withdrawal import (
    fact_source_turns,
    trusted_source_refs,
    withdraw_turns,
)

_SUMMARY_SOURCE = "[consolidated from similar facts]"


def lock_fact_changes(cur: Any, tenant_id: str) -> None:
    """Serialize edits before taking fact and same-source sibling row locks."""
    cur.execute(
        "SELECT pg_advisory_xact_lock(hashtext('memory:fact_change'), hashtext(%s))",
        (tenant_id,),
    )


def lock_source_write(cur: Any, tenant_id: str) -> None:
    """Allow concurrent extraction, but take the edit lock before any rows."""
    cur.execute(
        "SELECT pg_advisory_xact_lock_shared(hashtext('memory:fact_change'), hashtext(%s))",
        (tenant_id,),
    )


def linked_summaries(cur: Any, *, tenant_id: str, fact_id: int, lock: bool = True) -> list[int]:
    """Follow only same-scope consolidation links, including older pointers."""
    cur.execute(
        "SELECT scope_kind, scope_id FROM memory_facts WHERE tenant_id = %s AND id = %s",
        (tenant_id, fact_id),
    )
    source = cur.fetchone()
    if source is None:
        return []
    scope_kind, scope_id = source
    pending = [fact_id]
    seen = {fact_id}
    linked: list[int] = []
    while pending:
        parent = pending.pop()
        cur.execute(
            "SELECT superseded_by FROM memory_facts WHERE tenant_id = %s AND id = %s",
            (tenant_id, parent),
        )
        successor = cur.fetchone()[0]
        cur.execute(
            "SELECT id, metadata FROM memory_facts "
            "WHERE tenant_id = %s AND scope_kind = %s "
            "AND scope_id IS NOT DISTINCT FROM %s "
            "AND source_type = 'consolidation' AND source_content = %s "
            "AND (metadata->'source_fact_ids' @> jsonb_build_array(%s::int) "
            "OR (metadata->'source_fact_ids' IS NULL AND id = %s)) "
            "ORDER BY id" + (" FOR UPDATE" if lock else ""),
            (tenant_id, scope_kind, scope_id, _SUMMARY_SOURCE, parent, successor),
        )
        for child, metadata in cur.fetchall():
            if child in seen or is_retirement_protected({"metadata": metadata}):
                continue
            seen.add(child)
            linked.append(child)
            pending.append(child)
    return linked


def _archived_sources(
    cur: Any, tenant_id: str, fact_id: int, *, uncited_by: tuple[int, ...] = ()
) -> list[int]:
    """Find archived inputs, or just the original sources outside a set of citations.

    A citation covers the branch below it. Intermediate summaries do not
    introduce evidence of their own. A withdrawal still needs every node.
    """
    cited = list(uncited_by)
    cur.execute(
        """
        WITH RECURSIVE inputs(id, summary) AS (
            SELECT id, NULL::bigint FROM memory_facts WHERE tenant_id = %s AND id = %s
            UNION
            SELECT f.id, p.id::bigint FROM inputs i
            JOIN memory_facts p ON p.id = i.id AND p.tenant_id = %s
            JOIN memory_facts f ON f.superseded_by = p.id AND f.tenant_id = p.tenant_id
            WHERE p.source_type = 'consolidation' AND p.source_content = %s
              AND f.scope_kind = p.scope_kind AND f.scope_id IS NOT DISTINCT FROM p.scope_id
              AND NOT f.is_active AND p.id <> ALL(%s::bigint[])
              AND (p.metadata->'source_fact_ids' IS NULL
                   OR p.metadata->'source_fact_ids' @> jsonb_build_array(f.id))
        )
        SELECT DISTINCT n.id FROM inputs n
        WHERE %s OR (n.id <> ALL(%s::bigint[])
          AND NOT EXISTS (SELECT 1 FROM inputs child WHERE child.summary = n.id))
        ORDER BY n.id
        """,
        (tenant_id, fact_id, tenant_id, _SUMMARY_SOURCE, cited, not cited, cited),
    )
    return [int(row[0]) for row in cur.fetchall()]


def _linked_evidence(
    cur: Any, tenant_id: str, fact_id: int, siblings: list[int], *, lock: bool
) -> tuple[list[int], list[int]]:
    """Use the same evidence graph for the preview and the committed withdrawal."""
    summaries = sorted(
        {
            descendant
            for source_id in [fact_id, *siblings]
            for descendant in linked_summaries(
                cur, tenant_id=tenant_id, fact_id=source_id, lock=lock
            )
        }
    )

    evidence = sorted(
        {
            source_id
            for linked_id in [fact_id, *siblings]
            for source_id in _archived_sources(cur, tenant_id, linked_id)
        }
        | set(siblings)
        | set(summaries)
    )
    return summaries, evidence


def recall_impact(
    cur: Any, *, tenant_id: str, fact_id: int, previous_text: str | None = None
) -> tuple[list[int], int, int]:
    """Preview active copies, linked summaries, episodes and insights without locks."""
    siblings: list[int] = []
    if previous_text is not None:
        siblings, _ = _same_turn_dependents(
            cur, tenant_id=tenant_id, fact_id=fact_id, previous_text=previous_text, lock=False
        )
    summaries, evidence = _linked_evidence(cur, tenant_id, fact_id, siblings, lock=False)
    linked = [*siblings, *summaries]
    cur.execute(
        "SELECT id FROM memory_facts WHERE tenant_id = %s "
        "AND id = ANY(%s) AND is_active ORDER BY id",
        (tenant_id, linked),
    )
    active = [int(row[0]) for row in cur.fetchall()]
    cur.execute(
        "SELECT count(*) FROM memory_episodes WHERE tenant_id = %s "
        "AND is_active AND fact_ids && %s::int[]",
        (tenant_id, evidence),
    )
    episodes = int(cur.fetchone()[0])
    cur.execute(
        "SELECT count(*) FROM memory_insights WHERE tenant_id = %s "
        "AND is_active AND (source_fact_ids && %s::int[] "
        "OR (metadata->'draft_input_ids') ?| %s::text[])",
        (tenant_id, evidence, [str(fid) for fid in evidence]),
    )
    insights = int(cur.fetchone()[0])
    return active, episodes, insights


def archived_sibling_impact(
    cur: Any, *, tenant_id: str, fact_id: int, active_summaries: list[int]
) -> int:
    """Count other direct archived inputs of summaries this withdrawal retires.

    The selected row may itself be an active summary. Count only rows whose
    supersession pointer and recorded source link agree, in the same scope.
    This intentionally returns neither their IDs nor their content, and does
    not decide whether their claims remain true or appear elsewhere.
    """
    candidates = [fact_id, *active_summaries]
    cur.execute(
        """
        SELECT count(DISTINCT f.id)
        FROM memory_facts AS f
        JOIN memory_facts AS summary
          ON summary.id = f.superseded_by AND summary.tenant_id = f.tenant_id
        WHERE summary.tenant_id = %s AND summary.id = ANY(%s)
          AND f.id <> ALL(%s)
          AND summary.source_type = 'consolidation' AND summary.source_content = %s
          AND summary.is_active AND NOT f.is_active
          AND f.scope_kind = summary.scope_kind
          AND f.scope_id IS NOT DISTINCT FROM summary.scope_id
          AND (summary.metadata->'source_fact_ids' IS NULL
               OR summary.metadata->'source_fact_ids' @> jsonb_build_array(f.id))
          AND COALESCE(f.metadata->'forgotten', 'null'::jsonb) = 'null'::jsonb
        """,
        (tenant_id, candidates, candidates, _SUMMARY_SOURCE),
    )
    return int(cur.fetchone()[0])


# Third-person extraction can add a reporting clause or reverse the order
# of a value and its label. Neither speaker boilerplate nor a common source
# alone establishes that another row repeated the withdrawn claim.
# Prepositions are meaningful evidence ("from" and "to" can reverse a trip).
_ON_WEEKDAY = re.compile(r"\bon (monday|tuesday|wednesday|thursday|friday|saturday|sunday)$")
_PLACEMENT_REQUEST = re.compile(
    r"^(?:the )?assistant recommended (?:the )?user to (?=keep |store )"
)
_OWNER_WORDS = frozenset({"user", "i", "my", "me", "you", "your"})
_REPORT_WORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "is",
        "are",
        "was",
        "were",
        "it",
        "s",
        "stated",
        "said",
        "reported",
        "confirmed",
        "recommended",
    ]
)


def _placement_without_day(text: str) -> str:
    """A location can itself end in 'on ...'. Only drop a recognized day."""
    text = text.strip().casefold().rstrip(" .!?")
    clause, sep, day = text.rpartition(" on ")
    if not sep:
        return text
    if _ON_WEEKDAY.fullmatch(f"on {day}"):
        return clause
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y"):
        try:
            time.strptime(day, fmt)
        except ValueError:
            continue
        return clause
    return text


def _claim_parts(text: str) -> tuple[list[str], list[int]]:
    # Accept reporting syntax, never an arbitrary subject or object
    # attached to the same predicate. Keep modifiers such as "daughter".
    text = _PLACEMENT_REQUEST.sub("", text.strip().casefold())
    text = _ON_WEEKDAY.sub(r"\1", text.rstrip(" .!?"))
    text = re.sub(
        r"^(?:the )?(?:assistant|user|i|you) (?=(?:said|stated|reported|confirmed|recommended)\b)",
        "",
        text,
    )
    text = re.sub(r"\b(said|stated|reported|confirmed)\s+that\b", r"\1", text)
    text = re.sub(r"\bin other words[.!?]*$", "", text.strip())
    words: list[str] = []
    owner_positions: list[int] = []
    for word in re.findall(r"\w+", text):
        if word in _OWNER_WORDS:
            owner_positions.append(len(words))
        elif word not in _REPORT_WORDS:
            words.append(word)
    return words, owner_positions


def _repeats_claim(original: str, candidate: str, owner: str | None) -> bool:
    from robothor.memory.conflicts import compare_slots, fact_slot
    from robothor.memory.conversation_facts import _RELATIVE_PERIOD, _SAME_DAY, _negated

    if not original.strip() or not candidate.strip():
        return False
    if original.strip().casefold() == candidate.strip().casefold():
        return True
    if _negated(original) != _negated(candidate):
        return False
    if _RELATIVE_PERIOD.findall(original.lower()) != _RELATIVE_PERIOD.findall(candidate.lower()):
        return False
    old = fact_slot({"fact_text": original}, owner=owner)
    other = fact_slot({"fact_text": candidate}, owner=owner)
    if old is not None and other is not None:
        return compare_slots(other, old) == "repeat"

    a, a_owner = _claim_parts(original)
    b, b_owner = _claim_parts(candidate)
    if min(len(a), len(b)) < 2:
        return False
    # Keep the owner with the same participant. An echo can exchange
    # the two complete sides of "my contact is X", never individual names.
    if a_owner and b_owner and a_owner != b_owner:
        for text, other_parts in ((original, (b, b_owner)), (candidate, (a, a_owner))):
            label, _, value = text.strip(" .!?").casefold().partition(" is ")
            if (value.isalpha() or value == "the user") and _claim_parts(
                f"{value} is {label}"
            ) == other_parts:
                return True
        return False
    if a == b:
        return True
    # "Flight on Friday" can become "Friday flight". Arbitrary reversal
    # can swap the people in a claim after the reporting words are gone.
    if (
        len(a) == 2
        and a == b[::-1]
        and any(
            _ON_WEEKDAY.search(text.casefold().rstrip(" .!?")) for text in (original, candidate)
        )
    ):
        return True
    for first, second, left, right in (
        (original, candidate, a, b),
        (candidate, original, b, a),
    ):
        # An echo can omit a trailing clock time. Compare the entire
        # remaining clause, keeping different times and other qualifiers.
        clause, at, clock = first.strip(" .!?").casefold().rpartition(" at ")
        if (
            at
            and (clock in {"noon", "midnight"} or _SAME_DAY.fullmatch(f"at {clock}"))
            and _claim_parts(clause)[0] == right
        ):
            return True
        # An instruction and its passive recommendation can differ by
        # "use". An arbitrary leading word could name a different person.
        if (
            re.match(r"^use\s", first.strip(), re.IGNORECASE)
            and re.search(r"\bis recommended[.!?]*$", second.strip(), re.IGNORECASE)
            and left[1:] == right
        ):
            return True
        # A reply may name the same stored object and location without
        # repeating the date. Only strip explicit placement verbs.
        if (
            re.match(r"^(?:the )?user (?:put|placed|stored|left) ", first.strip(), re.IGNORECASE)
            and _PLACEMENT_REQUEST.match(second.strip().casefold())
            and len(right) >= 5
        ):
            return _claim_parts(_placement_without_day(first))[0][1:] == right[1:]
    return False


def _same_turn_dependents(
    cur: Any, *, tenant_id: str, fact_id: int, previous_text: str, lock: bool = True
) -> tuple[list[int], Any]:
    """Find only automatic facts supported by the same exact cited turn."""
    turns = fact_source_turns(cur, tenant_id=tenant_id, fact_id=fact_id, lock=lock)
    if turns is None:
        return [], None
    cur.execute(
        "SELECT scope_kind, scope_id FROM memory_facts WHERE tenant_id = %s AND id = %s",
        (tenant_id, fact_id),
    )
    scope = cur.fetchone()
    if scope is None:
        return [], turns
    links = turns.linked_ids
    cur.execute(
        "SELECT id, fact_text, source_content, metadata FROM memory_facts "
        "WHERE tenant_id = %s AND scope_kind = %s AND scope_id IS NOT DISTINCT FROM %s "
        "AND id <> %s AND source_type = 'conversation' "
        "AND metadata#>>'{source,ref}' = %s "
        "AND metadata#>'{source,turn_refs}' <@ to_jsonb(%s::bigint[]) "
        f"AND {NOT_AUTOMATIC_RETIRE_PROTECTED_SQL} "
        "ORDER BY id" + (" FOR UPDATE" if lock else ""),
        (tenant_id, scope[0], scope[1], fact_id, turns.ref, links),
    )
    related = []
    for sibling, text, content, metadata in cur.fetchall():
        cited = trusted_source_refs("conversation", content, metadata)
        if (
            cited
            and cited[0] == turns.ref
            and set(cited[1]).issubset(links)
            and not turns.separate_statement(cited[1], previous_text, text)
            and _repeats_claim(previous_text, text, scope[1] if scope[0] == "user" else None)
        ):
            related.append(int(sibling))
    return related, turns


def invalidate_fact_evidence(
    conn: Any,
    *,
    tenant_id: str,
    fact_id: int,
    tags_only: bool = False,
    previous_text: str | None = None,
    withdrawn_copy_ids: list[int] | None = None,
) -> list[int]:
    """Retire only exact generated descendants in the caller's transaction."""
    cur = conn.cursor()
    siblings: list[int] = []
    if not tags_only:
        if previous_text is not None:
            siblings, turns = _same_turn_dependents(
                cur, tenant_id=tenant_id, fact_id=fact_id, previous_text=previous_text
            )
            if turns is not None:
                withdraw_turns(cur, tenant_id, turns)
        else:
            from robothor.memory.source_withdrawal import withdraw_fact_turns

            withdraw_fact_turns(cur, tenant_id=tenant_id, fact_id=fact_id)
    if siblings:
        cur.execute(
            "UPDATE memory_facts SET is_active = false, "
            "valid_to = COALESCE(valid_to, now()), updated_at = now(), "
            "metadata = COALESCE(metadata, '{}'::jsonb) || "
            "jsonb_build_object('withdrawn_from_fact_id', %s::int) "
            "WHERE tenant_id = %s AND id = ANY(%s::int[]) AND is_active RETURNING id",
            (fact_id, tenant_id, siblings),
        )
        if withdrawn_copy_ids is not None:
            withdrawn_copy_ids.extend(sorted(int(row[0]) for row in cur.fetchall()))
    summaries, evidence = _linked_evidence(cur, tenant_id, fact_id, siblings, lock=True)
    retired: list[int] = []
    if summaries:
        cur.execute(
            "UPDATE memory_facts SET is_active = false, "
            "valid_to = COALESCE(valid_to, now()), updated_at = now(), "
            "metadata = COALESCE(metadata, '{}'::jsonb) || "
            "jsonb_build_object('withdrawn_from_fact_id', %s::int) "
            "WHERE tenant_id = %s AND id = ANY(%s) AND is_active RETURNING id",
            (fact_id, tenant_id, summaries),
        )
        retired = sorted(int(row[0]) for row in cur.fetchall())
    cur.execute(
        "UPDATE memory_episodes SET is_active = false "
        "WHERE tenant_id = %s AND is_active AND fact_ids && %s::int[]",
        (tenant_id, evidence),
    )
    cur.execute(
        "UPDATE memory_insights SET is_active = false "
        "WHERE tenant_id = %s AND is_active "
        "AND (source_fact_ids && %s::int[] "
        "OR (metadata->'draft_input_ids') ?| %s::text[])",
        (tenant_id, evidence, [str(fid) for fid in evidence]),
    )
    cur.execute(
        "SELECT 1 FROM memory_facts WHERE tenant_id = %s AND id = ANY(%s) "
        "AND scope_kind = 'shared' AND scope_id IS NULL LIMIT 1",
        (tenant_id, evidence),
    )
    if cur.fetchone():
        from robothor.memory.preferences import withdraw_preferences
        from robothor.memory.working_context import refresh_after_fact_change

        # Both projections are shared. Tags can invalidate a summary but
        # leave the original preference source unchanged.
        withdraw_preferences(
            cur, tenant_id=tenant_id, fact_ids=summaries if tags_only else evidence
        )
        refresh_after_fact_change(conn, tenant_id)
    return retired
