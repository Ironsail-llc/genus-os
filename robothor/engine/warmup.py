"""
Session Warmth — pre-loads context so agents start warm, not cold.

Builds a preamble string from:
1. Session history (last run status, duration, errors)
2. Memory blocks (operational_findings, contacts_summary, etc.)
3. Context files (status files agents would otherwise waste tool calls reading)
4. Peer agent status (what related agents did recently)

Every section wrapped in try/except — never crashes, silently degrades.
"""

from __future__ import annotations

import contextvars
import logging
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from robothor.constants import DEFAULT_TENANT

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from robothor.engine.models import AgentConfig
    from robothor.engine.private_recall import PrivateReader
    from robothor.identity import EnrichedIdentity, IdentityContext
    from robothor.identity.scope import DataScope

logger = logging.getLogger(__name__)

MAX_WARMTH_CHARS = 4000
MAX_BLOCK_CHARS = 800
MAX_FILE_CHARS = 600

# ── Unread alert digest ───────────────────────────────────────────
# ``robothor/engine/alerts.py`` pages Telegram only for level='critical';
# 'warning'/'info' become ``alert_digest`` rows in ``crm_agent_notifications``
# addressed to the operator-facing agent. Nothing used to read that table, so
# every warning-level alert the platform ever raised went to a write-only
# surface. These constants bound the reader below.

#: Agent the engine addresses operator-facing notifications to. Must match
#: ``alerts.py::_write_notification``'s ``to_agent`` and the digest is only
#: surfaced to this agent — workers do not get the operator's inbox.
OPERATOR_INBOX_AGENT_ID = "main"

#: Notification types written by the alert router (see ``alerts.py``).
#: ``alert_fallback`` is a *critical* page that failed to deliver, so it is
#: surfaced alongside the digest rather than lost.
ALERT_DIGEST_TYPES: tuple[str, ...] = ("alert_digest", "alert_fallback")

ALERT_SECTION_HEADER = "--- UNREAD ALERTS"
MAX_ALERT_ROWS = 8
MAX_ALERT_SECTION_CHARS = 900
MAX_ALERT_SUBJECT_CHARS = 120

# ── Warmup kind (cron | interactive) ──────────────────────────────
# Runner sets this around the warmup call so hooks can discriminate
# between scheduled heartbeat runs and interactive chat turns. ContextVars
# do not auto-propagate to executors, so runner sets it *inside* the
# executor closure via `set_warmup_kind`.

_CURRENT_WARMUP_KIND: ContextVar[str | None] = ContextVar("robothor_warmup_kind", default=None)


@contextmanager
def set_warmup_kind(kind: str | None) -> Iterator[None]:
    token = _CURRENT_WARMUP_KIND.set(kind)
    try:
        yield
    finally:
        _CURRENT_WARMUP_KIND.reset(token)


def current_warmup_kind() -> str | None:
    return _CURRENT_WARMUP_KIND.get()


# ── Warmup tenant ─────────────────────────────────────────────────
# Context hooks take no arguments, so the preamble builders publish whose run
# this is here. Hooks read it instead of the process environment: one engine
# per tenant shares the database, and a run can be scoped to another tenant.

_CURRENT_WARMUP_TENANT: ContextVar[str | None] = ContextVar("robothor_warmup_tenant", default=None)


@contextmanager
def set_warmup_tenant(tenant_id: str | None) -> Iterator[None]:
    token = _CURRENT_WARMUP_TENANT.set(tenant_id or None)
    try:
        yield
    finally:
        _CURRENT_WARMUP_TENANT.reset(token)


def current_warmup_tenant() -> str:
    """The tenant of the run being warmed up: the warmup's, the scope's, or the default."""
    from robothor import constants
    from robothor.db.connection import current_tenant_scope

    return _CURRENT_WARMUP_TENANT.get() or current_tenant_scope() or constants.DEFAULT_TENANT


# ── Dynamic context hooks ─────────────────────────────────────────
# Callables that return optional context strings. Called during warmup
# preamble construction. Each hook has a 100ms timeout.

_CONTEXT_HOOKS: list[Callable[[], str | None]] = []
_AGENT_CONTEXT_HOOKS: list[Callable[[AgentConfig], str | None]] = []


def register_context_hook(fn: Callable[[], str | None]) -> None:
    """Register a dynamic context hook for warmup preambles."""
    _CONTEXT_HOOKS.append(fn)


def register_agent_context_hook(fn: Callable[[AgentConfig], str | None]) -> None:
    """Register an agent-aware context hook (receives AgentConfig)."""
    _AGENT_CONTEXT_HOOKS.append(fn)


def _run_context_hooks(tenant_id: str | None = None) -> str:
    """Run all context hooks, collecting results within 100ms timeout each."""
    with set_warmup_tenant(tenant_id or _CURRENT_WARMUP_TENANT.get()):
        return _collect_context_hooks()


def _collect_context_hooks() -> str:
    import time

    results: list[str] = []
    for hook in _CONTEXT_HOOKS:
        try:
            start = time.monotonic()
            result = hook()
            elapsed = time.monotonic() - start
            if elapsed > 0.1:
                logger.debug("Context hook %s took %.0fms (>100ms)", hook.__name__, elapsed * 1000)
            if result:
                results.append(result)
        except Exception as e:
            logger.debug("Context hook %s failed: %s", hook.__name__, e)

    if not results:
        return ""
    return "--- SITUATIONAL CONTEXT ---\n" + "\n".join(results)


def sender_name_for(trigger_detail: str | None, operator_name: str | None) -> str:
    """The name an interactive warm-up addresses.

    The sender in the trigger detail (``chat:123|sender:Name``), else the
    operator's configured name for the primary chat, else nothing.
    """
    if trigger_detail and "|sender:" in trigger_detail:
        return trigger_detail.split("|sender:", 1)[1]
    return operator_name or ""


def wants_cron_warmup(config: AgentConfig) -> bool:
    """Whether a scheduled run of this agent should build a warmth preamble.

    Declared warmup content is the historical answer: memory blocks, context
    files or peer agents named in the manifest. Live engine state is the new
    one, and it has to be a *reason to warm* rather than a passenger — a
    heartbeat agent that declares no ``warmup:`` block built no preamble at
    all, so targeting the host-state section at heartbeat-class agents bought
    exactly nothing and both docs describing it were wrong.

    Lives here rather than inline in ``runner.execute`` so the condition is
    reachable by a test. It was inlined, and nothing could reach it.
    """
    from robothor.engine.host_state import wants_host_state

    return bool(
        config.warmup_memory_blocks
        or config.warmup_context_files
        or config.warmup_peer_agents
        or wants_host_state(config.id, config)
    )


