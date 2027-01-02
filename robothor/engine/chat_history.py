"""A session history that cannot hold a credential, whoever appends to it.

Round 1 routed the webchat path through a redacting helper and the report said
the remaining appends were platform-generated system messages. They were not:
``telegram.py`` — the incident's OWN channel, where the operator pasted the
token — appended the raw user turn, and so did ``telegram_plan_mode.py``,
``ide.py`` and ``channels/webchat.py``. Twenty-one call sites in four modules.

A per-call-site fix is a LIST of call sites, and the one that gets forgotten is
the one that matters; that is the mistake that produced this finding. So the
redaction moved into the container. :class:`ChatHistory` is a ``list`` that
redacts on the way in, which means:

* every existing ``session.history.append(...)`` is covered without being
  edited, including the ones nobody has found yet,
* the next channel is covered before it is written,
* and a guard test can assert the property on the TYPE rather than maintaining
  a list of blessed call sites.

What is redacted is the TEXT, not the message. "here is the token:
<redacted>" keeps an operator's own history readable and says plainly that the
platform took the value out. The current turn is unaffected — it never enters
the history; it goes to the model as ``user_message``, which it must, because
an assistant that cannot read a token cannot store one.
"""

from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, SupportsIndex

__all__ = [
    "MAX_HISTORY",
    "ChatHistory",
    "append_turn",
    "as_history",
    "model_history",
    "model_exploration_output",
]

logger = logging.getLogger(__name__)


def _clean(entry: Any) -> Any:
    """One history row with credentials taken out of it."""
    from robothor.secrets.redaction import redact_message

    return redact_message(entry) if isinstance(entry, dict) else entry


class StoredHistory(list[dict[str, Any]]):
    """A display transcript and the session it belongs to, even before the first model read."""

    def __init__(self, session_id: int, rows: list[dict[str, Any]]) -> None:
        super().__init__(rows)
        self.session_id = session_id


class ChatHistory(list):  # type: ignore[type-arg]
    """A list of chat messages that redacts every row it is given.

    Overrides every mutator that can introduce a row. ``__setitem__`` is not
    theoretical: the trim idiom used throughout the channel modules is
    ``session.history[:] = session.history[-MAX_HISTORY:]``, a slice assignment,
    and a subclass that covered only ``append`` would be silently bypassed by
    it the moment a history was rehydrated from the store.
    """

    def __init__(self, rows: Any = ()) -> None:
        super().__init__(_clean(row) for row in rows)
        self.session_id: int | None = rows.session_id if isinstance(rows, StoredHistory) else None
        self._pending_saves: list[asyncio.Task[Any]] = []
        self._local: tuple[HistoryRead, list[dict[str, Any]]] | None = None

    def keep_local(self, read: HistoryRead, count: int) -> None:
        """Remember an explicitly unsaved suffix only for the revision that produced it."""
        if count <= 0 or count > len(self):
            return
        suffix = self[-count:]
        if self._local:
            previous, rows = self._local
            if previous == read and len(self) > count and self[-count - 1] is rows[-1]:
                suffix = rows + suffix
        self._local = read, suffix[-MAX_HISTORY:]

    def local_rows(self, read: HistoryRead) -> list[dict[str, Any]]:
        if self._local:
            stamp, rows = self._local
            if stamp == read and self and self[-1] is rows[-1]:
                return rows
        return []

    def clear(self) -> None:
        self._local = None
        self.session_id = None
        super().clear()

    def needs_reload(self, read: HistoryRead) -> bool:
        """Reuse a warm cache only if it belongs to this stored conversation."""
        if self._local and self._local[0] != read:
            return True
        if self.session_id is None:
            # A first failure can be entirely local, with its own read stamp.
            # Otherwise only committed messages may populate this cache.
            return len(self.local_rows(read)) != len(self)
        return self.session_id != read.session_id

    def track_save(self, task: asyncio.Task[Any]) -> asyncio.Task[Any]:
        """Keep an ordered save visible to the next model read."""
        self._pending_saves = [job for job in self._pending_saves if not job.done()]
        self._pending_saves.append(task)
        return task

    def create_save(self, coro: Any) -> asyncio.Task[Any]:
        return self.track_save(asyncio.create_task(coro))

    def spawn_save(self, coro: Any, *, name: str) -> asyncio.Task[Any]:
        from robothor.engine.task_registry import get_task_registry

        return self.track_save(get_task_registry().spawn(coro, name=name))

    def append(self, entry: Any) -> None:
        super().append(_clean(entry))

    def insert(self, index: SupportsIndex, entry: Any) -> None:
        super().insert(index, _clean(entry))

    def extend(self, rows: Any) -> None:
        super().extend(_clean(row) for row in rows)

    def __iadd__(self, rows: Any) -> ChatHistory:  # type: ignore[misc]
        """``history += rows``.

        Needed, and the test is what proved it: ``list.__iadd__`` is implemented
        in C and concatenates directly, so it does NOT go through the
        ``extend`` above. A comment claiming otherwise was written here and the
        parametrised "every way in" case failed on it immediately.

        The ``type: ignore`` is for mypy's ``__iadd__``/``__add__`` variance
        rule. Narrowing the return type to ``ChatHistory`` is the whole point:
        an in-place add must not quietly produce a plain list and lose the
        property.
        """
        self.extend(rows)
        return self

    def __setitem__(self, index: Any, value: Any) -> None:
        if isinstance(index, slice):
            super().__setitem__(index, [_clean(row) for row in value])
        else:
            super().__setitem__(index, _clean(value))


