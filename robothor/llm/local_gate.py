"""One gate every local inference request passes, sized by the device and paced by heat.

Local work is registered at zero cost per token, which is true about money and false
about everything else. On the GB10 it is paid in watts, and watts are the whole story:
package temperature tracks instantaneous GPU power almost linearly, at roughly
0.65 C/W above idle (docs/instance/THERMAL.md, measured 2026-08-28).

Two consequences shape this module, and neither is served by a plain semaphore:

* **Bound the streams.** One 27B stream costs ~62W and plateaus near 85C. A second
  parallel stream plus concurrent embedding and reranking is what reached 96C and
  took the box down.
* **Pace between them.** A *single* 7.5k-token request lifts the package 22C in 11
  seconds, and two back-to-back requests cross THROTTLE_C. There is no concurrency
  setting at which continuous 27B work is safe, so the gate also refuses to start new
  work while hot. Recovery is near-instantaneous, which is what makes this cheap.

The primitive is a ``threading.Condition``, deliberately not an ``asyncio.Semaphore``:
an asyncio semaphore binds to the loop that created it, and this gate is reached from
``asyncio.run()`` call sites (``rlm_tool``, ``reranker.rerank_sync``, ``search_facts_compat``)
that would each silently get a fresh, empty gate. It is also resizable, because the right
limit is the device's capacity right now, not a constant.

Everything here fails OPEN, matching ``engine/admission.py``: an unreadable sensor admits.
A missing thermometer is not a cool machine, but a gate that stalls the only tier still
answering during a cloud outage is worse than one that runs a little warm.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

logger = logging.getLogger(__name__)


def _threshold(env: str, default: float) -> float:
    raw = os.environ.get(env)
    if raw is None:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        logger.warning("Invalid %s=%r, using %s", env, raw, default)
        return default


def _thermal_defaults() -> tuple[float, float, float]:
    """THROTTLE_C/RESTORE_C/WARN_C from the one thermal policy, if it can be read.

    Imported lazily so ``robothor.llm`` keeps no import-time dependency on the engine.
    """
    try:
        from robothor.engine import thermal_pressure as tp

        return float(tp.THROTTLE_C), float(tp.RESTORE_C), float(tp.WARN_C)
    except Exception:  # noqa: BLE001 - a gate must not fail to import
        return 85.0, 75.0, 90.0


_THROTTLE_C, _RESTORE_C, _WARN_C = _thermal_defaults()

#: Background work stops here. Below the shell guard's THROTTLE_C, so routine
#: cron work yields before the CPU cap engages and long before anything pages.
PACE_BACKGROUND_C = _threshold("ROBOTHOR_LOCAL_PACE_BACKGROUND_C", 80.0)

#: Everything except an operator's turn stops here. Shares the shell guard's
#: THROTTLE_C so there is one number, not a second competing policy.
PACE_ALL_C = _threshold("ROBOTHOR_LOCAL_PACE_ALL_C", _THROTTLE_C)

#: Paced work resumes only after cooling to here. Latched, because releasing at
#: the trip point oscillates -- the same reason the shell guard latches.
RESUME_C = _threshold("ROBOTHOR_LOCAL_PACE_RESUME_C", _RESTORE_C)

#: How long a caller waits for a slot before being told the device is busy.
DEFAULT_WAIT_SECONDS = _threshold("ROBOTHOR_LOCAL_GATE_WAIT_SECONDS", 120.0)

#: Critical thermal ceiling at which even interactive/sticky turns stop or spill.
#: Shares ``thermal_pressure.WARN_C`` (``ROBOTHOR_THERMAL_WARN_C``) so there is
#: one policy instead of a second competing constant.
CRITICAL_HEAT_C = _WARN_C


def _critical_resume_c() -> float:
    """Release point for the critical-heat latch — strictly below CRITICAL_HEAT_C."""
    return min(PACE_ALL_C, CRITICAL_HEAT_C - 5.0)


#: Seconds thermal sensor readings are cached between sysfs polls.
_THERMAL_CACHE_TTL_S = 5.0

#: Max wait between thermal re-checks while actively paced (event-driven slots wake immediately).
_THERMAL_RECHECK_SECONDS = 0.25


def _thermal_cache_ttl_s() -> float:
    from robothor.settings.env import process_env_get

    raw = process_env_get("ROBOTHOR_THERMAL_CACHE_TTL_S", None)
    if raw is None or not raw.strip():
        return _THERMAL_CACHE_TTL_S
    try:
        return max(0.0, float(raw.strip()))
    except (TypeError, ValueError):
        return _THERMAL_CACHE_TTL_S


class Lane(StrEnum):
    """Which traffic this is, and therefore how early it yields to heat."""

    INTERACTIVE = "interactive"  # a person is waiting; paced only at CRITICAL_HEAT_C
    NORMAL = "normal"
    BACKGROUND = "background"  # cron, sweeps, memory maintenance; yields first


def _turn_is_interactive() -> bool:
    """Is this request made from inside a person's turn (an interactive lane)?"""
    try:
        from robothor.engine.lanes import is_interactive

        return is_interactive()
    except Exception:  # noqa: BLE001
        return False


