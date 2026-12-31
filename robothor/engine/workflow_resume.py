"""Recheck the record used by completed steps before an approval continues."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any

from robothor.engine.models import (
    StepType,
    WorkflowRun,
    WorkflowStepStatus,
    WorkflowStepType,
)
from robothor.engine.wrapped_call import WRAPPER_TOOL, inner_call

if TYPE_CHECKING:
    from collections.abc import Iterator

    from robothor.engine.config import EngineConfig
    from robothor.engine.models import WorkflowDef, WorkflowStepDef

logger = logging.getLogger(__name__)

_EVIDENCE_FIELDS = (
    "fact",
    "category",
    "via",
    "superseded",
)


def _evidence_digest(row: dict[str, Any], *, origin_observed: bool | None = None) -> str:
    if origin_observed is None:
        origin_observed = "origin" in row
    values = [row.get(field) for field in _EVIDENCE_FIELDS]
    if origin_observed:
        values.append(row.get("origin"))
    return hashlib.sha256(json.dumps(values, sort_keys=True, allow_nan=False).encode()).hexdigest()


def observed_agent_memory(agent_run: Any) -> list[dict[str, Any]] | None:
    """Keep exact observed memory identities and hashes, without another text copy."""
    from robothor.engine.tools.constants import SPAWN_TOOLS

    steps = getattr(agent_run, "steps", None)
    if not isinstance(steps, list):
        return None
    saved: list[dict[str, Any]] = []
    try:
        for step in steps:
            if step.step_type in (StepType.DEEP_REASON, StepType.SPAWN_AGENT):
                return None  # Its internal reads have no per-tool output receipt here.
            name, _ = inner_call(step.tool_name or "", step.tool_input)
            if name in SPAWN_TOOLS:
                return None  # The child agent's reads are not in this step's receipt.
            if name != "search_memory":
                continue
            output = step.tool_output
            rows = output.get("results") if isinstance(output, dict) else None
            if not isinstance(rows, list) or not rows or len(saved) + len(rows) > 64:
                return None
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("fact"), str):
                    return None
                saved.append(
                    {
                        "source": row.get("source"),
                        "id": row.get("id"),
                        "knowledge_id": row.get("knowledge_id"),
                        "version": row.get("version"),
                        "digest_version": 2,
                        "origin_observed": "origin" in row,
                        "digest": _evidence_digest(row),
                    }
                )
    except (AttributeError, TypeError, ValueError, RecursionError):
        return None
    return saved


#: Context key of a run that resumes after an interruption: ``{"owner", "count"}``.
RESUME_KEY = "_resume"


def _saved_search_rows(run: WorkflowRun, workflow: WorkflowDef) -> Iterator[tuple[Any, str | None]]:
    """Read completed native search outputs, including finished parallel branches."""
    from robothor.engine.workflow import STARTED_WITH_KEY

    original = not run.context.get("_resume_step") or (
        bool(workflow.source) and workflow.source == run.context.get(STARTED_WITH_KEY)
    )
    saved = run.context.get("steps", {})
    for step in workflow.steps:
        for action in (step, *step.parallel_steps):
            if action.type != WorkflowStepType.TOOL:
                continue
            name, arguments = inner_call(action.tool_name, action.tool_args)
            if name != "search_memory":
                continue
            entry = saved.get(action.id)
            if not entry or entry.get("status") != WorkflowStepStatus.COMPLETED:
                continue
            output = entry.get("tool_output")
            results = output.get("results") if isinstance(output, dict) else None
            if not isinstance(results, list) or not results:
                yield None, None
                continue
            query = arguments.get("query") if original else None
            literal = query if isinstance(query, str) and "{{" not in query else None
            for row in results:
                yield row, literal


def note_external_read(
    marker: dict[str, Any], step: WorkflowStepDef, rendered: dict[str, Any]
) -> None:
    """Retain the extension's declaration even if it disappears before approval."""
    from robothor.engine.tools.dispatch import builtin_handlers
    from robothor.engine.tools.read_only import declared_read_only_tools

    name, _ = inner_call(step.tool_name, rendered)
    if name not in builtin_handlers() and name in declared_read_only_tools():
        marker.setdefault("read_tools", {})[step.id] = name


