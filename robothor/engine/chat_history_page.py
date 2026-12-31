"""The page of chat history the ``/chat/history`` endpoint answers with.

Lives outside ``chat.py`` because that module is on a size ratchet, and
because it is a separate decision: where a page of history comes from.

The page comes from ``chat_messages``, which keeps every row with its
``created_at``; the in-memory history is trimmed to ``MAX_HISTORY`` rows and
stores no time, so it can answer neither "when" nor "what came before".

The store read is a blocking psycopg2 call, so it runs in a worker thread
(engine rule 10). A first page the store cannot answer (no database, nothing
persisted yet, an error) falls back to the in-memory tail, so a chat the store
cannot answer is never empty. An older page never does: the tail is the NEWEST
rows, and returning it as "before" would show them twice.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from robothor.engine import chat_store
from robothor.engine.sanitize import sanitize_log

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

logger = logging.getLogger(__name__)


#: Fields a stored turn carries for conversation memory's attribution only
#: (``chat_store.build_user_extras`` / ``with_sender``): never shown in history.
_PRIVATE_FIELDS = frozenset({"sender_user_id", "sender_telegram_id", "sender_is_service"})


def shown_messages(messages: Sequence[Any]) -> list[Any]:
    """Remove attribution fields from browser-visible chat messages."""
    return [
        {k: v for k, v in m.items() if k not in _PRIVATE_FIELDS} if isinstance(m, dict) else m
        for m in messages
    ]


def _shown(page: dict[str, Any]) -> dict[str, Any]:
    return {**page, "messages": shown_messages(page.get("messages", []))}


def _whole(value: str | None) -> int | None:
    """A non-negative whole number from the query string, or ``None``."""
    return int(value) if value is not None and value.isdigit() else None


async def history_page(
    history: list[Any], session_key: str, limit: int, query: Mapping[str, str], auth: Any
) -> dict[str, Any]:
    """``{"messages": [...], "hasMore": bool}``.

    ``query`` is the request's query string: ``offset`` and ``before`` (a
    ``chat_messages.id`` cursor) are read here, so ``chat.py`` keeps one line.
    """
    offset = _whole(query.get("offset")) or 0
    before = _whole(query.get("before"))
    older = offset > 0 or before is not None
    try:
        page = await asyncio.to_thread(
            chat_store.load_history_page,
            session_key,
            limit=limit,
            offset=offset,
            before=before,
            tenant_id=auth.tenant_id,
        )
    except Exception as e:
        logger.warning("Chat history page unavailable for %s: %s", sanitize_log(session_key), e)
        page = None
    if page is not None:
        return _shown(page)
    tail = history[-limit:] if limit > 0 else history
    return _shown({"messages": [] if older else tail, "hasMore": False})


async def history_response(
    history: list[Any], session_key: str, limit: int, query: Mapping[str, str], auth: Any
) -> dict[str, Any]:
    """The whole ``/chat/history`` body: the page between the key and the recovery scope."""
    from robothor.engine.runtime.chat_control import recovery_scope

    page = await history_page(history, session_key, limit, query, auth)
    return {"sessionKey": session_key, **page, "recoveryScope": recovery_scope(auth, session_key)}
