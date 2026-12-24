"""Retention helper for the historical ``agent_messages`` table.

The legacy ``send_agent_message`` / ``receive_agent_messages`` mailbox tools
have been retired in favor of the A2A protocol tools (``a2a_discover``,
``a2a_delegate``, ``a2a_reply``, ``a2a_task_status``). The ``agent_messages``
table and its migration remain intact for backwards database compatibility;
this module retains ``purge_old_messages`` so daily retention sweeps continue
draining any pre-existing rows.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def purge_old_messages(delivered_days: int = 7, undelivered_days: int = 30) -> int:
    """Purge historical ``agent_messages`` rows past their retention windows."""
    try:
        from robothor.db.connection import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """DELETE FROM agent_messages
                   WHERE (delivered_at IS NOT NULL
                          AND delivered_at < now() - make_interval(days => %s))
                      OR (delivered_at IS NULL
                          AND created_at < now() - make_interval(days => %s))
                   RETURNING to_agent, delivered_at IS NULL""",
                (delivered_days, undelivered_days),
            )
            rows = cur.fetchall()
            conn.commit()
    except Exception as e:
        logger.warning("Message retention purge failed: %s", e)
        return 0

    undelivered_by_agent: dict[str, int] = {}
    for to_agent, was_undelivered in rows:
        if was_undelivered:
            undelivered_by_agent[to_agent] = undelivered_by_agent.get(to_agent, 0) + 1
    if undelivered_by_agent:
        logger.warning(
            "Message retention dropped UNDELIVERED mail (dead recipients?): %s",
            ", ".join(f"{a}={n}" for a, n in sorted(undelivered_by_agent.items())),
        )
    return len(rows)