def as_history(rows: Any) -> ChatHistory:
    """Wrap rows restored from the store, so a rehydrated session is covered too.

    Without this, a session evicted and reloaded came back with a plain ``list``
    and lost the property for the rest of its life — the shape of bug that
    passes every test written against a fresh session.
    """
    if isinstance(rows, ChatHistory):
        return rows
    if rows is None:
        return ChatHistory()
    if isinstance(rows, StoredHistory):
        return ChatHistory(rows)
    # Materialised before wrapping: a generator handed here would be consumed
    # by the truthiness test and arrive empty, which is a silently emptied
    # history rather than a loud failure.
    return ChatHistory(list(rows))


#: How many rows a session keeps. Lives here with the container it bounds; a
#: caller that remembered to append and forgot to trim is how a session grows
#: without bound.
MAX_HISTORY = 40  # 20 turns (user + assistant)


@dataclass(frozen=True)
class HistoryRead:
    """The durable conversation generation a running turn actually read."""

    tenant_id: str
    session_key: str
    session_id: int
    revision: int


_history_read: ContextVar[HistoryRead | None] = ContextVar("chat_history_read", default=None)


def history_read(tenant_id: str, session_key: str) -> HistoryRead | None:
    """Only the matching conversation can inherit a turn's read stamp."""
    read = _history_read.get()
    if read and (read.tenant_id, read.session_key) == (tenant_id, session_key):
        return read
    return None


async def retain_local(
    history: ChatHistory,
    count: int,
    key: str,
    tenant_id: str,
    *,
    feedback: bool = False,
) -> None:
    """Keep a retry or feedback in this process. Never index it as a fact."""
    from robothor.engine.chat_store import load_model_history_if_withdrawn

    if not isinstance(history, ChatHistory) or not history:
        return
    last = history[-1]
    read = history_read(tenant_id, key)
    try:
        if feedback:
            # Rejecting a plan is a new request, outside the prior model turn.
            stamp = await asyncio.to_thread(
                load_model_history_if_withdrawn, key, tenant_id=tenant_id, limit=0
            )
            read = stamp[0] if stamp else None
    except Exception as exc:
        logger.warning("Unable to retain unsaved chat context: %s", type(exc).__name__)
        return
    if read and history and history[-1] is last:
        history.keep_local(read, count)


