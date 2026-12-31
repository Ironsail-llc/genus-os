"""Uniform fleet circuit-breakers replacing static daily/pass/turn caps.

Provides two thread-safe, rolling-window circuit-breakers plus canonical
structured logging, Prometheus metrics, and an operator inspection snapshot:

* :class:`AgentErrorBreaker`: per-scope (``agent_id`` or ``workflow:<id>``)
  closed / open / half_open state machine driven by consecutive errors,
  consecutive identical error signatures, and rolling-window error rates.
  Healthy high-volume traffic never trips it. Automatic trips cool down into a
  single-probe half-open state; manual operator kill-switch trips stay open
  until explicitly reset.
* :class:`SpendVelocityBreaker`: rolling 1-hour and 24-hour fleet & per-agent
  USD spend anomaly breaker with per-run high-water de-duplication so tool cost
  deltas and final run totals are never double-counted.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from robothor.engine import budget_stops, metrics
from robothor.engine.log_fields import kv_line, short_reason

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_WHITESPACE_RE = re.compile(r"\s+")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_MAX_RUN_HIGH_WATER = 2000


def _sanitize_log_value(value: Any, max_len: int = 200) -> str:
    """Strip CR/LF and control characters and cap length for safe logging."""
    cleaned = str(value).replace("\r", " ").replace("\n", " ")
    cleaned = _CTRL_CHARS_RE.sub(" ", cleaned).strip()
    return cleaned[:max_len]


def _normalize_error_signature(error: str | None) -> str:
    """Normalize an error string into a stable signature for identical-error streaks."""
    if not error:
        return ""
    cleaned = _WHITESPACE_RE.sub(" ", str(error)).strip().lower()
    return cleaned[:160]


def _elapsed_since_last_run(last_run_at: Any) -> float | None:
    """Return non-negative elapsed wall seconds since ``last_run_at``, or None if unknown."""
    if last_run_at is None:
        return None
    if isinstance(last_run_at, datetime):
        dt = last_run_at if last_run_at.tzinfo is not None else last_run_at.replace(tzinfo=UTC)
        return max(0.0, (datetime.now(UTC) - dt).total_seconds())
    if isinstance(last_run_at, str):
        raw = last_run_at.strip()
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0.0, (datetime.now(UTC) - dt).total_seconds())
    if isinstance(last_run_at, (int, float)):
        return max(0.0, time.time() - float(last_run_at))
    return None


def _workflow_scope(workflow_id: str) -> str:
    """Normalize a workflow identifier into its canonical ``workflow:<id>`` scope."""
    return workflow_id if workflow_id.startswith("workflow:") else f"workflow:{workflow_id}"


def emit_breaker_trip(
    *,
    breaker: str,
    scope: str,
    mode: str,
    reason: str,
    observed: Any,
    limit: Any,
    state: str = "open",
    stateful: bool = True,
) -> None:
    """Emit the canonical structured trip log and update Prometheus metrics.

    Pass ``stateful=False`` for one-shot per-run stops (e.g. ``stuck_loop``,
    ``runaway_cost_cap``) that have no cross-run open/closed recovery lifecycle,
    so they increment the trip counter without latching the state gauge open.
    """
    safe_scope = _sanitize_log_value(scope)
    clean_reason = _sanitize_log_value(short_reason(reason))
    logger.warning(
        "%s",
        kv_line(
            "circuit_breaker_tripped",
            breaker=breaker,
            scope=safe_scope,
            state=state,
            mode=mode,
            reason=clean_reason,
            observed=observed,
            limit=limit,
        ),
        extra={
            "event": "circuit_breaker_tripped",
            "breaker": breaker,
            "scope": safe_scope,
            "state": state,
            "mode": mode,
            "reason": clean_reason,
            "observed": observed,
            "limit": limit,
        },
    )
    metrics.record_circuit_breaker_trip(breaker, safe_scope, mode)
    if stateful:
        metrics.set_circuit_breaker_state(breaker, safe_scope, state)


def emit_breaker_recovery(*, breaker: str, scope: str, reason: str) -> None:
    """Emit the canonical structured recovery log and reset the state gauge."""
    safe_scope = _sanitize_log_value(scope)
    clean_reason = _sanitize_log_value(short_reason(reason))
    logger.info(
        "%s",
        kv_line(
            "circuit_breaker_recovered",
            breaker=breaker,
            scope=safe_scope,
            state="closed",
            reason=clean_reason,
        ),
        extra={
            "event": "circuit_breaker_recovered",
            "breaker": breaker,
            "scope": safe_scope,
            "state": "closed",
            "reason": clean_reason,
        },
    )
    metrics.set_circuit_breaker_state(breaker, safe_scope, "closed")


@dataclass(frozen=True)
class BreakerDecision:
    """Verdict returned by a fleet circuit-breaker check."""

    allowed: bool
    state: str
    mode: str
    breaker: str
    scope: str
    reason: str = ""
    setting: str = ""
    observed: float | int | None = None
    limit: float | int | None = None
    manual: bool = False


@dataclass
class _ScopeState:
    outcomes: deque[tuple[float, bool, str]] = field(default_factory=deque)
    consecutive_errors: int = 0
    consecutive_identical_errors: int = 0
    last_error_signature: str = ""
    state: str = "closed"  # "closed" | "open" | "half_open"
    open_until: float = 0.0
    manual: bool = False
    probe_in_flight: bool = False
    probe_started_at: float = 0.0
    trip_reason: str = ""
    trip_setting: str = ""
    trip_observed: float | int | None = None
    trip_limit: float | int | None = None
    pause_task_created: bool = False


@dataclass
class _PersistedPauseState:
    """Persisted ``agent_schedules.consecutive_errors`` pause state for a schedule key.

    Tracked independently from :class:`_ScopeState` so live hook/sub-schedule
    outcomes on a shared bare ``agent_id`` neither clear a cron schedule's
    persisted pause nor inherit its DB error streak.
    """

    consecutive_errors: int = 0
    threshold: int = 5
    trip_reason: str = ""
    trip_setting: str = "ROBOTHOR_AGENT_BREAKER_CONSECUTIVE_ERRORS"
    pause_task_created: bool = False


def _engine_breaker_settings() -> tuple[int, int, float, int, int, int]:
    """Read dynamic agent-breaker settings with safe defaults."""
    try:
        from robothor.settings import get_settings

        eng = get_settings().engine
        return (
            int(eng.agent_breaker_consecutive_errors),
            int(eng.agent_breaker_identical_errors),
            float(eng.agent_breaker_error_rate),
            int(eng.agent_breaker_min_samples),
            int(eng.agent_breaker_window_seconds),
            int(eng.agent_breaker_cooldown_seconds),
        )
    except Exception:  # noqa: BLE001 - safe defaults when settings unavailable
        return (5, 3, 0.60, 5, 3600, 900)


def _spend_breaker_settings() -> tuple[float, float, float]:
    """Read dynamic spend-velocity breaker settings with safe defaults.

    ``hourly_cost_cap_usd`` is returned for informational snapshot reporting
    only; enforcement applies strictly to ``daily_cost_cap_usd`` and
    ``agent_hourly_cost_cap_usd``.
    """
    try:
        from robothor.settings import get_settings

        prov = get_settings().providers
        return (
            float(prov.hourly_cost_cap_usd),
            float(prov.daily_cost_cap_usd),
            float(prov.agent_hourly_cost_cap_usd),
        )
    except Exception:  # noqa: BLE001 - safe defaults when settings unavailable
        return (5.0, 0.0, 0.0)


class AgentErrorBreaker:
    """Thread-safe per-scope error-rate and streak circuit-breaker."""

    def __init__(
        self,
        *,
        consecutive_error_threshold: int | None = None,
        identical_error_threshold: int | None = None,
        error_rate_threshold: float | None = None,
        min_samples: int | None = None,
        window_seconds: int | None = None,
        cooldown_seconds: int | None = None,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._consecutive_override = consecutive_error_threshold
        self._identical_override = identical_error_threshold
        self._error_rate_override = error_rate_threshold
        self._min_samples_override = min_samples
        self._window_override = window_seconds
        self._cooldown_override = cooldown_seconds
        self._now = now
        self._lock = threading.Lock()
        self._scopes: dict[str, _ScopeState] = {}
        self._persisted_pauses: dict[str, _PersistedPauseState] = {}

    def _config(self) -> tuple[int, int, float, int, int, int]:
        defaults = _engine_breaker_settings()
        return (
            defaults[0] if self._consecutive_override is None else self._consecutive_override,
            defaults[1] if self._identical_override is None else self._identical_override,
            defaults[2] if self._error_rate_override is None else self._error_rate_override,
            defaults[3] if self._min_samples_override is None else self._min_samples_override,
            defaults[4] if self._window_override is None else self._window_override,
            defaults[5] if self._cooldown_override is None else self._cooldown_override,
        )

    def _prune(self, st: _ScopeState, now_ts: float, window_seconds: int) -> None:
        cutoff = now_ts - max(1, window_seconds)
        while st.outcomes and st.outcomes[0][0] < cutoff:
            st.outcomes.popleft()

    def _open_scope(
        self,
        scope: str,
        st: _ScopeState,
        *,
        reason: str,
        setting: str,
        observed: float | int,
        limit: float | int,
        cooldown_seconds: float,
        manual: bool = False,
    ) -> None:
        was_open = st.state == "open" and st.manual == manual
        st.state = "open"
        st.manual = manual
        st.probe_in_flight = False
        st.probe_started_at = 0.0
        st.open_until = (
            float("inf") if manual else self._now() + max(0.001, float(cooldown_seconds))
        )
        st.trip_reason = reason
        st.trip_setting = setting
        st.trip_observed = observed
        st.trip_limit = limit
        if not was_open:
            st.pause_task_created = False
            emit_breaker_trip(
                breaker=budget_stops.AGENT_ERROR_BREAKER,
                scope=scope,
                mode="enforce",
                reason=reason,
                observed=observed,
                limit=limit,
                state="open",
            )

    def check(self, scope: str, *, include_persisted_pause: bool = True) -> BreakerDecision:
        """Evaluate whether ``scope`` may start a run right now.

        Pass ``include_persisted_pause=False`` when checking a parent ``agent_id``
        from a distinct execution path (e.g. heartbeat/worker/hook) so a cron
        job's persisted ``agent_schedules.consecutive_errors`` latch only pauses
        that schedule key without freezing unrelated paths on the same agent.
        """
        _, _, _, _, window_seconds, cooldown_seconds = self._config()
        now_ts = self._now()
        with self._lock:
            st = self._scopes.get(scope)
            pp = self._persisted_pauses.get(scope) if include_persisted_pause else None
            if st is not None:
                self._prune(st, now_ts, window_seconds)
                if st.state == "open" and st.manual:
                    return BreakerDecision(
                        allowed=False,
                        state="open",
                        mode="enforce",
                        breaker=budget_stops.AGENT_ERROR_BREAKER,
                        scope=scope,
                        reason=st.trip_reason,
                        setting=st.trip_setting,
                        observed=st.trip_observed,
                        limit=st.trip_limit,
                        manual=True,
                    )

            if pp is not None:
                return BreakerDecision(
                    allowed=False,
                    state="open",
                    mode="enforce",
                    breaker=budget_stops.AGENT_ERROR_BREAKER,
                    scope=scope,
                    reason=pp.trip_reason,
                    setting=pp.trip_setting,
                    observed=pp.consecutive_errors,
                    limit=pp.threshold,
                    manual=False,
                )

            if st is None:
                return BreakerDecision(
                    allowed=True,
                    state="closed",
                    mode="enforce",
                    breaker=budget_stops.AGENT_ERROR_BREAKER,
                    scope=scope,
                )

            if st.state == "closed":
                return BreakerDecision(
                    allowed=True,
                    state="closed",
                    mode="enforce",
                    breaker=budget_stops.AGENT_ERROR_BREAKER,
                    scope=scope,
                )

            if st.state == "open":
                if not st.manual and now_ts >= st.open_until:
                    st.state = "half_open"
                    st.probe_in_flight = True
                    st.probe_started_at = now_ts
                    if scope not in self._persisted_pauses:
                        metrics.set_circuit_breaker_state(
                            budget_stops.AGENT_ERROR_BREAKER, scope, "half_open"
                        )
                    return BreakerDecision(
                        allowed=True,
                        state="half_open",
                        mode="enforce",
                        breaker=budget_stops.AGENT_ERROR_BREAKER,
                        scope=scope,
                        reason="cooldown elapsed; admitting single probe run",
                        setting=st.trip_setting,
                        observed=st.trip_observed,
                        limit=st.trip_limit,
                        manual=False,
                    )
                return BreakerDecision(
                    allowed=False,
                    state="open",
                    mode="enforce",
                    breaker=budget_stops.AGENT_ERROR_BREAKER,
                    scope=scope,
                    reason=st.trip_reason,
                    setting=st.trip_setting,
                    observed=st.trip_observed,
                    limit=st.trip_limit,
                    manual=st.manual,
                )

            # half_open: allow at most one concurrent probe (with a stale-probe safety TTL)
            probe_ttl = float(max(cooldown_seconds, 60))
            probe_expired = (
                st.probe_in_flight
                and st.probe_started_at > 0.0
                and (now_ts - st.probe_started_at) >= probe_ttl
            )
            if not st.probe_in_flight or probe_expired:
                st.probe_in_flight = True
                st.probe_started_at = now_ts
                return BreakerDecision(
                    allowed=True,
                    state="half_open",
                    mode="enforce",
                    breaker=budget_stops.AGENT_ERROR_BREAKER,
                    scope=scope,
                    reason="admitting single half-open probe run",
                )
            return BreakerDecision(
                allowed=False,
                state="half_open",
                mode="enforce",
                breaker=budget_stops.AGENT_ERROR_BREAKER,
                scope=scope,
                reason="half-open probe already in flight",
                setting=st.trip_setting,
                observed=st.trip_observed,
                limit=st.trip_limit,
            )

    def is_blocked(self, scope: str, *, include_persisted_pause: bool = True) -> bool:
        """Return True when ``scope`` is blocked without mutating state or claiming a probe."""
        _, _, _, _, window_seconds, cooldown_seconds = self._config()
        now_ts = self._now()
        with self._lock:
            if include_persisted_pause and scope in self._persisted_pauses:
                return True
            st = self._scopes.get(scope)
            if st is None:
                return False
            self._prune(st, now_ts, window_seconds)
            if st.state == "closed":
                return False
            if st.state == "open":
                return st.manual or now_ts < st.open_until
            probe_ttl = float(max(cooldown_seconds, 60))
            probe_expired = (
                st.probe_in_flight
                and st.probe_started_at > 0.0
                and (now_ts - st.probe_started_at) >= probe_ttl
            )
            return st.probe_in_flight and not probe_expired

    def release_probe(self, scope: str) -> None:
        """Release an admitted half-open probe slot if the caller did not execute."""
        with self._lock:
            st = self._scopes.get(scope)
            if st is not None and st.state == "half_open":
                st.probe_in_flight = False
                st.probe_started_at = 0.0

    def has_half_open_probe(self, scope: str) -> bool:
        """Return True when ``scope`` is currently in ``half_open`` state."""
        with self._lock:
            st = self._scopes.get(scope)
            return st is not None and st.state == "half_open"

    def sync_persisted_errors(
        self,
        scope: str,
        *,
        consecutive_errors: int,
        last_run_at: Any = None,
        db_error_threshold: int = 5,
    ) -> None:
        """Synchronize persisted ``agent_schedules`` error counts into breaker state.

        Persisted DB schedule pauses stay open until an operator resets the
        schedule (via ``POST /api/breakers/{scope}/reset`` or the Automations
        ``reset-breaker`` endpoint), matching ``agent_schedules.consecutive_errors``
        so slower hourly/daily jobs are never silently unpaused after cooldown.
        Emits a trip at most once per open episode and respects
        ``ROBOTHOR_AGENT_BREAKER_CONSECUTIVE_ERRORS=0`` as disabled.
        """
        _ = last_run_at
        consec_limit, _, _, _, _, _ = self._config()
        threshold = consec_limit if consec_limit >= 0 else db_error_threshold

        with self._lock:
            if threshold <= 0 or consecutive_errors < threshold:
                pp = self._persisted_pauses.pop(scope, None)
                if pp is not None:
                    st = self._scopes.get(scope)
                    if st is None or st.state == "closed":
                        emit_breaker_recovery(
                            breaker=budget_stops.AGENT_ERROR_BREAKER,
                            scope=scope,
                            reason="persisted_schedule_reset",
                        )
                    elif st.state == "half_open":
                        metrics.set_circuit_breaker_state(
                            budget_stops.AGENT_ERROR_BREAKER, scope, "half_open"
                        )
                return

            reason = f"consecutive_errors ({consecutive_errors}/{threshold})"
            pp = self._persisted_pauses.get(scope)
            if pp is not None:
                pp.consecutive_errors = max(pp.consecutive_errors, consecutive_errors)
                pp.threshold = threshold
                pp.trip_reason = reason
                return

            st = self._scopes.get(scope)
            already_open = st is not None and st.state == "open"
            self._persisted_pauses[scope] = _PersistedPauseState(
                consecutive_errors=consecutive_errors,
                threshold=threshold,
                trip_reason=reason,
            )
            if not already_open:
                emit_breaker_trip(
                    breaker=budget_stops.AGENT_ERROR_BREAKER,
                    scope=scope,
                    mode="enforce",
                    reason=reason,
                    observed=consecutive_errors,
                    limit=threshold,
                    state="open",
                )

    def record_outcome(
        self,
        scope: str,
        *,
        ok: bool,
        error: str | None = None,
    ) -> BreakerDecision:
        """Record a run outcome for ``scope`` and update breaker state."""
        (
            consec_limit,
            ident_limit,
            rate_limit,
            min_samples,
            window_seconds,
            cooldown_seconds,
        ) = self._config()
        now_ts = self._now()
        sig = "" if ok else _normalize_error_signature(error)

        with self._lock:
            st = self._scopes.setdefault(scope, _ScopeState())
            self._prune(st, now_ts, window_seconds)

            if ok:
                was_tripped = st.state in ("open", "half_open") and not st.manual
                st.consecutive_errors = 0
                st.consecutive_identical_errors = 0
                st.last_error_signature = ""
                if was_tripped:
                    st.state = "closed"
                    st.open_until = 0.0
                    st.probe_in_flight = False
                    st.probe_started_at = 0.0
                    st.trip_reason = ""
                    st.trip_setting = ""
                    st.trip_observed = None
                    st.trip_limit = None
                    st.pause_task_created = False
                    st.outcomes.clear()
                    st.outcomes.append((now_ts, True, ""))
                    if scope not in self._persisted_pauses:
                        emit_breaker_recovery(
                            breaker=budget_stops.AGENT_ERROR_BREAKER,
                            scope=scope,
                            reason="probe_succeeded",
                        )
                else:
                    st.outcomes.append((now_ts, True, ""))
                return BreakerDecision(
                    allowed=(not st.manual),
                    state=st.state,
                    mode="enforce",
                    breaker=budget_stops.AGENT_ERROR_BREAKER,
                    scope=scope,
                    manual=st.manual,
                )

            # Failure path
            st.outcomes.append((now_ts, False, sig))
            st.consecutive_errors += 1
            if sig and sig == st.last_error_signature:
                st.consecutive_identical_errors += 1
            elif sig:
                st.last_error_signature = sig
                st.consecutive_identical_errors = 1
            else:
                st.last_error_signature = ""
                st.consecutive_identical_errors = 0

            if st.state == "half_open":
                self._open_scope(
                    scope,
                    st,
                    reason=f"half_open probe failed: {short_reason(error or 'unknown error')}",
                    setting=st.trip_setting or "ROBOTHOR_AGENT_BREAKER_COOLDOWN_SECONDS",
                    observed=st.consecutive_errors,
                    limit=consec_limit,
                    cooldown_seconds=cooldown_seconds,
                )
            elif not st.manual:
                self._evaluate_trip(
                    scope,
                    st,
                    consec_limit=consec_limit,
                    ident_limit=ident_limit,
                    rate_limit=rate_limit,
                    min_samples=min_samples,
                    cooldown_seconds=cooldown_seconds,
                )

            return BreakerDecision(
                allowed=(st.state != "open"),
                state=st.state,
                mode="enforce",
                breaker=budget_stops.AGENT_ERROR_BREAKER,
                scope=scope,
                reason=st.trip_reason,
                setting=st.trip_setting,
                observed=st.trip_observed,
                limit=st.trip_limit,
                manual=st.manual,
            )

    def _evaluate_trip(
        self,
        scope: str,
        scope_state: _ScopeState,
        *,
        consec_limit: int,
        ident_limit: int,
        rate_limit: float,
        min_samples: int,
        cooldown_seconds: int,
    ) -> None:
        if ident_limit > 0 and scope_state.consecutive_identical_errors >= ident_limit:
            self._open_scope(
                scope,
                scope_state,
                reason=(
                    f"identical_errors ({scope_state.consecutive_identical_errors}/{ident_limit}): "
                    f"{scope_state.last_error_signature}"
                ),
                setting="ROBOTHOR_AGENT_BREAKER_IDENTICAL_ERRORS",
                observed=scope_state.consecutive_identical_errors,
                limit=ident_limit,
                cooldown_seconds=cooldown_seconds,
            )
            return
        if consec_limit > 0 and scope_state.consecutive_errors >= consec_limit:
            self._open_scope(
                scope,
                scope_state,
                reason=f"consecutive_errors ({scope_state.consecutive_errors}/{consec_limit})",
                setting="ROBOTHOR_AGENT_BREAKER_CONSECUTIVE_ERRORS",
                observed=scope_state.consecutive_errors,
                limit=consec_limit,
                cooldown_seconds=cooldown_seconds,
            )
            return
        total = len(scope_state.outcomes)
        if rate_limit > 0.0 and total >= max(1, min_samples):
            err_count = sum(1 for _, ok_flag, _ in scope_state.outcomes if not ok_flag)
            ratio = err_count / total
            if ratio >= rate_limit:
                self._open_scope(
                    scope,
                    scope_state,
                    reason=(f"error_rate ({err_count}/{total} = {ratio:.2f} >= {rate_limit:.2f})"),
                    setting="ROBOTHOR_AGENT_BREAKER_ERROR_RATE",
                    observed=round(ratio, 4),
                    limit=rate_limit,
                    cooldown_seconds=cooldown_seconds,
                )

    def manual_trip(
        self, scope: str, reason: str = "manual operator kill-switch"
    ) -> dict[str, Any]:
        """Trip the operator manual kill-switch for ``scope`` (ignores cooldown)."""
        with self._lock:
            st = self._scopes.setdefault(scope, _ScopeState())
            self._open_scope(
                scope,
                st,
                reason=reason or "manual operator kill-switch",
                setting="operator_manual_trip",
                observed=1,
                limit=1,
                cooldown_seconds=0,
                manual=True,
            )
            return self._scope_snapshot(scope, st, self._now(), self._config()[4])

    def reset(self, scope: str, reason: str = "operator_reset") -> dict[str, Any]:
        """Explicitly close and clear breaker state for ``scope``."""
        with self._lock:
            st = self._scopes.get(scope)
            pp = self._persisted_pauses.pop(scope, None)
            was_not_closed = pp is not None
            if st is not None:
                was_not_closed = was_not_closed or st.state != "closed" or st.manual
                st.outcomes.clear()
                st.consecutive_errors = 0
                st.consecutive_identical_errors = 0
                st.last_error_signature = ""
                st.state = "closed"
                st.open_until = 0.0
                st.manual = False
                st.probe_in_flight = False
                st.probe_started_at = 0.0
                st.trip_reason = ""
                st.trip_setting = ""
                st.trip_observed = None
                st.trip_limit = None
                st.pause_task_created = False
            if was_not_closed:
                emit_breaker_recovery(
                    breaker=budget_stops.AGENT_ERROR_BREAKER,
                    scope=scope,
                    reason=reason,
                )
            return {
                "scope": scope,
                "state": "closed",
                "manual": False,
                "consecutive_errors": 0,
                "consecutive_identical_errors": 0,
            }

    def mark_pause_task_created(self, scope: str) -> bool:
        """Return True the first time a pause task is requested for the current open cycle."""
        with self._lock:
            st = self._scopes.get(scope)
            pp = self._persisted_pauses.get(scope)
            if st is not None and st.state == "open" and pp is not None:
                if st.pause_task_created or pp.pause_task_created:
                    st.pause_task_created = True
                    pp.pause_task_created = True
                    return False
                st.pause_task_created = True
                pp.pause_task_created = True
                return True
            if pp is not None:
                if pp.pause_task_created:
                    return False
                pp.pause_task_created = True
                return True
            if st is None:
                return True
            if st.pause_task_created:
                return False
            st.pause_task_created = True
            return True

    def _scope_snapshot(
        self,
        scope: str,
        st: _ScopeState | None,
        now_ts: float,
        window_seconds: int,
    ) -> dict[str, Any]:
        pp = self._persisted_pauses.get(scope)
        if st is not None:
            self._prune(st, now_ts, window_seconds)
            total = len(st.outcomes)
            errors = sum(1 for _, ok_flag, _ in st.outcomes if not ok_flag)
            state = st.state
            manual = st.manual
            reason = st.trip_reason
            consec_errors = st.consecutive_errors
            consec_ident = st.consecutive_identical_errors
            remaining: float | None = None
            if st.state == "open":
                remaining = None if st.manual else max(0.0, round(st.open_until - now_ts, 1))
        else:
            total = 0
            errors = 0
            state = "closed"
            manual = False
            reason = ""
            consec_errors = 0
            consec_ident = 0
            remaining = None

        if pp is not None:
            consec_errors = max(consec_errors, pp.consecutive_errors)
            if state != "open":
                state = "open"
                reason = pp.trip_reason
                remaining = None
            elif not manual:
                remaining = None

        return {
            "scope": scope,
            "state": state,
            "mode": "enforce",
            "manual": manual,
            "persisted_pause": pp is not None,
            "reason": reason,
            "consecutive_errors": consec_errors,
            "consecutive_identical_errors": consec_ident,
            "window_total": total,
            "window_errors": errors,
            "error_rate": round(errors / total, 4) if total else 0.0,
            "open_until_remaining_s": remaining,
        }

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """Return a thread-safe live status mapping for every tracked scope."""
        _, _, _, _, window_seconds, _ = self._config()
        now_ts = self._now()
        with self._lock:
            all_scopes = sorted(set(self._scopes.keys()) | set(self._persisted_pauses.keys()))
            return {
                scope: self._scope_snapshot(scope, self._scopes.get(scope), now_ts, window_seconds)
                for scope in all_scopes
            }


class SpendVelocityBreaker:
    """Thread-safe rolling 1h and 24h fleet & per-agent USD spend breaker.

    Enforces only explicit spend-velocity ceilings (``ROBOTHOR_DAILY_COST_CAP_USD``
    and ``ROBOTHOR_AGENT_HOURLY_COST_CAP_USD``, both disabled at ``0.0`` by default).
    The legacy ``ROBOTHOR_HOURLY_COST_CAP_USD`` ($5/hr reporting threshold handled
    by ``pool.py`` / ``admission.py``) is surfaced in :meth:`snapshot` for operator
    visibility and is never turned into a hard stop.
    """

    def __init__(
        self,
        *,
        hourly_cost_cap_usd: float | None = None,
        daily_cost_cap_usd: float | None = None,
        agent_hourly_cost_cap_usd: float | None = None,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._hourly_override = hourly_cost_cap_usd
        self._daily_override = daily_cost_cap_usd
        self._agent_hourly_override = agent_hourly_cost_cap_usd
        self._now = now
        self._lock = threading.Lock()
        self._entries: deque[tuple[float, str, float]] = deque()
        self._run_high_water: OrderedDict[str, float] = OrderedDict()
        self._open_scopes: set[str] = set()

    def _config(self) -> tuple[float, float, float]:
        defaults = _spend_breaker_settings()
        return (
            defaults[0] if self._hourly_override is None else self._hourly_override,
            defaults[1] if self._daily_override is None else self._daily_override,
            defaults[2] if self._agent_hourly_override is None else self._agent_hourly_override,
        )

    def _prune(self, now_ts: float) -> None:
        cutoff = now_ts - 86400.0
        while self._entries and self._entries[0][0] < cutoff:
            self._entries.popleft()

    def _remember_run_cost(self, run_id: str, total_cost: float) -> None:
        self._run_high_water[run_id] = total_cost
        self._run_high_water.move_to_end(run_id)
        while len(self._run_high_water) > _MAX_RUN_HIGH_WATER:
            self._run_high_water.popitem(last=False)

    def record_spend(
        self,
        agent_id: str,
        cost_usd: float,
        *,
        run_id: str | None = None,
        timestamp: float | None = None,
        emit_metric: bool = True,
    ) -> None:
        """Record an incremental USD spend delta in the rolling 24h buffer."""
        if cost_usd <= 0:
            return
        amount = float(cost_usd)
        ts = self._now() if timestamp is None else float(timestamp)
        with self._lock:
            self._prune(ts)
            self._entries.append((ts, str(agent_id or "unknown"), amount))
            if run_id:
                prev = self._run_high_water.get(run_id, 0.0)
                self._remember_run_cost(run_id, prev + amount)
        if emit_metric:
            metrics.record_spend_usd(agent_id, amount)

    def sync_run_cost(self, run_id: str | None, agent_id: str, cumulative_cost_usd: float) -> float:
        """Record only the uncounted delta of a run's cumulative ``total_cost_usd``."""
        if not run_id or cumulative_cost_usd <= 0:
            return 0.0
        total = float(cumulative_cost_usd)
        ts = self._now()
        with self._lock:
            prev = self._run_high_water.get(run_id, 0.0)
            delta = total - prev
            if delta <= 0:
                return 0.0
            self._prune(ts)
            self._entries.append((ts, str(agent_id or "unknown"), delta))
            self._remember_run_cost(run_id, total)
        metrics.record_spend_usd(agent_id, delta)
        return delta

    def seed_from_runs(self, lookback_hours: int = 24, tenant_id: str | None = None) -> int:
        """Best-effort warm-start from recent ``agent_runs`` rows in PostgreSQL."""
        try:
            from robothor.db.connection import get_connection

            hours = max(1, min(int(lookback_hours), 24))
            now_wall = time.time()
            now_mono = self._now()
            query = (
                "SELECT agent_id, total_cost_usd, EXTRACT(EPOCH FROM started_at) "
                "FROM agent_runs "
                "WHERE started_at >= NOW() - (%s * INTERVAL '1 hour') "
                "AND total_cost_usd > 0"
            )
            params: list[Any] = [hours]
            if tenant_id:
                query += " AND tenant_id = %s"
                params.append(tenant_id)
            query += " ORDER BY started_at ASC"

            with get_connection() as conn, conn.cursor() as cur:
                cur.execute(query, params)
                rows = cur.fetchall()

            seeded = 0
            for row in rows:
                agent_id, cost, started_epoch = row[0], float(row[1] or 0.0), float(row[2] or 0.0)
                if cost <= 0:
                    continue
                age = max(0.0, now_wall - started_epoch)
                if age > 86400.0:
                    continue
                self.record_spend(
                    str(agent_id),
                    cost,
                    timestamp=now_mono - age,
                    emit_metric=False,
                )
                seeded += 1
            return seeded
        except Exception:  # noqa: BLE001 - warm-start is best-effort
            logger.debug("SpendVelocityBreaker warm-start skipped", exc_info=True)
            return 0

    def _compute_windows(self, now_ts: float, agent_id: str | None) -> tuple[float, float, float]:
        self._prune(now_ts)
        hour_cutoff = now_ts - 3600.0
        fleet_24h = 0.0
        fleet_1h = 0.0
        agent_1h = 0.0
        for ts, aid, cost in self._entries:
            fleet_24h += cost
            if ts >= hour_cutoff:
                fleet_1h += cost
                if agent_id and aid == agent_id:
                    agent_1h += cost
        return fleet_1h, fleet_24h, agent_1h

    def window_spend(self, agent_id: str | None = None) -> dict[str, float]:
        """Return rolling 1h/24h fleet spend and optional 1h per-agent spend."""
        now_ts = self._now()
        with self._lock:
            fleet_1h, fleet_24h, agent_1h = self._compute_windows(now_ts, agent_id)
        return {
            "fleet_1h_usd": round(fleet_1h, 6),
            "fleet_24h_usd": round(fleet_24h, 6),
            "agent_1h_usd": round(agent_1h, 6),
        }

    def check(self, agent_id: str | None = None) -> BreakerDecision:
        """Evaluate rolling 24h fleet and 1h per-agent spend against configured caps.

        ``ROBOTHOR_HOURLY_COST_CAP_USD`` ($5/hr reporting cap) is intentionally
        not enforced here; it stays observe-only in ``pool.py`` / ``admission.py``.
        """
        _, daily_cap, agent_hourly_cap = self._config()
        if daily_cap <= 0.0 and agent_hourly_cap <= 0.0 and not self._open_scopes:
            return BreakerDecision(
                allowed=True,
                state="closed",
                mode="enforce",
                breaker=budget_stops.SPEND_VELOCITY_CAP,
                scope=agent_id or "fleet",
            )
        now_ts = self._now()
        with self._lock:
            _, fleet_24h, agent_1h = self._compute_windows(now_ts, agent_id)

            breach: tuple[str, str, str, float, float] | None = None
            if agent_id and agent_hourly_cap > 0 and agent_1h >= agent_hourly_cap:
                breach = (
                    agent_id,
                    "ROBOTHOR_AGENT_HOURLY_COST_CAP_USD",
                    f"agent_1h_spend (${agent_1h:.2f} >= ${agent_hourly_cap:.2f})",
                    round(agent_1h, 4),
                    agent_hourly_cap,
                )
            elif daily_cap > 0 and fleet_24h >= daily_cap:
                breach = (
                    "fleet",
                    "ROBOTHOR_DAILY_COST_CAP_USD",
                    f"fleet_24h_spend (${fleet_24h:.2f} >= ${daily_cap:.2f})",
                    round(fleet_24h, 4),
                    daily_cap,
                )

            if breach is not None:
                scope, setting, reason, observed, limit = breach
                is_new = scope not in self._open_scopes
                self._open_scopes.add(scope)
                if is_new:
                    emit_breaker_trip(
                        breaker=budget_stops.SPEND_VELOCITY_CAP,
                        scope=scope,
                        mode="enforce",
                        reason=reason,
                        observed=observed,
                        limit=limit,
                        state="open",
                    )
                return BreakerDecision(
                    allowed=False,
                    state="open",
                    mode="enforce",
                    breaker=budget_stops.SPEND_VELOCITY_CAP,
                    scope=scope,
                    reason=reason,
                    setting=setting,
                    observed=observed,
                    limit=limit,
                )

            # Clear recovered scopes if rolling spend dropped below caps
            recovered = [s for s in self._open_scopes if s == "fleet" or s == agent_id]
            for scope in recovered:
                self._open_scopes.discard(scope)
                emit_breaker_recovery(
                    breaker=budget_stops.SPEND_VELOCITY_CAP,
                    scope=scope,
                    reason="rolling_spend_below_cap",
                )

        return BreakerDecision(
            allowed=True,
            state="closed",
            mode="enforce",
            breaker=budget_stops.SPEND_VELOCITY_CAP,
            scope=agent_id or "fleet",
        )

    def reset(self) -> None:
        """Clear spend buffer and open-scope gauges."""
        with self._lock:
            self._entries.clear()
            self._run_high_water.clear()
            recovered = list(self._open_scopes)
            self._open_scopes.clear()
        for scope in recovered:
            emit_breaker_recovery(
                breaker=budget_stops.SPEND_VELOCITY_CAP,
                scope=scope,
                reason="operator_reset",
            )

    def snapshot(self) -> dict[str, Any]:
        """Return live rolling 1h/24h spend windows and configured caps.

        ``hourly_cost_cap_usd`` is included for operator reporting visibility
        only and does not open the breaker.
        """
        hourly_cap, daily_cap, agent_hourly_cap = self._config()
        now_ts = self._now()
        with self._lock:
            self._prune(now_ts)
            hour_cutoff = now_ts - 3600.0
            fleet_24h = 0.0
            fleet_1h = 0.0
            agents_1h: dict[str, float] = {}
            for ts, aid, cost in self._entries:
                fleet_24h += cost
                if ts >= hour_cutoff:
                    fleet_1h += cost
                    agents_1h[aid] = agents_1h.get(aid, 0.0) + cost
            tripped = bool(
                (daily_cap > 0 and fleet_24h >= daily_cap)
                or (
                    agent_hourly_cap > 0
                    and any(val >= agent_hourly_cap for val in agents_1h.values())
                )
            )
            return {
                "mode": "enforce",
                "state": "open" if tripped else "closed",
                "fleet_1h_usd": round(fleet_1h, 4),
                "fleet_24h_usd": round(fleet_24h, 4),
                "hourly_cost_cap_usd": hourly_cap,
                "daily_cost_cap_usd": daily_cap,
                "agent_hourly_cost_cap_usd": agent_hourly_cap,
                "agents_1h_usd": {k: round(v, 4) for k, v in sorted(agents_1h.items())},
            }