def build_warmth_preamble(
    config: AgentConfig,
    workspace: Path,
    tenant_id: str = DEFAULT_TENANT,
    *,
    accessible_tenant_ids: tuple[str, ...] | None = None,
) -> tuple[str, dict[str, float]]:
    """Build a warmth preamble string for an agent run.

    Returns (preamble, section_timings) where preamble is up to
    MAX_WARMTH_CHARS of pre-loaded context (empty string if none) and
    section_timings is a dict mapping section name -> elapsed seconds.
    The caller can record per-section warmup_phase steps using this data.

    ``accessible_tenant_ids`` is the run's ``AgentRun.accessible_tenant_ids``;
    the ORGANISATION section names only the child tenants it holds.
    """
    sections: list[str] = []
    total_start = time.monotonic()
    # Section timings for stall diagnosis — heartbeat runs have been timing
    # out before the first LLM call, and warmup is the biggest blocking
    # slab in init. Log anything > 500ms per section, and total > 5s.
    _section_timings: dict[str, float] = {}

    def _run_section(name: str, fn: Callable[[], str | None]) -> None:
        start = time.monotonic()
        try:
            result = fn()
        except Exception as e:
            logger.debug("Warmup %s failed for %s: %s", name, config.id, e)
            result = None
        elapsed = time.monotonic() - start
        _section_timings[name] = elapsed
        if elapsed > 0.5:
            logger.info("warmup %s: section=%s ms=%d", config.id, name, int(elapsed * 1000))
        if result:
            sections.append(result)

    # Unread alert digest first: it is the only section carrying alerts that
    # deliberately did not page, and it must survive MAX_WARMTH_CHARS.
    _surfaced_alert_ids: list[str] = []

    def _unread_alerts() -> str | None:
        if config.id != OPERATOR_INBOX_AGENT_ID:
            return None
        # Never inject UNREAD ALERTS into interactive chat turns — alerts stay
        # viewable on demand via tools/dashboard/health without derailing chat.
        if current_warmup_kind() == "interactive":
            return None
        text, ids = _build_unread_alerts_section(tenant_id)
        _surfaced_alert_ids.extend(ids)
        return text or None

    def _unread_messages() -> str | None:
        if config.tools_allowed and "receive_agent_messages" not in config.tools_allowed:
            return None
        if "receive_agent_messages" in (config.tools_denied or ()):
            return None
        return _build_unread_messages_section(config.id, tenant_id) or None

    _run_section("unread_alerts", _unread_alerts)
    _run_section("unread_messages", _unread_messages)
    _run_section("organisation", lambda: _organisation_section(tenant_id, accessible_tenant_ids))
    _run_section("history", lambda: _build_history_section(config.id, tenant_id))
    _run_section(
        "memory_blocks",
        lambda: _build_memory_blocks_section(config.warmup_memory_blocks, tenant_id=tenant_id),
    )
    _run_section(
        "context_files",
        lambda: _build_context_files_section(
            config.warmup_context_files, workspace, snapshot=config.knowledge_snapshot
        ),
    )
    _run_section("peers", lambda: _build_peer_section(config.warmup_peer_agents, tenant_id))
    _run_section("context_hooks", lambda: _run_context_hooks(tenant_id))

    def _breadcrumbs() -> str | None:
        from robothor.memory.breadcrumbs import (
            format_breadcrumbs_for_warmup,
            load_recent_breadcrumbs,
        )

        breadcrumbs = load_recent_breadcrumbs(config.id, limit=5, tenant_id=tenant_id)
        return format_breadcrumbs_for_warmup(breadcrumbs)

    _run_section("breadcrumbs", _breadcrumbs)

    def _preferences() -> str | None:
        from robothor.memory.preferences import get_stale_preferences

        stale = get_stale_preferences(tenant_id=tenant_id)
        if not stale:
            return None
        lines = ["# Preferences flagged as possibly stale (verify with operator)"]
        lines.extend(f"- {p.get('preference', '?')}" for p in stale[:5])
        return "\n".join(lines)

    _run_section("preferences", _preferences)
    _run_section("agent_hooks", lambda: _run_agent_context_hooks(config, tenant_id))

    def _agent_goal() -> str | None:
        # Late import: session_goal + goals import robothor.crm.dal which
        # transitively touches DB drivers. Keep warmup lightweight when unused.
        from robothor.engine.session_goal import build_agent_goal_context

        ctx = build_agent_goal_context(
            tenant_id=tenant_id,
            agent_id=config.id,
            manifest_path=getattr(config, "manifest_path", None),
        )
        return ctx or None

    _run_section("agent_goal", _agent_goal)

    def _goal_recall() -> str | None:
        # R2: cron/scheduled runs otherwise start with no query-relevant recall
        # (only interactive warmup extracts entities). Seed entity recall from
        # the agent's goal so a heartbeat run recalls facts about its objective's
        # entities instead of re-deriving them. Reuses the interactive helper.
        from robothor.engine.feature_flags import cron_warmup_recall_enabled

        if not cron_warmup_recall_enabled():
            return None
        from robothor.engine.session_goal import build_agent_goal_context

        goal_text = build_agent_goal_context(
            tenant_id=tenant_id,
            agent_id=config.id,
            manifest_path=getattr(config, "manifest_path", None),
        )
        if not goal_text:
            return None
        return _build_entity_context(goal_text, tenant_id=tenant_id) or None

    _run_section("goal_recall", _goal_recall)

    def _active_intents() -> str | None:
        # Prospective/intent memory (RIP 14) — what the operator is working
        # toward, so the heartbeat can advance standing objectives.
        from robothor.engine.feature_flags import is_rip_enabled

        if not is_rip_enabled(14):
            return None
        from robothor.memory.intents import build_active_intents_context

        return build_active_intents_context(tenant_id)

    _run_section("active_intents", _active_intents)

    total_elapsed = time.monotonic() - total_start
    if total_elapsed > 5.0:
        breakdown = " ".join(
            f"{k}={int(v * 1000)}" for k, v in _section_timings.items() if v > 0.05
        )
        logger.warning(
            "warmup %s: total_ms=%d breakdown=%s",
            config.id,
            int(total_elapsed * 1000),
            breakdown,
        )

    if not sections:
        return "", _section_timings

    preamble = "\n\n".join(sections)
    if len(preamble) > MAX_WARMTH_CHARS:
        preamble = preamble[:MAX_WARMTH_CHARS] + "\n[warmup truncated]"

    _ack_surfaced_alerts(_surfaced_alert_ids, preamble, tenant_id)

    return preamble, _section_timings


def _build_unread_messages_section(agent_id: str, tenant_id: str = DEFAULT_TENANT) -> str:
    """Render a concise reminder when the agent has unread inter-agent messages."""
    try:
        from robothor.engine.messaging import AgentMessenger, get_messenger

        messenger = get_messenger()
        if messenger is None:
            messenger = AgentMessenger(redis_client=False)
        count = messenger.inbox_count(agent_id, tenant_id=tenant_id)
    except Exception as e:
        logger.debug("Unread agent messages check failed for %s: %s", agent_id, e)
        return ""
    if count <= 0:
        return ""
    noun = "message" if count == 1 else "messages"
    return (
        f"--- UNREAD AGENT MESSAGES ({count}) ---\n"
        f"You have {count} unread inter-agent {noun}. Call receive_agent_messages to read them."
    )


def _organisation_section(tenant_id: str, accessible_tenant_ids: tuple[str, ...] | None) -> str:
    """The ORGANISATION block (``robothor.engine.org_context``); "" on failure."""
    from robothor.engine.org_context import organisation_block

    return organisation_block(tenant_id, accessible_tenant_ids)


def _build_history_section(agent_id: str, tenant_id: str = DEFAULT_TENANT) -> str:
    """Build session history from agent_schedules."""
    from robothor.engine.tracking import get_schedule

    schedule = get_schedule(agent_id, tenant_id=tenant_id)
    if not schedule:
        return ""

    lines = ["--- SESSION HISTORY ---"]

    last_status = schedule.get("last_status")
    if last_status:
        lines.append(f"Last run: {last_status}")

    last_duration = schedule.get("last_duration_ms")
    if last_duration is not None:
        lines.append(f"Duration: {last_duration}ms")

    last_run_at = schedule.get("last_run_at")
    if last_run_at:
        if isinstance(last_run_at, datetime):
            now = datetime.now(UTC)
            delta = (
                now - last_run_at.replace(tzinfo=UTC)
                if last_run_at.tzinfo is None
                else now - last_run_at
            )
            hours = delta.total_seconds() / 3600
            lines.append(f"Hours since last run: {hours:.1f}")
        else:
            lines.append(f"Last run at: {last_run_at}")

    consecutive_errors = schedule.get("consecutive_errors", 0)
    if consecutive_errors and consecutive_errors > 0:
        lines.append(f"WARNING: {consecutive_errors} consecutive errors")

    return "\n".join(lines) if len(lines) > 1 else ""


def _build_memory_blocks_section(block_names: list[str], tenant_id: str = DEFAULT_TENANT) -> str:
    """Read memory blocks and format them, flagging stale ones.

    Every block is read in one SELECT (``read_blocks``) and the read
    accounting is deferred to one batched write (``touch_blocks``), instead of
    one ``UPDATE ... RETURNING`` per block.
    """
    from robothor.engine.tools.handlers.memory import is_hidden_block

    # Engine state is never warm-up context, whatever a manifest names.
    block_names = [name for name in block_names if not is_hidden_block(name)]
    if not block_names:
        return ""

    from robothor.memory.blocks import read_blocks, touch_blocks

    fetched = read_blocks(block_names, tenant_id=tenant_id)
    if fetched:
        _defer_write(touch_blocks, list(fetched), tenant_id)

    lines = ["--- MEMORY BLOCKS ---"]
    for name in block_names:
        try:
            result = fetched.get(name, {})
            content = (
                result.get("content", "")
                if isinstance(result, dict)
                else str(result)
                if result
                else ""
            )
            if content:
                # Check staleness — flag blocks older than 24h
                stale_tag = ""
                last_written = result.get("last_written_at") if isinstance(result, dict) else None
                if last_written:
                    try:
                        from datetime import datetime as _dt

                        written_dt = _dt.fromisoformat(last_written)
                        if written_dt.tzinfo is None:
                            written_dt = written_dt.replace(tzinfo=UTC)
                        age_hours = (datetime.now(UTC) - written_dt).total_seconds() / 3600
                        if age_hours > 24:
                            stale_tag = f" [STALE — {age_hours:.0f}h old]"
                    except (ValueError, TypeError):
                        pass

                truncated = content[:MAX_BLOCK_CHARS]
                if len(content) > MAX_BLOCK_CHARS:
                    truncated += "..."
                lines.append(f"[{name}]{stale_tag}\n{truncated}")
        except Exception as e:
            logger.debug("Failed to read memory block %s: %s", name, e)

    return "\n".join(lines) if len(lines) > 1 else ""


# Memory blocks that describe the OPERATOR (not the agent) — under
# ``ROBOTHOR_DATA_SCOPING=enforce`` a restricted (non-privileged) identity
# must not have these pre-loaded into its prompt. ``persona`` is excluded —
# it describes the AGENT, not the operator, so every caller keeps it.
_OPERATOR_PERSONAL_BLOCKS: tuple[str, ...] = ("user_profile", "user_model", "working_context")


def _count_operator_blocks_with_content(
    block_names: tuple[str, ...] = _OPERATOR_PERSONAL_BLOCKS, tenant_id: str = DEFAULT_TENANT
) -> int:
    """How many of ``block_names`` currently have content.

    Used only for observe-mode would-drop counting (Task 5 warmup fix) —
    counts blocks that enforce mode would have excluded, without altering
    output. Mirrors the content-extraction logic in
    ``_build_memory_blocks_section``.
    """
    from robothor.memory.blocks import read_block

    count = 0
    for name in block_names:
        try:
            result = read_block(name, tenant_id=tenant_id)
            content = (
                result.get("content", "")
                if isinstance(result, dict)
                else str(result)
                if result
                else ""
            )
            if content:
                count += 1
        except Exception as e:
            logger.debug("Observe-scope block count failed for %s: %s", name, e)
    return count


