"""The last model of a private chat refuses for a moment: the person waits with it.

An agent's run that fails is started again, and a chat with fallbacks moves on to
the next model. A private chat may have one model and a person watching, so the last
model left is asked again for about half a minute. The run's page hears
``{"event": "model_waiting", "seconds"}`` before each pause, and
``{"event": "model_unavailable"}`` when no answer came because a model is down.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

import httpx
import openai

from robothor.assistant.privacy import error_kind, in_private_chat

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

logger = logging.getLogger(__name__)

#: Seconds before each new try, and the longest the pauses go on from the first
#: refusal, however long the tries themselves take.
PAUSES = (1.0, 2.0, 4.0, 6.0, 8.0)
LONGEST = 30.0

#: Overloaded, or nobody behind the gateway.
_COME_BACK_LATER = frozenset({429, 502, 503, 504, 529})

_sleep = asyncio.sleep
_now = time.monotonic


def _causes(error: BaseException | None) -> Iterator[BaseException]:
    for _ in range(10):  # a chain may go round
        if error is None:
            return
        yield error
        error = error.__cause__ or error.__context__


def _refused(error: BaseException) -> bool:
    """Whether the provider takes no requests now and may in a moment."""
    from robothor.engine.llm_client import is_credit_exhausted

    status = getattr(error, "status_code", None)
    if status in _COME_BACK_LATER:
        return not (isinstance(error, Exception) and is_credit_exhausted(error))
    # The provider library gives a connection nobody took the status 500.
    return status in (None, 500) and any(
        isinstance(cause, (ConnectionError, httpx.ConnectError, openai.APIConnectionError))
        and not isinstance(cause, openai.APITimeoutError)
        for cause in _causes(error)
    )


async def _tell(event: dict[str, Any]) -> None:
    from robothor.engine.model_breaker import _current_run_id_var
    from robothor.engine.run_status import emit_status

    if run_id := _current_run_id_var.get():
        await emit_status(run_id, event)


def is_last_hope(model: str, models: list[str], broken: Collection[str] | None) -> bool:
    """Whether a private chat has nothing left to ask after ``model``."""
    left = [m for m in models if m not in (broken or ())]
    return in_private_chat() and bool(left) and model == left[-1]


class Patience:
    """The pauses one model call may take. None at all when ``allowed`` is false."""

    def __init__(self, allowed: bool) -> None:
        self._pauses = iter(PAUSES if allowed else ())
        self._until: float | None = None

    async def wait(self, model: str, error: Exception, watchdog: Any) -> bool:
        """Pause before ``model`` is asked again. False when it should not be."""
        from robothor.engine.llm_client import rate_limit_wait_seconds

        pause = next(self._pauses, None) if _refused(error) else None
        if pause is None:
            return False
        if self._until is None:
            self._until = _now() + LONGEST
        pause = min(max(pause, rate_limit_wait_seconds(error) or 0), self._until - _now())
        if pause <= 0:
            return False
        logger.warning("Model %s: %s, asking again in %.0fs", model, error_kind(error), pause)
        await _tell({"event": "model_waiting", "seconds": round(pause)})
        if watchdog:
            watchdog.touch(f"model_waiting:{model}")
        await _sleep(pause)
        return True


async def gave_up(error: BaseException | None) -> None:
    """Every model was asked. Say so to a private chat's page when one is down."""
    if in_private_chat() and error is not None:
        silent = isinstance(error, TimeoutError) or getattr(error, "status_code", None) == 408
        if silent or _refused(error):
            await _tell({"event": "model_unavailable"})