def _model_breakers_snapshot() -> dict[str, dict[str, Any]]:
    """Inspect the process-global ModelBreaker without mutating it."""
    try:
        from robothor.engine.model_breaker import get_model_breaker

        mb = get_model_breaker()
        now_ts = mb.now()
        out: dict[str, dict[str, Any]] = {}
        for model_name, st in sorted(mb._models.items()):
            is_open = bool(st.open_until and now_ts < st.open_until)
            remaining = max(0.0, round(st.open_until - now_ts, 1)) if is_open else 0.0
            out[model_name] = {
                "state": "open" if is_open else "closed",
                "consecutive_failures": int(st.consecutive_failures),
                "open_until_remaining_s": remaining,
            }
        return out
    except Exception:  # noqa: BLE001 - inspection must never fail
        return {}


class FleetBreakers:
    """Process-wide registry combining agent, spend-velocity, and model breakers."""

    def __init__(
        self,
        *,
        agent_breaker: AgentErrorBreaker | None = None,
        spend_breaker: SpendVelocityBreaker | None = None,
    ) -> None:
        self.agent_breaker = agent_breaker or AgentErrorBreaker()
        self.spend_breaker = spend_breaker or SpendVelocityBreaker()

    def snapshot(self) -> dict[str, Any]:
        """Return a combined JSON-serializable snapshot of all fleet breakers."""
        agents = self.agent_breaker.snapshot()
        return {
            "agent_breakers": agents,
            "spend_breaker": self.spend_breaker.snapshot(),
            "model_breakers": _model_breakers_snapshot(),
            "manual_trips": sorted(scope for scope, info in agents.items() if info.get("manual")),
        }