def _build_context_files_section(
    file_paths: list[str], workspace: Path, *, snapshot: tuple[tuple[str, str], ...] | None = None
) -> str:
    """Read context files (status files etc.) and format them."""
    if not file_paths:
        return ""

    if snapshot is not None:
        files = dict(snapshot)
        if any(path not in files for path in file_paths):
            raise ValueError("Warmup context is outside its verified fleet snapshot")
        lines = ["--- CONTEXT FILES ---"]
        for path in file_paths:
            content = files[path]
            if content.strip():
                truncated = content[:MAX_FILE_CHARS] + (
                    "..." if len(content) > MAX_FILE_CHARS else ""
                )
                lines.append(f"[{path}] (release snapshot)\n{truncated}")
        return "\n".join(lines) if len(lines) > 1 else ""

    lines = ["--- CONTEXT FILES ---"]
    for rel_path in file_paths:
        try:
            full_path = workspace / rel_path
            if not full_path.exists():
                continue
            content = full_path.read_text()
            if not content.strip():
                continue
            truncated = content[:MAX_FILE_CHARS]
            if len(content) > MAX_FILE_CHARS:
                truncated += "..."
            age_hours = (time.time() - full_path.stat().st_mtime) / 3600
            age_label = f" (stale — {age_hours:.0f}h ago)" if age_hours > 4 else ""
            lines.append(f"[{rel_path}]{age_label}\n{truncated}")
        except Exception as e:
            logger.debug("Failed to read context file %s: %s", rel_path, e)

    return "\n".join(lines) if len(lines) > 1 else ""


def _alert_age_label(created_at: Any) -> str:
    """Render a compact age label ('2h ago') for a notification timestamp."""
    try:
        if isinstance(created_at, str):
            created = datetime.fromisoformat(created_at)
        elif isinstance(created_at, datetime):
            created = created_at
        else:
            return "?"
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        minutes = (datetime.now(UTC) - created).total_seconds() / 60
    except (ValueError, TypeError):
        return "?"
    if minutes < 60:
        return f"{max(int(minutes), 0)}m ago"
    if minutes < 60 * 48:
        return f"{int(minutes // 60)}h ago"
    return f"{int(minutes // 1440)}d ago"


def _fetch_unread_alerts(tenant_id: str, limit: int = MAX_ALERT_ROWS) -> list[dict[str, Any]]:
    """Read unread ``alert_digest``/``alert_fallback`` rows for the operator agent.

    Returns up to ``limit + 1`` rows (newest first) — the extra row is how the
    caller detects "there are more pending" without a second count query.
    """
    from robothor.crm.dal import get_agent_inbox

    rows: list[dict[str, Any]] = []
    for notification_type in ALERT_DIGEST_TYPES:
        rows.extend(
            get_agent_inbox(
                agent_id=OPERATOR_INBOX_AGENT_ID,
                unread_only=True,
                type_filter=notification_type,
                limit=limit + 1,
                tenant_id=tenant_id,
            )
        )
    rows.sort(key=lambda r: str(r.get("createdAt") or ""), reverse=True)
    return rows[: limit + 1]


def _build_unread_alerts_section(
    tenant_id: str,
    limit: int = MAX_ALERT_ROWS,
    max_chars: int = MAX_ALERT_SECTION_CHARS,
) -> tuple[str, list[str]]:
    """Render the operator's unread alert digest, plus the ids actually rendered.

    Every ``warning``/``info`` alert is written to ``crm_agent_notifications``
    instead of paging Telegram. Without this section a row reaches nobody.

    Args:
        tenant_id: Tenant whose operator inbox to read.
        limit: Maximum digest rows to render.
        max_chars: Hard character cap for the whole section, header included.

    Returns:
        ``(section_text, rendered_ids)``. ``("", [])`` when there is nothing
        unread — an empty inbox must add no noise to the preamble. Only ids
        whose line survived the caps appear in ``rendered_ids``, so the caller
        never acknowledges a row it did not actually show.
    """
    rows = _fetch_unread_alerts(tenant_id, limit=limit)
    if not rows:
        return "", []

    more_pending = len(rows) > limit
    rows = rows[:limit]

    header = f"{ALERT_SECTION_HEADER} ({len(rows)}) ---"
    # These rows are marked acknowledged the moment their text is delivered
    # (see ``_ack_surfaced_alerts``), so the agent must NOT be told to clear
    # them: an instruction to ack already-acked rows produced a loop of
    # ``success:false`` ack calls that consumed whole runs.
    hint = (
        "Warning/info alerts that did NOT page; already marked read. Mention "
        "or act on one only if it needs the operator's judgment."
    )
    lines = [header, hint]
    chars_used = len(header) + len(hint) + 1
    rendered_ids: list[str] = []

    for row in rows:
        row_id = str(row.get("id") or "")
        if not row_id:
            continue
        subject = str(row.get("subject") or "(no subject)").replace("\n", " ")
        if len(subject) > MAX_ALERT_SUBJECT_CHARS:
            subject = subject[:MAX_ALERT_SUBJECT_CHARS] + "…"
        line = f"• {_alert_age_label(row.get('createdAt'))} — {subject} — id={row_id}"
        if chars_used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        chars_used += len(line) + 1
        rendered_ids.append(row_id)

    if not rendered_ids:
        return "", []

    hidden = len(rows) - len(rendered_ids)
    if hidden or more_pending:
        note = f"({hidden}+ older alerts not shown — read them with get_inbox)"
        if chars_used + len(note) + 1 <= max_chars:
            lines.append(note)

    return "\n".join(lines), rendered_ids


def _ack_surfaced_alerts(ids: list[str], delivered: str, tenant_id: str) -> int:
    """Acknowledge digest rows whose text verifiably reached the delivered preamble.

    The preamble is hard-truncated at ``MAX_WARMTH_CHARS`` *after* the sections
    are assembled, so "the section was built" is not "the operator saw it".
    This mirrors ``alerts.py``'s ``delivered = bool(sent)``: check, don't
    assume — the Telegram arity bug hid behind exactly that assumption while
    432+ alerts went nowhere. A row whose id is absent from ``delivered`` stays
    unread and is surfaced again on the next run.

    Args:
        ids: Notification ids the section rendered.
        delivered: The final preamble text, post-truncation.
        tenant_id: Tenant the notifications belong to.

    Returns:
        Number of rows acknowledged. Never raises.
    """
    if not ids or not delivered:
        return 0
    acked = 0
    try:
        from robothor.crm.dal import acknowledge_notification

        for row_id in ids:
            if row_id not in delivered:
                logger.debug("Alert %s truncated out of preamble; leaving unread", row_id)
                continue
            try:
                if acknowledge_notification(row_id, tenant_id=tenant_id):
                    acked += 1
            except Exception as e:
                logger.debug("Acking surfaced alert %s failed: %s", row_id, e)
    except Exception as e:
        logger.debug("Alert acknowledgement pass failed: %s", e)
    return acked


def _open_tasks_section(
    tenant_id: str,
    limit: int = 10,
    scope: DataScope | None = None,
    observe_scope_obj: DataScope | None = None,
    user_id: str | None = None,
) -> str:
    """Render the top open tasks grouped by assigned agent.

    For main's Telegram warmup — lets the supervisor answer 'what's open?'
    without spinning tool calls.

    ``scope`` (final-review Fix 2 / Task 5 follow-up): threaded straight into
    ``list_tasks`` — under enforce, a restricted identity's FIRST Telegram
    message otherwise pre-loaded the tenant's whole open-task queue with no
    prior tool call to filter it through. ``observe_scope_obj`` is
    dry-run-only would-drop counting, same as ``_build_entity_context``.
    """
    try:
        from robothor.crm.dal import list_tasks
        from robothor.identity.scope import log_would_drop, rows_dropped_by_scope

        rows = list_tasks(
            tenant_id=tenant_id,
            exclude_resolved=True,
            limit=limit,
            scope=scope,
        )

        if observe_scope_obj is not None and rows:
            # list_tasks() rows are task_to_dict() output (camelCase keys),
            # not raw DB columns — person_key must match that shape.
            _dropped = rows_dropped_by_scope(rows, observe_scope_obj, person_key="personId")
            log_would_drop(
                tool_name="warmup:open_tasks",
                user_id=user_id,
                scope=observe_scope_obj,
                dropped=_dropped,
                table="crm_tasks",
            )

        if not rows:
            return "--- OPEN TASKS ---\nNothing open."
        grouped: dict[str, list[dict[str, Any]]] = {}
        for t in rows:
            key = t.get("assigned_to_agent") or "unassigned"
            grouped.setdefault(key, []).append(t)
        lines = ["--- OPEN TASKS ---"]
        for agent, tasks in sorted(grouped.items()):
            lines.append(f"[{agent}]")
            for t in tasks[:5]:
                obj = t.get("objective") or ""
                obj_part = f" — {obj}" if obj else ""
                short_id = str(t.get("id") or "")[:8]
                lines.append(
                    f"  • {t.get('title', '(no title)')} "
                    f"({t.get('status', '?')}{obj_part}) [{short_id}]"
                )
        return "\n".join(lines)
    except Exception as e:
        logger.debug("Open-tasks section failed: %s", e)
        return ""