class LocalCapacityBusyError(RuntimeError):
    """The device is full or too hot to start new work.

    Carries ``status_code = 503`` so ``llm_client.is_capacity_error`` recognises it
    and the existing local-capacity retry path applies unchanged.
    """

    status_code = 503


def _read_temperature_c() -> float | None:
    """Hottest zone, or None when it cannot be read. Indirected so tests can drive it."""
    try:
        from robothor.engine.thermal_pressure import read_max_temperature_c

        return read_max_temperature_c()
    except Exception:  # noqa: BLE001
        return None


class LocalInferenceGate:
    """Admission for on-device inference: N streams, and none of them while hot."""

    def __init__(self, slots: int = 1) -> None:
        self._cv = threading.Condition()
        self._slots = max(1, int(slots))
        self._active = 0
        self._paced = False
        self._critical_paced = False
        # Interactive requests waiting for a slot.
        self._interactive_waiting = 0
        # Event-driven async waiters across arbitrary event loops: (loop, event).
        self._async_waiters: set[tuple[Any, Any]] = set()
        # Cached thermal reading keyed by reader function identity so test
        # monkeypatches of `_read_temperature_c` invalidate immediately.
        self._temp_cache_reader: Callable[[], float | None] | None = None
        self._temp_cache_ts: float = 0.0
        self._temp_cache_value: float | None = None

    def invalidate_thermal_cache(self) -> None:
        """Force the next thermal check to re-read the sensor."""
        with self._cv:
            self._temp_cache_reader = None
            self._temp_cache_ts = 0.0
            self._temp_cache_value = None

    def _notify_waiters_locked(self) -> None:
        """Wake sync and cross-loop async waiters. Caller must hold ``self._cv``."""
        self._cv.notify_all()
        for loop, event in list(self._async_waiters):
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(event.set)

    # ── capacity ────────────────────────────────────────────────────────
    @property
    def slots(self) -> int:
        """How many concurrent local requests the gate admits right now.

        Callers sizing a batch to the device want this number, not
        ``snapshot()["slots"]`` — the snapshot is a display dict of
        ``object`` values, so reading a size out of it costs an unchecked
        ``int(...)`` cast at every call site.
        """
        with self._cv:
            return self._slots

    def resize(self, slots: int) -> None:
        """Retune without a restart. Never below one: a gate of zero is a stalled
        fleet, and the shell guard owns the genuinely protective actions."""
        with self._cv:
            new = max(1, int(slots))
            if new != self._slots:
                logger.info("Local gate resized %d -> %d slots", self._slots, new)
            self._slots = new
            self._notify_waiters_locked()

    def _try_take(self, priority: bool) -> bool:
        """Take a slot. ``priority`` is True for an interactive request, which
        alone may use the slot held back when there are two or more, and goes
        first."""
        with self._cv:
            limit = self._slots
            if not priority:
                if self._interactive_waiting > 0:
                    return False
                if self._slots >= 2:
                    limit = self._slots - 1
            if self._active < limit:
                self._active += 1
                return True
            return False

    def release(self) -> None:
        with self._cv:
            if self._active > 0:
                self._active -= 1
            self._notify_waiters_locked()

    # ── heat ────────────────────────────────────────────────────────────
    def _read_temperature_cached(self) -> float | None:
        reader = _read_temperature_c
        ttl = _thermal_cache_ttl_s()
        now = time.monotonic()
        with self._cv:
            if (
                ttl > 0.0
                and self._temp_cache_reader is reader
                and (now - self._temp_cache_ts) < ttl
            ):
                return self._temp_cache_value
        value = reader()
        with self._cv:
            self._temp_cache_reader = reader
            self._temp_cache_ts = now
            self._temp_cache_value = value
        return value

    def is_critical_heat(self) -> bool:
        """Non-blocking check: True when >= CRITICAL_HEAT_C (90C) or latched above resume."""
        celsius = self._read_temperature_cached()
        if celsius is None:
            return False
        with self._cv:
            if self._critical_paced:
                if celsius <= _critical_resume_c():
                    self._critical_paced = False
                    return False
                return True
            if celsius >= CRITICAL_HEAT_C:
                self._critical_paced = True
                return True
            return False

    def is_hot_or_busy(self, lane: Lane = Lane.NORMAL) -> tuple[bool, str | None]:
        """Non-blocking spillover hint: ``(should_spill, reason)`` for ``lane``."""
        if self.is_critical_heat():
            return True, "critical_heat"
        if lane is Lane.INTERACTIVE:
            return False, None
        celsius = self._read_temperature_cached()
        limit = PACE_BACKGROUND_C if lane is Lane.BACKGROUND else PACE_ALL_C
        with self._cv:
            if self._paced:
                if celsius is None or celsius > RESUME_C:
                    return True, "thermal_pacing"
                self._paced = False
            elif celsius is not None and celsius >= limit:
                self._paced = True
                return True, "thermal_pacing"
            effective_limit = self._slots - 1 if self._slots >= 2 else self._slots
            if self._interactive_waiting > 0 or self._active >= effective_limit:
                return True, "queue_busy"
        return False, None

    def _paced_now(self, lane: Lane) -> bool:
        """Should this lane hold off? Latches until cool, fails open on no sensor."""
        celsius = self._read_temperature_cached()
        if celsius is None:
            return False
        if lane is Lane.INTERACTIVE:
            with self._cv:
                if self._critical_paced:
                    resume = _critical_resume_c()
                    if celsius <= resume:
                        self._critical_paced = False
                        logger.info(
                            "Local gate resuming interactive at %.1fC (<= %.0fC)",
                            celsius,
                            resume,
                        )
                        return False
                    return True
                if celsius >= CRITICAL_HEAT_C:
                    self._critical_paced = True
                    logger.warning(
                        "Local gate pacing interactive at %.1fC (>= %.0fC critical ceiling): "
                        "holding new local work",
                        celsius,
                        CRITICAL_HEAT_C,
                    )
                    return True
            return False
        limit = PACE_BACKGROUND_C if lane is Lane.BACKGROUND else PACE_ALL_C
        with self._cv:
            if self._paced:
                if celsius <= RESUME_C:
                    self._paced = False
                    logger.info("Local gate resuming at %.1fC (<= %.0fC)", celsius, RESUME_C)
                    return False
                return True
            if celsius >= limit:
                self._paced = True
                logger.warning(
                    "Local gate pacing %s at %.1fC (>= %.0fC): holding new work",
                    lane,
                    celsius,
                    limit,
                )
                return True
        return False

    # ── acquisition ─────────────────────────────────────────────────────
    def _priority(self, lane: Lane) -> bool:
        """Whether this request is interactive.

        Interactive turns (``Lane.INTERACTIVE`` or ``_turn_is_interactive()``) get
        slot priority over background work. Callers passing ``Lane.INTERACTIVE``
        retain local access up to ``CRITICAL_HEAT_C`` (default 90C, latched until
        ``min(PACE_ALL_C, CRITICAL_HEAT_C - 5)``); callers passing ``Lane.NORMAL``
        still yield at ``PACE_ALL_C`` (default 85C).
        """
        return lane is Lane.INTERACTIVE or _turn_is_interactive()

    def _count_interactive_waiter(self, priority: bool, delta: int) -> None:
        """Track interactive requests in the queue, which background work defers to."""
        if priority:
            with self._cv:
                self._interactive_waiting = max(0, self._interactive_waiting + delta)
                if delta < 0 and self._interactive_waiting == 0:
                    self._notify_waiters_locked()

    def _acquire_blocking(self, lane: Lane, timeout: float | None) -> None:
        deadline = time.monotonic() + (DEFAULT_WAIT_SECONDS if timeout is None else timeout)
        reason = "no slot"
        priority = self._priority(lane)
        self._count_interactive_waiter(priority, +1)
        try:
            while True:
                paced = self._paced_now(lane)
                if paced:
                    reason = "device too hot to start new work"
                elif self._try_take(priority):
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LocalCapacityBusyError(f"local inference gate: {reason}")
                wait_s = min(remaining, _THERMAL_RECHECK_SECONDS) if paced else remaining
                with self._cv:
                    if not paced and self._try_take(priority):
                        return
                    self._cv.wait(timeout=wait_s)
        finally:
            self._count_interactive_waiter(priority, -1)

    async def _acquire_async(self, lane: Lane, timeout: float | None) -> None:
        import asyncio

        deadline = time.monotonic() + (DEFAULT_WAIT_SECONDS if timeout is None else timeout)
        reason = "no slot"
        priority = self._priority(lane)
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        waiter = (loop, event)
        self._count_interactive_waiter(priority, +1)
        with self._cv:
            self._async_waiters.add(waiter)
        try:
            while True:
                event.clear()
                paced = self._paced_now(lane)
                if paced:
                    reason = "device too hot to start new work"
                elif self._try_take(priority):
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LocalCapacityBusyError(f"local inference gate: {reason}")
                wait_s = min(remaining, _THERMAL_RECHECK_SECONDS) if paced else remaining
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(event.wait(), timeout=wait_s)
        finally:
            with self._cv:
                self._async_waiters.discard(waiter)
            self._count_interactive_waiter(priority, -1)

    def acquire_sync(self, lane: Lane = Lane.NORMAL, timeout: float | None = None) -> None:
        """Take a slot from synchronous code. Pair with ``release()`` in a finally."""
        self._acquire_blocking(lane, timeout)

    @asynccontextmanager
    async def slot(
        self, lane: Lane = Lane.NORMAL, timeout: float | None = None
    ) -> AsyncIterator[None]:
        """Hold one inference slot for the duration of ONE leaf request.

        Gate the leaf HTTP call, never a composite: a caller that holds a slot while
        awaiting gated children deadlocks the moment the children need the last slot.
        """
        await self._acquire_async(lane, timeout)
        try:
            yield
        finally:
            self.release()

    def snapshot(self) -> dict[str, object]:
        with self._cv:
            return {
                "slots": self._slots,
                "active": self._active,
                "paced": self._paced,
                "interactive_waiting": self._interactive_waiting,
                "pace_background_c": PACE_BACKGROUND_C,
                "pace_all_c": PACE_ALL_C,
                "resume_c": RESUME_C,
            }


_GATE: LocalInferenceGate | None = None
_GATE_LOCK = threading.Lock()


def gate() -> LocalInferenceGate:
    """The process-wide gate, sized from the host on first use.

    Process-wide, not fleet-wide: the engine, orchestrator and vision service are
    separate processes. Ollama's own OLLAMA_NUM_PARALLEL is the cross-process bound;
    what every process shares here is the *temperature*, which is why pacing works
    even though the slot counts do not add up across them.
    """
    global _GATE
    with _GATE_LOCK:
        if _GATE is None:
            _GATE = LocalInferenceGate(slots=_detect_slots())
        return _GATE


def _detect_slots() -> int:
    try:
        from robothor.engine.host_profile import detect_inference_slots

        slots, _source = detect_inference_slots()
        return slots
    except Exception:  # noqa: BLE001
        return 1
