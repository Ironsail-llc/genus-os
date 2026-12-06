"""Task-local goal binding; child agents cannot mutate their coordinator's goal."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from robothor.engine.models import AgentConfig, AgentRun, SpawnContext
    from robothor.engine.session import AgentSession
    from robothor.engine.tools.dispatch import ToolContext


# Commands that preserve uncertainty rather than dispatch a new business
# action. The runtime effect ledger lets these through while an earlier
# action is still unresolved; anything else has to wait for readback.
RECOVERY_BOOKKEEPING_ACTIONS = frozenset(
    {"progress", "wait", "block", "pause", "cancel", "reconciled"}
)


@dataclass
class Binding:
    tenant: str
    goal_id: str
    attempt: str
    cost_remaining_usd: float | None = None
    run_id: str = ""
    yield_requested: bool = False
    # Set when the coordinator run itself ended because provider admission
    # refused a request after actual USD spend reached the goal's ceiling.
    admission_refused: bool = False
    runs: dict[str, AgentRun] = field(default_factory=dict)
    monetary_budget: Any = field(default=None, init=False)

    def __post_init__(self) -> None:
        from robothor.engine.runtime.budget import MonetaryBudget

        self.monetary_budget = MonetaryBudget(self.cost_remaining_usd)


binding: ContextVar[Binding | None] = ContextVar("pursuit_goal", default=None)


def attach_run(run: AgentRun) -> None:
    current = binding.get()
    if current:
        current.runs[run.id] = run
    if current and run.trigger_detail == f"goal:{current.goal_id}" and not current.run_id:
        current.run_id = run.id
        from robothor.goals.store import transaction

        with transaction() as cur:
            cur.execute(
                """UPDATE pursuit_goal_attempts SET run_id=%s
                           WHERE tenant_id=%s AND id=%s AND status='running'""",
                (run.id, current.tenant, current.attempt),
            )


def apply_budget(run: AgentRun) -> None:
    """No-op: goals enforce optional USD budgets, never per-run token caps."""
    del run


def budget_hit() -> bool:
    """True only when an optional USD ceiling is set and actual spend reached it."""
    current = binding.get()
    remaining = getattr(current, "cost_remaining_usd", None) if current is not None else None
    if current is None or remaining is None:
        return False
    runs = getattr(current, "runs", {}) or {}
    monetary = getattr(current, "monetary_budget", None)
    cost_spent = max(
        sum(float(r.total_cost_usd or 0.0) for r in runs.values()),
        monetary.spent_usd if monetary is not None else 0.0,
    )
    return bool(cost_spent >= remaining)


def pursuit_yielded(run: AgentRun | None) -> bool:
    current = binding.get()
    return bool(current and run and current.run_id == run.id and current.yield_requested)


def stop_pursuit(session: AgentSession) -> bool:
    return pursuit_yielded(session.run) or stop_at_budget(session)


def stop_at_budget(session: AgentSession) -> bool:
    if not budget_hit():
        return False
    session.run.budget_exhausted = True
    session.record_error("Goal monetary budget (USD) exhausted")
    return True


def admit_tool(name: str, args: dict[str, Any], ctx: ToolContext) -> None:
    # Deferred invocation must obey the underlying tool's read/write contract.
    # The normal dispatcher still enforces its allow-list on the nested call.
    if name == "tool_call":
        from robothor.engine.wrapped_call import unwrap

        name, args = unwrap(args)
    current = binding.get()
    if current is None:
        from robothor.engine.session_registry import lookup
        from robothor.goals.compat import tenant_links_tasks

        session = lookup(ctx.run_id) if ctx.run_id else None
        task_id = getattr(session.run, "task_id", None) if session else None
        task_ids = {task_id, args.get("parent_task_id")}
        # A task can only be gated if some goal linked it. Asking that once
        # per tenant per thirty seconds is what keeps every OTHER agent's
        # every tool call off the database entirely.
        if (
            any(task_ids - {None})
            and tenant_links_tasks(ctx.tenant_id)
            and any(task and not task_runnable(task, ctx.tenant_id) for task in task_ids)
        ):
            raise ValueError("the goal owning this task is inactive")
        return
    from robothor.engine.tools.constants import READONLY_TOOLS
    from robothor.goals.store import transaction

    with transaction() as cur:
        cur.execute(
            """SELECT g.status,g.data,g.lease_id,s.enabled FROM pursuit_goals g
                       LEFT JOIN goal_pursuit_settings s ON s.tenant_id=g.tenant_id
                       WHERE g.tenant_id=%s AND g.id=%s""",
            (current.tenant, current.goal_id),
        )
        row = cur.fetchone()
    if not row or str(row["lease_id"]) != current.attempt or not row["enabled"]:
        raise ValueError("goal execution is no longer authorized")
    if row["status"] in {"paused", "canceled", "blocked"} or budget_hit():
        raise ValueError("goal execution has stopped")
    # wait_seconds is read-only (it changes nothing) but sleeping is not how a
    # goal that has finished its work period ends the turn.
    if row["status"] in {"waiting", "complete", "review"} and (
        name not in READONLY_TOOLS or name == "wait_seconds"
    ):
        raise ValueError("goal has finished this work period; end the turn")
    if (
        row["data"]["recovery_required"]
        and name not in READONLY_TOOLS
        and not (
            name == "update_pursuit_goal" and args.get("action") in RECOVERY_BOOKKEEPING_ACTIONS
        )
    ):
        raise ValueError(
            "inspect previous run results, then record reconciled before taking more actions"
        )


def prepare_task(
    cur: Any, tenant: str, title: str, body: str | None, assigned: str | None
) -> str | None:
    """Deduplicate task creation across retries while holding the caller's transaction."""
    current = binding.get()
    if not current or current.tenant != tenant:
        return None
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("goals:" + tenant,))
    cur.execute(
        """SELECT t.id FROM pursuit_goal_tasks l JOIN crm_tasks t ON t.id=l.task_id AND t.tenant_id=l.tenant_id
                   WHERE l.tenant_id=%s AND l.goal_id=%s AND t.title=%s
                   AND COALESCE(t.body,'')=%s AND t.assigned_to_agent IS NOT DISTINCT FROM %s
                   AND t.deleted_at IS NULL LIMIT 1""",
        (tenant, current.goal_id, title, body or "", assigned),
    )
    row = cur.fetchone()
    if row:
        from robothor.engine.runtime.task_receipts import remember_existing

        remember_existing(tenant, str(row["id"]), cursor=cur)
        return str(row["id"])
    return None