def _recent_fleet_surfaces(
    tenant_id: str,
    hours: int = 6,
    limit: int = 6,
    scope: DataScope | None = None,
    observe_scope_obj: DataScope | None = None,
    user_id: str | None = None,
) -> str:
    """Pull recent fleet agent deliveries from the channel bus (dual-writes
    into main's session with origin='channel_bus'). Gives main awareness of
    what other agents posted to the operator's Telegram channel in the last
    few hours.

    ``scope`` (final-review Fix 2 / Task 5 follow-up): fleet surfaces are
    operator-oriented (what other agents told the operator on their own
    Telegram channel) — they carry no ``person_id`` to filter row-by-row, so
    under enforce a restricted identity skips the section entirely rather
    than the "own data + shared" row rule used elsewhere. ``observe_scope_obj``
    is dry-run-only would-drop counting: every row surfaced counts as a drop
    since the whole section would have been skipped under enforce.
    """
    if scope is not None and scope.restricted:
        return ""
    try:
        from robothor.db import get_connection

        sql = """
            SELECT
                cm.created_at,
                cm.message->>'author_agent_id' AS author,
                COALESCE(cm.message->>'content', '') AS content
            FROM chat_messages cm
            JOIN chat_sessions cs ON cs.id = cm.session_id
            WHERE cs.tenant_id = %s
              AND cm.message->>'origin' = 'channel_bus'
              AND cm.message->>'author_agent_id' IS NOT NULL
              AND cm.message->>'author_agent_id' != 'main'
              AND cm.created_at > NOW() - (%s || ' hours')::interval
            ORDER BY cm.created_at DESC
            LIMIT %s
        """
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (tenant_id, str(hours), limit))
                rows = cur.fetchall()
        if not rows:
            return ""

        if observe_scope_obj is not None:
            from robothor.identity.scope import log_would_drop

            log_would_drop(
                tool_name="warmup:fleet_surfaces",
                user_id=user_id,
                scope=observe_scope_obj,
                dropped=len(rows),
                table="chat_messages",
            )

        lines = [f"--- RECENT FLEET SURFACES (last {hours}h) ---"]
        for created_at, author, content in rows:
            ts = created_at.strftime("%H:%M") if created_at else "?"
            snippet = (content or "").strip().split("\n", 1)[0][:140]
            lines.append(f"[@{author} {ts}] {snippet}")
        return "\n".join(lines)
    except Exception as e:
        logger.debug("Fleet surfaces section failed: %s", e)
        return ""


#: Agents the FLEET ROSTER lists before it summarises the rest.
MAX_ROSTER_ROWS = 25


def _fleet_roster_section(tenant_id: str) -> str:
    """The tenant's agents and their schedule state, from ``agent_schedules``.

    Lets the operator-facing agent answer "what agents do we have, and are they
    running?" from context, instead of reading a directory of manifests (which
    its instructions once told it to do, and which failed on every turn).
    """
    try:
        from robothor.engine.tracking import list_schedules

        rows = list_schedules(tenant_id=tenant_id)
    except Exception as e:
        logger.warning("Fleet roster section failed: %s", e)
        return ""
    if not rows:
        return ""
    lines = ["--- FLEET ROSTER ---"]
    for row in rows[:MAX_ROSTER_ROWS]:
        state = "enabled" if row.get("enabled") else "disabled"
        cron = row.get("cron_expr") or ""
        cron_part = f', cron "{cron}"' if cron else ", no cron"
        last = row.get("last_status") or "never run"
        lines.append(f"- {row.get('agent_id', '?')}: {state}{cron_part}, last run: {last}")
    if len(rows) > MAX_ROSTER_ROWS:
        lines.append(f"... and {len(rows) - MAX_ROSTER_ROWS} more (list_agent_schedules)")
    return "\n".join(lines)


def _interactive_supervisor_sections(
    agent_id: str,
    *,
    tenant_id: str,
    scope: DataScope | None,
    observe_scope_obj: DataScope | None,
    user_id: str | None,
    agent_config: AgentConfig | None = None,
) -> list[tuple[str, Callable[[], list[str]]]]:
    """The panorama an operator-facing agent gets on an interactive turn.

    Sections that answer "what is going on?" from context alone: live engine
    state, the open task queue, the fleet roster with each agent's schedule
    state, and what the fleet recently surfaced.
    They share a condition — this is the agent the operator talks to — so they
    share a function rather than three inline blocks in a builder that the
    function-size ratchet had already flagged.

    Host state is here, and not only in ``build_warmth_preamble``, because the
    agent context hooks run from the cron builder alone. An interactive turn is
    exactly where the incident happened: the operator asked main, in chat,
    whether the engine had been restarted, and main answered from a nine-day-old
    memory fact. A correction absent from the channel the question arrives on
    corrects nothing.

    Returns the sections as named builders, in order, so the caller can run
    them one after another or concurrently and join them in this order either
    way. Each builder is independently guarded — one failing must not cost the
    other two, nor the preamble.
    """

    def _host_state() -> list[str]:
        try:
            from robothor.engine.host_state import host_state_section

            # The config matters, and passing only the id was a defect: without
            # it the reach sentence took its "no primary is configured" branch on
            # every interactive turn, so main told the operator — in chat, under
            # a header saying to prefer this over memory — that it had no
            # configured primary. It has one; manifests carry model.primary.
            live_state = host_state_section(agent_id, agent_config)
        except Exception as e:
            logger.debug("Interactive warmup host state failed: %s", e)
            return []
        return [live_state] if live_state else []

    builders: list[tuple[str, Callable[[], list[str]]]] = [("host_state", _host_state)]
    if agent_id != OPERATOR_INBOX_AGENT_ID:
        return builders

    def _panorama(name: str) -> Callable[[], list[str]]:
        def _run() -> list[str]:
            # Looked up at call time so the module attribute is what runs.
            builder = _open_tasks_section if name == "open_tasks" else _recent_fleet_surfaces
            try:
                section = builder(
                    tenant_id=tenant_id,
                    scope=scope,
                    observe_scope_obj=observe_scope_obj,
                    user_id=user_id,
                )
            except Exception as e:
                logger.debug("Interactive warmup %s failed: %s", name, e)
                return []
            return [section] if section else []

        return _run

    def _roster() -> list[str]:
        section = _fleet_roster_section(tenant_id)
        return [section] if section else []

    builders.append(("open_tasks", _panorama("open_tasks")))
    builders.append(("fleet_roster", _roster))
    builders.append(("fleet_surfaces", _panorama("fleet_surfaces")))
    return builders


# ── Running the interactive sections ──────────────────────────────
# In place, the first interactive turn waits for the sum of its sections.
# Fanned out they run on this pool and are joined in their original order, so
# the text is identical and the wait is the slowest section. Shared by every
# concurrent warmup in the process and bounded; a section never submits to it,
# so it cannot deadlock on itself.
_SECTION_WORKERS = 12
_section_pool: ThreadPoolExecutor | None = None
# Writes the read path does not wait for (memory-block read accounting).
_deferred_pool: ThreadPoolExecutor | None = None
_deferred_pending: set[Future[Any]] = set()
_pool_lock = threading.Lock()
#: A section slower than this in an agent's previous warmup makes the
#: next one fan out. Below it, the queries are fast enough that a thread
#: hand-off per section costs more than overlapping them saves.
FAN_OUT_MIN_SECTION_SECONDS = 0.03
#: Once fanned out, every this-many-th warmup runs in place to measure again.
#: A fanned-out section's time includes waiting on the sections beside it, so
#: only an in-place warmup can say whether in place is fast again.
FAN_OUT_RECHECK_EVERY = 10
#: Each agent's slowest section in its last in-place warmup, in seconds.
_slowest_section_by_agent: dict[str, float] = {}
#: Each agent's fanned-out warmups since its last in-place one.
_fanned_out_runs_by_agent: dict[str, int] = {}


def _get_section_pool() -> ThreadPoolExecutor:
    global _section_pool
    with _pool_lock:
        if _section_pool is None:
            _section_pool = ThreadPoolExecutor(
                max_workers=_SECTION_WORKERS, thread_name_prefix="warmup-section"
            )
        return _section_pool


def _defer_write(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    """Run a best-effort write off the warmup's critical path."""
    global _deferred_pool

    def _guarded() -> None:
        try:
            fn(*args, **kwargs)
        except Exception as e:
            logger.debug("Deferred warmup write %s failed: %s", fn.__name__, e)

    with _pool_lock:
        if _deferred_pool is None:
            _deferred_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="warmup-deferred")
        # Copied context: the tenant scope the connection binds to is a ContextVar.
        future = _deferred_pool.submit(contextvars.copy_context().run, _guarded)
        _deferred_pending.add(future)
    future.add_done_callback(_deferred_pending.discard)


def wait_for_deferred_writes(timeout: float | None = None) -> bool:
    """Block until every deferred warmup write has finished. True if they all did."""
    with _pool_lock:
        pending = set(_deferred_pending)
    if not pending:
        return True
    _done, not_done = wait(pending, timeout=timeout)
    return not not_done


def _timed(fn: Callable[[], list[str]]) -> tuple[list[str], float]:
    start = time.perf_counter()
    parts = fn()
    return parts, time.perf_counter() - start


