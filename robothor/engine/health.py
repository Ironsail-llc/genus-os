"""
Health endpoint — lightweight FastAPI app for monitoring.

GET /health returns daemon status, scheduler running, bot connected,
and last run per agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import os
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any

from robothor import __version__
from robothor.engine.models import TriggerType
from robothor.engine.sanitize import sanitize_log
from robothor.engine.startup import startup_ms

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI

    from robothor.engine.config import EngineConfig
    from robothor.engine.runner import AgentRunner

# `Request` has to be a MODULE global, and importing it must not require the
# optional `api` extra.
#
# This file sets `from __future__ import annotations`, so every annotation in
# it is a string, and FastAPI resolves a handler's annotations against its
# module globals. `Request` was imported inside `create_health_app`, so the
# string never resolved, and FastAPI's fallback for an unrecognised annotation
# is "treat it as a query parameter" — which made `request` a REQUIRED query
# field and rejected the call before the handler ran. Three POST routes
# answered 422 to every caller: /api/agents/{id}/trigger (the in-engine "fire
# now" the benchmark-runner flow was built for), /api/runs/{id}/resume and
# /api/workflows/{id}/execute. Nothing noticed because the tests for them
# called the handler functions directly, where annotations are never resolved.
#
# The try/except is not defensive noise: `fastapi` lives in the optional `api`
# extra, and `daemon.py` imports this module unconditionally. A base install
# must still be able to import health.py. It can never REACH a route with the
# fallback bound, because `create_health_app` imports FastAPI itself and would
# raise first.
try:
    from fastapi import Request
except ImportError:  # pragma: no cover - only without the `api` extra
    Request = Any  # type: ignore[assignment,misc]

logger = logging.getLogger(__name__)

#: Step columns that are JSONB and go out as JSON, not as their ``str()``.
_STEP_JSON_COLUMNS = frozenset({"tool_input", "tool_output"})


def _display_run_detail(run: dict[str, Any]) -> dict[str, Any]:
    """Bound a display copy. Never rewrite the stored context a worker needs."""
    from robothor.engine.guardrails import redact_secrets
    from robothor.engine.workflow import _capped_json
    from robothor.secrets.redaction import redact_checkpoint_data

    # Use one pass across payloads. A value named only in the original event
    # can be repeated in an error message or an entirely different step.
    run_fields = ("context", "trigger_detail", "error_message")
    step_fields = ("tool_name", "tool_input", "tool_output", "output_text", "error_message")
    payload = {key: run.get(key) for key in run_fields}
    payload["steps"] = [{key: step.get(key) for key in step_fields} for step in run["steps"]]
    safe = redact_secrets(redact_checkpoint_data(payload))
    steps = [
        {**original, **clean}
        for original, clean in zip(run["steps"], safe.pop("steps"), strict=True)
    ]
    safe["context"] = _capped_json(safe["context"])
    return {**run, **safe, "steps": steps}


def _workflow_run_detail(run_id: str, tenant_id: str) -> tuple[int, dict[str, Any]]:
    """``(status, body)`` for ``GET /api/workflows/runs/{run_id}``.

    The step payloads carry whatever the tools saw, so the route needs the
    control capability (``robothor.engine.auth``), reads only this engine's
    tenant, and is sent ``no-store``.
    """
    import uuid

    try:
        uuid.UUID(run_id)
    except ValueError:
        return 404, {"error": "Run not found"}
    try:
        from robothor.db.connection import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """SELECT id, workflow_id, status, trigger_type, trigger_detail,
                          steps_total, steps_completed, steps_failed, steps_skipped,
                          duration_ms, error_message, context,
                          started_at, completed_at
                   FROM workflow_runs WHERE id = %s AND tenant_id = %s""",
                (run_id, tenant_id),
            )
            run_row = cur.fetchone()
            if not run_row:
                return 404, {"error": "Run not found"}
            cols = [d[0] for d in cur.description]
            run_data: dict[str, Any] = {
                c: v if c == "context" or v is None else str(v)
                for c, v in zip(cols, run_row, strict=False)
            }

            cur.execute(
                """SELECT step_id, step_type, status, agent_id, agent_run_id,
                          tool_name, tool_input, tool_output,
                          condition_branch, output_text,
                          error_message, duration_ms, started_at, completed_at
                   FROM workflow_run_steps WHERE run_id = %s
                   ORDER BY created_at""",
                (run_id,),
            )
            step_rows = cur.fetchall()
            step_cols = [d[0] for d in cur.description]
            run_data["steps"] = [
                {
                    c: v if c in _STEP_JSON_COLUMNS or v is None else str(v)
                    for c, v in zip(step_cols, row, strict=False)
                }
                for row in step_rows
            ]
        return 200, _display_run_detail(run_data)
    except Exception:
        logger.exception("Failed to get workflow run")
        return 500, {"error": "Internal server error"}


def validate_engine_auth_configuration() -> None:
    """Fail closed unless the Engine's token-verification mode is safe."""
    from robothor.auth.runtime import validate_auth_configuration

    validate_auth_configuration(
        bind_host=os.environ.get("ROBOTHOR_ENGINE_HOST", "127.0.0.1"),
        require_sso_configuration=False,
    )


def _inference_block() -> dict[str, Any]:
    """Summary of active inference topology, endpoints, and spillover counters."""
    try:
        from robothor.engine.endpoints import inference_status_snapshot

        return inference_status_snapshot()
    except Exception:
        logger.debug("Inference status snapshot unavailable", exc_info=True)
        return {}


def _render_prometheus_metrics() -> Any:
    """Refresh on-scrape gauges and return Prometheus text exposition."""
    from fastapi.responses import PlainTextResponse
    from prometheus_client import generate_latest

    try:
        from robothor.engine.endpoints import inference_profile
        from robothor.engine.metrics import set_inference_profile

        set_inference_profile(str(inference_profile()))
    except Exception:
        logger.debug("Inference profile metric refresh skipped", exc_info=True)

    return PlainTextResponse(generate_latest(), media_type="text/plain; version=0.0.4")


def _execution_lanes_block() -> dict[str, Any]:
    """Lane occupancy for /health. Never raises."""
    try:
        from robothor.engine.lanes import get_lanes

        return get_lanes().snapshot()
    except Exception:
        logger.warning("Execution lanes snapshot failed", exc_info=True)
        return {"available": False}


def _execution_mode_block() -> dict[str, Any]:
    """Which economics are in force, and why we believe the numbers.

    Reported rather than asserted: a capability probe that cannot be inspected
    is indistinguishable from a guess, so every host number carries its source.
    Never raises -- a sensor problem must not take down the health endpoint
    that would be used to diagnose it.
    """
    try:
        from robothor.engine.execution_mode import tracker
        from robothor.engine.host_profile import detect_host_profile
        from robothor.engine.mode_policy import policy_for

        snapshot = tracker().snapshot()
        host = detect_host_profile()
        policy = policy_for(tracker().mode(), host)
        return {
            "available": True,
            **snapshot,
            "host": host.describe(),
            "policy": policy.describe(),
        }
    except Exception:
        logger.warning("Execution-mode block unavailable", exc_info=True)
        return {"available": False}


