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
import re
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, timedelta
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

from robothor.assistant.keys import names_private_chat

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_private: ContextVar[bool] = ContextVar("assistant_private_chat", default=False)

#: What stands in for text that may quote the chat.
WITHHELD = "private chat: details are not recorded"


#: What a name of ours never has: a space or a letter outside ASCII, an address,
#: a path or a file's ending. Run ids, tools, agents and models have none of it.
_MAY_QUOTE = re.compile(r"[^!-~]|://|[?\\]|^[/~.]|\.[A-Za-z]\w{0,4}$")

#: What :func:`error_kind` writes, alone or as the engine says why a model failed.
_A_KIND = re.compile(r"(?:(?:\d{3}|provider unavailable): )?\w+(?: \(status \d+\))?| \(streaming\)")


class LogFields(str):
    """A finished ``key=value`` line, whose writer withheld what may quote the chat."""

    __slots__ = ()


@contextmanager
def private_chat() -> Iterator[None]:
    """Everything started inside answers a private chat."""
    _keep_words_out_of_the_log()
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


def _loggable(value: Any) -> Any:
    """``value`` as a log line of a private chat may have it. A single plain word
    passes: nothing tells it from a name of ours."""
    if isinstance(value, BaseException):
        return error_kind(value)
    if value is None or isinstance(value, (int, float, date, timedelta, LogFields)):
        return value
    if isinstance(value, (list, tuple, set, frozenset)):
        return value if all(_loggable(item) is item for item in value) else WITHHELD
    text = str(value)
    if isinstance(value, Mapping) or _MAY_QUOTE.search(text) and not _A_KIND.fullmatch(text):
        return WITHHELD
    return value


def _wordless(
    make: Callable[..., logging.LogRecord],
) -> Callable[..., logging.LogRecord]:
    """``make``, which fills in a private chat's lines with :func:`_loggable` values only.
    What the MCP library logs there is withheld: it writes what an app sent into the
    line itself, under no name of its own."""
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
            if "%(" in str(msg) and args and isinstance(args[0], Mapping):
                args = ({key: _loggable(a) for key, a in args[0].items()},)
            else:
                args = tuple(_loggable(a) for a in args or ())
            if exc_info and exc_info[1] is not None:
                msg, exc_info = f"{msg}: {error_kind(exc_info[1])}", None
        return make(name, level, file, line, msg, args, exc_info, *more, **extra)

    record.wordless = True  # type: ignore[attr-defined]
    return record


def _keep_words_out_of_the_log() -> None:
    """At the one place every log record is made, so no call has to remember it."""
    make = logging.getLogRecordFactory()
    if not getattr(make, "wordless", False):
        logging.setLogRecordFactory(_wordless(make))