def _run_interactive_sections(
    builders: list[tuple[str, Callable[[], list[str]]]],
    *,
    section_timings: dict[str, float] | None,
    fan_out_key: str = "",
) -> list[str]:
    """Run the builders, timing each, and join their sections in builder order.

    They fan out to the section pool only when ``fan_out_key``'s last in-place
    warmup had a section slower than ``FAN_OUT_MIN_SECTION_SECONDS``: on a fast
    database a thread hand-off costs more than the queries it overlaps (QA
    measured the fanned-out preamble at roughly twice the in-place one), so a
    fast instance stays in place and keeps only the statement savings.

    A slow fanned-out timing is not remembered: fanned out, a section's time
    includes waiting on its siblings and would keep the agent fanned out for
    good. A fast one is, since in place could only be faster. So a fanned-out
    agent runs in place every ``FAN_OUT_RECHECK_EVERY``-th warmup to measure
    again, and stays there once its sections are fast.
    """
    sections: list[str] = []
    timings: dict[str, float] = {}
    with _pool_lock:
        fan_out = _slowest_section_by_agent.get(fan_out_key, 0.0) > FAN_OUT_MIN_SECTION_SECONDS
        if fan_out:
            runs = _fanned_out_runs_by_agent.get(fan_out_key, 0) + 1
            fan_out = runs < FAN_OUT_RECHECK_EVERY
            _fanned_out_runs_by_agent[fan_out_key] = runs if fan_out else 0
    if fan_out:
        sections = _fan_out(builders, timings)
        # Fanned out a section can only be slower than in place, so a fast run
        # here already shows in place is fast; a slow one shows nothing.
        if timings and max(timings.values()) <= FAN_OUT_MIN_SECTION_SECONDS:
            with _pool_lock:
                _slowest_section_by_agent[fan_out_key] = max(timings.values())
                _fanned_out_runs_by_agent[fan_out_key] = 0
    else:
        for name, fn in builders:
            parts, timings[name] = _timed(fn)
            sections.extend(parts)
        if timings:
            with _pool_lock:
                _slowest_section_by_agent[fan_out_key] = max(timings.values())
    if section_timings is not None:
        section_timings.update(timings)
    return sections


def _fan_out(
    builders: list[tuple[str, Callable[[], list[str]]]], timings: dict[str, float]
) -> list[str]:
    """Run the builders on the section pool, joined in builder order."""
    sections: list[str] = []
    pool = _get_section_pool()
    # Each section gets a copy of this context: set_warmup_kind and the
    # connection's tenant scope are ContextVars, which a worker thread does not
    # otherwise inherit.
    futures = [
        (name, pool.submit(contextvars.copy_context().run, _timed, fn)) for name, fn in builders
    ]
    for name, future in futures:
        try:
            parts, elapsed = future.result()
        except Exception as e:  # builders guard themselves; belt and braces
            logger.debug("Interactive warmup %s failed: %s", name, e)
            parts, elapsed = [], 0.0
        timings[name] = elapsed
        sections.extend(parts)
    return sections


def enrichment_call_for_turn(
    agent_id: str, identity: IdentityContext
) -> tuple[Callable[..., EnrichedIdentity | None], tuple[Any, ...]]:
    """The enrichment function and arguments for one interactive turn.

    Returned rather than called so the runner can hand both to
    ``run_in_executor``: the session-held cache (``enrich_identity_for_session``).
    """
    from robothor.identity import enrichment

    return enrichment.enrich_identity_for_session, (agent_id, identity)


def enrich_identity_for_turn(agent_id: str, identity: IdentityContext) -> EnrichedIdentity | None:
    """Identity enrichment for one interactive turn of ``agent_id``."""
    fn, args = enrichment_call_for_turn(agent_id, identity)
    return fn(*args)


def _interactive_section_builders(
    agent_id: str,
    *,
    user_message: str,
    include_blocks: bool,
    tenant_id: str,
    extra_memory_blocks: list[str] | None,
    sender_name: str,
    identity: IdentityContext | None,
    agent_config: AgentConfig | None,
    enforce_scope: DataScope | None,
    observe_scope_obj: DataScope | None,
    scope_user_id: str | None,
    accessible_tenant_ids: tuple[str, ...] | None = None,
    private_reader: PrivateReader | None = None,
) -> list[tuple[str, Callable[[], list[str]]]]:
    """The interactive preamble's sections, as named builders in output order.

    Every condition here is decided without I/O; the builders do the I/O, so
    ``_run_interactive_sections`` can run them one after another or at once.
    """
    from robothor.identity.scope import log_would_drop

    exclude_name = sender_name
    builders: list[tuple[str, Callable[[], list[str]]]] = []

    # Current-user identity — tell the agent exactly who it's talking to.
    # `identity` (the unified context) always wins over the legacy
    # `sender_name` string when both are present.
    if identity is not None:
        exclude_name = identity.display_name or sender_name

        def _identity_section() -> list[str]:
            try:
                enriched = enrich_identity_for_turn(agent_id, identity)
            except Exception as e:
                logger.debug("Interactive warmup identity enrichment failed: %s", e)
                enriched = None
            try:
                return [identity.prompt_block(enriched)]
            except Exception as e:
                logger.debug("Interactive warmup identity prompt_block failed: %s", e)
                return []

        builders.append(("identity", _identity_section))
    elif sender_name:
        legacy = (
            f"--- CURRENT USER ---\n"
            f"You are speaking with {sender_name}. Address them by this name.\n"
            f"Do not confuse them with other people who may share the same name."
        )
        builders.append(("identity", lambda: [legacy]))

    # Which organisation this is, next to who is talking.
    def _organisation() -> list[str]:
        section = _organisation_section(tenant_id, accessible_tenant_ids)
        return [section] if section else []

    builders.append(("organisation", _organisation))

    # Core memory blocks — only for new sessions (no prior history)
    if include_blocks:
        core_blocks = ["persona", "user_profile", "user_model", "working_context"]
        # Also include agent-configured warmup blocks (e.g. devops_latest_report)
        if extra_memory_blocks:
            core_blocks = list(dict.fromkeys(core_blocks + extra_memory_blocks))

        # user_profile/user_model/working_context describe the OPERATOR —
        # a restricted identity under enforce must not have them pre-loaded.
        # persona describes the AGENT and always stays; the identity's own
        # CRM/memory-graph enrichment (above, via enrich_identity) is what a
        # restricted caller gets instead.
        if enforce_scope is not None:
            core_blocks = [b for b in core_blocks if b not in _OPERATOR_PERSONAL_BLOCKS]

        def _memory_blocks() -> list[str]:
            out: list[str] = []
            try:
                blocks_section = _build_memory_blocks_section(core_blocks, tenant_id=tenant_id)
                if blocks_section:
                    out.append(blocks_section)
            except Exception as e:
                logger.debug("Interactive warmup blocks failed: %s", e)

            if observe_scope_obj is not None:
                try:
                    _dropped_blocks = _count_operator_blocks_with_content(tenant_id=tenant_id)
                    if _dropped_blocks:
                        log_would_drop(
                            tool_name="warmup:memory_blocks",
                            user_id=scope_user_id,
                            scope=observe_scope_obj,
                            dropped=_dropped_blocks,
                            table="agent_memory_blocks",
                        )
                except Exception as e:
                    logger.debug("Interactive warmup observe-scope block count failed: %s", e)
            return out

        builders.append(("memory_blocks", _memory_blocks))

    # Entity-aware context — if user mentions a name, pull relevant facts
    # Exclude the sender's name to avoid pulling facts about other people
    # who share the same name — the sender's identity comes from their
    # tenant's persona/user_profile blocks, not from entity search.
    if user_message and len(user_message) > 5:

        def _entity_context() -> list[str]:
            try:
                exclude = {exclude_name} if exclude_name else None
                context = _build_entity_context(
                    user_message,
                    tenant_id=tenant_id,
                    exclude_names=exclude,
                    scope=enforce_scope,
                    observe_scope_obj=observe_scope_obj,
                    user_id=scope_user_id,
                    sender_person_id=identity.person_id if identity is not None else None,
                    reader_person_id=(
                        private_reader.person_id if private_reader is not None else None
                    ),
                )
            except Exception as e:
                # WARNING, not DEBUG: a failure here empties entity recall
                # for every turn, and at DEBUG nobody ever saw it.
                logger.warning("Interactive warmup entity context failed: %s", e)
                return []
            return [context] if context else []

        builders.append(("entity_context", _entity_context))

    # Dynamic context hooks (date, travel, weather, etc.)
    def _context_hooks() -> list[str]:
        try:
            situational = _run_context_hooks(tenant_id)
        except Exception as e:
            logger.debug("Interactive warmup context hooks failed: %s", e)
            return []
        return [situational] if situational else []

    builders.append(("context_hooks", _context_hooks))

    builders.extend(
        _interactive_supervisor_sections(
            agent_id,
            tenant_id=tenant_id,
            scope=enforce_scope,
            observe_scope_obj=observe_scope_obj,
            user_id=scope_user_id,
            agent_config=agent_config,
        )
    )

    # Unified agent goal — every agent sees its own (no owner-only scoping).
    def _agent_goal() -> list[str]:
        try:
            from robothor.engine.session_goal import build_agent_goal_context

            goal_section = build_agent_goal_context(tenant_id=tenant_id, agent_id=agent_id)
        except Exception as e:
            logger.debug("Interactive warmup agent_goal failed: %s", e)
            return []
        return [goal_section] if goal_section else []

    builders.append(("agent_goal", _agent_goal))
    return builders