def _install_engine_auth(app: FastAPI, config: EngineConfig) -> None:
    """Attach the engine-wide authentication boundary.

    NetworkPolicy/ClusterIP isolation remains defence in depth, but every
    non-probe HTTP request must also carry a signed, scoped Genus identity.
    Webhook POSTs are the sole exception, because the webhook handler
    authenticates the exact raw payload with its channel-specific HMAC.

    Lifted out of ``create_health_app`` rather than left inline: this is the
    engine's whole authorization boundary, and it should be findable without
    reading a 1,400-line function to locate the decorator.
    """
    from fastapi import HTTPException
    from fastapi.responses import JSONResponse

    @app.middleware("http")
    async def _authenticate_engine_request(request: Request, call_next: Any) -> Any:
        from robothor.engine.auth import (
            SESSION_NO_LONGER_VALID,
            authenticate_http_request,
            session_stands,
        )

        try:
            context = authenticate_http_request(request, tenant_id=config.tenant_id)
        except HTTPException as error:
            return JSONResponse(
                {"error": str(error.detail)},
                status_code=error.status_code,
            )
        if context is not None:
            # Off the loop: a cache miss is a SELECT.
            if not await asyncio.to_thread(session_stands, context):
                return JSONResponse({"error": SESSION_NO_LONGER_VALID}, status_code=401)
            request.state.auth = context
        return await call_next(request)


def _mount_subsystem_routers(
    app: Any,
    config: EngineConfig,
    runner: AgentRunner | None,
    scheduler: Any = None,
    restore_sessions: bool = True,
    workflow_engine: Any = None,
) -> None:
    """Attach every subsystem that owns its own router.

    Lifted out of ``create_health_app`` so that adding a subsystem is one line
    there instead of another five in the engine's largest function. Imports stay
    inside the body on purpose: each subsystem pulls in its own dependencies,
    and importing all of them at module scope would make a bare
    ``import robothor.engine.health`` load the chat stack, the IDE websocket,
    and the webhook ingress.
    """
    from robothor.engine.dashboards import (
        get_completion_router,
        get_dashboard_router,
        get_public_router,
    )

    # Dashboard endpoints (replaces the brain/ Node.js servers)
    app.include_router(get_dashboard_router())
    app.include_router(get_public_router())
    app.include_router(get_completion_router())

    # Chat + IDE endpoints only exist when there is a runner to serve them
    if runner is not None:
        from robothor.engine.chat import init_chat
        from robothor.engine.chat import router as chat_router
        from robothor.engine.ide import init_ide
        from robothor.engine.ide import router as ide_router

        init_chat(runner, config, restore=restore_sessions)
        app.include_router(chat_router)
        from robothor.engine.chat_steer import router as chat_steer_router

        app.include_router(chat_steer_router)  # /chat/steer, /chat/interrupt
        init_ide(runner, config)
        app.include_router(ide_router)

    # Webhook ingress
    from robothor.engine.webhooks import get_webhook_router

    app.include_router(get_webhook_router())

    # Provider credentials, models, and the test connection. Its own module so
    # the credential surface is findable rather than buried in this file.
    from robothor.engine.admin_providers import register as register_admin_providers

    register_admin_providers(app)

    from robothor.engine.admin_sales_deployment import register as register_sales_deployment

    register_sales_deployment(app, scheduler)

    # Channel status and verify. A channel is an object in THIS process holding
    # this process's credentials, so nothing outside it can ask one whether it
    # is configured or make it prove it works.
    from robothor.engine.admin_channels import register as register_admin_channels

    register_admin_channels(app)

    # Installed plugins, the lockfile, and the reload. Third-party code is
    # imported into THIS process, so only this process knows what loaded and
    # what it refused.
    from robothor.engine.admin_plugins import register as register_admin_plugins

    register_admin_plugins(app)

    # Scheduler reconcile + the registered tool list. The engine owns the job
    # registry, so a manifest written anywhere else only takes effect through
    # this route.
    from robothor.engine.admin_scheduler import register as register_admin_scheduler

    register_admin_scheduler(app, scheduler)

    # The agent fleet's files. The workspace is mounted on THIS process, so the
    # Helm's agent builder reads, writes, validates and runs through here; a
    # bridge with no workspace volume would otherwise see an empty fleet. One
    # engine per tenant cell: a child tenant's builder calls reach its own
    # cell's engine, and ``engine/auth.py`` refuses another tenant's token.
    from robothor.engine.admin_manifests import register as register_admin_manifests

    register_admin_manifests(app, scheduler, runner)

    # Pausing, running and rescheduling a workflow. The workflows and their
    # schedule are objects in THIS process.
    from robothor.engine.admin_workflows import register as register_admin_workflows

    register_admin_workflows(app, workflow_engine, scheduler)

    # Dropping the identity caches. The binding is a row anyone can write; the
    # belief about who a sender IS lives in THIS process for up to 300s, so a
    # revoke from the Helm has to reach here to take effect promptly.
    from robothor.engine.admin_identities import register as register_admin_identities

    register_admin_identities(app)

    # Answering an in-RAM permission escalation. The pending request lives in
    # THIS process, so the bridge has to proxy here rather than write a row.
    from robothor.engine.admin_approvals import register as register_admin_approvals

    register_admin_approvals(app)

    # What an agent can reach: its tools by source and the MCP servers. The
    # registry and the pool are objects in THIS process, so the chat's Tools
    # dialog has to ask here.
    from robothor.engine.admin_tools import register as register_admin_tools

    register_admin_tools(app)

    from robothor.engine.admin_knowledge import register as register_admin_knowledge

    register_admin_knowledge(app)

    # Remote tools: a parent tenant's agent running a tool a plugin here
    # declared remote. The plugins, the registry and the dispatch live in THIS
    # process, so the bridge forwards the parent's call here.
    from robothor.engine.admin_remote_tools import register as register_admin_remote_tools

    register_admin_remote_tools(app)

    # Workspace routes that start runs (a period's edition). The run lives in
    # THIS process; the bridge serves the rest of /api/rooms.
    from robothor.engine.rooms_api import register as register_rooms_api

    register_rooms_api(app)

    # The receiving half of an armed plugin channel. `Channel.inbound_router`
    # has been a declared-and-empty slot since the channel protocol landed, and
    # a channel that receives over HTTP cannot mount itself. Only channels the
    # operator named in ROBOTHOR_CHANNELS are mounted, and only under
    # /api/channels/<name> -- see channels/routers.py for why the second half
    # of that sentence is a security property and not tidiness.
    from robothor.engine.channels.routers import mount_plugin_channel_routers

    mount_plugin_channel_routers(app, runner=runner, tenant_id=config.tenant_id)

    # Uniform fleet circuit-breaker inspection and operator kill-switch API.
    from robothor.engine.routers.breakers import register as register_breakers

    register_breakers(app)

    # A2A v1.0 HTTP+SSE protocol server and process-wide task dispatcher.
    from robothor.engine.a2a_server import register as register_a2a

    register_a2a(app, config, runner)


async def _sales_runtime_readiness(scheduler: Any) -> str:
    runtime = getattr(scheduler, "sales_runtime", None)
    return await runtime.readiness() if runtime is not None else "ok"


async def _fleet_readiness(config: EngineConfig, details: dict[str, Any]) -> str:
    """Readiness for the agent fleet. Broken and absent are different answers.

    This used to build its id set from ``load_all_manifests``, which drops
    every failure bucket identically — so a manifest the schema refused read as
    "agent missing", and the operator was told to re-create an agent whose file
    is sitting right there with a typo in it. The scan knows the difference;
    readiness has to say it.

    ``details`` is the caller's mutable payload extras. A check may only return
    a string, and "1 broken" is a status where "bob" is something to act on.
    """
    import asyncio
    from pathlib import Path

    from robothor.engine.config import load_manifest_dir

    scan = await asyncio.to_thread(load_manifest_dir, config.manifest_dir)
    broken = [f.agent_id or Path(f.filename).stem for f in scan.failures]
    if broken:
        details["broken_agents"] = sorted(broken)
        return f"error:broken:{len(broken)}"

    manifests = list(scan.manifests)
    if not manifests and config.allow_empty_fleet:
        return "ok"

    agent_ids = {str(manifest["id"]) for manifest in manifests}
    if len(agent_ids) < config.min_agent_count:
        raise RuntimeError(
            f"valid agent fleet has {len(agent_ids)} agents; "
            f"requires at least {config.min_agent_count}"
        )

    missing = set(config.required_agent_ids) - agent_ids
    if missing:
        raise RuntimeError(f"required agents missing: {', '.join(sorted(missing))}")
    return "ok"


