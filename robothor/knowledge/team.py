"""Versioned, tenant-owned staff teaching with no personal-memory fallback."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import psycopg2
from psycopg2.extras import RealDictCursor

from robothor.db.connection import get_connection, tenant_scope
from robothor.llm import ollama as llm_client
from robothor.memory.fusion import rrf_fuse

logger = logging.getLogger(__name__)

_MAX_VERSION = 2**53 - 1
_ITEM_COLUMNS = "id, version, title, body, staff_only, removed, updated_by, updated_at, source"
_WRITES = frozenset({"create", "update", "remove", "restore"})
_EMBED_TIMEOUT_S = 5.0
_MIN_VECTOR_SIMILARITY = 0.45
# A shortlist may contain weak matches. A single article is delivered to an
# agent as staff guidance, so it must also stand out from the runner-up.
_GUIDANCE_SIMILARITY = 0.60
_GUIDANCE_LEAD = 0.05


def _embed_text(text: str, *, warn_on_failure: bool = False) -> list[float] | None:
    """Best-effort 1024-dim embedding for hybrid recall; degrades cleanly to None."""
    clean = text.strip()
    if not clean:
        return None
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        return None
    try:
        vec = asyncio.run(
            asyncio.wait_for(
                llm_client.get_embedding_async(clean, max_retries=1),
                timeout=_EMBED_TIMEOUT_S,
            )
        )
        return list(vec) if vec else None
    except Exception as exc:  # noqa: BLE001 -- degrade to keyword search on any provider error
        if warn_on_failure:
            logger.warning(
                "team knowledge embedding unavailable on write (%s); saved without vector",
                type(exc).__name__,
            )
        else:
            logger.debug("team knowledge embedding unavailable (%s)", type(exc).__name__)
        return None


def _embedding_literal(vector: list[float] | None) -> str | None:
    if not vector:
        return None
    return "[" + ",".join(str(float(x)) for x in vector) + "]"


def _result(status: int, **body: Any) -> dict[str, Any]:
    return {"status": status, "body": body}


def _text(value: Any, maximum: int) -> str | None:
    if not isinstance(value, str):
        return None
    clean = value.strip()
    return clean if 0 < len(clean) <= maximum and "\0" not in clean else None


def _version(value: Any) -> int | None:
    return value if type(value) is int and 1 <= value <= _MAX_VERSION else None


def _id(value: Any) -> str | None:
    try:
        return str(uuid.UUID(value)) if isinstance(value, str) else None
    except ValueError:
        return None


def _item(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "kind": "taught",
        "version": int(row["version"]),
        "title": row["title"],
        "body": row["body"],
        "staff_only": bool(row["staff_only"]),
        "removed": bool(row["removed"]),
        "updated_by": row["updated_by"],
        "updated_at": row["updated_at"].isoformat(),
        "source": row["source"],
    }


def _source(params: dict[str, Any]) -> str | None:
    value = params.get("source", "knowledge_page")
    return value if isinstance(value, str) and value in {"knowledge_page", "chat"} else None


def _save_version(cur: Any, tenant_id: str, row: dict[str, Any], reason: str) -> None:
    cur.execute(
        "INSERT INTO team_knowledge_versions "
        "(tenant_id, item_id, version, title, body, staff_only, removed, "
        "updated_by, updated_at, source, reason) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            tenant_id,
            row["id"],
            row["version"],
            row["title"],
            row["body"],
            row["staff_only"],
            row["removed"],
            row["updated_by"],
            row["updated_at"],
            row["source"],
            reason,
        ),
    )


def _write(
    cur: Any,
    tenant_id: str,
    actor: str,
    action: str,
    params: dict[str, Any],
    *,
    embedding: str | None = None,
) -> dict[str, Any]:
    reason = _text(params.get("reason"), 200)
    source = _source(params)
    if reason is None or source is None:
        return _result(422, detail="A valid reason and source are required.")
    if action in {"create", "update"}:
        title = _text(params.get("title"), 80)
        body = _text(params.get("body"), 3000)
        staff_only = params.get("staff_only")
        if title is None or body is None or type(staff_only) is not bool:
            return _result(422, detail="Valid title, body and audience are required.")
    if action == "create":
        cur.execute(
            "INSERT INTO team_knowledge_items "
            "(tenant_id, id, version, title, body, staff_only, removed, updated_by, source, "
            "embedding) "
            "VALUES (%s, %s, 1, %s, %s, %s, false, %s, %s, %s::vector) "
            f"RETURNING {_ITEM_COLUMNS}",  # noqa: S608 -- fixed column list
            (tenant_id, str(uuid.uuid4()), title, body, staff_only, actor, source, embedding),
        )
        saved = dict(cur.fetchone())
        _save_version(cur, tenant_id, saved, reason)
        return _result(201, item=_item(saved))

    entry_id = _id(params.get("id"))
    expected = _version(params.get("expected_version"))
    if entry_id is None or expected is None:
        return _result(422, detail="A valid id and expected version are required.")
    cur.execute(
        f"SELECT {_ITEM_COLUMNS} FROM team_knowledge_items "  # noqa: S608 -- fixed column list
        "WHERE tenant_id = %s AND id = %s FOR UPDATE",
        (tenant_id, entry_id),
    )
    current = cur.fetchone()
    if current is None:
        return _result(404, detail="Knowledge entry not found.")
    if int(current["version"]) != expected or expected == _MAX_VERSION:
        return _result(409, detail="Changed since reading.")
    if action == "update":
        if current["removed"]:
            return _result(409, detail="Restore this entry before editing it.")
        removed = False
        next_embedding = embedding
    elif action == "remove":
        if current["removed"]:
            return _result(409, detail="Entry is already removed.")
        title, body, staff_only, removed = (
            current["title"],
            current["body"],
            current["staff_only"],
            True,
        )
        next_embedding = None
    else:
        old_version = _version(params.get("version"))
        if old_version is None:
            return _result(422, detail="A valid historical version is required.")
        cur.execute(
            "SELECT title, body, staff_only, removed FROM team_knowledge_versions "
            "WHERE tenant_id = %s AND item_id = %s AND version = %s",
            (tenant_id, entry_id, old_version),
        )
        historic = cur.fetchone()
        if historic is None or historic["removed"]:
            return _result(404, detail="Restorable version not found.")
        title, body, staff_only, removed = (
            historic["title"],
            historic["body"],
            historic["staff_only"],
            False,
        )
        next_embedding = None
    cur.execute(
        "UPDATE team_knowledge_items SET version = version + 1, title = %s, body = %s, "
        "staff_only = %s, removed = %s, updated_by = %s, updated_at = NOW(), source = %s, "
        "embedding = %s::vector "
        "WHERE tenant_id = %s AND id = %s AND version = %s "
        f"RETURNING {_ITEM_COLUMNS}",  # noqa: S608 -- fixed column list
        (
            title,
            body,
            staff_only,
            removed,
            actor,
            source,
            next_embedding,
            tenant_id,
            entry_id,
            expected,
        ),
    )
    saved = cur.fetchone()
    if saved is None:
        return _result(409, detail="Changed since reading.")
    _save_version(cur, tenant_id, saved, reason)
    return _result(200, item=_item(saved))


def _read(cur: Any, tenant_id: str, action: str, params: dict[str, Any]) -> dict[str, Any]:
    if action == "list":
        q = params.get("q", "")
        cursor = params.get("cursor")
        limit = params.get("limit", 50)
        include_removed = params.get("include_removed", False)
        if (
            not isinstance(q, str)
            or len(q) > 200
            or type(limit) is not int
            or not 1 <= limit <= 100
            or type(include_removed) is not bool
            or (cursor is not None and _id(cursor) is None)
        ):
            return _result(422, detail="Invalid list parameters.")
        conditions = ["tenant_id = %s"]
        args: list[Any] = [tenant_id]
        if not include_removed:
            conditions.append("NOT removed")
        if q.strip():
            conditions.append("search_tsv @@ plainto_tsquery('english', %s)")
            args.append(q.strip())
        if cursor is not None:
            conditions.append("id > %s")
            args.append(_id(cursor))
        cur.execute(
            "SELECT id, version, title, body, staff_only, removed, updated_by, updated_at, source "
            "FROM team_knowledge_items WHERE " + " AND ".join(conditions) + " ORDER BY id LIMIT %s",  # noqa: S608 -- fixed clauses
            (*args, limit + 1),
        )
        rows = list(cur.fetchall())
        more = len(rows) > limit
        rows = rows[:limit]
        items = [
            {key: value for key, value in _item(row).items() if key != "body"}
            | {"excerpt": row["body"][:160]}
            for row in rows
        ]
        return _result(200, items=items, next_cursor=str(rows[-1]["id"]) if more else None)
    entry_id = _id(params.get("id"))
    if entry_id is None:
        return _result(422, detail="A valid id is required.")
    if action == "read":
        cur.execute(
            f"SELECT {_ITEM_COLUMNS} FROM team_knowledge_items "  # noqa: S608 -- fixed column list
            "WHERE tenant_id = %s AND id = %s",
            (tenant_id, entry_id),
        )
        row = cur.fetchone()
        return (
            _result(200, item=_item(row))
            if row
            else _result(404, detail="Knowledge entry not found.")
        )
    cur.execute(
        "SELECT version, title, body, staff_only, removed, updated_by, updated_at, source, reason "
        "FROM team_knowledge_versions WHERE tenant_id = %s AND item_id = %s "
        "ORDER BY version DESC",
        (tenant_id, entry_id),
    )
    versions = [
        {**dict(row), "updated_at": row["updated_at"].isoformat()} for row in cur.fetchall()
    ]
    return (
        _result(200, versions=versions)
        if versions
        else _result(404, detail="Knowledge entry not found.")
    )


def team_knowledge(
    *, tenant_id: str, actor: str, action: str, params: dict[str, Any]
) -> dict[str, Any]:
    """Serve an authorized editor's request with tenant-scoped durable history."""
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        return _result(403, detail="Unknown workspace.")
    if _text(actor, 200) is None:
        return _result(403, detail="An identified editor is required.")
    if (
        not isinstance(params, dict)
        or not isinstance(action, str)
        or action not in _WRITES | {"list", "read", "history"}
    ):
        return _result(400, detail="Unknown knowledge action.")
    if action in _WRITES:
        from robothor.engine.run_context import benchmark_write_refused

        if benchmark_write_refused(tenant_id, what="team_knowledge"):
            return _result(403, detail="Knowledge writes are unavailable.")
    embedding_lit: str | None = None
    if action in {"create", "update"}:
        title = _text(params.get("title"), 80)
        body = _text(params.get("body"), 3000)
        staff_only = params.get("staff_only")
        if (
            title is not None
            and body is not None
            and type(staff_only) is bool
            and not staff_only
            and _text(params.get("reason"), 200) is not None
            and _source(params) is not None
        ):
            embedding_lit = _embedding_literal(
                _embed_text(f"{title}\n\n{body}", warn_on_failure=True)
            )
    try:
        with tenant_scope(tenant_id), get_connection() as conn:
            cur = conn.cursor(cursor_factory=RealDictCursor)
            cur.execute("SELECT 1 FROM crm_tenants WHERE id = %s AND active = TRUE", (tenant_id,))
            if cur.fetchone() is None:
                return _result(403, detail="Unknown workspace.")
            if action in _WRITES:
                response = _write(
                    cur, tenant_id, actor.strip(), action, params, embedding=embedding_lit
                )
            else:
                return _read(cur, tenant_id, action, params)
    except psycopg2.Error:
        return _result(503, detail="Knowledge store is unavailable.")

    if action == "restore" and response.get("status") == 200:
        restored = (response.get("body") or {}).get("item")
        if isinstance(restored, dict) and not restored.get("staff_only"):
            restored_vec = _embedding_literal(
                _embed_text(f"{restored['title']}\n\n{restored['body']}", warn_on_failure=True)
            )
            if restored_vec is not None:
                try:
                    with tenant_scope(tenant_id), get_connection() as conn:
                        cur = conn.cursor()
                        cur.execute(
                            "UPDATE team_knowledge_items SET embedding = %s::vector "
                            "WHERE tenant_id = %s AND id = %s AND version = %s AND NOT removed",
                            (restored_vec, tenant_id, restored["id"], restored["version"]),
                        )
                except Exception as exc:  # noqa: BLE001 -- restore already committed; never 503
                    logger.warning(
                        "team knowledge restore embedding backfill skipped (%s)",
                        type(exc).__name__,
                    )
    return response


def _format_hit(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "version": int(row["version"]),
        "title": row["title"],
        "body": row["body"],
    }


def search_team_knowledge(*, tenant_id: str, query: str, limit: int = 3) -> list[dict[str, Any]]:
    """Bounded shared recall from current, nonremoved teaching using hybrid FTS + vector search."""
    if (
        not isinstance(tenant_id, str)
        or not tenant_id
        or not isinstance(query, str)
        or not query.strip()
    ):
        return []
    count = max(1, min(limit, 10)) if type(limit) is int else 3
    fetch_limit = max(count * 3, 10)
    query_vec = _embedding_literal(_embed_text(query[:500]))

    with tenant_scope(tenant_id), get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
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