_FLEET_BREAKERS = FleetBreakers()


def get_fleet_breakers() -> FleetBreakers:
    """Return the process-wide fleet circuit-breaker registry."""
    return _FLEET_BREAKERS


def reset_fleet_breakers() -> FleetBreakers:
    """Replace the process-wide registry with a fresh instance (primarily for tests)."""
    global _FLEET_BREAKERS
    _FLEET_BREAKERS = FleetBreakers()
    return _FLEET_BREAKERS


def _publish_admission_stop(
    decision: BreakerDecision,
    *,
    agent_id: str,
    tenant_id: str,
) -> None:
    """Record a pre-run budget_stop (observe via note_pending; enforce via telemetry + metric)."""
    detail = {
        "stop": decision.breaker,
        "reason": decision.reason,
        "setting": decision.setting,
        "limit": decision.limit,
        "observed": decision.observed,
        "mode": decision.mode,
    }
    if decision.mode == "observe":
        budget_stops.note_pending(agent_id, **detail)
    else:
        metrics.record_budget_stop(decision.breaker, decision.mode)
        budget_stops.publish("", agent_id, tenant_id, detail)


def _create_paused_agent_task(
    dedup_key: str,
    agent_config: Any,
    tenant_id: str,
    reason: str,
) -> None:
    """Create a high-priority CRM task so heartbeat surfaces a paused scheduled job."""
    try:
        from robothor.crm.dal import create_task as dal_create_task

        dal_create_task(
            title=f"{agent_config.name} paused — circuit breaker open",
            body=(
                f"Agent has been automatically paused ({reason}).\n"
                f"Check agent_runs for {agent_config.id}.\n"
                f"To resume: POST /api/breakers/{dedup_key}/reset or reset "
                f"consecutive_errors in agent_schedules."
            ),
            status="TODO",
            assigned_to_agent="main",
            created_by_agent="engine",
            priority="high",
            tags=[agent_config.id, "paused", "needs-attention"],
            requires_human=True,
            tenant_id=tenant_id,
        )
    except Exception as exc:  # noqa: BLE001 - pause task is a courtesy; the breaker still trips
        logger.warning(
            "Circuit breaker: failed to create paused-agent task for %s: %s",
            dedup_key,
            exc,
        )