def link_created_task(cur: Any, tenant: str, task_id: str) -> None:
    from robothor.goals.compat import note_task_linked

    current = binding.get()
    if current and current.tenant == tenant:
        cur.execute(
            """INSERT INTO pursuit_goal_tasks(tenant_id,goal_id,task_id) VALUES (%s,%s,%s)
                       ON CONFLICT DO NOTHING""",
            (tenant, current.goal_id, task_id),
        )
        note_task_linked(tenant)


def task_runnable(task_id: str, tenant: str) -> bool:
    from robothor.goals.compat import pursuit_installed
    from robothor.goals.store import transaction

    with transaction() as cur:
        # No migration 126, no goals, so no task can be owned by one.
        if not pursuit_installed(cur):
            return True
        cur.execute("SELECT pursuit_task_runnable(%s::uuid,%s) AS runnable", (task_id, tenant))
        return bool(cur.fetchone()["runnable"])


def initialize_token_budget(
    run: AgentRun, agent_config: AgentConfig, spawn_context: SpawnContext | None = None
) -> None:
    """Resolve tracking, inherited and explicitly requested pursuit budgets once."""
    from robothor.engine.model_registry import compute_token_budget

    auto_budget = compute_token_budget(agent_config.model_primary, agent_config.max_iterations)
    run.token_budget = auto_budget
    if spawn_context and spawn_context.remaining_token_budget > 0:
        run.token_budget = (
            min(auto_budget, spawn_context.remaining_token_budget)
            if auto_budget > 0
            else spawn_context.remaining_token_budget
        )
    apply_budget(run)
