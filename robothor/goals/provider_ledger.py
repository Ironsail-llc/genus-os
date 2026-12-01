"""Durable per-request accounting for alternative runtime goal attempts.

Reservations and attempt totals commit before dispatch. Separate processes share
one ledger; constructing a new object never grants a fresh spending allowance.
"""

from typing import Any

from robothor.db.connection import tenant_scope
from robothor.engine.runtime.contracts import ExecutionContext
from robothor.goals import store
from robothor.goals.model import INACTIVE, token_budget_of


class DurableAttemptBudget:
    def __init__(self, tenant: str, goal_id: str, attempt: str) -> None:
        self.tenant, self.goal_id, self.attempt = tenant, goal_id, attempt

    def _attempt(self, cur: Any) -> dict[str, Any]:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("goals:" + self.tenant,))
        cur.execute(
            """SELECT a.tokens,a.status,g.data,g.lease_id,g.lease_until>now() AS live,s.enabled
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
    def charged(self) -> int:
        with tenant_scope(self.tenant), store.transaction() as cur:
            return int(self._attempt(cur)["tokens"])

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
    def limit(self) -> int:
        with tenant_scope(self.tenant), store.transaction() as cur:
            goal = self._authorized_attempt(cur)["data"]
            family = [goal]
            if goal["parent_goal_id"]:
                family.append(store.locked(cur, self.tenant, goal["parent_goal_id"]))
            limits = [token_budget_of(g) - int(g["tokens_used"]) for g in family]
            return min(limits)

    def validate_context(self, context: ExecutionContext) -> None:
        with tenant_scope(self.tenant), store.transaction() as cur:
            goal = self._authorized_attempt(cur)["data"]
            if context.parent_goal_id != goal["parent_goal_id"] or context.budget_id != (
                goal["parent_goal_id"] or goal["id"]
            ):
                raise ValueError("goal family identity mismatch")

    async def value_async(self, name: str) -> int:
        import asyncio

        if name not in {"limit", "charged"}:
            raise ValueError("unsupported budget property")
        return int(await asyncio.to_thread(getattr, self, name))

    async def reserve_async(self, call_id: str, maximum: int) -> None:
        import asyncio

        await asyncio.to_thread(self.reserve, call_id, maximum)

    async def settle_async(self, call_id: str, actual: int | None) -> None:
        import asyncio

        await asyncio.to_thread(self.settle, call_id, actual)

    def reserve(self, call_id: str, maximum: int) -> None:
        if not call_id or type(maximum) is not int or maximum <= 0:
            raise ValueError("call identity and positive bound required")
        with tenant_scope(self.tenant), store.transaction() as cur:
            row = self._authorized_attempt(cur)
            goal = row["data"]
            cur.execute(
                """SELECT call_id,actual,reserved FROM pursuit_goal_provider_reservations
                   WHERE tenant_id=%s AND attempt_id=%s""",
                (self.tenant, self.attempt),
            )
            reservations = cur.fetchall()
            if any(r["call_id"] == call_id for r in reservations):
                raise ValueError("provider call already reserved; do not redispatch")
            # Unlike SharedBudget, which only logs a per-call overrun (the bound
            # is an estimate), this ledger still treats one as fatal. It is not
            # wired into production; align the two before wiring it in.
            if any(r["actual"] is not None and r["actual"] > r["reserved"] for r in reservations):
                raise ValueError("provider overrun closes further admission")
            budgets = [goal]
            if goal["parent_goal_id"]:
                budgets.append(store.locked(cur, self.tenant, goal["parent_goal_id"]))
            total = row["tokens"] + maximum
            if any(
                g["status"] in INACTIVE or g["tokens_used"] + total > token_budget_of(g)
                for g in budgets
            ):
                raise ValueError("goal family budget or authority exhausted")
            cur.execute(
                """INSERT INTO pursuit_goal_provider_reservations
                   (tenant_id,attempt_id,call_id,reserved) VALUES (%s,%s,%s,%s)""",
                (self.tenant, self.attempt, call_id, maximum),
            )
            cur.execute(
                "UPDATE pursuit_goal_attempts SET tokens=%s WHERE tenant_id=%s AND id=%s",
                (total, self.tenant, self.attempt),
            )

    def settle(self, call_id: str, actual: int | None) -> None:
        if actual is not None and (type(actual) is not int or actual < 0):
            raise ValueError("invalid usage")
        overrun = False
        with tenant_scope(self.tenant), store.transaction() as cur:
            attempt = self._attempt(cur)
            cur.execute(
                """SELECT reserved,actual FROM pursuit_goal_provider_reservations
                   WHERE tenant_id=%s AND attempt_id=%s AND call_id=%s FOR UPDATE""",
                (self.tenant, self.attempt, call_id),
            )
            row = cur.fetchone()
            if not row:
                raise ValueError("provider call was not reserved")
            if actual is None:
                return
            if row["actual"] is not None:
                if row["actual"] != actual:
                    raise ValueError("conflicting usage event")
                return
            if attempt["status"] != "running" or str(attempt["lease_id"]) != self.attempt:
                raise ValueError("closed attempt requires explicit usage reconciliation")
            cur.execute(
                """UPDATE pursuit_goal_provider_reservations SET actual=%s
                   WHERE tenant_id=%s AND attempt_id=%s AND call_id=%s""",
                (actual, self.tenant, self.attempt, call_id),
            )
            cur.execute(
                """UPDATE pursuit_goal_attempts SET tokens=tokens+%s
                   WHERE tenant_id=%s AND id=%s""",
                (actual - row["reserved"], self.tenant, self.attempt),
            )
            overrun = actual > row["reserved"]
        # Commit the actual charge before rejecting the response.
        if overrun:
            raise ValueError("provider exceeded reserved bound")