def _cost_breakdown(tenant_id: str, hours: int) -> dict[str, Any]:
    """The `/costs` body: per-agent spend, with benchmark spend broken out.

    Benchmark spend is real money but it is not agent cost, so it is reported
    alongside and never folded into the agent's number.

    **An unreadable break-out is `None`, never `0`.** `get_agent_stats` reports
    None when it could not read the benchmark rows at all (see
    ``analytics._benchmark_spend``), and coercing that back with ``or 0`` would
    republish as a measurement the number the layer below explicitly refused to
    publish — "this agent ran no benchmarks" when the truth is "I could not
    look". One unreadable agent nulls the fleet totals too: a partial sum
    presented as a total is a wrong number stated confidently.
    """
    from robothor.engine.tracking import get_agent_stats, list_schedules

    total_cost = 0.0
    total_runs = 0
    benchmark_cost = 0.0
    benchmark_runs = 0
    unreadable = False
    breakdown: dict[str, Any] = {}

    for schedule in list_schedules(tenant_id=tenant_id):
        agent_id = schedule["agent_id"]
        stats = get_agent_stats(agent_id, hours=hours, tenant_id=tenant_id)
        runs = int(stats.get("total_runs", 0) or 0)
        cost = float(stats.get("total_cost_usd", 0) or 0)
        total_runs += runs
        total_cost += cost

        bench_runs = stats.get("benchmark_runs")
        bench_cost = stats.get("benchmark_cost_usd")
        if bench_runs is None or bench_cost is None:
            unreadable = True
        else:
            benchmark_runs += int(bench_runs)
            benchmark_cost += float(bench_cost)

        if runs > 0:
            breakdown[agent_id] = {
                "runs": runs,
                "completed": int(stats.get("completed", 0) or 0),
                "failed": int(stats.get("failed", 0) or 0),
                "timeouts": int(stats.get("timeouts", 0) or 0),
                "avg_duration_ms": int(stats.get("avg_duration_ms", 0) or 0),
                "total_input_tokens": int(stats.get("total_input_tokens", 0) or 0),
                "total_output_tokens": int(stats.get("total_output_tokens", 0) or 0),
                "total_cost_usd": round(cost, 6),
                "benchmark_runs": int(bench_runs) if bench_runs is not None else None,
                "benchmark_cost_usd": (
                    round(float(bench_cost), 6) if bench_cost is not None else None
                ),
            }

    return {
        "hours": hours,
        "total_runs": total_runs,
        "total_cost_usd": round(total_cost, 6),
        "benchmark_runs": None if unreadable else benchmark_runs,
        "benchmark_cost_usd": None if unreadable else round(benchmark_cost, 6),
        # Said outright, because a null reads as "nothing" to anyone not
        # expecting it. The tracking layer logs an ERROR naming this endpoint.
        "benchmark_spend_unreadable": unreadable,
        "agents": breakdown,
    }