def build_interactive_preamble(
    agent_id: str,
    user_message: str = "",
    include_blocks: bool = True,
    tenant_id: str = DEFAULT_TENANT,
    extra_memory_blocks: list[str] | None = None,
    sender_name: str = "",
    identity: IdentityContext | None = None,
    agent_config: AgentConfig | None = None,
    section_timings: dict[str, float] | None = None,
    accessible_tenant_ids: tuple[str, ...] | None = None,
    private_reader: PrivateReader | None = None,
) -> str:
    """Build a lightweight warmup preamble for interactive (Telegram) sessions.

    Injects core memory blocks (persona, user_profile, working_context) and
    optionally pulls relevant facts based on entities mentioned in the user's message.

    Args:
        agent_id: The agent ID (for history lookup).
        user_message: The user's message (for entity-aware context).
        include_blocks: If True, inject core memory blocks (persona, user_profile,
            working_context). Set to False for ongoing sessions where blocks are
            already in conversation history.
        sender_name: Display name of the current user. When set (and ``identity``
            is not), injects a legacy identity section and excludes the name
            from entity context search. Kept for back-compat.
        identity: Unified identity context (see ``robothor.identity``). When
            set, takes precedence over ``sender_name`` — the agent gets the
            full ``--- CURRENT USER ---`` block (enriched with CRM/memory-graph
            context when available) instead of the bare-name legacy text, and
            ``identity.display_name`` is what gets excluded from entity search.
        agent_config: The agent's manifest, when the caller has it. Only the
            host-state section reads it, and only to name the configured
            primary model — but omitting it is not neutral there: without a
            config that section cannot tell "no primary is set" from "nobody
            told me", and it used to assert the former.
        section_timings: When given, filled with ``{section name: elapsed
            seconds}`` for each section that ran, for ``record_warmup_steps``.
        accessible_tenant_ids: The run's ``AgentRun.accessible_tenant_ids``.
            The ORGANISATION section names only the child tenants it holds.
        private_reader: The person this run serves in their own conversation
            (``robothor.engine.private_recall.private_reader_for_run``): the
            only reader of private facts and evidence in the entity context.
            ``None`` (the default): shared memory only, whoever the sender is.

    Returns:
        Warmup preamble string, or empty string if nothing to inject.
    """
    # No alert digest here, deliberately. An interactive turn is a human
    # talking; alerts remain viewable on-demand via tools/dashboard/health
    # without hijacking interactive chat turns.

    # "Own data + shared" row scoping (Task 5 / final-review Fix 1) — a
    # restricted (non-privileged) identity's FIRST message has no prior tool
    # call to filter through, so this pipeline is the one place scoping must
    # be applied at build time rather than at the DAL layer. Off mode /
    # identity=None / privileged identity all resolve to ``None`` here, so
    # the rest of this function is byte-identical to pre-Task-5 behavior in
    # those cases — see ``robothor.identity.scope``.
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import observe_scope, scope_for_query

    _scoping_mode = data_scoping_mode()
    _enforce_scope: DataScope | None = scope_for_query(_scoping_mode, identity)
    _observe_scope: DataScope | None = observe_scope(_scoping_mode, identity)
    _scope_user_id = (
        (identity.user_account_id or identity.tenant_user_id or identity.identifier)
        if identity is not None
        else None
    )

    builders = _interactive_section_builders(
        agent_id,
        user_message=user_message,
        include_blocks=include_blocks,
        tenant_id=tenant_id,
        extra_memory_blocks=extra_memory_blocks,
        sender_name=sender_name,
        identity=identity,
        agent_config=agent_config,
        enforce_scope=_enforce_scope,
        observe_scope_obj=_observe_scope,
        scope_user_id=_scope_user_id,
        accessible_tenant_ids=accessible_tenant_ids,
        private_reader=private_reader,
    )

    sections = _run_interactive_sections(
        builders,
        section_timings=section_timings,
        fan_out_key=f"{tenant_id}:{agent_id}",
    )

    if not sections:
        return ""

    preamble = "\n\n".join(sections)
    if len(preamble) > MAX_WARMTH_CHARS:
        preamble = preamble[:MAX_WARMTH_CHARS] + "\n[warmup truncated]"

    return preamble


MAX_ENTITY_CONTEXT_CHARS = 1000

#: Hard time budget for graph activation in warm-up, in seconds. Past it the
#: entity context falls back to the name-matching path below. A starting value
#: until the measured warm-up baseline sets it.
GRAPH_WARMUP_BUDGET_SECONDS = 0.150

_graph_pool: ThreadPoolExecutor | None = None


def _get_graph_pool() -> ThreadPoolExecutor:
    global _graph_pool
    with _pool_lock:
        if _graph_pool is None:
            _graph_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="warmup-graph")
        return _graph_pool


def _graph_entity_lines(
    user_message: str,
    tenant_id: str,
    exclude_names: set[str] | None,
    scope: DataScope | None,
    sender_person_id: str | None,
    phrases: list[str],
    *,
    reader_person_id: str | None = None,
) -> list[dict[str, Any]]:
    """Connected context from graph activation, within the time budget.

    Automatic recall, so trusted evidence only (operator-confirmed,
    user-stated, CRM); the operator's own entity is neither seed nor transit;
    no model call. ``phrases`` are runs of today's name candidates
    (``_candidate_phrases``). A message with no such phrase, no e-mail or
    handle and no known sender cannot seed a walk, and costs nothing: no
    thread hand-off, no connection. Otherwise the walk runs on one read-only
    connection (no BEGIN or COMMIT) under a server-side ``statement_timeout``
    set to the time left of the budget (``activation.recall_for_message``), so
    Postgres stops it at the budget. Nothing is cancelled from this side: a
    cancel can reach a connection that is already back in the pool and serving
    another request.

    Returns the facts' payloads, best first, or ``[]`` on a timeout, an error
    or no result.
    """
    from robothor.memory import activation

    if not activation.has_anything_to_link(user_message, phrases, sender_person_id):
        return []

    import robothor.db
    from robothor.memory.visibility import served_reader

    restricted = scope is not None and scope.restricted
    person_id = scope.person_id if restricted and scope is not None else None
    reader, _ = served_reader(scope, reader_person_id, None)
    budget = GRAPH_WARMUP_BUDGET_SECONDS
    deadline = time.monotonic() + budget

    @contextmanager
    def _read_only_connection() -> Iterator[Any]:
        with robothor.db.get_connection(read_only=True) as conn:
            yield conn

    future = _get_graph_pool().submit(
        contextvars.copy_context().run,
        lambda: activation.recall_for_message(
            tenant_id,
            user_message,
            sender_person_id=sender_person_id,
            reader_scope_id=reader,
            exclude_names=exclude_names,
            person_restricted=restricted,
            person_id=person_id,
            trusted_only=True,
            phrases=phrases,
            deadline=deadline,
            connect=_read_only_connection,
        ),
    )
    try:
        candidates = future.result(timeout=budget)
    except TimeoutError:
        # The worker finishes on its own: the server stops its walk at the
        # deadline and it resets the limit before returning the connection.
        future.cancel()
        logger.info("Warmup graph activation exceeded %d ms; using name matching", budget * 1000)
        return []
    except Exception as e:
        logger.warning("Warmup graph activation failed, using name matching: %s", e)
        return []
    return [c.payload for c in candidates]


# Words that are never entities (grammar) and capitalized sentence-starters that
# must not be mistaken for proper nouns.
_ENTITY_STOPWORDS = frozenset(
    {"the", "what", "how", "when", "where", "why", "can", "does", "did", "hey", "hi",
     "is", "are", "was", "were", "this", "that", "with", "for", "you", "your", "please",
     "and", "but", "about", "have", "has"}
)  # fmt: skip


def _warmup_recall_v2_enabled() -> bool:
    """Case-insensitive + recency-blended interactive entity recall (WS-5).

    Default OFF. The legacy path only extracts CAPITALIZED words (so a lowercase
    Telegram query surfaced nothing) and ordered hits by importance alone (so it
    returned the stalest high-importance alert and never the fresh event). When
    on, candidates are case-insensitive and hits are ranked by a recency/
    importance blend with a recency tilt, so the current state wins.
    """
    raw = os.environ.get("MEMORY_WARMUP_RECALL_V2", "0").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _candidate_word(i: int, cleaned: str, *, lowercase_ok: bool) -> bool:
    """Whether the ``i``-th word of a message, stripped of punctuation, is a
    name candidate: capitalized, or (``lowercase_ok``) a lowercase content word
    of four letters or more. Never a stopword or a word of two letters."""
    if len(cleaned) <= 2:
        return False
    low = cleaned.lower()
    if low in _ENTITY_STOPWORDS:
        return False
    if cleaned[0].isupper() and (i > 0 or low not in _ENTITY_STOPWORDS):
        return True
    return lowercase_ok and cleaned.isalpha() and len(cleaned) >= 4


