"""Retire generated recall with an exact link to a reviewed fact.

The caller changes the fact and calls this helper in the same transaction.
Independent facts and historical rows remain available.
"""

from __future__ import annotations

from typing import Any

from robothor.memory.confirmed import is_retirement_protected

_SUMMARY_SOURCE = "[consolidated from similar facts]"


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


def recall_impact(cur: Any, *, tenant_id: str, fact_id: int) -> tuple[list[int], int, int]:
    """Preview active linked summaries, episodes and insights."""
    linked = linked_summaries(cur, tenant_id=tenant_id, fact_id=fact_id, lock=False)
    evidence = [*_archived_sources(cur, tenant_id, fact_id), *linked]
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


def invalidate_fact_evidence(
    conn: Any, *, tenant_id: str, fact_id: int, tags_only: bool = False
) -> list[int]:
    """Retire only exact generated descendants in the caller's transaction."""
    cur = conn.cursor()
    summaries = linked_summaries(cur, tenant_id=tenant_id, fact_id=fact_id)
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
    evidence = [*_archived_sources(cur, tenant_id, fact_id), *summaries]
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