def create_health_app(
    config: EngineConfig,
    runner: AgentRunner | None = None,
    workflow_engine: Any = None,
    scheduler: Any = None,
    restore_sessions: bool = True,
) -> Any:
    """Create a lightweight FastAPI health app.

    ``restore_sessions=False`` skips the synchronous webchat session restore;
    :func:`serve_health` then restores them in a thread before it serves.
    """
    from fastapi import FastAPI

    app = FastAPI(title="Genus OS Agent Engine", docs_url=None, redoc_url=None)

    _install_engine_auth(app, config)
    _mount_subsystem_routers(app, config, runner, scheduler, restore_sessions, workflow_engine)

    # ── Buddy / KAIROS / Extensions API routes ───────────────────────────

    @app.get("/api/buddy/stats")
    async def buddy_stats() -> dict[str, Any]:
        """Fleet achievement snapshot — aggregated goal satisfaction, not RPG."""
        from robothor.engine.buddy import BuddyEngine

        engine = BuddyEngine()
        fleet = engine.compute_daily_stats()
        current_streak, longest_streak = engine.get_streak()
        return {
            "stat_date": fleet.stat_date.isoformat(),
            # null when nothing could be measured — never a fabricated 0.
            "fleet_achievement_score": fleet.fleet_achievement_score,
            "coverage": {
                "agents_measured": fleet.agents_measured,
                "agents_total": fleet.agents_total,
            },
            "streak": {"current": current_streak, "longest": longest_streak},
            "today": {"tasks": fleet.tasks_completed},
            "agents": [
                {
                    "agent_id": s.agent_id,
                    "achievement_score": s.achievement_score,
                    "rating": s.rating,
                    "measured": s.measured,
                    "satisfied_goals": s.satisfied_goals,
                    "breached_goals": s.breached_goals,
                    "rank": s.rank,
                }
                for s in fleet.per_agent
            ],
        }

    @app.get("/api/buddy/history")
    async def buddy_history(days: int = 7) -> dict[str, Any]:
        """Fleet achievement history for the last N days."""
        days = max(1, min(days, 365))
        from robothor.db.connection import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT stat_date, tasks_completed, achievement_score,
                       current_streak_days
                FROM buddy_stats
                ORDER BY stat_date DESC
                LIMIT %s
                """,
                (days,),
            )
            rows = cur.fetchall()
        return {
            "days": [
                {
                    "date": str(r[0]),
                    "tasks": r[1],
                    "achievement_score": r[2],
                    "streak": r[3],
                }
                for r in rows
            ]
        }

    @app.get("/api/buddy/agents")
    async def buddy_agents() -> dict[str, Any]:
        """Fleet leaderboard — agents ranked by achievement_score (goals.py)."""
        try:
            from robothor.engine.buddy import BuddyEngine

            scores = BuddyEngine().compute_fleet_scores()
            return {
                "agents": [
                    {
                        "rank": s.rank,
                        "agentId": s.agent_id,
                        "achievementScore": s.achievement_score,
                        "rating": s.rating,
                        "measured": s.measured,
                        "satisfiedGoals": s.satisfied_goals,
                        "breachedGoals": s.breached_goals,
                        "statDate": s.stat_date.isoformat(),
                    }
                    for s in scores
                ]
            }
        except Exception as e:
            logger.warning("Failed to load buddy agents leaderboard: %s", e)
            return {"agents": [], "error": "Failed to load leaderboard"}

    @app.get("/api/buddy/agents/{agent_id}")
    async def buddy_agent_history(agent_id: str, days: int = 14) -> dict[str, Any]:
        """Per-agent achievement history for sparkline/trend charts."""
        days = max(1, min(days, 365))
        try:
            from robothor.db.connection import get_connection

            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    """
                    SELECT stat_date, achievement_score, tasks_completed
                    FROM agent_buddy_stats
                    WHERE agent_id = %s
                    ORDER BY stat_date DESC
                    LIMIT %s
                    """,
                    (agent_id, days),
                )
                rows = cur.fetchall()
            return {
                "agentId": agent_id,
                "days": [
                    {
                        "date": str(r[0]),
                        "achievementScore": r[1],
                        "tasks": r[2],
                    }
                    for r in rows
                ],
            }
        except Exception as e:
            logger.warning("Failed to load buddy agent history: %s", e)
            return {"agentId": agent_id, "days": [], "error": "Failed to load agent history"}

    @app.get("/api/buddy/ratings")
    async def buddy_ratings() -> dict[str, Any]:
        """Per-agent latest achievement + 7d trend — source of truth for the dashboard."""
        from robothor.db.connection import get_connection

        try:
            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    """
                    SELECT DISTINCT ON (agent_id)
                           agent_id, achievement_score, stat_date
                    FROM agent_buddy_stats
                    WHERE stat_date >= CURRENT_DATE - INTERVAL '1 day'
                      AND achievement_score IS NOT NULL
                    ORDER BY agent_id, stat_date DESC
                    """
                )
                latest = {
                    row[0]: {"score": row[1], "stat_date": str(row[2])} for row in cur.fetchall()
                }

                cur.execute(
                    """
                    SELECT agent_id, stat_date, achievement_score
                    FROM agent_buddy_stats
                    WHERE stat_date >= CURRENT_DATE - INTERVAL '7 days'
                      AND achievement_score IS NOT NULL
                    ORDER BY agent_id, stat_date
                    """
                )
                trend: dict[str, list[dict[str, Any]]] = {}
                for agent_id, stat_date, score in cur.fetchall():
                    trend.setdefault(agent_id, []).append({"date": str(stat_date), "score": score})
            return {
                "agents": [
                    {
                        "agentId": aid,
                        "latestScore": v["score"],
                        "statDate": v["stat_date"],
                        "trend": trend.get(aid, []),
                    }
                    for aid, v in sorted(latest.items(), key=lambda kv: -kv[1]["score"])
                ]
            }
        except Exception as e:
            logger.warning("Failed to load buddy ratings: %s", e)
            return {"agents": [], "error": "internal error"}

    @app.get("/api/buddy/reviews")
    async def buddy_reviews(limit: int = 50, agent_id: str | None = None) -> dict[str, Any]:
        """Recent Buddy reviews — filter optionally by agent."""
        limit = max(1, min(limit, 500))
        from robothor.db.connection import get_connection

        try:
            with get_connection() as conn:
                cur = conn.cursor()
                if agent_id:
                    cur.execute(
                        """
                        SELECT id, agent_id, run_id, rating, categories, feedback,
                               action_items, created_at
                        FROM agent_reviews
                        WHERE reviewer_type = 'buddy' AND agent_id = %s
                        ORDER BY created_at DESC
                        LIMIT %s
                        """,
                        (agent_id, limit),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, agent_id, run_id, rating, categories, feedback,
                               action_items, created_at
                        FROM agent_reviews
                        WHERE reviewer_type = 'buddy'
                        ORDER BY created_at DESC
                        LIMIT %s
                        """,
                        (limit,),
                    )
                rows = cur.fetchall()
            return {
                "reviews": [
                    {
                        "id": str(r[0]),
                        "agentId": r[1],
                        "runId": str(r[2]) if r[2] else None,
                        "rating": r[3],
                        "categories": r[4],
                        "feedback": r[5],
                        "actionItems": list(r[6]) if r[6] else [],
                        "createdAt": r[7].isoformat() if r[7] else None,
                    }
                    for r in rows
                ]
            }
        except Exception as e:
            logger.warning("Failed to load buddy reviews: %s", e)
            return {"reviews": [], "error": "internal error"}

    @app.get("/api/buddy/findings")
    async def buddy_findings() -> dict[str, Any]:
        """Open/in-progress/verifying/resolved/persistent self-improve findings."""
        try:
            from robothor.crm.dal import list_tasks

            open_tasks = list_tasks(
                tags=["self-improve"],
                limit=500,
                exclude_resolved=False,
            )

            def classify(task: dict[str, Any]) -> str | None:
                tags = task.get("tags") or []
                status = (task.get("status") or "").upper()
                # Legacy pre-rebuild tasks (no buddy-baseline marker) are tagged
                # legacy-no-baseline — exclude from the live findings summary.
                if "legacy-no-baseline" in tags:
                    return None
                if task.get("requires_human") or "escalation:3" in tags:
                    return "requires_human"
                if "verified_resolved" in tags:
                    return "resolved"
                if "verify_failed" in tags:
                    return "persistent"
                if status == "DONE":
                    return "verifying"
                if status == "IN_PROGRESS":
                    return "in_progress"
                return "open"

            buckets: dict[str, list[dict[str, Any]]] = {
                "open": [],
                "in_progress": [],
                "verifying": [],
                "resolved": [],
                "persistent": [],
                "requires_human": [],
            }
            for task in open_tasks:
                classification = classify(task)
                if classification is None:
                    continue
                buckets.setdefault(classification, []).append(
                    {
                        "id": str(task.get("id")),
                        "title": task.get("title"),
                        "tags": task.get("tags"),
                        "status": task.get("status"),
                        "priority": task.get("priority"),
                        "createdAt": (
                            task["created_at"].isoformat()
                            if isinstance(task.get("created_at"), datetime)
                            else task.get("created_at")
                        ),
                        "assignedToAgent": task.get("assigned_to_agent"),
                    }
                )
            return {
                "summary": {k: len(v) for k, v in buckets.items()},
                "findings": buckets,
            }
        except Exception as e:
            logger.warning("Failed to load buddy findings: %s", e)
            return {"summary": {}, "findings": {}, "error": "internal error"}

    @app.get("/api/buddy/verifications")
    async def buddy_verifications() -> dict[str, Any]:
        """List of verified tasks with baseline → current → held_7d for auditor."""
        try:
            import re as _re

            from robothor.crm.dal import list_tasks

            pattern = _re.compile(r"<!--\s*buddy-baseline:\s*(\{.*?\})\s*-->", _re.DOTALL)
            verified = list_tasks(
                tags=["verified_resolved"],
                limit=500,
                exclude_resolved=False,
            )
            out = []
            for task in verified:
                body = task.get("body") or ""
                m = pattern.search(body)
                baseline_blob = None
                if m:
                    try:
                        import json as _json

                        baseline_blob = _json.loads(m.group(1))
                    except Exception:
                        baseline_blob = None
                tags = task.get("tags") or []
                held_7d = None
                if "held_7d=true" in tags:
                    held_7d = True
                elif "held_7d=false" in tags:
                    held_7d = False
                out.append(
                    {
                        "id": str(task.get("id")),
                        "title": task.get("title"),
                        "tags": tags,
                        "verifiedAt": (
                            task["updated_at"].isoformat()
                            if isinstance(task.get("updated_at"), datetime)
                            else task.get("updated_at")
                        ),
                        "baseline": baseline_blob,
                        "held7d": held_7d,
                        "requiresHuman": bool(task.get("requires_human")),
                    }
                )
            return {"verifications": out}
        except Exception as e:
            logger.warning("Failed to load buddy verifications: %s", e)
            return {"verifications": [], "error": "internal error"}

    @app.get("/api/buddy/loop-health")
    async def buddy_loop_health(
        open_window_days: int = 30,
        hold_window_days: int = 14,
    ) -> dict[str, Any]:
        """Fleet-level view of the self-improvement loop.

        Returns four metrics derived from `crm_tasks` tags + timestamps
        (no new table, no schema change):

        - `open_breach_count_by_day` — count of non-DONE self-improve tasks
          with created_at on each day, over `open_window_days`. Lets the
          operator see whether the loop's backlog is rising or falling.
        - `time_to_verified_resolved_ms` — p50/p95 latency from
          created_at → verified_at tag. Measures how fast the loop closes
          findings.
        - `escalation_distribution` — count of currently-open tasks at each
          escalation level (0, 1, 2) plus a `requires_human` bucket.
        - `held_7d_rate_rolling_14d` — `held_7d=true / (true + false)` over
          the last `hold_window_days` days (same computation as
          buddy_auditor, exposed as a KPI).
        """
        import re as _re
        from collections import Counter
        from datetime import timedelta
        from statistics import median

        from robothor.crm.dal import list_tasks

        open_window_days = max(1, min(open_window_days, 365))
        hold_window_days = max(1, min(hold_window_days, 365))

        verified_at_re = _re.compile(r"^verified_at:(.+)$")
        escalation_re = _re.compile(r"^escalation:(\d+)$")

        def _parse_verified_at(tags: list[str]) -> datetime | None:
            for t in tags or []:
                m = verified_at_re.match(str(t).strip())
                if not m:
                    continue
                try:
                    parsed = datetime.fromisoformat(m.group(1).strip())
                except ValueError:
                    continue
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                return parsed
            return None

        def _as_dt(value: Any) -> datetime | None:
            if isinstance(value, datetime):
                return value if value.tzinfo else value.replace(tzinfo=UTC)
            return None

        now = datetime.now(UTC)
        try:
            tasks = list_tasks(
                tags=["self-improve"],
                limit=2000,
                exclude_resolved=False,
            )
        except Exception as e:
            logger.warning("loop-health: list_tasks failed: %s", e)
            return {"error": "internal error"}

        # 1) Open breach count by day
        open_cutoff = now - timedelta(days=open_window_days)
        open_by_day: Counter[str] = Counter()
        for t in tasks:
            if (t.get("status") or "").upper() == "DONE":
                continue
            created = _as_dt(t.get("created_at"))
            if created is None or created < open_cutoff:
                continue
            open_by_day[created.date().isoformat()] += 1
        obd = [{"day": day, "count": open_by_day[day]} for day in sorted(open_by_day)]

        # 2) Verification latency (created_at → verified_at tag)
        latencies_ms: list[float] = []
        for t in tasks:
            tags = t.get("tags") or []
            if "verified_resolved" not in tags:
                continue
            verified_at = _parse_verified_at(tags) or _as_dt(t.get("updated_at"))
            created = _as_dt(t.get("created_at"))
            if verified_at is None or created is None:
                continue
            latencies_ms.append((verified_at - created).total_seconds() * 1000)

        def _percentile(values: list[float], pct: float) -> float | None:
            if not values:
                return None
            values_sorted = sorted(values)
            k = max(
                0, min(len(values_sorted) - 1, int(round((pct / 100) * (len(values_sorted) - 1))))
            )
            return float(values_sorted[k])

        latency = {
            "p50_ms": float(median(latencies_ms)) if latencies_ms else None,
            "p95_ms": _percentile(latencies_ms, 95.0),
            "sample_size": len(latencies_ms),
        }

        # 3) Escalation distribution — current state of non-verified tasks
        esc_counts: dict[str, int] = {"0": 0, "1": 0, "2": 0, "requires_human": 0}
        for t in tasks:
            tags = t.get("tags") or []
            if "verified_resolved" in tags:
                continue  # settled state, not an open escalation
            if t.get("requires_human") or "escalation:3" in tags:
                esc_counts["requires_human"] += 1
                continue
            level = 0
            for tag in tags:
                m = escalation_re.match(str(tag).strip())
                if m:
                    level = max(level, int(m.group(1)))
            if level <= 2:
                esc_counts[str(level)] += 1
            else:
                esc_counts["requires_human"] += 1

        # 4) Rolling held_7d rate
        hold_cutoff = now - timedelta(days=hold_window_days)
        held_true = 0
        held_false = 0
        for t in tasks:
            tags = t.get("tags") or []
            if "verified_resolved" not in tags:
                continue
            updated = _as_dt(t.get("updated_at"))
            if updated is None or updated < hold_cutoff:
                continue
            if "held_7d=true" in tags:
                held_true += 1
            elif "held_7d=false" in tags:
                held_false += 1
        scored = held_true + held_false
        hold_rate = (held_true / scored) if scored > 0 else None

        return {
            "open_breach_count_by_day": obd,
            "time_to_verified_resolved_ms": latency,
            "escalation_distribution": esc_counts,
            "held_7d_rate_rolling_14d": {
                "held_true": held_true,
                "held_false": held_false,
                "rate": hold_rate,
                "window_days": hold_window_days,
            },
            "generated_at": now.isoformat(),
        }

    @app.get("/api/reviews/{agent_id}")
    async def api_get_reviews(agent_id: str, days: int = 30) -> dict[str, Any]:
        """Get reviews for an agent."""
        days = max(1, min(days, 365))
        try:
            from robothor.crm.dal import get_reviews

            reviews = get_reviews(agent_id, days=days)
            return {"agentId": agent_id, "reviews": reviews}
        except Exception as e:
            logger.warning("Failed to load reviews for %s: %s", sanitize_log(agent_id), e)
            return {"agentId": agent_id, "reviews": [], "error": "internal error"}

    @app.get("/api/reviews/{agent_id}/summary")
    async def api_review_summary(agent_id: str, days: int = 30) -> dict[str, Any]:
        """Get aggregate review summary for an agent."""
        days = max(1, min(days, 365))
        try:
            from robothor.crm.dal import get_review_summary

            summary = get_review_summary(agent_id, days=days)
            return {"agentId": agent_id, **summary}
        except Exception as e:
            logger.warning("Failed to load review summary for %s: %s", sanitize_log(agent_id), e)
            return {"agentId": agent_id, "count": 0, "error": "internal error"}

    @app.get("/api/dreams")
    async def autodream_runs(limit: int = 10) -> dict[str, Any]:
        """Get recent autoDream runs."""
        limit = max(1, min(limit, 1000))
        from robothor.db.connection import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, mode, started_at, completed_at, duration_ms,
                       facts_consolidated, facts_pruned, insights_discovered,
                       error_message
                FROM autodream_runs
                ORDER BY started_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            rows = cur.fetchall()
        return {
            "dreams": [
                {
                    "id": str(r[0]),
                    "mode": r[1],
                    "started_at": str(r[2]) if r[2] else None,
                    "completed_at": str(r[3]) if r[3] else None,
                    "duration_ms": r[4],
                    "facts_consolidated": r[5],
                    "facts_pruned": r[6],
                    "insights_discovered": r[7],
                    "error": r[8],
                }
                for r in rows
            ]
        }

    @app.get("/api/extensions")
    async def list_extensions() -> dict[str, Any]:
        """List loaded business adapters / extensions."""
        try:
            from robothor.engine.adapters import get_loaded_adapters

            adapters = get_loaded_adapters()
            return {
                "count": len(adapters),
                "extensions": [
                    {
                        "name": a.name,
                        "transport": a.transport,
                        "version": a.version,
                        "author": a.author,
                        "description": a.description,
                        "agents": a.agents,
                    }
                    for a in adapters
                ],
            }
        except Exception:
            logger.exception("Failed to list extensions")
            return {"error": "Internal server error"}

    @app.post("/api/extensions/reload")
    async def reload_extensions() -> dict[str, Any]:
        """Reload adapters from disk."""
        from robothor.engine.adapters import refresh_adapters

        adapters = refresh_adapters()
        return {"reloaded": True, "count": len(adapters)}

    @app.get("/metrics")
    async def metrics() -> Any:
        """Prometheus metrics endpoint."""
        return _render_prometheus_metrics()

    @app.get("/health")
    async def health() -> dict[str, Any]:
        """Health check endpoint."""
        try:
            # Get schedule summary
            schedules = []
            try:
                from robothor.engine.tracking import list_schedules

                schedules = list_schedules(tenant_id=config.tenant_id)
            except Exception:
                logger.warning("Failed to load schedules", exc_info=True)

            agents = {}
            for s in schedules:
                agents[s["agent_id"]] = {
                    "enabled": s.get("enabled"),
                    "last_status": s.get("last_status"),
                    "last_run_at": str(s.get("last_run_at", "")),
                    "last_duration_ms": s.get("last_duration_ms"),
                    "consecutive_errors": s.get("consecutive_errors", 0),
                }

            return {
                "status": "healthy",
                "timestamp": datetime.now(UTC).isoformat(),
                "engine_version": __version__,
                "tenant_id": config.tenant_id,
                "bot_configured": bool(config.bot_token),
                "agents": agents,
                "execution_mode": _execution_mode_block(),
                "inference": _inference_block(),
                # Milliseconds this process took to reach READY=1; null before.
                "startup_ms": startup_ms(),
                "execution_lanes": _execution_lanes_block(),
            }
        except Exception:
            logger.exception("Health check failed")
            return {"status": "error", "error": "Internal server error"}

    # Startup state tracking
    _startup_complete = {"ready": False}

    @app.get("/health/startup")
    async def startup() -> Any:
        """Startup probe — returns 503 until initialization is complete."""
        from fastapi.responses import JSONResponse

        if _startup_complete["ready"]:
            return {"status": "started", "service": "engine"}
        return JSONResponse(
            {"status": "starting", "service": "engine"},
            status_code=503,
        )

    @app.get("/live")
    @app.get("/liveness")
    async def liveness() -> dict[str, Any]:
        """Liveness probe — always 200 if the process can serve requests.

        ``/liveness`` remains as a compatibility alias for older operators.
        """
        try:
            from robothor.health_contract import liveness_response

            return liveness_response("engine", __version__)
        except Exception:
            logger.exception("Liveness check failed")
            return {"status": "error", "error": "Internal server error"}

    @app.get("/ready")
    async def readiness() -> Any:
        """Readiness probe — checks all dependencies."""
        from fastapi.responses import JSONResponse

        from robothor.health_contract import readiness_response

        # Filled in by check_fleet and merged into the payload after the checks
        # run. A check can only return a string; "which agents" needs a list,
        # and an id the operator can act on beats a count they cannot.
        readiness_details: dict[str, Any] = {}

        async def check_db() -> str:
            import asyncio

            from robothor.db.connection import get_connection

            def _query() -> None:
                with get_connection() as conn:
                    conn.cursor().execute("SELECT 1")

            await asyncio.to_thread(_query)
            return "ok"

        async def check_schedules() -> str:
            import asyncio

            from robothor.engine.tracking import list_schedules

            await asyncio.to_thread(list_schedules, tenant_id=config.tenant_id)
            return "ok"

        async def check_redis() -> str:
            import redis.asyncio as aioredis

            from robothor.config import get_config

            redis_config = get_config().redis
            client = aioredis.Redis(
                host=redis_config.host,
                port=redis_config.port,
                db=redis_config.db,
                password=redis_config.password or None,
                socket_connect_timeout=2,
                socket_timeout=2,
            )
            try:
                # redis-py's async ping() is typed Awaitable[bool] | bool
                # depending on the client flavour; normalise before awaiting.
                result = client.ping()
                if inspect.isawaitable(result):
                    await result
            finally:
                await client.aclose()
            return "ok"

        async def check_federation() -> str:
            """Federation is ready when every link that says it is running,
            is. An instance with no connections is ready — most are.

            Deliberately reports the gap between "rows exist" and "transport
            attached", because that gap was invisible for five months and
            `federation status` agreed with the wrong answer the whole time.
            """
            import asyncio

            from robothor.federation.connections import load_connections
            from robothor.federation.health import fleet_health

            connections = await asyncio.to_thread(load_connections)
            summary = fleet_health(connections)
            if summary.healthy:
                return "ok"
            broken = [
                f"{c.peer_name or c.id[:12]}: {h.verdict.value}"
                for c, h in summary.links
                if h.alarming
            ]
            raise RuntimeError(
                f"{summary.alarming} of {summary.total} federation link(s) are not "
                f"carrying traffic ({'; '.join(broken)})"
            )

        try:
            checks: dict[str, Any] = {
                "database": check_db,
                "redis": check_redis,
                "schedules": check_schedules,
                "fleet": partial(_fleet_readiness, config, readiness_details),
                "sales_runtime": partial(_sales_runtime_readiness, scheduler),
                "federation": check_federation,
            }
            body, status = await readiness_response(
                "engine", __version__, checks, details=readiness_details
            )
            return JSONResponse(body, status_code=status)
        except Exception:
            logger.exception("Readiness check failed")
            return JSONResponse(
                {"status": "error", "error": "Internal server error"}, status_code=500
            )

    @app.get("/health/timeouts/last-24h")
    async def timeouts_last_24h() -> dict[str, Any]:
        """Per-category breakdown of timeout runs in the last 24h.

        The `reap_category` column (migration 038) gives the true cause of
        each reap event rather than the reaper's generic error_message.
        Helm dashboard reads this to render a meaningful breakdown.

        Returned shape::

            {
                "categories": [
                    {"category": "post_tool_crash", "count": 4,
                     "example_agents": ["buddy", "main"]},
                    ...
                ],
                "total": 12,
                "uncategorized": 3,   # timeouts without reap_category set
                "window_hours": 24,
            }
        """
        from robothor.db.connection import get_connection

        try:
            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    """
                    SELECT
                        reap_category,
                        COUNT(*) AS cnt,
                        array_agg(DISTINCT agent_id) AS agents
                    FROM agent_runs
                    -- Both terminal states. External cancellation moved to
                    -- 'cancelled' (2026-08-27) so resume could find it and the
                    -- timeout RATE could stop counting deploys; filtering on
                    -- 'timeout' alone would have made every interrupted run
                    -- vanish from this panel instead. The rate is where the
                    -- distinction belongs (analytics.GENUINE_TIMEOUT_SQL) --
                    -- the operator's 24h view is where the count belongs.
                    WHERE status IN ('timeout', 'cancelled')
                      AND started_at > NOW() - INTERVAL '24 hours'
                    GROUP BY reap_category
                    ORDER BY cnt DESC
                    """
                )
                rows = cur.fetchall()
        except Exception:
            logger.exception("timeouts_last_24h query failed")
            return {"error": "query failed"}

        categories: list[dict[str, Any]] = []
        uncategorized = 0
        total = 0
        for cat, cnt, agents in rows:
            total += int(cnt or 0)
            if cat is None:
                uncategorized = int(cnt or 0)
                continue
            categories.append(
                {
                    "category": cat,
                    "count": int(cnt or 0),
                    "example_agents": sorted(agents or [])[:5],
                }
            )

        return {
            "categories": categories,
            "total": total,
            "uncategorized": uncategorized,
            "window_hours": 24,
        }

    @app.on_event("startup")
    async def _mark_startup_complete() -> None:
        """Mark startup as complete once FastAPI is serving."""
        from robothor.db.connection import get_connection

        try:
            with get_connection() as conn:
                conn.cursor().execute("SELECT 1")
            _startup_complete["ready"] = True
            logger.info("Engine startup probe: ready")
        except Exception as e:
            logger.warning("Engine startup probe: DB not ready yet — %s", e)

    @app.get("/runs")
    async def list_recent_runs() -> dict[str, Any]:
        """List recent agent runs."""
        try:
            from robothor.engine.tracking import list_runs

            runs = list_runs(limit=20, tenant_id=config.tenant_id)
            return {
                "runs": [
                    {
                        "id": r["id"],
                        "agent_id": r["agent_id"],
                        "status": r["status"],
                        "trigger_type": r["trigger_type"],
                        "duration_ms": r.get("duration_ms"),
                        "model_used": r.get("model_used"),
                        "input_tokens": r.get("input_tokens"),
                        "output_tokens": r.get("output_tokens"),
                        "cache_creation_tokens": r.get("cache_creation_tokens", 0),
                        "cache_read_tokens": r.get("cache_read_tokens", 0),
                        "parent_run_id": str(r["parent_run_id"])
                        if r.get("parent_run_id")
                        else None,
                        "nesting_depth": r.get("nesting_depth", 0),
                        "created_at": str(r.get("created_at", "")),
                    }
                    for r in runs
                ]
            }
        except Exception:
            logger.exception("Failed to list runs")
            return {"error": "Internal server error"}

    @app.get("/api/runs/{run_id}/children")
    async def get_run_children(run_id: str) -> dict[str, Any]:
        """Get direct child runs of a parent run."""
        try:
            from robothor.engine.tracking import get_run_children as _get_children

            children = _get_children(run_id)
            return {
                "parent_run_id": run_id,
                "children": [
                    {
                        "id": c["id"],
                        "agent_id": c["agent_id"],
                        "status": c["status"],
                        "nesting_depth": c.get("nesting_depth", 0),
                        "duration_ms": c.get("duration_ms"),
                        "input_tokens": c.get("input_tokens"),
                        "output_tokens": c.get("output_tokens"),
                        "total_cost_usd": c.get("total_cost_usd"),
                        "started_at": str(c.get("started_at", "")),
                    }
                    for c in children
                ],
            }
        except Exception:
            logger.exception("Failed to get run children")
            return {"error": "Internal server error"}

    @app.get("/api/runs/{run_id}/tree")
    async def get_run_tree(run_id: str) -> dict[str, Any]:
        """Get full execution tree (recursive) for a run."""
        try:
            from robothor.engine.tracking import get_run_tree as _get_tree

            tree = _get_tree(run_id)
            return tree
        except Exception:
            logger.exception("Failed to get run tree")
            return {"error": "Internal server error"}

    @app.get("/api/analytics/threads")
    async def thread_pool_analytics(window_days: int = 7) -> dict[str, Any]:
        """Stage 4 — thread pool metrics (advance rate, question answer rate,
        stall rate, planner override rate)."""
        try:
            from robothor.engine.analytics import thread_pool_metrics

            return thread_pool_metrics(tenant_id=config.tenant_id, window_days=window_days)
        except Exception:
            logger.exception("Failed to compute thread_pool_metrics")
            return {"error": "Internal server error"}

    @app.get("/costs")
    async def costs(hours: int = 24) -> dict[str, Any]:
        """Cost tracking — per-agent breakdown over the last N hours."""
        try:
            return _cost_breakdown(config.tenant_id, hours)
        except Exception:
            logger.exception("Failed to compute costs")
            return {"error": "Internal server error"}

    @app.get("/costs/deep")
    async def costs_deep(hours: int = 24) -> dict[str, Any]:
        """RLM deep reasoning cost tracking — queries runs with deep_reason steps."""
        try:
            from robothor.db.connection import get_connection

            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    """
                    SELECT
                        COUNT(DISTINCT r.id) AS total_calls,
                        COALESCE(SUM(r.total_cost_usd), 0) AS total_cost_usd,
                        COALESCE(AVG(r.total_cost_usd), 0) AS avg_cost_usd,
                        COALESCE(AVG(r.duration_ms / 1000.0), 0) AS avg_duration_s
                    FROM agent_runs r
                    JOIN agent_run_steps s ON s.run_id = r.id
                    WHERE s.step_type = 'deep_reason'
                      AND r.started_at >= NOW() - make_interval(hours => %s)
                      AND r.tenant_id = %s
                    """,
                    (hours, config.tenant_id),
                )
                row = cur.fetchone()
                if row:
                    return {
                        "hours": hours,
                        "total_calls": row[0],
                        "total_cost_usd": round(float(row[1]), 4),
                        "avg_cost_usd": round(float(row[2]), 4),
                        "avg_duration_s": round(float(row[3]), 1),
                    }
                return {
                    "hours": hours,
                    "total_calls": 0,
                    "total_cost_usd": 0,
                    "avg_cost_usd": 0,
                    "avg_duration_s": 0,
                }
        except Exception:
            logger.exception("LLM cost query failed")
            return {"error": "Internal server error"}

    # ── Workflow API endpoints ───────────────────────────────────────

    @app.get("/api/workflows")
    async def list_workflows() -> dict[str, Any]:
        """List loaded workflow definitions, with the triggers in force."""
        if not workflow_engine:
            return {"workflows": []}
        await workflow_engine.edits.reload()
        paused = workflow_engine.edits.paused
        return {
            "workflows": [
                {
                    "id": wf.id,
                    "name": wf.name,
                    "description": wf.description,
                    "version": wf.version,
                    "steps": len(wf.steps),
                    "paused": mark.why() if (mark := paused(wf.id)) else None,
                    "triggers": [
                        {
                            "type": t.type,
                            "stream": t.stream,
                            "event_type": t.event_type,
                            "cron": t.cron,
                            "timezone": t.timezone,
                        }
                        for t in workflow_engine.triggers(wf)
                    ],
                }
                for wf in workflow_engine.list_workflows()
            ]
        }

    @app.get("/api/workflows/{workflow_id}/runs")
    async def list_workflow_runs(workflow_id: str, limit: int = 20) -> dict[str, Any]:
        """List runs for a specific workflow."""
        try:
            from robothor.db.connection import get_connection

            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    """SELECT id, status, trigger_type, trigger_detail,
                              steps_total, steps_completed, steps_failed, steps_skipped,
                              duration_ms, error_message,
                              started_at, completed_at, created_at
                       FROM workflow_runs
                       WHERE workflow_id = %s AND tenant_id = %s
                       ORDER BY created_at DESC LIMIT %s""",
                    (workflow_id, config.tenant_id, limit),
                )
                rows = cur.fetchall()
                cols = [d[0] for d in cur.description]
                return {
                    "runs": [
                        {
                            c: str(v) if v is not None else None
                            for c, v in zip(cols, row, strict=False)
                        }
                        for row in rows
                    ]
                }
        except Exception:
            logger.exception("Failed to list workflow runs")
            return {"error": "Internal server error"}

    @app.get("/api/workflows/runs/{run_id}")
    async def get_workflow_run(run_id: str) -> Any:
        """Workflow run detail with each step's tool name, input, output and error."""
        from fastapi.responses import JSONResponse

        status, body = _workflow_run_detail(run_id, config.tenant_id)
        return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    # ── v2 Enhancement endpoints ─────────────────────────────────────

    @app.post("/api/runs/{run_id}/resume")
    async def resume_run(run_id: str, request: Request) -> dict[str, Any]:
        """Resume a run from its latest checkpoint."""
        if not runner:
            return {"error": "Runner not available"}
        try:
            from robothor.engine.tracking import get_run

            original = get_run(run_id)
            if not original:
                return {"error": f"Run not found: {run_id}"}

            import asyncio

            from robothor.engine.auth import request_context

            auth = request_context(request)
            asyncio.create_task(
                runner.execute(
                    agent_id=original["agent_id"],
                    message="Resume from checkpoint — continue where you left off.",
                    trigger_type=TriggerType.MANUAL,
                    trigger_detail=f"resume:{run_id}",
                    resume_from_run_id=run_id,
                    tenant_id=auth.tenant_id,
                    user_id=auth.user_id,
                    user_role=auth.role,
                )
            )
            return {"status": "resuming", "original_run_id": run_id}
        except Exception:
            logger.exception("Failed to resume run")
            return {"error": "Internal server error"}

    @app.get("/api/runs/active")
    async def list_active_runs() -> dict[str, Any]:
        """List currently-registered live sessions (this worker process only).

        Sourced from the in-process session_registry (Rip 9) — sessions
        don't survive a restart and this reflects only runs live in this
        engine process, not historical runs (see GET /runs for those).
        """
        try:
            from robothor.engine import session_registry

            runs: list[dict[str, Any]] = []
            for run_id in session_registry.active_run_ids():
                session = session_registry.lookup(run_id)
                if session is None:
                    continue
                runs.append(
                    {
                        "run_id": session.run_id,
                        "agent_id": session.run.agent_id,
                        "started_at": session.run.started_at.isoformat()
                        if session.run.started_at
                        else None,
                        "iterations": session._step_counter,
                    }
                )
            return {"runs": runs}
        except Exception:
            logger.exception("Failed to list active runs")
            return {"error": "Internal server error"}

    @app.post("/api/runs/{run_id}/steer")
    async def steer_run(
        run_id: str,
        body: dict[str, Any],
    ) -> dict[str, Any]:
        """Inject a steering message into a live run (it continues, adjusted)."""
        from robothor.engine.interrupt_api import steer_session

        text = str((body or {}).get("text", ""))
        if not text:
            return {"error": "text required"}
        found = steer_session(run_id, text)
        return {"ok": found, "run_id": run_id, "found": found}

    @app.post("/api/runs/{run_id}/interrupt")
    async def interrupt_run(
        run_id: str,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Halt a live run at the next iteration boundary (optional note)."""
        from robothor.engine.interrupt_api import interrupt_session

        message = (body or {}).get("message")
        found = interrupt_session(run_id, message)
        return {"ok": found, "run_id": run_id, "found": found}

    @app.get("/api/v2/stats")
    async def v2_stats(hours: int = 24) -> dict[str, Any]:
        """v2 enhancement stats — guardrail events, budget exhaustions, checkpoints."""
        try:
            from robothor.db.connection import get_connection

            with get_connection() as conn:
                cur = conn.cursor()
                # Guardrail events
                cur.execute(
                    """SELECT guardrail_name, action, COUNT(*)
                       FROM agent_guardrail_events
                       WHERE created_at > NOW() - INTERVAL '%s hours'
                       GROUP BY guardrail_name, action
                       ORDER BY count DESC""",
                    (hours,),
                )
                guardrails = [
                    {"guardrail": r[0], "action": r[1], "count": r[2]} for r in cur.fetchall()
                ]

                # Budget exhaustions
                cur.execute(
                    """SELECT agent_id, COUNT(*)
                       FROM agent_runs
                       WHERE budget_exhausted = TRUE
                         AND created_at > NOW() - INTERVAL '%s hours'
                       GROUP BY agent_id""",
                    (hours,),
                )
                budgets = {r[0]: r[1] for r in cur.fetchall()}

                # Checkpoints
                cur.execute(
                    """SELECT COUNT(*) FROM agent_run_checkpoints
                       WHERE created_at > NOW() - INTERVAL '%s hours'""",
                    (hours,),
                )
                checkpoint_count = cur.fetchone()[0]

                return {
                    "hours": hours,
                    "guardrail_events": guardrails,
                    "budget_exhaustions": budgets,
                    "checkpoints_saved": checkpoint_count,
                }
        except Exception:
            logger.exception("Failed to get v2 stats")
            return {"error": "Internal server error"}

    @app.post("/api/agents/{agent_id}/trigger")
    async def trigger_agent(agent_id: str, request: Request) -> dict[str, Any]:
        """Manually trigger an agent run with TriggerType.MANUAL.

        Added 2026-05-06 for the benchmark-runner verification flow — there
        was no in-engine "fire now" mechanism for agents (only for workflows).
        Reuses the daemon's runner so sub-agent spawning works. The body is
        ``manual_trigger.trigger_agent``, shared with the agent builder's
        ``run`` route.
        """
        from robothor.engine import manual_trigger
        from robothor.engine.auth import request_context

        return await manual_trigger.trigger_agent(
            runner, config.manifest_dir, agent_id, lambda: request_context(request)
        )

    @app.post("/api/workflows/{workflow_id}/execute")
    async def execute_workflow(workflow_id: str, request: Request) -> dict[str, Any]:
        """Manually trigger a workflow execution."""
        if not workflow_engine:
            return {"error": "Workflow engine not available"}

        wf = workflow_engine.get_workflow(workflow_id)
        if not wf:
            return {"error": f"Workflow not found: {workflow_id}"}
        paused = await workflow_engine.edits.pause_of(workflow_id)
        if paused is not None:
            return {"error": paused.why()}

        from robothor.engine import workflow_control
        from robothor.engine.auth import request_context

        auth = request_context(request)
        await workflow_control.start(
            workflow_engine,
            workflow_id,
            wait=0,
            trigger_type="manual",
            trigger_detail="api" if auth.is_service else f"user:{auth.user_id}",
        )
        return {"status": "started", "workflow_id": workflow_id}

    # ── Config + hook introspection endpoints ──────────────────────────

    @app.get("/api/config/explain/{agent_id}")
    async def explain_agent_config(agent_id: str) -> dict[str, Any]:
        import os
        from pathlib import Path

        from robothor.engine.config import explain_config

        _ws = Path(os.environ.get("ROBOTHOR_WORKSPACE", str(Path.home() / "robothor")))
        manifest_dir = _ws / "docs" / "agents"
        workspace = _ws

        result = explain_config(agent_id, manifest_dir, workspace=workspace)
        if not result.get("merged"):
            return {"error": f"Agent '{agent_id}' not found"}
        return result

    @app.get("/api/hooks/metrics")
    async def hook_metrics() -> dict[str, Any]:
        from robothor.engine.hook_registry import get_hook_registry

        registry = get_hook_registry()
        if not registry:
            return {"metrics": {}}

        raw = registry.get_metrics()
        # Convert tuple keys to strings for JSON serialization
        return {
            "metrics": {
                f"{handler}:{event}": {
                    "executions": m.executions,
                    "failures": m.failures,
                    "total_duration_ms": round(m.total_duration_ms, 2),
                    "timeouts": m.timeouts,
                }
                for (handler, event), m in raw.items()
            }
        }

    return app


def _health_server_class() -> type:
    """The ``uvicorn.Server`` this process serves on: one that never touches
    the process's signal dispositions.

    ``Server.serve`` wraps itself in ``capture_signals()``: a ``signal.signal``
    handler for SIGTERM/SIGINT installed over whatever was there, and — on the
    way out — every signal it caught re-raised with ``signal.raise_signal``.
    In a process whose stop is owned by the daemon's loop handler
    (``daemon._install_shutdown_signals``) that is a second delivery of the
    same signal: one SIGTERM from systemd trips the loop's wakeup fd AND
    uvicorn's handler, and ~100 ms later, as ``serve()`` unwinds, uvicorn
    raises it again. On 2026-09-17 the daemon read that echo as a human
    insisting, exited 1 and paged (tests/test_daemon_signal_echo.py).

    uvicorn has no configuration switch for this; overriding the method is the
    supported seam. With it inert the daemon's handler is the process's only
    disposition — the health server keeps answering during the drain and is
    cancelled with the other subsystem tasks at the end of it, exactly like
    the Telegram poller since ``handle_signals=False``. Stop-by-cancel means
    ``Server.shutdown()`` and the ASGI lifespan shutdown never run: a future
    shutdown hook for the health app must be wired into the daemon's drain,
    not registered on the app.

    Built lazily because ``uvicorn`` is imported lazily here, and a module-level
    subclass would move that import to every reader of this module.
    """
    import uvicorn

    class _HealthServer(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self) -> Iterator[None]:
            yield

    return _HealthServer


async def serve_health(
    config: EngineConfig,
    runner: AgentRunner | None = None,
    workflow_engine: Any = None,
    scheduler: Any = None,
    restore_sessions: bool = True,
) -> None:
    """Start the health endpoint server.

    ``restore_sessions=False`` when the caller has already restored the
    webchat sessions (the daemon does, off the loop, before any channel).

    ``scheduler`` is the live :class:`CronScheduler` — threaded through so
    ``POST /api/admin/scheduler/reconcile`` acts on THIS process's job registry
    instead of answering 503 to a Helm that has just written a manifest.
    """
    validate_engine_auth_configuration()

    import uvicorn

    app = create_health_app(
        config,
        runner=runner,
        workflow_engine=workflow_engine,
        scheduler=scheduler,
        restore_sessions=restore_sessions,
    )
    uvi_config = uvicorn.Config(
        app,
        host=os.environ.get("ROBOTHOR_ENGINE_HOST", "127.0.0.1"),
        port=config.port,
        log_level="warning",
    )
    server = _health_server_class()(uvi_config)
    await server.serve()
