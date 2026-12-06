"""Durable actual USD spend accounting for goal attempts.

Enforces lease authority and optional monetary (USD) ceilings across goal
families without pre-request token reservations.
"""

from __future__ import annotations

import asyncio
import math
from typing import TYPE_CHECKING, Any

from robothor.db.connection import tenant_scope
from robothor.goals import store
from robothor.goals.model import INACTIVE, cost_budget_of

if TYPE_CHECKING:
    from robothor.engine.runtime.contracts import ExecutionContext


class DurableAttemptBudget:
    def __init__(self, tenant: str, goal_id: str, attempt: str) -> None:
        self.tenant, self.goal_id, self.attempt = tenant, goal_id, attempt

    def _attempt(self, cur: Any) -> dict[str, Any]:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("goals:" + self.tenant,))
        cur.execute(
            """SELECT a.tokens,a.cost_usd,a.status,g.data,g.lease_id,g.lease_until>now() AS live,s.enabled
               FROM pursuit_goal_attempts a JOIN pursuit_goals g
                 ON g.tenant_id=a.tenant_id AND g.id=a.goal_id
               JOIN goal_pursuit_settings s ON s.tenant_id=g.tenant_id
               WHERE a.tenant_id=%s AND a.id=%s AND a.goal_id=%s FOR UPDATE OF a,g""",
            (self.tenant, self.attempt, self.goal_id),
        )
        row = cur.fetchone()
        if not row:
            raise ValueError("goal attempt not found")
        return dict(row)

    @property
    def charged_usd(self) -> float:
        with tenant_scope(self.tenant), store.transaction() as cur:
            return float(self._attempt(cur)["cost_usd"] or 0.0)

    def _authorized_attempt(self, cur: Any) -> dict[str, Any]:
        row = self._attempt(cur)
        goal = row["data"]
        if (
            row["status"] != "running"
            or str(row["lease_id"]) != self.attempt
            or not row["live"]
            or not row["enabled"]
            or goal["status"] not in {"running", "queued"}
        ):
            raise ValueError("goal lease no longer authorizes provider spending")
        if goal["parent_goal_id"]:
            parent = store.locked(cur, self.tenant, goal["parent_goal_id"])
            if parent["status"] in INACTIVE:
                raise ValueError("goal family authority exhausted")
        return dict(row)

    def assert_tool_authorized(self) -> None:
        """Check durable authority again after provider work, before host dispatch."""
        with tenant_scope(self.tenant), store.transaction() as cur:
            row = self._authorized_attempt(cur)
            if row["data"].get("recovery_required"):
                raise ValueError("goal requires reconciliation before business actions")

    @property
    def limit_usd(self) -> float | None:
        with tenant_scope(self.tenant), store.transaction() as cur:
            goal = self._authorized_attempt(cur)["data"]
            family = [goal]
            if goal["parent_goal_id"]:
                family.append(store.locked(cur, self.tenant, goal["parent_goal_id"]))
            limits: list[float] = []
            for g in family:
                cap = cost_budget_of(g)
                if cap is not None:
                    limits.append(max(0.0, cap - float(g.get("cost_usd", 0.0))))
            return min(limits) if limits else None

    def validate_context(self, context: ExecutionContext) -> None:
        with tenant_scope(self.tenant), store.transaction() as cur:
            goal = self._authorized_attempt(cur)["data"]
            if context.parent_goal_id != goal["parent_goal_id"] or context.budget_id != (
                goal["parent_goal_id"] or goal["id"]
            ):
                raise ValueError("goal family identity mismatch")

    def check_admitted(self) -> None:
        with tenant_scope(self.tenant), store.transaction() as cur:
            row = self._authorized_attempt(cur)
            goal = row["data"]
            attempt_cost = float(row["cost_usd"] or 0.0)
            family = [goal]
            if goal["parent_goal_id"]:
                family.append(store.locked(cur, self.tenant, goal["parent_goal_id"]))
            for g in family:
                if g["status"] in INACTIVE:
                    raise ValueError("goal family authority exhausted")
                cap = cost_budget_of(g)
                if cap is not None and float(g.get("cost_usd", 0.0)) + attempt_cost >= cap:
                    raise ValueError("goal family monetary budget exhausted")

    def record_cost(self, cost_usd: float | None) -> None:
        if cost_usd is None:
            return
        if isinstance(cost_usd, bool) or not isinstance(cost_usd, (int, float)):
            raise ValueError("invalid cost_usd")
        value = float(cost_usd)
        if not math.isfinite(value) or value < 0.0:
            raise ValueError("invalid cost_usd")
        with tenant_scope(self.tenant), store.transaction() as cur:
            attempt = self._attempt(cur)
            if attempt["status"] != "running" or str(attempt["lease_id"]) != self.attempt:
                raise ValueError("closed attempt requires explicit usage reconciliation")
            if value == 0.0:
                return
            cur.execute(
                """UPDATE pursuit_goal_attempts SET cost_usd=cost_usd+%s
                   WHERE tenant_id=%s AND id=%s""",
                (value, self.tenant, self.attempt),
            )

    async def check_admitted_async(self) -> None:
        await asyncio.to_thread(self.check_admitted)

    async def record_cost_async(self, cost_usd: float | None) -> None:
        await asyncio.to_thread(self.record_cost, cost_usd)
