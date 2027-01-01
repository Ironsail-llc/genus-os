"""Whether the code running now answers a private chat.

The turn binds it (:func:`private_chat`); every task and worker thread the turn
starts through asyncio inherits it, a sub-agent's run included. What reads it
keeps the chat's words out of a log, a trace, an alert, shared memory or someone
else's page. The run records themselves are kept wordless by the database
(migration 214), whoever writes them.
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

from robothor.assistant.keys import names_private_chat

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_private: ContextVar[bool] = ContextVar("assistant_private_chat", default=False)

#: What stands in for text that may quote the chat.
WITHHELD = "private chat: details are not recorded"


@contextmanager
def private_chat() -> Iterator[None]:
    """Everything started inside answers a private chat."""
    _keep_errors_out_of_the_log()
    token = _private.set(True)
    try:
        yield
    finally:
        _private.reset(token)


def in_private_chat() -> bool:
    return _private.get()


def is_private_run(run: Any) -> bool:
    """Whether ``run`` answers a private chat, or was started by one that does."""
    return in_private_chat() or names_private_chat(getattr(run, "trigger_detail", None))


def error_kind(error: BaseException | None) -> str:
    """What kind of error it is: its type, and the status it came with."""
    status = getattr(error, "status_code", None)
    return type(error).__name__ + (f" (status {status})" if isinstance(status, int) else "")


def error_text(error: BaseException | None, text: str | None = None) -> str:
    """What may be written down about an error: its words (``text`` when given),
    or in a private chat its kind. A provider or a tool quotes what it was asked."""
    if in_private_chat():
        return error_kind(error)
    return str(error) if text is None else text


def _wordless(
    make: Callable[..., logging.LogRecord],
) -> Callable[..., logging.LogRecord]:
    """``make``, for which an error logged from a private chat is only its kind, and
    what the MCP library logs there is withheld: it quotes what an app sent, and
    logs it under no name of its own."""
    found = find_spec("mcp")  # found, not loaded
    library = tuple(f"{at}{os.sep}" for at in (found and found.submodule_search_locations) or ())

    def record(
        name: str,
        level: int,
        file: str,
        line: int,
        msg: Any,
        args: Any,
        exc_info: Any,
        *more: Any,
        **extra: Any,
    ) -> logging.LogRecord:
        if in_private_chat():
            if library and file.startswith(library):
                msg, args, exc_info = WITHHELD, (), None
            if isinstance(msg, BaseException):
                msg = error_kind(msg)
            if isinstance(args, tuple):
                args = tuple(error_kind(a) if isinstance(a, BaseException) else a for a in args)
            if exc_info and exc_info[1] is not None:
                msg, exc_info = f"{msg}: {error_kind(exc_info[1])}", None
        return make(name, level, file, line, msg, args, exc_info, *more, **extra)

    record.wordless = True  # type: ignore[attr-defined]
    return record


def _keep_errors_out_of_the_log() -> None:
    """At the one place every log record is made, so no call has to remember it."""
    make = logging.getLogRecordFactory()
    if not getattr(make, "wordless", False):
        logging.setLogRecordFactory(_wordless(make))
