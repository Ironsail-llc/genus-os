"""Keep the generated part of working context current without model calls.

Scheduled refreshes and edits serialize with note appends. A corrected or
forgotten fact refreshes an existing generated snapshot in the same
transaction. A manual block stays under the author's control.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg2.errors
from psycopg2.extras import RealDictCursor

from robothor.constants import DEFAULT_TENANT
from robothor.db.connection import get_connection
from robothor.engine.run_context import benchmark_write_refused
from robothor.memory.block_budget import budget_mode, check_budget

logger = logging.getLogger(__name__)

_BLOCK = "working_context"
_GENERATED_PREFIX = "# Working context — refreshed "
_GENERATED_END = "\n<!-- end generated working context -->"
_OPEN_STATUSES = ("TODO", "IN_PROGRESS", "REVIEW")
_MAX_TASKS = 12
_MAX_FACTS = 8
_FACT_WINDOW_DAYS = 3
_MAX_INTENTS = 5

# Scheduler run-artifact titles (runner.py mints one crm_task per run) — never
# operational signal, always noise. Excluded from the live snapshot.
_ARTIFACT_SUFFIXES = ("cron run", "workflow run", "sub_agent run", "hook run", "manual run")


def _open_tasks(cur: Any, tenant_id: str) -> list[dict[str, Any]]:
    artifact_clause = " ".join(f"AND title NOT LIKE '%%: {s}'" for s in _ARTIFACT_SUFFIXES)
    cur.execute(
        f"""
        SELECT title, status, COALESCE(next_action, '') AS next_action, updated_at
        FROM crm_tasks
        WHERE tenant_id = %s AND status = ANY(%s) AND deleted_at IS NULL
          {artifact_clause}
        ORDER BY updated_at DESC NULLS LAST
        LIMIT %s
        """,
        (tenant_id, list(_OPEN_STATUSES), _MAX_TASKS),
    )
    return [dict(r) for r in cur.fetchall()]


def _recent_facts(cur: Any, tenant_id: str) -> list[dict[str, Any]]:
    cutoff = datetime.now(UTC) - timedelta(days=_FACT_WINDOW_DAYS)
    cur.execute(
        """
        SELECT fact_text, category
        FROM memory_facts
        WHERE tenant_id = %s AND is_active AND superseded_by IS NULL
          AND (valid_from IS NULL OR valid_from <= now())
          AND (valid_to IS NULL OR valid_to > now())
          AND created_at >= %s
          AND scope_kind = 'shared'  -- derived for every reader: shared facts only (memory/visibility.py)
          AND scope_id IS NULL
          AND importance_score >= 0.6
          AND COALESCE(source_channel, '') <> 'camera'
          AND fact_text NOT ILIKE '%%camera%%'
          AND fact_text NOT ILIKE '%%in the image%%'
        ORDER BY importance_score DESC, created_at DESC
        LIMIT %s
        """,
        (tenant_id, cutoff, _MAX_FACTS),
    )
    return [dict(r) for r in cur.fetchall()]


def _active_intents(cur: Any, tenant_id: str) -> list[dict[str, Any]]:
    cur.execute("SAVEPOINT working_context_intents")
    try:
        cur.execute(
            """
            SELECT title FROM memory_intents
            WHERE tenant_id = %s AND status = 'active'
            ORDER BY priority ASC, last_advanced_at ASC NULLS FIRST
            LIMIT %s
            """,
            (tenant_id, _MAX_INTENTS),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.execute("RELEASE SAVEPOINT working_context_intents")
        return rows
    except psycopg2.errors.UndefinedTable:
        cur.execute("ROLLBACK TO SAVEPOINT working_context_intents")
        cur.execute("RELEASE SAVEPOINT working_context_intents")
        return []


def _render(
    tasks: list[dict[str, Any]], facts: list[dict[str, Any]], intents: list[dict[str, Any]]
) -> str:
    ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"# Working context — refreshed {ts}", ""]

    lines.append(f"## Open tasks ({len(tasks)})")
    if tasks:
        for t in tasks:
            na = f" → {t['next_action']}" if t.get("next_action") else ""
            lines.append(f"- [{t['status']}] {t['title']}{na}")
    else:
        lines.append("- (none open)")

    lines.append("")
    lines.append(f"## Recent context (last {_FACT_WINDOW_DAYS}d, high-signal)")
    if facts:
        lines.extend(f"- ({f['category']}) {f['fact_text']}" for f in facts)
    else:
        lines.append("- (no recent high-importance facts)")

    if intents:
        lines.append("")
        lines.append("## Standing intents")
        lines.extend(f"- {i['title']}" for i in intents)

    # A copied boundary in a title or fact belongs to that generated line.
    rendered = "\n".join(lines).replace(
        _GENERATED_END, "\n&lt;!-- end generated working context -->"
    )
    return rendered + _GENERATED_END


def _legacy_generated_only(content: str, *, intents: list[dict[str, Any]] | None = None) -> bool:
    """Recognize an old generated snapshot only when no note suffix is ambiguous."""
    lines = content.splitlines()
    if len(lines) < 6 or not lines[0].startswith(_GENERATED_PREFIX) or lines[1] != "":
        return False
    match = re.fullmatch(r"## Open tasks \((\d+)\)", lines[2])
    if match is None:
        return False
    task_count = int(match[1])
    cursor = 3
    if task_count:
        task_lines = lines[cursor : cursor + task_count]
        if len(task_lines) != task_count or any(
            re.match(r"^- \[(?:TODO|IN_PROGRESS|REVIEW)\] .+", line) is None for line in task_lines
        ):
            return False
        cursor += task_count
    elif cursor < len(lines) and lines[cursor] == "- (none open)":
        cursor += 1
    else:
        return False
    if lines[cursor : cursor + 2] != [
        "",
        f"## Recent context (last {_FACT_WINDOW_DAYS}d, high-signal)",
    ]:
        return False
    context_lines = lines[cursor + 2 :]
    # Older refreshes could end with live standing intents. An arbitrary
    # bulleted suffix is indistinguishable from an appended note.
    if intents:
        tail = ["", "## Standing intents", *(f"- {i['title']}" for i in intents)]
        if context_lines[-len(tail) :] == tail:
            context_lines = context_lines[: -len(tail)]
    if context_lines == ["- (no recent high-importance facts)"]:
        return True
    return bool(context_lines) and all(
        re.match(r"^- \([^)]+\) .+", line) is not None for line in context_lines
    )


def _locked_block(cur: Any, tenant_id: str) -> dict[str, Any] | None:
    """Coordinate creation and updates even when the block is absent."""
    cur.execute(
        "SELECT pg_advisory_xact_lock(hashtext('working_context'), hashtext(%s))",
        (tenant_id,),
    )
    cur.execute(
        "SELECT content, max_chars, pruned_at FROM agent_memory_blocks "
        "WHERE tenant_id = %s AND block_name = %s FOR UPDATE",
        (tenant_id, _BLOCK),
    )
    block: dict[str, Any] | None = cur.fetchone()
    return block


def _insert_if_missing(cur: Any, tenant_id: str, content: str) -> bool:
    # A direct manual writer does not take the generated block's advisory lock.
    cur.execute(
        "INSERT INTO agent_memory_blocks "
        "(tenant_id, block_name, content, last_written_at, write_count) "
        "VALUES (%s, %s, %s, NOW(), 1) ON CONFLICT (tenant_id, block_name) DO NOTHING "
        "RETURNING id",
        (tenant_id, _BLOCK, content),
    )
    return cur.fetchone() is not None


def _withhold(cur: Any, tenant_id: str, reason: str) -> None:
    """Retain the original block and record the decision without copying its text."""
    cur.execute(
        """
        WITH held AS (
            UPDATE agent_memory_blocks SET pruned_at = NOW()
            WHERE tenant_id = %s AND block_name = %s AND pruned_at IS NULL
            RETURNING tenant_id, id, block_name, block_type, length(content) AS chars, write_count
        )
        INSERT INTO memory_block_prune_log
            (tenant_id, block_id, block_name, block_type, content_chars, write_count, reason)
        SELECT tenant_id, id, block_name, block_type, chars, write_count, %s FROM held
        """,
        (tenant_id, _BLOCK, reason),
    )


def _refresh(cur: Any, tenant_id: str, *, existing_only: bool) -> dict[str, Any]:
    """Build and write one snapshot while holding the same tenant lock."""
    block = _locked_block(cur, tenant_id)
    if block and block.get("pruned_at") is not None:
        return {"tasks": 0, "facts": 0, "intents": 0, "refreshed": False, "withheld": True}
    if existing_only and block is None:
        return {"tasks": 0, "facts": 0, "intents": 0, "refreshed": False}
    old_content = block["content"] if block else ""
    if old_content and not old_content.startswith(_GENERATED_PREFIX):
        return {"tasks": 0, "facts": 0, "intents": 0, "refreshed": False}
    tasks = _open_tasks(cur, tenant_id)
    facts = _recent_facts(cur, tenant_id)
    intents = _active_intents(cur, tenant_id)
    suffix = ""
    if old_content:
        if old_content.count(_GENERATED_END) == 1:
            suffix = old_content.split(_GENERATED_END, 1)[1]
        elif not _legacy_generated_only(old_content, intents=intents):
            # A background refresh alone must not retire a mixed staff block.
            # A fact change must prevent delivery of its stale snapshot.
            if not existing_only:
                return {"tasks": 0, "facts": 0, "intents": 0, "refreshed": False}
            _withhold(cur, tenant_id, "ambiguous_context_after_fact_change")
            logger.warning("Ambiguous legacy working context withheld")
            return {"tasks": 0, "facts": 0, "intents": 0, "refreshed": False, "withheld": True}

    content = _render(tasks, facts, intents) + suffix
    withheld = False
    mode = budget_mode()
    if mode != "off":
        verdict = check_budget(content, max_chars=block["max_chars"] if block else None)
        if verdict.over:
            logger.warning("working_context over budget: %s", verdict.reason)
            if mode == "enforce":
                if not existing_only:
                    raise ValueError("working_context refresh exceeds its block budget")
                if suffix:
                    _withhold(cur, tenant_id, "context_over_budget_after_fact_change")
                    return {
                        "tasks": len(tasks),
                        "facts": len(facts),
                        "intents": len(intents),
                        "refreshed": False,
                        "withheld": True,
                    }
                content = ""
                withheld = True

    if block:
        cur.execute(
            "UPDATE agent_memory_blocks SET content = %s, last_written_at = NOW(), "
            "write_count = write_count + 1 "
            "WHERE tenant_id = %s AND block_name = %s AND pruned_at IS NULL",
            (content, tenant_id, _BLOCK),
        )
    elif not existing_only and not _insert_if_missing(cur, tenant_id, content):
        return {
            "tasks": len(tasks),
            "facts": len(facts),
            "intents": len(intents),
            "refreshed": False,
            "withheld": False,
        }
    return {
        "tasks": len(tasks),
        "facts": len(facts),
        "intents": len(intents),
        "refreshed": True,
        "withheld": withheld,
    }


def refresh_after_fact_change(conn: Any, tenant_id: str) -> dict[str, Any]:
    """Refresh existing generated context inside the fact-change transaction."""
    if benchmark_write_refused(tenant_id, what="write_block"):
        raise PermissionError("working_context write is unavailable in this run")
    cur = conn.cursor(cursor_factory=RealDictCursor)
    return _refresh(cur, tenant_id, existing_only=True)


def refresh_working_context(tenant_id: str = "") -> dict[str, Any]:
    """Rebuild generated context from live state in one locked transaction."""
    tid = tenant_id or DEFAULT_TENANT
    if benchmark_write_refused(tid, what="write_block"):
        raise PermissionError("working_context write is unavailable in this run")
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        stats = _refresh(cur, tid, existing_only=False)
    logger.info("refresh_working_context: %s", stats)
    return stats


def append_remembered_context(note: str, tenant_id: str = DEFAULT_TENANT) -> bool:
    """Append a compression note after any concurrent generated refresh settles."""
    if benchmark_write_refused(tenant_id, what="write_block"):
        return False
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        mode = budget_mode()
        # At most one reread. A manual block created after an empty read can
        # have its own text, budget or pruning decision. Respect all three.
        for _ in range(2):
            block = _locked_block(cur, tenant_id)
            if block and block["pruned_at"] is not None:
                return False
            old_content = (block["content"] or "") if block else ""
            content = f"{old_content}\n{note}" if old_content else note
            if mode != "off":
                verdict = check_budget(content, max_chars=block["max_chars"] if block else None)
                if verdict.over:
                    logger.warning("working_context append over budget: %s", verdict.reason)
                    if mode == "enforce":
                        return False
            if block:
                cur.execute(
                    "UPDATE agent_memory_blocks SET content = %s, last_written_at = NOW(), "
                    "write_count = write_count + 1 WHERE tenant_id = %s AND block_name = %s "
                    "AND pruned_at IS NULL",
                    (content, tenant_id, _BLOCK),
                )
                return True
            if _insert_if_missing(cur, tenant_id, content):
                return True
    return False
