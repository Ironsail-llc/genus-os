"""Read a document in parts, never losing any of it without saying so."""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from robothor.engine.documents.package import (
    DocumentError,
    detect_format,
    has_macros,
    open_package,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from robothor.engine.documents.blocks import Block, Source

__all__ = ["DocumentPart", "open_document", "read_document"]

#: Characters in one part: what ``read_file`` returns.
DEFAULT_PART_CHARS = 50_000
#: Inside the default 120 s tool timeout.
DEFAULT_MAX_SECONDS = 60.0

_CURSOR = re.compile(r"([0-9a-f]{8}):(\d{1,9}):(\d{1,9}):(\d{1,9})")


@dataclass(frozen=True)
class DocumentPart:
    """Some of a document's text, and everything needed to get the rest.

    The ``text`` of all parts, joined as they are, is the whole document.
    """

    format: str
    text: str
    #: Pass it back to read on. None when this part reaches the end.
    next_cursor: str | None = None
    #: One sentence on what this part leaves out. Empty at the end.
    omitted: str = ""
    starts_at: str = ""
    ends_at: str = ""
    #: ``30 pages``, ``2 sheets``; empty for a format that has neither.
    total: str = ""
    #: Pages in this part that are pictures: see :func:`read_scanned_pages`.
    scanned_pages: list[int] = field(default_factory=list)
    #: What the document has that is not in the text at all.
    notes: list[str] = field(default_factory=list)


def _opener(kind: str) -> Callable[[bytes], Source]:
    # Imported here so that each format needs only its own library.
    if kind == "docx":
        from robothor.engine.documents.word import open_docx

        return open_docx
    if kind == "xlsx":
        from robothor.engine.documents.excel import open_xlsx

        return open_xlsx
    if kind == "pptx":
        from robothor.engine.documents.powerpoint import open_pptx

        return open_pptx
    if kind == "pdf":
        from robothor.engine.documents.pdf import open_pdf

        return open_pdf
    if kind == "csv":
        from robothor.engine.documents.delimited import open_csv

        return open_csv
    from robothor.engine.documents.pictures import open_picture

    return open_picture


def check_package(raw: bytes) -> bool:
    """Refuse an Office file that is unsafe to unpack; whether it has macros."""
    with open_package(raw) as package:
        if "_rels/.rels" not in package.namelist():
            raise DocumentError("corrupt", "the file is damaged or is not an Office file")
        if b"purl.oclc.org/ooxml" in package.read("_rels/.rels"):
            raise DocumentError(
                "unsupported",
                "the file is saved as Strict Open XML; save it as a normal Office file",
            )
        return has_macros(package)


def open_document(raw: bytes, kind: str, *, allow_macros: bool = False) -> Source:
    """The document's sections, checked and opened but not yet read."""
    macros = kind in {"docx", "xlsx", "pptx"} and check_package(raw)
    if macros and not allow_macros:
        raise DocumentError(
            "macros",
            "the file contains macros (programs); ask for a copy saved without them",
        )
    source = _opener(kind)(raw)
    if macros:
        source.notes.append("the file contains macros; they were not run")
    return source


class _Budget:
    """Stops the work at a deadline, checked between blocks."""

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds
        self._end = time.monotonic() + seconds

    def check(self) -> None:
        if time.monotonic() >= self._end:
            raise DocumentError(
                "timeout", f"reading took longer than {self._seconds:g} seconds and was stopped"
            )


def _parse_cursor(cursor: str | None, digest: str, sections: int) -> tuple[int, int, int]:
    if cursor is None:
        return 0, 0, 0
    match = _CURSOR.fullmatch(cursor)
    if match is None:
        raise DocumentError("bad_cursor", "this is not a cursor returned by an earlier read")
    if match.group(1) != digest:
        raise DocumentError("bad_cursor", "this cursor belongs to another file")
    section, block, offset = (int(g) for g in match.groups()[1:])
    if section >= sections:
        raise DocumentError("bad_cursor", "this cursor points past the end of the file")
    return section, block, offset


def _walk(
    source: Source, section: int, block: int, budget: _Budget
) -> Iterator[tuple[int, int, Block]]:
    """Every block from a position on, with the position it has."""
    for s in range(section, len(source.sections)):
        first = block if s == section else 0
        for b, item in enumerate(source.sections[s].blocks()):
            budget.check()
            if b >= first:
                yield s, b, item


def _cut(text: str, room: int) -> int:
    """Where to split a block that is longer than a whole part: after a word."""
    space = max(text.rfind(" ", room // 2, room), text.rfind("\n", room // 2, room))
    return space + 1 if space > 0 else room


def read_document(
    raw: bytes,
    name: str = "",
    *,
    cursor: str | None = None,
    max_chars: int = DEFAULT_PART_CHARS,
    allow_macros: bool = False,
    max_seconds: float = DEFAULT_MAX_SECONDS,
) -> DocumentPart:
    """The document's text from ``cursor`` on, up to ``max_chars`` characters.

    The format is recognised from the content; ``name`` matters only for CSV.
    Raises :class:`DocumentError`. Blocking: call it from a thread, or use
    ``read_document_isolated``, which can also stop a parser that hangs.
    """
    if max_chars < 1:
        raise ValueError("max_chars must be at least 1")
    budget = _Budget(max_seconds)
    kind = detect_format(raw, name)
    try:
        source = open_document(raw, kind, allow_macros=allow_macros)
        return _read_part(raw, kind, source, cursor, max_chars, budget)
    except DocumentError:
        raise
    except ImportError as exc:
        raise DocumentError("unsupported", f"reading {kind} files needs {exc.name}") from exc
    except MemoryError as exc:
        raise DocumentError("too_large", "the file needs too much memory to read") from exc
    except Exception as exc:  # noqa: BLE001 - every parser has its own error types
        raise DocumentError(
            "corrupt", f"the {kind} file is damaged and could not be read ({type(exc).__name__})"
        ) from exc


def _read_part(
    raw: bytes, kind: str, source: Source, cursor: str | None, max_chars: int, budget: _Budget
) -> DocumentPart:
    digest = hashlib.sha256(raw).hexdigest()[:8]
    section, block, offset = _parse_cursor(cursor, digest, len(source.sections))
    parts: list[str] = []
    used = 0
    starts_at = ends_at = ""
    scanned: list[int] = []
    next_at: tuple[int, int, int] | None = None
    reached = False

    for s, b, item in _walk(source, section, block, budget):
        reached = True
        text = item.text if (s, b) == (0, 0) else item.sep + item.text
        skip = offset if (s, b) == (section, block) else 0
        if skip and skip >= len(text):
            raise DocumentError("bad_cursor", "this cursor points past the end of the file")
        text = text[skip:]
        room = max_chars - used
        if len(text) > room and len(text) <= max_chars:
            next_at = (s, b, skip)
            break
        starts_at = starts_at or item.where
        ends_at = item.where
        if item.kind == "scan":
            scanned.append(item.page)
        if len(text) > room:
            cut = _cut(text, room) if room else 0
            if cut:
                parts.append(text[:cut])
            next_at = (s, b, skip + cut)
            break
        parts.append(text)
        used += len(text)

    if cursor is not None and not reached:
        raise DocumentError("bad_cursor", "this cursor points past the end of the file")
    text = "".join(parts)
    notes = list(source.notes)
    if cursor is None and next_at is None and not text:
        notes.append("the document has no text")
    if next_at is None:
        return DocumentPart(kind, text, None, "", starts_at, ends_at, source.total, scanned, notes)
    next_cursor = ":".join([digest, *map(str, next_at)])
    of = f" (the document has {source.total})" if source.total else ""
    omitted = (
        f"This part ends at {ends_at or 'the start'}{of}; the rest is not shown. "
        f'Read on with cursor "{next_cursor}".'
    )
    return DocumentPart(
        kind, text, next_cursor, omitted, starts_at, ends_at, source.total, scanned, notes
    )