def release_breaker_probe(scope: str, *, agent_id: str | None = None) -> None:
    """Release an admitted half-open probe when a caller does not execute a run."""
    fleet = get_fleet_breakers()
    fleet.agent_breaker.release_probe(scope)
    if agent_id and agent_id != scope:
        fleet.agent_breaker.release_probe(agent_id)


def check_scheduled_breaker(
    dedup_key: str,
    agent_config: Any,
    *,
    tenant_id: str,
    db_error_threshold: int = 5,
) -> bool:
    """Check DB consecutive_errors, AgentErrorBreaker, and SpendVelocityBreaker.

    Returns True when the scheduled run should be skipped.
    """
    fleet = get_fleet_breakers()

    # 1. Sync tenant-scoped DB consecutive_errors into AgentErrorBreaker for restart
    # durability, honoring cooldown and emitting trips only on state transitions.
    try:
        from robothor.engine.tracking import get_schedule

        schedule = get_schedule(dedup_key, tenant_id=tenant_id)
        if schedule:
            errors = int(schedule.get("consecutive_errors", 0) or 0)
            fleet.agent_breaker.sync_persisted_errors(
                dedup_key,
                consecutive_errors=errors,
                last_run_at=schedule.get("last_run_at"),
                db_error_threshold=db_error_threshold,
            )
    except Exception as exc:  # noqa: BLE001 - DB read failure lets in-memory checks continue
        logger.warning("Circuit breaker check failed for %s: %s", dedup_key, exc)

    # 2. In-memory AgentErrorBreaker (check both dedup_key and bare agent_id;
    # persisted DB schedule pause applies only to the schedule's own dedup_key)
    scopes = (dedup_key,) if dedup_key == agent_config.id else (dedup_key, agent_config.id)
    probed_scopes: list[str] = []
    for idx, scope in enumerate(scopes):
        decision = fleet.agent_breaker.check(scope, include_persisted_pause=(idx == 0))
        if decision.state == "half_open" and decision.allowed:
            probed_scopes.append(scope)
        if decision.state == "open" or not decision.allowed:
            _publish_admission_stop(decision, agent_id=agent_config.id, tenant_id=tenant_id)
            if not decision.allowed:
                for probed in probed_scopes:
                    fleet.agent_breaker.release_probe(probed)
                if (
                    decision.state == "open"
                    and not decision.manual
                    and fleet.agent_breaker.mark_pause_task_created(scope)
                ):
                    _create_paused_agent_task(dedup_key, agent_config, tenant_id, decision.reason)
                return True

    # 3. Rolling SpendVelocityBreaker
    spend_decision = fleet.spend_breaker.check(agent_config.id)
    if spend_decision.state == "open" or not spend_decision.allowed:
        _publish_admission_stop(spend_decision, agent_id=agent_config.id, tenant_id=tenant_id)
        if not spend_decision.allowed:
            for probed in probed_scopes:
                fleet.agent_breaker.release_probe(probed)
            return True

    return False


