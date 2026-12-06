"""Actual USD spend tracking shared by all runs in a goal attempt.

No pre-request token reservations and no USD-to-token conversion: only actual
provider-reported USD spend counts against an optional ``limit_usd`` ceiling.
When ``limit_usd`` is ``None`` the budget is unlimited; on local ``$0.00``
models ``spent_usd`` stays ``0.0`` and never trips a monetary cap.
"""

from __future__ import annotations

import math
import threading


class MonetaryBudget:
    """Thread-safe actual USD spend tracker for a goal attempt."""

    def __init__(self, limit_usd: float | None = None) -> None:
        if limit_usd is not None:
            if isinstance(limit_usd, bool) or not isinstance(limit_usd, (int, float)):
                raise ValueError("nonnegative finite limit_usd or None required")
            if not math.isfinite(limit_usd) or limit_usd < 0:
                raise ValueError("nonnegative finite limit_usd or None required")
            limit_usd = float(limit_usd)
        self.limit_usd: float | None = limit_usd
        self._spent_usd: float = 0.0
        self._lock = threading.Lock()

    @property
    def spent_usd(self) -> float:
        with self._lock:
            return self._spent_usd

    @property
    def exhausted(self) -> bool:
        if self.limit_usd is None:
            return False
        with self._lock:
            return self._spent_usd >= self.limit_usd

    def check_admitted(self) -> None:
        if self.exhausted:
            raise ValueError("monetary budget exhausted")

    def record_cost(self, cost_usd: float | None) -> None:
        if cost_usd is None:
            return
        if isinstance(cost_usd, bool) or not isinstance(cost_usd, (int, float)):
            return
        value = float(cost_usd)
        if not math.isfinite(value) or value <= 0.0:
            return
        with self._lock:
            self._spent_usd += value