async def model_history(
    session_key: str,
    history: list[dict[str, Any]],
    *,
    tenant_id: str,
    limit: int = MAX_HISTORY,
    channel: str | None = None,
) -> list[dict[str, Any]]:
    """Use durable, nonwithdrawn rows after a source change, including for hot caches."""
    _history_read.set(None)
    if not history and channel is None and not isinstance(history, ChatHistory):
        return []
    from psycopg2 import Error as DatabaseError

    from robothor.engine.chat_store import load_model_history_if_withdrawn, open_chat_session

    async def checked(
        *, refresh: bool = False
    ) -> tuple[HistoryRead, list[dict[str, Any]] | None] | None:
        try:
            if refresh:
                return await asyncio.to_thread(
                    load_model_history_if_withdrawn,
                    session_key,
                    limit=limit,
                    tenant_id=tenant_id,
                    refresh=True,
                )
            return await asyncio.to_thread(
                load_model_history_if_withdrawn,
                session_key,
                limit=limit if history else 0,
                tenant_id=tenant_id,
            )
        except (ConnectionError, DatabaseError) as exc:
            # Both interactive channels display the exception message.
            raise RuntimeError("Cannot verify chat history. Please try again.") from exc

    safe = await checked()
    # A first save may not have committed its messages yet.
    pending = (
        list(history._pending_saves)
        if isinstance(history, ChatHistory)
        and (safe is None or safe[1] is not None or history.needs_reload(safe[0]))
        else []
    )
    if pending:
        for job in pending:
            try:
                await asyncio.shield(job)
            except asyncio.CancelledError:
                if not job.cancelled():
                    raise
                logger.warning("chat history save was cancelled before refresh")
            except Exception as exc:
                logger.warning("chat history save failed before refresh: %s", type(exc).__name__)
        safe = await checked()
        if isinstance(history, ChatHistory):
            history._pending_saves = [job for job in history._pending_saves if job not in pending]
    if safe and isinstance(history, ChatHistory) and not history:
        # An empty context still needs a generation for its eventual save.
        # The id alone does not authorize unsaved text appended later.
        history.session_id = None
        _history_read.set(safe[0])
        return []
    if safe and isinstance(history, ChatHistory) and history.needs_reload(safe[0]):
        # Another worker can recreate a key at revision zero between turns.
        if safe[1] is None:
            safe = await checked(refresh=True)
        if safe:
            local = history.local_rows(safe[0])
            history.clear()
            history.extend(safe[1] or [])
            if local:
                history.extend(local)
                history.keep_local(safe[0], len(local))
            history.session_id = safe[0].session_id
            _history_read.set(safe[0])
            return list(history[-limit:]) if limit else []
    if safe is None:
        if isinstance(history, ChatHistory):
            history.clear()
        if channel is not None:
            # A clear on another worker must invalidate even a first turn.
            # Claim just the id. No prompt, draft or retry text is persisted.
            try:
                sid = await asyncio.to_thread(
                    open_chat_session, session_key, channel=channel, tenant_id=tenant_id
                )
            except (ConnectionError, DatabaseError) as exc:
                raise RuntimeError("Cannot verify chat history. Please try again.") from exc
            if sid is None:
                raise RuntimeError("Conversation changed. Please try again.")
            _history_read.set(HistoryRead(tenant_id, session_key, sid, 0))
        return []
    read, rows = safe
    if isinstance(history, ChatHistory):
        history.session_id = read.session_id
    _history_read.set(read)
    if rows is None:
        return list(history)
    local = history.local_rows(read) if isinstance(history, ChatHistory) else []
    return list(as_history((rows + local)[-limit:]))


async def model_exploration_output(
    session_key: str, history: list[dict[str, Any]], *, tenant_id: str
) -> str:
    """Return the last assistant reply still eligible for model context."""
    safe = await model_history(session_key, history, tenant_id=tenant_id)
    return next(
        (
            row["content"]
            for row in reversed(safe)
            if row.get("role") == "assistant" and isinstance(row.get("content"), str)
        ),
        "",
    )


async def telegram_history(
    session_key: str, history: list[dict[str, Any]], *, tenant_id: str, limit: int = MAX_HISTORY
) -> list[dict[str, Any]]:
    """Open the same turn for interactive messages, plans and idle resumption."""
    return await model_history(
        session_key, history, tenant_id=tenant_id, limit=limit, channel="telegram"
    )


async def compress_idle_history(
    session_key: str, cached: list[dict[str, Any]], *, tenant_id: str, limit: int = MAX_HISTORY
) -> tuple[list[dict[str, Any]], bool]:
    """Compact only model-eligible history and identify safe cache replacements."""
    from robothor.engine.context import maybe_compress

    safe = await telegram_history(session_key, cached, tenant_id=tenant_id, limit=limit)
    if len(safe) <= 5:
        return safe, False
    try:
        compressed = await maybe_compress(list(safe), threshold=20_000)
    except Exception as exc:
        logger.debug("Idle compression failed: %s", exc)
        return safe, False
    return compressed, safe == cached and len(compressed) < len(safe)


def append_turn(
    session: Any,
    *,
    user_message: str,
    assistant_text: str | None = None,
    user_extras: dict[str, Any] | None = None,
) -> None:
    """Record one exchange in a session's history, and trim it.

    Lives beside :class:`ChatHistory` rather than in ``chat.py`` because it is
    the same concern — what enters a history and how much of it is kept — and
    because ``chat.py`` is on a decomposition ratchet that (rightly) makes a new
    behaviour pay for itself by extraction.

    Redaction is the container's job now, not this function's: every mutator on
    :class:`ChatHistory` redacts, so a caller that bypasses this helper is
    covered anyway. What this adds is the TRIM, and one obvious place for a
    caller to reach for.
    """
    row: dict[str, Any] = {"role": "user", "content": user_message}
    if user_extras:
        # What arrived with the turn (attached files), beside the text: the
        # Helm reads the names back from here. Only role + content reach the
        # model (`session._render_history_for_llm`).
        from robothor.engine.chat_store import _redact_captions

        row["extras"] = _redact_captions(user_extras)
    session.history.append(row)
    if assistant_text:
        session.history.append({"role": "assistant", "content": assistant_text})
    if len(session.history) > MAX_HISTORY:
        session.history[:] = session.history[-MAX_HISTORY:]