def check_hook_breaker(agent_id: str, *, tenant_id: str) -> bool:
    """Check AgentErrorBreaker and SpendVelocityBreaker before a hook run.

    Returns True when the hook run should be skipped. A cron schedule's
    persisted ``agent_schedules.consecutive_errors`` pause does not block
    inbound hook triggers on the same agent; manual kill-switches and live
    in-memory trips still apply.
    """
    fleet = get_fleet_breakers()
    decision = fleet.agent_breaker.check(agent_id, include_persisted_pause=False)
    admitted_probe = decision.state == "half_open" and decision.allowed
    if decision.state == "open" or not decision.allowed:
        _publish_admission_stop(decision, agent_id=agent_id, tenant_id=tenant_id)
        if not decision.allowed:
            return True

    spend_decision = fleet.spend_breaker.check(agent_id)
    if spend_decision.state == "open" or not spend_decision.allowed:
        _publish_admission_stop(spend_decision, agent_id=agent_id, tenant_id=tenant_id)
        if not spend_decision.allowed:
            if admitted_probe:
                fleet.agent_breaker.release_probe(agent_id)
            return True

    return False


def is_workflow_breaker_blocked(workflow_id: str) -> bool:
    """Return True if ``workflow:<id>`` is currently blocked without claiming a probe."""
    scope = _workflow_scope(workflow_id)
    fleet = get_fleet_breakers()
    if fleet.agent_breaker.is_blocked(scope):
        return True
    return not fleet.spend_breaker.check(scope).allowed