def _unverified_external_reads(run: WorkflowRun, workflow: WorkflowDef) -> bool:
    """A completed external read needs a source-specific freshness contract."""
    from robothor.engine.tools.constants import SPAWN_TOOLS
    from robothor.engine.tools.dispatch import builtin_handlers
    from robothor.engine.tools.read_only import declared_read_only_tools

    marker = run.context.get(RESUME_KEY) or {}
    reads = marker.get("read_tools") or {}
    saved = run.context.get("steps") or {}
    if not isinstance(reads, dict) or not isinstance(saved, dict):
        return True
    builtins = builtin_handlers()
    currently_read_only = declared_read_only_tools()
    for step in workflow.steps:
        for action in (step, *step.parallel_steps):
            if action.type != WorkflowStepType.TOOL:
                continue
            entry = saved.get(action.id)
            if not isinstance(entry, dict) or entry.get("status") != WorkflowStepStatus.COMPLETED:
                continue
            name, _ = inner_call(action.tool_name, action.tool_args)
            if name in SPAWN_TOOLS or name == WRAPPER_TOOL or "{{" in name:
                return True
            if name not in builtins and (
                reads.get(action.id) in (name, action.tool_name) or name in currently_read_only
            ):
                return True
    return False


def _current_evidence(cur: Any, tenant_id: str, kind: str, ids: list[int]) -> list[dict[str, Any]]:
    """Read current evidence with the same eligibility required for a new search."""
    from robothor.memory.visibility import shared_only_sql

    if kind == "insight":
        cur.execute(
            """
            SELECT id, insight_text, categories, metadata, 'insight' AS source
              FROM memory_insights
             WHERE tenant_id = %s AND id = ANY(%s) AND is_active AND embedding IS NOT NULL
            """,
            (tenant_id, ids),
        )
        return [dict(row) for row in cur.fetchall()]
    if kind == "episode":
        from robothor.memory.episodes import episode_for_recall

        cur.execute(
            """
            SELECT id, title, summary FROM memory_episodes
             WHERE tenant_id = %s AND id = ANY(%s) AND is_active AND summary_embedding IS NOT NULL
            """,
            (tenant_id, ids),
        )
        return [episode_for_recall(dict(row)) for row in cur.fetchall()]
    if kind != "fact":
        raise ValueError("Unknown saved evidence kind")
    from robothor.memory.facts import _open_dispute_ids

    visible = f"""
        FROM memory_facts
        WHERE tenant_id = %s AND id = ANY(%s)
          AND {shared_only_sql()} AND person_id IS NULL
          AND is_active AND superseded_by IS NULL
          AND (valid_from IS NULL OR valid_from <= now())
          AND (valid_to IS NULL OR valid_to > now())
          AND COALESCE(metadata->'forgotten', 'null'::jsonb) = 'null'::jsonb
    """
    cur.execute(
        f"SELECT id, fact_text, category, confidence, origin, metadata {visible}",
        (tenant_id, ids),
    )
    rows = [dict(row) for row in cur.fetchall()]
    # The text and ID can survive a new dispute. A visible alternative
    # requires reconciliation even when the original result is still active.
    peers = sorted({peer for row in rows for peer in _open_dispute_ids(row)})
    if peers:
        cur.execute(f"SELECT 1 {visible} LIMIT 1", (tenant_id, peers))
        if cur.fetchone():
            return []
    return rows


def _rows_current(cur: Any, tenant_id: str, kind: str, saved: list[dict[str, Any]]) -> bool:
    """Match the displayed native evidence, including edits that retain its ID."""
    from robothor.engine.tools.handlers.memory import _format_results

    ids = sorted({row["id"] for row in saved})
    current = {
        row["id"]: row
        for row in _format_results(_current_evidence(cur, tenant_id, kind, ids), "default")[
            "results"
        ]
    }
    fields = ("fact", "category", "via", "superseded")
    return all(
        (row.get("source") == kind or (kind == "fact" and row.get("source") == "entity_expansion"))
        and row["id"] in current
        and all(row.get(key) == current[row["id"]].get(key) for key in fields)
        and ("origin" not in row or row["origin"] == current[row["id"]].get("origin"))
        for row in saved
    )