def _extract_entity_candidates(user_message: str, *, lowercase_ok: bool) -> list[str]:
    """Ordered candidate entity names from a message (pure, testable).

    Capitalized proper nouns first (highest precision). When ``lowercase_ok``,
    also append lowercase content words (len>=4) so a lowercase query still
    finds entities — the case-insensitive SQL match filters out non-entities.
    """
    import re

    capitalized: list[str] = []
    lowercased: list[str] = []
    seen: set[str] = set()
    for i, word in enumerate(user_message.split()):
        cleaned = re.sub(r"[^\w]", "", word)
        low = cleaned.lower()
        if low in seen or not _candidate_word(i, cleaned, lowercase_ok=lowercase_ok):
            continue
        if cleaned[0].isupper():
            capitalized.append(cleaned)
        else:
            lowercased.append(cleaned)
        seen.add(low)
    return capitalized + lowercased


def _candidate_phrases(user_message: str, *, lowercase_ok: bool) -> list[str]:
    """Graph seed phrases from today's name candidates (pure, testable).

    Runs of adjacent candidate words, lower-cased, two to
    ``activation.MAX_NAME_TOKENS`` words long: "Alice Smith" in "Did Alice
    Smith sign?". A lone candidate is never a phrase — a single token never
    resolves to an entity — so a message whose candidates stand alone costs
    graph recall nothing.
    """
    import re

    from robothor.memory.activation import MAX_NAME_TOKENS

    runs: list[list[str]] = [[]]
    for i, word in enumerate(user_message.split()):
        # "Alice Smith's" names Alice Smith: drop the possessive, then punctuation.
        cleaned = re.sub(r"[^\w]", "", re.sub(r"['’]s(?=\W*$)", "", word))
        if _candidate_word(i, cleaned, lowercase_ok=lowercase_ok):
            runs[-1].append(cleaned.lower())
            if word != word.rstrip(".,;:!?"):
                runs.append([])  # punctuation ends a name
        elif runs[-1]:
            runs.append([])
    out: list[str] = []
    for run in runs:
        for size in range(2, MAX_NAME_TOKENS + 1):
            for j in range(len(run) - size + 1):
                phrase = " ".join(run[j : j + size])
                if phrase not in out:
                    out.append(phrase)
    return out


#: Whether warm-up adds graph-activation lines unless told otherwise. Off, as
#: ``robothor.memory.facts.GRAPH_LEG_DEFAULT``: warm-up's automatic recall
#: ranks what the walk reaches by activation, not by the message, and nothing
#: has measured a benefit for it.
WARMUP_GRAPH_DEFAULT = False


def _build_entity_context(
    user_message: str,
    tenant_id: str = DEFAULT_TENANT,
    exclude_names: set[str] | None = None,
    scope: DataScope | None = None,
    observe_scope_obj: DataScope | None = None,
    user_id: str | None = None,
    record_access: bool = True,
    sender_person_id: str | None = None,
    include_graph: bool | None = None,
    reader_person_id: str | None = None,
) -> str:
    """Extract entities from the user message and pull relevant facts.

    With ``include_graph`` (``None`` reads ``WARMUP_GRAPH_DEFAULT`` at call
    time: off, as ``facts.GRAPH_LEG_DEFAULT``; nothing has measured a benefit
    for warm-up), connected context comes first from graph activation
    (``_graph_entity_lines``: trusted evidence only, within
    ``GRAPH_WARMUP_BUDGET_SECONDS``), then today's name-matched facts fill the
    rest of the budget, each fact once. On a timeout, an error or an empty
    graph result — which is every instance whose memory predates origins — the
    section is exactly what the name-matching path returns.

    Args:
        exclude_names: Names to skip during entity search (e.g. the current
            user's name, to avoid confusing them with other people).
        scope: "Own data + shared" DataScope (Task 5 / final-review Fix 1).
            ``None`` (the default — every pre-existing caller) issues the
            exact same SQL as before Task 5. A restricted scope adds
            ``AND (person_id = %s OR person_id IS NULL)`` to both candidate
            queries — see ``robothor.identity.scope`` and
            ``robothor.memory.facts.search_facts`` for the same pattern.
        observe_scope_obj: When set (observe mode + restricted identity),
            the query itself is NOT filtered (``scope`` should be ``None``
            in this case) but every fetched row is checked against this
            scope and a would-drop count is logged — never used to alter
            the returned text.
        user_id: Identity's stable id, for the observe-mode log line only.
        record_access: Count every injected name-matched fact as used
            (``access_count`` and ``last_accessed``, the decay and prune
            inputs). The write is deferred off the warm-up's critical path and
            never fails it; pass False for a caller that must have no side
            effects. Graph lines are not counted, as in ``search_memory``.
        sender_person_id: The sender's CRM person, when known: its linked
            entity seeds the graph. Not a reader.
        reader_person_id: The person the run serves in their own
            conversation (``robothor.engine.private_recall``), the one reader
            whose private evidence the walk may cross; a restricted ``scope``
            keeps it only when it is the scope's person. ``None``: shared only.

    Every candidate's facts come from one statement
    (``_fetch_entity_facts_batched``).

    Budget: max 1000 chars. Stays synchronous (no async search_facts) so it can
    run inside the sync warmup path; recency awareness is done in SQL.
    """
    from robothor.identity.scope import log_would_drop, rows_dropped_by_scope

    v2 = _warmup_recall_v2_enabled()
    candidates = _extract_entity_candidates(user_message, lowercase_ok=v2)

    # Graph lines first; today's name-matched lines fill the rest of the same
    # budget, so a graph result never hides the facts about the people the
    # message names. With no graph result the section is exactly today's.
    lines = ["--- RELEVANT CONTEXT ---"]
    chars_used = 0
    shown: set[str] = set()
    _would_drop = 0
    injected: list[dict[str, Any]] = []

    if include_graph is None:
        include_graph = WARMUP_GRAPH_DEFAULT
    graph_rows = (
        _graph_entity_lines(
            user_message,
            tenant_id,
            exclude_names,
            scope,
            sender_person_id,
            _candidate_phrases(user_message, lowercase_ok=v2),
            reader_person_id=reader_person_id,
        )
        if include_graph
        else []
    )
    for f in graph_rows:
        path = f.get("graph_path") or []
        via = f" [via {' > '.join(path)}]" if f.get("graph_hops") and len(path) > 1 else ""
        line = f"- {f['fact_text']}{via}"
        if chars_used + len(line) > MAX_ENTITY_CONTEXT_CHARS:
            break
        lines.append(line)
        chars_used += len(line)
        shown.add(f["fact_text"])
    if observe_scope_obj is not None and graph_rows:
        _would_drop += rows_dropped_by_scope(graph_rows, observe_scope_obj)

    if exclude_names:
        excluded = {n.lower() for n in exclude_names if n}
        candidates = [c for c in candidates if c.lower() not in excluded]

    if candidates:
        from psycopg2.extras import RealDictCursor

        from robothor.db import get_connection

        # Restricted is passed on its own: a restricted caller with no linked
        # person must still be filtered (to facts about no one), not treated
        # as unrestricted because its person id is None.
        restricted = scope is not None and scope.restricted
        scope_person_id = scope.person_id if restricted and scope is not None else None

        # V2 looks at a few more candidates (lowercase queries are noisier)
        # and ranks by a recency/importance blend; legacy keeps the
        # importance-only sort.
        max_candidates = 5 if v2 else 3

        with get_connection() as conn:
            cur = conn.cursor(cursor_factory=RealDictCursor)

            fetched = _fetch_entity_facts_batched(
                cur, candidates[:max_candidates], tenant_id, v2, restricted, scope_person_id
            )
            for rows in fetched:
                if observe_scope_obj is not None:
                    _would_drop += rows_dropped_by_scope(rows, observe_scope_obj)
                for f in rows:
                    if f["fact_text"] in shown:
                        continue
                    line = f"- {f['fact_text']}"
                    if chars_used + len(line) > MAX_ENTITY_CONTEXT_CHARS:
                        break
                    lines.append(line)
                    chars_used += len(line)
                    shown.add(f["fact_text"])
                    injected.append(f)

    if record_access and injected:
        _record_injected_facts(injected, tenant_id)

    if observe_scope_obj is not None and _would_drop > 0:
        log_would_drop(
            tool_name="warmup:entity_context",
            user_id=user_id,
            scope=observe_scope_obj,
            dropped=_would_drop,
            table="memory_facts",
        )

    return "\n".join(lines) if len(lines) > 1 else ""


def _record_injected_facts(rows: list[dict[str, Any]], tenant_id: str) -> None:
    """Count facts warm-up injected as used, off the warm-up's critical path.

    A row with an ``id`` (the legacy fetch) is recorded by id. The v2 fetch,
    ``entity_facts_for_candidates`` (migration 166), returns no id, so its rows
    are found by their active ``(tenant_id, content_hash)`` pair, hashed over
    the same fields the stored hash covers, ``person_id`` included. Returning
    ids from that function needs a migration. Best-effort: a failure is logged
    and the recall is returned unchanged.
    """
    try:
        from robothor.memory.drift import compute_fact_hash
        from robothor.memory.outcomes import record_fact_access

        ids = [int(r["id"]) for r in rows if r.get("id")]
        hashes = [
            compute_fact_hash(
                r["fact_text"],
                tenant_id=tenant_id,
                category=r.get("category") or "",
                person_id=str(r["person_id"]) if r.get("person_id") else None,
            )
            for r in rows
            if not r.get("id") and r.get("fact_text")
        ]
        _defer_write(record_fact_access, tenant_id, fact_ids=ids, content_hashes=hashes)
    except Exception as e:
        logger.warning("Warmup could not schedule fact access recording: %s", e)