def check_workflow_breaker(
    workflow_id: str,
    *,
    tenant_id: str,
    record_stop: bool = True,
) -> bool:
    """Check AgentErrorBreaker and SpendVelocityBreaker for ``workflow:<id>``.

    Returns True when the workflow run should be skipped. Pass ``record_stop=False``
    on high-frequency retry loops (such as backlog drain polls) once an admission
    stop has already been emitted for the current open episode.
    """
    scope = _workflow_scope(workflow_id)
    fleet = get_fleet_breakers()
    decision = fleet.agent_breaker.check(scope)
    admitted_probe = decision.state == "half_open" and decision.allowed
    if decision.state == "open" or not decision.allowed:
        if record_stop:
            _publish_admission_stop(decision, agent_id=scope, tenant_id=tenant_id)
        if not decision.allowed:
            return True

    spend_decision = fleet.spend_breaker.check(scope)
    if spend_decision.state == "open" or not spend_decision.allowed:
        if record_stop:
            _publish_admission_stop(spend_decision, agent_id=scope, tenant_id=tenant_id)
        if not spend_decision.allowed:
            if admitted_probe:
                fleet.agent_breaker.release_probe(scope)
            return True

    return False


def sync_final_run_cost(run: Any) -> float:
    """Best-effort sync of a finished run's cumulative USD spend into SpendVelocityBreaker.

    Called from ``run_finalizer.py`` so interactive, sub-agent, workflow,
    scheduled, and hook LLM spend (including final-iteration spend) is always
    captured and de-duplicated by ``run_id``.
    """
    try:
        cost = float(getattr(run, "total_cost_usd", 0.0) or 0.0)
        if cost <= 0:
            return 0.0
        agent_id = str(getattr(run, "agent_id", "") or "unknown")
        run_id = getattr(run, "id", None) or getattr(run, "run_id", None)
        spend_breaker = get_fleet_breakers().spend_breaker
        if run_id:
            return spend_breaker.sync_run_cost(str(run_id), agent_id, cost)
        spend_breaker.record_spend(agent_id, cost)
        return cost
    except Exception:  # noqa: BLE001 - spend tracking must never break finalization
        logger.debug("Final run spend sync failed", exc_info=True)
        return 0.0


