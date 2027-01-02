"""The one shape every format is read into: sections of text blocks, in order."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, TypeVar

from robothor.engine.documents.package import DocumentError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

T = TypeVar("T")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Block:
    """A heading, a paragraph, one table row, or a marker such as ``[Page 3]``."""

    text: str
    #: What separates it from the block before. A table's rows sit one per line.
    sep: str = "\n"
    #: Where it is, for a person: ``page 3``, ``sheet 'Sales' row 12``.
    where: str = ""
    #: ``scan`` marks a page that is a picture of text, ``blank`` one
    #: without text, ``damaged`` one that could not be read.
    kind: Literal["text", "scan", "blank", "damaged"] = "text"
    page: int = 0


@dataclass(frozen=True)
class Section:
    """A page, slide or sheet. Opened only when it is reached."""

    blocks: Callable[[], Iterator[Block]]


@dataclass(frozen=True)
class Source:
    """An opened document."""

    sections: list[Section]
    #: How much there is: ``30 pages``. Empty when the format does not say.
    total: str = ""
    #: What the reader saw and did not turn into text.
    notes: list[str] = field(default_factory=list)


def count(n: int, thing: str) -> str:
    return f"{n} {thing}" if n == 1 else f"{n} {thing}s"


def or_else(read: Iterable[T], failed: T) -> Iterator[T]:
    """What ``read`` yields, and ``failed`` from where it raises.

    Around each part of a file, so that a broken one costs itself and is named.
    """
    try:
        yield from read
    except (DocumentError, MemoryError):
        raise
    except Exception as exc:  # noqa: BLE001 - every parser has its own error types
        logger.debug("part of a document not read: %s", type(exc).__name__)
        yield failed


def one_line(text: str) -> str:
    """Text as it may stand in a table cell, where tabs and newlines mean structure."""
    return " ".join(text.split())


def table_row(cells: Iterable[str]) -> str:
    """Cells joined by tabs, with empty ones at the end dropped."""
    return "\t".join(one_line(c) for c in cells).rstrip("\t")


def struck(text: str) -> str:
    """Text crossed out on the page: still there to read, no longer meant."""
    words = text.strip()
    return text.replace(words, f"~~{words}~~", 1) if words else text


#: Columns one merged cell is repeated over; a wider one is a banner, not data.
_MAX_REPEATS = 100


def merged_row(cells: list[str], merges: Iterable[tuple[int, int, str, bool]]) -> list[str]:
    """A table row whose merged cells say their value in every column they cover.

    Each merge is its first column, the column after its last, its value, and
    whether it began in an earlier row. A row that is one merged cell from its
    first column on is a heading: it is said once.
    """
    merges = [m for m in merges if m[2]]
    own = {i for i, c in enumerate(cells) if c}
    covered = {
        i for a, b, _, earlier in merges if earlier for i in range(a, min(b, a + _MAX_REPEATS))
    }
    if not own - covered:
        return []
    out = list(cells)
    for first, end, text, earlier in merges:
        if first == 0 and not earlier and all(i < end for i in own):
            return [text]
        last = min(end, first + _MAX_REPEATS)
        out += [""] * (last - len(out))
        out[first:last] = [text] * (last - first)
    return out