def _agent_rows_current(cur: Any, tenant_id: str, saved: list[dict[str, Any]]) -> bool:
    """Reformat current rows through the native reader before comparing hashes."""
    from robothor.engine.tools.handlers.memory import _format_results
    from robothor.knowledge import team

    grouped: dict[str, list[dict[str, Any]]] = {}
    articles: list[dict[str, Any]] = []
    for row in saved:
        source = row.get("source")
        if (
            row.get("digest_version") != 2
            or type(row.get("origin_observed")) is not bool
            or not isinstance(row.get("digest"), str)
            or len(row["digest"]) != 64
        ):
            return False
        if source == "team_knowledge":
            if not isinstance(row.get("knowledge_id"), str) or type(row.get("version")) is not int:
                return False
            articles.append(row)
        elif source in ("fact", "entity_expansion", "insight", "episode"):
            if type(row.get("id")) is not int:
                return False
            kind = source if source in ("insight", "episode") else "fact"
            grouped.setdefault(kind, []).append(row)
        else:
            return False
    for kind, rows in grouped.items():
        ids = sorted({row["id"] for row in rows})
        current = {
            row["id"]: row
            for row in _format_results(_current_evidence(cur, tenant_id, kind, ids), "default")[
                "results"
            ]
        }
        if any(
            row["id"] not in current
            or _evidence_digest(current[row["id"]], origin_observed=row["origin_observed"])
            != row["digest"]
            for row in rows
        ):
            return False
    if not articles:
        return True
    from robothor.engine import services

    if services.get_service("team_knowledge_v1") is not team.team_knowledge:
        return False
    ids = sorted({row["knowledge_id"] for row in articles})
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
        (tenant_id, ids),
    )
    current_articles = {str(row["id"]): row for row in cur.fetchall()}
    for saved_row in articles:
        article = current_articles.get(saved_row["knowledge_id"])
        if not article or article["repeated"] or article["version"] != saved_row["version"]:
            return False
        current_rows = [
            _format_results(
                [
                    {
                        "source": "team_knowledge",
                        "knowledge_id": saved_row["knowledge_id"],
                        "version": article["version"],
                        "fact_text": team.format_search_result(article, related=related),
                        "confidence": 0,
                    }
                ],
                "default",
            )["results"][0]
            for related in (False, True)
        ]
        if all(
            _evidence_digest(row, origin_observed=saved_row["origin_observed"])
            != saved_row["digest"]
            for row in current_rows
        ):
            return False
    return True


def saved_memory_current(
    run: WorkflowRun, workflow: WorkflowDef, config: EngineConfig | None = None
) -> bool:
    """Check the recorded guidance and native evidence before any resumed step."""
    from psycopg2.extras import RealDictCursor

    from robothor.db.connection import get_connection, tenant_scope
    from robothor.engine import services
    from robothor.engine.workflow_guidance import saved_guidance_current
    from robothor.knowledge import team

    try:
        if not saved_guidance_current(run, workflow, run.context.get(RESUME_KEY, {}), config):
            return False
        if _unverified_external_reads(run, workflow):
            return False
    except Exception as exc:
        logger.warning("Cannot check saved workflow guidance (%s)", type(exc).__name__)
        return False

    articles: list[dict[str, Any]] = []
    groups: dict[str, list[dict[str, Any]]] = {}
    questions: dict[str, set[str | None]] = {}
    agent_rows: list[dict[str, Any]] = []
    observed = run.context.get(RESUME_KEY, {}).get("agent_memory", {})
    if not isinstance(observed, dict):
        return False
    for step in workflow.steps:
        for action in (step, *step.parallel_steps):
            entry = run.context.get("steps", {}).get(action.id)
            if (
                action.type != WorkflowStepType.AGENT
                or not entry
                or entry.get("status") != WorkflowStepStatus.COMPLETED
            ):
                continue
            receipt = observed.get(action.id)
            if not isinstance(receipt, list):
                return False
            agent_rows.extend(receipt)
    for row, literal in _saved_search_rows(run, workflow):
        if not isinstance(row, dict):
            return False
        source = row.get("source")
        if source == "team_knowledge":
            article_id = row.get("knowledge_id")
            if not isinstance(article_id, str):
                return False
            questions.setdefault(article_id, set()).add(literal)
            articles.append(row)
            continue
        if source not in ("fact", "entity_expansion", "graph", "insight", "episode"):
            # An unknown result cannot be verified from the native stores.
            return False
        if type(row.get("id")) is not int or not row.get("fact"):
            return False
        kind = source if source in ("insight", "episode") else "fact"
        groups.setdefault(kind, []).append(row)
    if not groups and not articles and not agent_rows:
        return True
    try:
        versions = team.saved_article_versions(articles)
        if versions is None:
            return False
        if versions and services.get_service("team_knowledge_v1") is not team.team_knowledge:
            return False
        with tenant_scope(run.tenant_id), get_connection() as conn:
            cur = conn.cursor(cursor_factory=RealDictCursor)
            if versions and not team.current_articles_match(
                cur, run.tenant_id, versions, questions
            ):
                return False
            if agent_rows and not _agent_rows_current(cur, run.tenant_id, agent_rows):
                return False
            return all(
                _rows_current(cur, run.tenant_id, kind, rows) for kind, rows in groups.items()
            )
    except Exception as exc:
        logger.warning("Cannot check saved workflow sources (%s)", type(exc).__name__)
        return False