def record_run_outcome(
    scope: str,
    *,
    agent_id: str,
    ok: bool,
    error: str | None = None,
    run_id: str | None = None,
    cost_usd: float = 0.0,
) -> None:
    """Record run success/failure and incremental USD spend into fleet breakers."""
    fleet = get_fleet_breakers()
    fleet.agent_breaker.record_outcome(scope, ok=ok, error=error)
    if scope != agent_id and fleet.agent_breaker.has_half_open_probe(agent_id):
        fleet.agent_breaker.record_outcome(agent_id, ok=ok, error=error)
    if cost_usd > 0:
        if run_id:
            fleet.spend_breaker.sync_run_cost(run_id, agent_id, cost_usd)
        else:
            fleet.spend_breaker.record_spend(agent_id, cost_usd)


def record_scheduled_run(dedup_key: str, agent_id: str, run: Any) -> None:
    """Best-effort adapter recording a completed scheduled/ambient run into fleet breakers."""
    try:
        raw_status = getattr(run, "run_status", None)
        if raw_status is None:
            status_obj = getattr(run, "status", None)
            raw_status = (
                status_obj.value
                if status_obj is not None and hasattr(status_obj, "value")
                else str(status_obj or "")
            )
        failed = str(raw_status) in ("failed", "timeout")
        record_run_outcome(
            dedup_key,
            agent_id=agent_id,
            ok=not failed,
            error=getattr(run, "error_message", None) if failed else None,
            run_id=getattr(run, "run_id", None) or getattr(run, "id", None),
            cost_usd=float(getattr(run, "total_cost_usd", 0.0) or 0.0),
        )
    except Exception:  # noqa: BLE001 - best-effort breaker tracking
        logger.debug("Scheduled breaker outcome recording failed for %s", dedup_key, exc_info=True)


