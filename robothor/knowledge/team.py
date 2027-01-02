"""Versioned, tenant-owned staff teaching with no personal-memory fallback."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Literal

import psycopg2
from psycopg2.extras import RealDictCursor

from robothor.db.connection import get_connection, tenant_scope
from robothor.llm import ollama as llm_client

logger = logging.getLogger(__name__)

_MAX_VERSION = 2**53 - 1
_ITEM_COLUMNS = "id, version, title, body, staff_only, removed, updated_by, updated_at, source"
_WRITES = frozenset({"create", "update", "remove", "restore"})
_EMBED_TIMEOUT_S = 5.0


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
        or action not in _WRITES | {"list", "read", "history", "preview"}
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
            elif action != "preview":
                return _read(cur, tenant_id, action, params)
    except psycopg2.Error:
        return _result(503, detail="Knowledge store is unavailable.")

    # Search only after returning the connection used for the active-workspace check.
    if action == "preview":
        try:
            return preview_search(tenant_id=tenant_id, params=params)
        except psycopg2.Error:
            return _result(503, detail="Knowledge search is unavailable.")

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


def search_team_knowledge(
    *,
    tenant_id: str,
    query: str,
    limit: int = 3,
    purpose: Literal["guidance", "references"] = "references",
) -> list[dict[str, Any]]:
    """Look up direct staff guidance or search explicitly for related references."""
    from robothor.knowledge.team_search import direct_match, related_articles

    if (
        not isinstance(tenant_id, str)
        or not tenant_id
        or not isinstance(query, str)
        or not query.strip()
    ):
        return []
    count = max(1, min(limit, 10)) if type(limit) is int else 3
    query = query.strip()
    # Ordinary recall has already spent its inference budget. A standalone
    # document search embeds the query once, outside the database transaction.
    query_vec = None
    if purpose == "references":
        query_vec = _embedding_literal(_embed_text(llm_client.format_embedding_query(query[:500])))
    with tenant_scope(tenant_id), get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        if purpose == "guidance":
            return direct_match(cur, tenant_id, query)
        return related_articles(cur, tenant_id, query, count, query_vec)


def format_search_result(item: dict[str, Any], *, related: bool) -> str:
    """Use the same complete article text for delivery and preview budgeting."""
    label = (
        "Related staff reference (check that it answers the question)"
        if related
        else "Current staff guidance"
    )
    return f"{label} — {item['title']} (v{item['version']})\n{item['body']}"


def saved_article_versions(saved: list[dict[str, Any]]) -> dict[str, tuple[int, str]] | None:
    """Reject incomplete or contradictory saved article evidence."""
    articles: dict[str, tuple[int, str]] = {}
    for row in saved:
        article = _id(row.get("knowledge_id"))
        version = _version(row.get("version"))
        text = row.get("fact")
        if (
            not article
            or article != row.get("knowledge_id")
            or not version
            or not isinstance(text, str)
            or not text
        ):
            return None
        if articles.setdefault(article, (version, text)) != (version, text):
            return None
    return articles


def current_articles_match(
    cur: Any,
    tenant_id: str,
    articles: dict[str, tuple[int, str]],
    questions: dict[str, set[str | None]] | None = None,
) -> bool:
    """Compare saved wording and recheck a literal choice when titles collide."""

    def same_article(row: dict[str, Any], saved: tuple[int, str]) -> bool:
        version, text = saved
        return version == row["version"] and text in (
            format_search_result(row, related=False),
            format_search_result(row, related=True),
        )

    cur.execute(
        """
        SELECT k.id::text AS id, k.title, k.body, k.version,
               EXISTS (
                   SELECT 1 FROM team_knowledge_items other
                    WHERE other.tenant_id = k.tenant_id AND other.id <> k.id
                      AND NOT other.staff_only AND NOT other.removed
                      AND lower(regexp_replace(other.title, '[[:space:]]+', ' ', 'g'))
                        = lower(regexp_replace(k.title, '[[:space:]]+', ' ', 'g'))
               ) AS repeated
          FROM team_knowledge_items k JOIN crm_tenants t ON t.id = k.tenant_id AND t.active
         WHERE k.tenant_id = %s AND k.id = ANY(%s::uuid[]) AND NOT k.staff_only AND NOT k.removed
        """,
        (tenant_id, sorted(articles)),
    )
    rows = cur.fetchall()
    if set(articles) != {row["id"] for row in rows} or any(
        not same_article(row, articles[row["id"]]) for row in rows
    ):
        return False
    if not any(row.get("repeated") for row in rows):
        return True

    from robothor.knowledge.team_search import direct_match

    for row in rows:
        if not row.get("repeated"):
            continue
        article_id = row["id"]
        for query in (questions or {}).get(article_id, {None}):
            if not query or not query.strip():
                return False
            # Whitespace and case variants of the title are a peer choice,
            # even when the provider's literal lookup favors one spelling.
            normalized = " ".join(query.lower().split())
            if normalized == " ".join(row["title"].lower().split()):
                return False
            matches = direct_match(cur, tenant_id, query)
            if len(matches) != 1 or matches[0]["id"] != article_id:
                return False
            if not same_article(matches[0], articles[article_id]):
                return False
    return True


def preview_search(*, tenant_id: str, params: dict[str, Any]) -> dict[str, Any]:
    """Describe saved shared results without returning document text or IDs."""
    query = _text(params.get("query"), 200)
    if query is None or set(params) != {"query"}:
        return _result(422, detail="Enter search terms of up to 200 characters.")
    from robothor.memory.recall import recall_context_chars

    budget = recall_context_chars()
    direct = search_team_knowledge(tenant_id=tenant_id, query=query, limit=1, purpose="guidance")
    if direct:
        item = direct[0]
        return _result(
            200,
            match={
                "title": item["title"],
                "version": item["version"],
                "fits": len(format_search_result(item, related=False)) <= budget,
            },
            suggestions=[],
            related_only=False,
        )
    related = search_team_knowledge(tenant_id=tenant_id, query=query, limit=3, purpose="references")
    suggestions = []
    for item in related:
        size = len(format_search_result(item, related=True))
        fits = size <= budget
        suggestions.append({"title": item["title"], "version": item["version"], "fits": fits})
        if fits:
            budget -= size
    return _result(200, match=None, suggestions=suggestions, related_only=bool(suggestions))
