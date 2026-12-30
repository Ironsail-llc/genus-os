"""Keep the generated part of working context current without model calls.

Scheduled refreshes and edits serialize with note appends. A corrected or
forgotten fact refreshes an existing generated snapshot in the same
transaction. Authored notes stay separate from the generated snapshot.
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
_MAX_NOTES = 20
_NOTES_HEADER = "<!-- recent working notes -->"
_FACTS_HEADER = f"## Recent context (last {_FACT_WINDOW_DAYS}d, high-signal)"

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
    lines.append(_FACTS_HEADER)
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
    return rendered.replace(_NOTES_HEADER, "&lt;!-- recent working notes -->") + _GENERATED_END


_TIMED = re.compile(r"^\[\d\d:\d\d\] ")
_LEGACY_FACT = re.compile(r"^- \([^)]+\) .+")
_EMPTY_FACTS = "- (no recent high-importance facts)"


def _split_context(content: str, intents: list[dict[str, Any]]) -> tuple[str, str]:
    """Return a suffix safe to keep and any ambiguous text to retain off prompt."""
    if not content:
        return "", ""
    if _GENERATED_END in content:
        # Works even after older append_to_block versions dropped the header.
        return content.partition(_GENERATED_END)[2], ""
    if content.startswith(_GENERATED_END.lstrip()):
        return content.removeprefix(_GENERATED_END.lstrip()), ""
    # A new hook can append to an old block before the first scheduled pass.
    # Separate that stream before examining the unknown legacy boundary.
    base, marker, recent = content.partition("\n" + _NOTES_HEADER + "\n")
    if marker:
        safe, pending = _split_legacy(base, intents)
        return safe + marker + recent, pending
    return _split_legacy(content, intents)


def _split_legacy(content: str, intents: list[dict[str, Any]]) -> tuple[str, str]:
    # Before the delimiter, the renderer wrote tasks, then facts and sometimes
    # intents. A DAL line trim may have removed part or all of the task list.
    _, heading, tail = ("\n" + content).partition("\n" + _FACTS_HEADER + "\n")
    if not heading:
        if content.startswith(_GENERATED_PREFIX):
            return "", content
        # A long run of older tool appends could even trim the facts heading.
        # Keep uncertain text off prompt but recoverable from the same ledger.
        first_tool = re.search(r"\n\[\d\d:\d\d\] ", content)
        if _LEGACY_FACT.match(content) and first_tool:
            return content[first_tool.start() :], content[: first_tool.start()]
        # Freeform writes have no generated section. Wrap the original bytes
        # on this pass rather than opting this block out of future refreshes.
        return "\n" + content, ""

    # Old multiline facts could contain bullets of their own. A bullet
    # before another generated fact cannot safely become a permanent note.
    lines = tail.split("\n")
    last_fact = -1
    ambiguous = []
    for i, line in enumerate(lines):
        if line == _EMPTY_FACTS or _LEGACY_FACT.match(line):
            ambiguous.extend(lines[last_fact + 1 : i])
            last_fact = i
    lines = lines[last_fact + 1 :]

    # A trailing timestamp is a DAL entry, even after a changed intent list.
    notes: list[str] = []
    while lines and _TIMED.match(lines[-1]):
        notes.append(lines.pop())
    if lines[:2] == ["", "## Standing intents"]:
        # Legacy intent bullets and hook bullets share the same format.
        # Never turn a removed intent into a standing note.
        if lines[2:] != [f"- {intent['title']}" for intent in intents]:
            ambiguous.extend(lines[2:])
    elif all(line.startswith("- ") for line in lines):
        notes.extend(reversed(lines))
    else:
        ambiguous.extend(lines)
    return "".join("\n" + line for line in reversed(notes)), "\n".join(ambiguous)


def _with_recent_notes(content: str, note: str, max_entries: int) -> str:
    """Bound the hook and tool stream without pruning handwritten lists."""
    prefix, marker, appended = ("\n" + content).rpartition("\n" + _NOTES_HEADER + "\n")
    base = prefix[1:] if marker else content
    prior = appended.splitlines() if marker else []
    # A compaction can read the same tagged messages more than once.
    seen = set(base.splitlines()) | set(prior)
    for line in note.splitlines():
        if line and line not in seen:
            prior.append(line)
            seen.add(line)
    if not prior:
        return content
    latest = prior[-max(1, min(max_entries, _MAX_NOTES)) :]
    return (base + "\n" if base else "") + _NOTES_HEADER + "\n" + "\n".join(latest)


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


def _archive_notes(cur: Any, tenant_id: str, reason: str, notes: str) -> None:
    """Keep uncertain notes in the existing restore ledger, never in logs."""
    cur.execute(
        """
        INSERT INTO memory_block_prune_log
            (tenant_id, block_id, block_name, block_type, content_chars, write_count,
             reason, content_snapshot)
        SELECT tenant_id, id, block_name, block_type, %s, write_count, %s, %s
        FROM agent_memory_blocks WHERE tenant_id = %s AND block_name = %s
        """,
        (len(notes), reason, notes, tenant_id, _BLOCK),
    )
    logger.warning("Working context notes saved for review: %s (%d chars)", reason, len(notes))


def _refresh(cur: Any, tenant_id: str, *, existing_only: bool) -> dict[str, Any]:
    """Build and write one snapshot while holding the same tenant lock."""
    block = _locked_block(cur, tenant_id)
    if block and block.get("pruned_at") is not None:
        return {"tasks": 0, "facts": 0, "intents": 0, "refreshed": False, "withheld": True}
    if existing_only and block is None:
        return {"tasks": 0, "facts": 0, "intents": 0, "refreshed": False}
    tasks = _open_tasks(cur, tenant_id)
    facts = _recent_facts(cur, tenant_id)
    intents = _active_intents(cur, tenant_id)
    suffix, ambiguous = _split_context((block["content"] or "") if block else "", intents)
    if ambiguous:
        _archive_notes(cur, tenant_id, "ambiguous_context_notes", ambiguous)
    generated = _render(tasks, facts, intents)
    content = generated + suffix
    withheld = False
    mode = budget_mode()
    if mode != "off":
        limit = block["max_chars"] if block else None
        verdict = check_budget(content, max_chars=limit)
        if verdict.over:
            logger.warning("working_context over budget: %s", verdict.reason)
            if mode == "enforce":
                # A fitting snapshot must not get stuck behind the same
                # oversized suffix forever. Retain displaced notes for review.
                notes = suffix.removeprefix("\n")
                withheld = check_budget(generated, max_chars=limit).over
                if withheld and not check_budget(notes, max_chars=limit).over:
                    content = notes
                else:
                    if notes:
                        _archive_notes(cur, tenant_id, "context_notes_over_budget", notes)
                    content = "" if withheld else generated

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


def append_remembered_context(
    note: str, tenant_id: str = DEFAULT_TENANT, *, max_entries: int = _MAX_NOTES
) -> bool:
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
            content = _with_recent_notes(old_content, note, max_entries)
            if content == old_content:
                return True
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
