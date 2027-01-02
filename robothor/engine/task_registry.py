"""Background task registry — track all fire-and-forget asyncio tasks.

Replaces bare ``asyncio.create_task()`` calls throughout the engine with a
tracked ``spawn()`` that stores task references, logs exceptions on completion,
and supports graceful drain on shutdown.

Usage::

    from robothor.engine.task_registry import get_task_registry

    registry = get_task_registry()
    registry.spawn(some_coroutine(), name="hook:agent_end")

    # During shutdown:
    await registry.drain(timeout=10.0)
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine  # noqa: TC003
from typing import Any

logger = logging.getLogger(__name__)

_instance: TaskRegistry | None = None


class TaskRegistry:
    """Singleton registry for background asyncio tasks."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[Any]] = set()

    def spawn(
        self,
        coro: Coroutine[Any, Any, Any],
        *,
        name: str | None = None,
    ) -> asyncio.Task[Any]:
        """Create a tracked asyncio task.

        The task reference is stored until completion. On failure, the
        exception is logged at ERROR level.
        """
        try:
            task = asyncio.create_task(coro, name=name)
        except BaseException:
            # No task owns this coroutine when admission fails. Release it
            # without executing work, and preserve the caller's exception.
            coro.close()
            raise
        self._tasks.add(task)
        task.add_done_callback(self._on_done)
        return task

    def _on_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            logger.error(
                "Background task '%s' failed: %s: %s",
                task.get_name(),
                type(exc).__name__,
                exc,
            )

    @property
    def pending_count(self) -> int:
        """Number of tasks still running."""
        return len(self._tasks)

    async def wait_for(self, name: str) -> None:
        """Wait for a named task still in flight without cancelling it or its peers."""
        task = next((item for item in self._tasks if item.get_name() == name), None)
        if task is not None:
            await asyncio.shield(task)

    async def drain(self, timeout: float = 10.0) -> None:
        """Wait for all pending tasks to complete (with timeout).

        Called during graceful shutdown to ensure background work finishes.
        """
        if not self._tasks:
            return
        logger.info(
            "TaskRegistry: draining %d pending tasks (timeout=%.1fs)", len(self._tasks), timeout
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0, timeout)
        caller = asyncio.current_task()
        pending = {task for task in self._tasks if not task.done() and task is not caller}
        while pending and (remaining := deadline - loop.time()) > 0:
            await asyncio.wait(pending, timeout=remaining)
            # Finishing workers can enqueue persistence; include it without
            # resetting the caller's overall drain deadline.
            pending = {task for task in self._tasks if not task.done() and task is not caller}
        for task in pending:
            task.cancel()
        if pending:
            logger.warning("TaskRegistry: cancelled %d tasks after drain timeout", len(pending))
            await asyncio.gather(*pending, return_exceptions=True)

    def cancel_all(self) -> int:
        """Cancel all pending tasks. Returns number cancelled."""
        count = 0
        for task in list(self._tasks):
            if not task.done():
                task.cancel()
                count += 1
        return count


def get_task_registry() -> TaskRegistry:
    """Return the global TaskRegistry singleton (created on first call)."""
    global _instance
    if _instance is None:
        _instance = TaskRegistry()
    return _instance


def reset_task_registry() -> None:
    """Reset the singleton. Only for testing."""
    global _instance
    _instance = None
