"""Select current shared articles for direct recall or intentional reference search."""

from __future__ import annotations

from typing import Any

from robothor.memory.fusion import rrf_fuse

_MIN_VECTOR_SIMILARITY = 0.45
# A single reference needs stronger evidence than a shortlist. The runner-up
# must be considered even when it falls below the single-result floor.
_GUIDANCE_SIMILARITY = 0.60
_GUIDANCE_LEAD = 0.05


def _format_hit(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "version": int(row["version"]),
        "title": row["title"],
        "body": row["body"],
    }


def direct_match(cur: Any, tenant_id: str, query: str) -> list[dict[str, Any]]:
    """An exact title wins. Otherwise require one article covering all search terms.

    A topic alone cannot answer a question with extra detail. Do not truncate
    the query or silently choose between two equally named documents.
    """
    if len(query) > 500:
        return []
    cur.execute(
        """
        WITH q AS (
            SELECT lower(%(text)s) AS title,
                   plainto_tsquery('english', %(text)s) AS terms,
                   length(to_tsvector('english', %(text)s)) AS words
        )
        SELECT k.id, k.version, k.title, k.body, lower(k.title) = q.title AS exact
        FROM team_knowledge_items k CROSS JOIN q
        JOIN crm_tenants t ON t.id = k.tenant_id AND t.active
        WHERE k.tenant_id = %(tenant)s AND NOT k.removed AND NOT k.staff_only
          AND (lower(k.title) = q.title OR (q.words >= 2 AND k.search_tsv @@ q.terms))
        ORDER BY exact DESC, k.id
        LIMIT 2
        """,
        {"text": query, "tenant": tenant_id},
    )
    rows = cur.fetchall()
    if not rows or (len(rows) > 1 and rows[0]["exact"] == rows[1]["exact"]):
        return []
    return [_format_hit(rows[0])]


def related_articles(
    cur: Any, tenant_id: str, query: str, count: int, query_vec: str | None
) -> list[dict[str, Any]]:
    """Return related candidates. A match does not establish that the article answers the question."""
    fetch_limit = max(count * 3, 10)
    # A complete named title takes precedence over reciprocal-rank fusion.
    # A longer title contains its shorter phrase; two independently named
    # articles have no unique winner. Duplicate visible titles must not
    # choose an arbitrary article for the one-item agent result.
    cur.execute(
        """
        WITH q AS (SELECT to_tsvector('english', %(text)s) AS words),
        named AS MATERIALIZED (
            SELECT k.id, k.title, phraseto_tsquery('english', k.title) AS phrase
            FROM team_knowledge_items k CROSS JOIN q
            JOIN crm_tenants t ON t.id = k.tenant_id AND t.active
            WHERE k.tenant_id = %(tenant)s AND NOT k.removed AND NOT k.staff_only
              AND length(to_tsvector('english', k.title)) >= 2
              AND q.words @@ phraseto_tsquery('english', k.title)
        ),
        dominant AS (
            SELECT n.id FROM named n
            WHERE NOT EXISTS (
                SELECT 1 FROM named other WHERE other.id <> n.id
                  AND NOT (
                      numnode(n.phrase) > numnode(other.phrase)
                      AND to_tsvector('english', n.title) @@ other.phrase
                  )
            )
        )
        SELECT (SELECT id FROM dominant LIMIT 1) AS named_id,
               EXISTS (SELECT 1 FROM named) AS has_named
        """,
        {"text": query[:200], "tenant": tenant_id},
    )
    selection_rows = cur.fetchall()
    selection = selection_rows[0] if selection_rows else {}
    named_id = selection.get("named_id")
    if count == 1 and named_id is None and selection.get("has_named"):
        return []
    # Preserve ordinary full-text hits when no complete title is unique.
    cur.execute(
        """
        WITH q AS (
            SELECT plainto_tsquery('english', %(text)s) AS terms,
                   to_tsvector('english', %(text)s) AS words
        )
        SELECT k.id, k.version, k.title, k.body
        FROM team_knowledge_items k CROSS JOIN q
        JOIN crm_tenants t ON t.id = k.tenant_id AND t.active
        WHERE k.tenant_id = %(tenant)s AND NOT k.removed AND NOT k.staff_only
          AND (k.search_tsv @@ q.terms OR
               (length(to_tsvector('english', k.title)) >= 2
                AND (q.words @@ phraseto_tsquery('english', k.title)
                     OR (q.words @@ plainto_tsquery('english', k.title)
                         AND NOT EXISTS (
                             SELECT 1 FROM team_knowledge_items other
                             WHERE other.tenant_id = k.tenant_id AND other.id <> k.id
                               AND NOT other.removed AND NOT other.staff_only
                               AND length(to_tsvector('english', other.title)) >= 2
                               AND q.words @@ plainto_tsquery('english', other.title)
                         )))))
        ORDER BY (k.id = %(named_id)s) DESC,
                 (q.words @@ phraseto_tsquery('english', k.title)) DESC,
                 ts_rank_cd(k.search_tsv, q.terms) DESC, k.updated_at DESC, k.id
        LIMIT %(limit)s
        """,
        {"text": query[:200], "tenant": tenant_id, "limit": fetch_limit, "named_id": named_id},
    )
    keyword_hits = [_format_hit(row) for row in cur.fetchall()]

    vector_hits: list[dict[str, Any]] = []
    if query_vec is not None:
        cur.execute(
            """
            SELECT k.id, k.version, k.title, k.body,
                   1 - (k.embedding <=> %(vec)s::vector) AS similarity
            FROM team_knowledge_items k
            JOIN crm_tenants t ON t.id = k.tenant_id AND t.active
            WHERE k.tenant_id = %(tenant)s
              AND NOT k.removed
              AND NOT k.staff_only
              AND k.embedding IS NOT NULL
              AND 1 - (k.embedding <=> %(vec)s::vector) >= %(min_sim)s
            ORDER BY k.embedding <=> %(vec)s::vector, k.updated_at DESC, k.id
            LIMIT %(limit)s
            """,
            {
                "vec": query_vec,
                "tenant": tenant_id,
                "min_sim": _MIN_VECTOR_SIMILARITY,
                "limit": fetch_limit,
            },
        )
        ranked = cur.fetchall()
        if count == 1 and not keyword_hits and ranked:
            best = ranked[0]["similarity"]
            if best < _GUIDANCE_SIMILARITY or (
                len(ranked) > 1 and best - ranked[1]["similarity"] < _GUIDANCE_LEAD
            ):
                return []
        vector_hits = [_format_hit(row) for row in ranked]

    if named_id is not None:
        named = next((row for row in keyword_hits if row["id"] == str(named_id)), None)
        if named is not None:
            fused = rrf_fuse([keyword_hits, vector_hits], key=lambda row: row["id"])
            ordered = [named, *[row for row in fused if row["id"] != named["id"]]]
            return [_format_hit(row) for row in ordered[:count]]
    if not vector_hits:
        return keyword_hits[:count]
    if not keyword_hits:
        return vector_hits[:count]
    fused = rrf_fuse([keyword_hits, vector_hits], key=lambda row: row["id"])
    return [_format_hit(row) for row in fused[:count]]