def _fetch_entity_facts_batched(
    cur: Any,
    candidates: list[str],
    tenant_id: str,
    v2: bool,
    restricted: bool,
    scope_person_id: str | None,
) -> list[list[dict[str, Any]]]:
    """Every candidate's top facts in one statement, grouped per candidate in order.

    Per candidate: its active facts in the tenant, at most three, and when
    ``restricted`` only the facts of ``scope_person_id`` and facts about no one
    (with no linked person, facts about no one alone). ``candidate_ordinal`` keeps the extraction order.

    v2 calls ``entity_facts_for_candidates`` (migration 166): the case-blind
    match on idx_facts_entities_lower (migration 109), ranked by a
    recency/importance blend. It is a SECURITY DEFINER function because, as the
    engine's RLS-bound role, the tenant_isolation policy keeps the planner from
    using that index (neither ``lower_entities()`` nor ``&&`` is LEAKPROOF), so
    an inline lookup scanned the tenant's whole fact set per candidate. The
    function enforces the policy's tenant rule itself.

    The legacy path matches the raw array and ranks by importance alone. No
    bare percent sign may appear in its SQL: psycopg2 reads it as a parameter.
    """
    if v2:
        cur.execute(
            "SELECT candidate_ordinal, fact_text, category, importance_score, person_id "
            "FROM entity_facts_for_candidates(%s, %s::text[], %s, %s::uuid)",
            (tenant_id, list(candidates), restricted, scope_person_id),
        )
    else:
        # person_id = NULL matches nothing, so no linked person leaves only
        # the facts about no one.
        scope_clause = "AND (person_id = %s OR person_id IS NULL)" if restricted else ""
        scope_params = (scope_person_id,) if restricted else ()
        cur.execute(
            f"""
            SELECT c.ord AS candidate_ordinal,
                   f.id, f.fact_text, f.category, f.importance_score, f.person_id
            FROM unnest(%s::text[]) WITH ORDINALITY AS c(name, ord)
            CROSS JOIN LATERAL (
                SELECT id, fact_text, category, importance_score, person_id, created_at
                FROM memory_facts
                WHERE is_active = TRUE AND c.name = ANY(entities) AND tenant_id = %s
                  AND scope_kind = 'shared'  -- no reader on this path (migration 191)
                  {scope_clause}
                ORDER BY importance_score DESC, created_at DESC
                LIMIT 3
            ) f
            ORDER BY c.ord, f.importance_score DESC, f.created_at DESC
            """,
            (list(candidates), tenant_id, *scope_params),
        )
    grouped: list[list[dict[str, Any]]] = [[] for _ in candidates]
    for row in cur.fetchall():
        ordinal = int(row["candidate_ordinal"])
        grouped[ordinal - 1].append({k: v for k, v in row.items() if k != "candidate_ordinal"})
    return grouped


def _build_peer_section(peer_agent_ids: list[str], tenant_id: str = DEFAULT_TENANT) -> str:
    """Query peer agent schedules for recent status."""
    if not peer_agent_ids:
        return ""

    from robothor.engine.tracking import get_schedule

    lines = ["--- PEER AGENTS ---"]
    for peer_id in peer_agent_ids:
        try:
            schedule = get_schedule(peer_id, tenant_id=tenant_id)
            if not schedule:
                lines.append(f"{peer_id}: no data")
                continue

            status = schedule.get("last_status", "unknown")
            last_run = schedule.get("last_run_at", "")
            run_str = ""
            if last_run:
                if isinstance(last_run, datetime):
                    now = datetime.now(UTC)
                    delta = (
                        now - last_run.replace(tzinfo=UTC)
                        if last_run.tzinfo is None
                        else now - last_run
                    )
                    hours = delta.total_seconds() / 3600
                    run_str = f" ({hours:.1f}h ago)"
                else:
                    run_str = f" (at {last_run})"

            errors = schedule.get("consecutive_errors", 0)
            err_str = f" [{errors} errors]" if errors else ""

            lines.append(f"{peer_id}: {status}{run_str}{err_str}")
        except Exception as e:
            logger.debug("Failed to get peer schedule for %s: %s", peer_id, e)

    return "\n".join(lines) if len(lines) > 1 else ""


# ── Built-in context hooks (always active) ────────────────────────


_holidays_cache: dict[int, Any] = {}


def _get_us_holidays(year: int) -> Any:
    """Get cached US holidays object for a given year."""
    if year not in _holidays_cache:
        import holidays

        _holidays_cache[year] = holidays.US(years=year)
    return _holidays_cache[year]


def _date_context() -> str | None:
    """Current date, day of week, and upcoming US holidays."""
    from datetime import UTC, datetime, timedelta

    today = datetime.now(tz=UTC).date()
    day_name = today.strftime("%A")
    date_str = today.strftime("%Y-%m-%d")
    result = f"Today: {day_name}, {date_str}"

    # Check for upcoming US holidays (next 7 days)
    try:
        us_holidays = _get_us_holidays(today.year)
        upcoming = []
        for delta in range(8):
            check = today + timedelta(days=delta)
            if check in us_holidays:
                name = us_holidays[check]
                if delta == 0:
                    upcoming.append(f"Today is {name}")
                elif delta == 1:
                    upcoming.append(f"Tomorrow is {name}")
                else:
                    upcoming.append(f"{name} in {delta} days ({check.strftime('%a %b %d')})")
        if upcoming:
            result += "\n" + "; ".join(upcoming)
    except ImportError:
        pass  # holidays package not installed — skip

    return result


def _travel_status() -> str | None:
    """Read travel_status memory block if non-empty."""
    try:
        from robothor.memory.blocks import read_block

        result = read_block("travel_status", tenant_id=current_warmup_tenant())
        content = (
            result.get("content", "") if isinstance(result, dict) else str(result) if result else ""
        )
        if content and content.strip():
            return f"Travel: {content.strip()[:200]}"
    except Exception as e:  # noqa: BLE001 - a context hook never blocks warmup
        logger.debug("Warmup travel_status block unavailable: %s", e)
    return None


def _weather_context() -> str | None:
    """Read weather status file if present."""
    try:
        _ws = Path(os.environ.get("ROBOTHOR_WORKSPACE", str(Path.home() / "robothor")))
        weather_file = _ws / "brain" / "memory" / "weather-status.md"
        if weather_file.exists():
            content = weather_file.read_text().strip()
            if content:
                return f"Weather: {content[:200]}"
    except (OSError, UnicodeDecodeError) as e:
        logger.debug("Warmup weather status unreadable: %s", e)
    return None


def _run_agent_context_hooks(config: AgentConfig, tenant_id: str | None = None) -> str:
    """Run agent-aware context hooks, collecting results."""
    with set_warmup_tenant(tenant_id or _CURRENT_WARMUP_TENANT.get()):
        return _collect_agent_context_hooks(config)


def _collect_agent_context_hooks(config: AgentConfig) -> str:
    results: list[str] = []
    for hook in _AGENT_CONTEXT_HOOKS:
        try:
            start = time.monotonic()
            result = hook(config)
            elapsed = time.monotonic() - start
            if elapsed > 0.1:
                logger.debug("Agent hook %s took %.0fms", hook.__name__, elapsed * 1000)
            if result:
                results.append(result)
        except Exception as e:
            logger.debug("Agent context hook %s failed: %s", hook.__name__, e)
    return "\n".join(results) if results else ""


def _git_status_context(config: AgentConfig) -> str | None:
    """Git repo status for agents with git tools."""
    from robothor.engine.tools.constants import GIT_TOOLS

    agent_tools = set(config.tools_allowed) if config.tools_allowed else set()
    if not agent_tools & GIT_TOOLS:
        return None

    import subprocess

    workspace = Path(os.environ.get("ROBOTHOR_WORKSPACE", str(Path.home() / "robothor")))
    parts: list[str] = []
    try:
        status = subprocess.run(
            ["git", "status", "--short", "--branch"],
            capture_output=True,
            text=True,
            timeout=0.08,
            cwd=str(workspace),
        )
        if status.stdout.strip():
            parts.append(f"Branch & status:\n{status.stdout.strip()}")
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug("Warmup git status skipped: %s", e)
    try:
        log = subprocess.run(
            ["git", "log", "--oneline", "-5"],
            capture_output=True,
            text=True,
            timeout=0.08,
            cwd=str(workspace),
        )
        if log.stdout.strip():
            parts.append(f"Recent commits:\n{log.stdout.strip()}")
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug("Warmup git log skipped: %s", e)
    return "Git:\n" + "\n".join(parts) if parts else None


# Register built-in hooks on import
register_context_hook(_date_context)
register_context_hook(_travel_status)
register_context_hook(_weather_context)
register_agent_context_hook(_git_status_context)

from robothor.engine.thread_pool import _thread_pool_context  # noqa: E402

register_agent_context_hook(_thread_pool_context)

# Live engine uptime, version and 24h model reach. Registered here rather than
# implemented here: an agent's only source of truth about its own host used to
# be semantic memory, which held a nine-day-old undated sentence and re-asserted
# it as present tense. See robothor/engine/host_state.py for the incident.
from robothor.engine.host_state import host_state_context  # noqa: E402

register_agent_context_hook(host_state_context)
