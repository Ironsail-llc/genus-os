"""Hand a finished exchange to conversation memory, from any chat channel.

Webchat and Telegram both call :func:`remember_exchange` after a turn. It
spawns conversation ingest (``robothor.memory.conversation_ingest``) in the
background; ingest extracts only the turns not yet extracted, so every
exchange, however short, is handed over. Here rather than in ``chat.py`` and
``telegram.py``: both are on the module-size ratchet.
"""

from __future__ import annotations

import asyncio
from typing import Any


def remember_exchange(
    *,
    session_key: str,
    history: list[dict[str, Any]],
    agent_id: str,
    channel: str,
    run_id: str,
    tenant_id: str,
    name: str,
    after: asyncio.Future[Any] | None = None,
) -> None:
    """Spawn capture after any pending save, without delaying delivery.

    Ingest reads committed stored turns under the same tenant as the save.
    """
    from robothor.engine.lanes import detached
    from robothor.engine.task_registry import get_task_registry
    from robothor.memory.conversation_ingest import ingest_conversation_session

    snapshot = list(history)

    async def ingest() -> None:
        if after is not None:
            # Cancelling capture must not cancel the pending chat write.
            await asyncio.shield(after)
        await ingest_conversation_session(
            session_key=session_key,
            history=snapshot,
            agent_id=agent_id,
            trigger_type=channel,
            run_id=run_id,
            tenant_id=tenant_id,
        )

    with detached():  # an early answer spawns this while its turn still holds the lane
        get_task_registry().spawn(ingest(), name=name)