def record_workflow_outcome(
    workflow_id: str,
    *,
    ok: bool | None = None,
    run: Any = None,
    error: str | None = None,
) -> None:
    """Record a cron or hook workflow execution outcome into ``workflow:<id>``."""
    scope = _workflow_scope(workflow_id)
    try:
        if run is not None:
            status_obj = getattr(run, "status", None)
            status_val = (
                status_obj.value
                if status_obj is not None and hasattr(status_obj, "value")
                else str(status_obj or "")
            )
            if status_val in ("skipped", "awaiting_approval") or getattr(
                run, "approval_checkpoint_unverified", False
            ):
                release_breaker_probe(scope)
                return
            failed = status_val in ("failed", "timeout")
            record_run_outcome(
                scope,
                agent_id=scope,
                ok=not failed,
                error=getattr(run, "error_message", None) if failed else None,
                run_id=getattr(run, "id", None),
                cost_usd=float(getattr(run, "total_cost_usd", 0.0) or 0.0),
            )
            return
        record_run_outcome(
            scope,
            agent_id=scope,
            ok=bool(ok) if ok is not None else False,
            error=error,
        )
    except Exception:  # noqa: BLE001 - best-effort breaker tracking
        logger.debug("Workflow breaker outcome recording failed for %s", scope, exc_info=True)
