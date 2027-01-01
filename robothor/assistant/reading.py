"""What a person's file says: how it starts, and its text in parts.

Documents are parsed by ``read_document_isolated``, in a process of its own.
Plain text has nothing to parse and is only decoded. Blocking: call it from a
worker thread.
"""

from __future__ import annotations

import codecs
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from robothor.engine.attachments import human_size
from robothor.engine.documents import DocumentError, DocumentPart, read_document_isolated
from robothor.engine.file_extract import looks_binary

if TYPE_CHECKING:
    from collections.abc import Iterable

#: Characters of a file the model is given in one call.
PART_CHARS = 30_000
#: How much of a file its preview is made from, and shows.
_START_CHARS = 20_000
_PREVIEW_CHARS = 5_000
_PREVIEW_ROWS = 50

#: A file's own line in a list has room for a few words.
_FAILED = {
    "encrypted": "Password-protected",
    "corrupt": "Damaged",
    "too_large": "Too large to read",
    "timeout": "Took too long to read",
}


@dataclass(frozen=True)
class Start:
    """What the person is shown of a file."""

    state: str
    detail: str
    preview: dict[str, Any] | None = None


def _plain_text(data: bytes) -> str | None:
    """The text of a file that is nothing but text, else None."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    if looks_binary(data):
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _text_part(text: str, cursor: str | None, max_chars: int) -> DocumentPart:
    start = int(cursor) if cursor and cursor.isdecimal() else 0
    if cursor is not None and not 0 < start < len(text):
        raise DocumentError("bad_cursor", "this is not a cursor returned by an earlier read")
    end = start + max_chars
    if end >= len(text):
        return DocumentPart("text", text[start:])
    omitted = (
        f"This part ends at character {end} of {len(text)}; the rest is not shown. "
        f'Read on with cursor "{end}".'
    )
    return DocumentPart("text", text[start:end], str(end), omitted)


def read_part(
    data: bytes, name: str, *, cursor: str | None = None, max_chars: int = PART_CHARS
) -> DocumentPart:
    """The file's text from ``cursor`` on. Raises :class:`DocumentError`."""
    try:
        # Macros are never run, and the reader's notes say that the file has some.
        return read_document_isolated(
            data, name, cursor=cursor, max_chars=max_chars, allow_macros=True
        )
    except DocumentError as exc:
        text = _plain_text(data) if exc.code == "unsupported" else None
        if text is None:
            raise
    return _text_part(text, cursor, max_chars)


def read_start(data: bytes, name: str) -> Start:
    """Whether the file can be read, how much there is, and how it starts."""
    try:
        part = read_part(data, name, max_chars=_START_CHARS)
    except DocumentError as exc:
        return Start("failed", _FAILED.get(exc.code, "Not readable"))
    if part.scanned_pages[:1] == [1]:  # a picture: there is no text to show yet
        return Start("ready", "Picture" if part.format == "image" else f"{part.total}, scanned")
    return Start("ready", part.total or human_size(len(data)), _preview(part))


def _preview(part: DocumentPart) -> dict[str, Any] | None:
    text = part.text.replace("\x00", "")  # which the database cannot hold
    more = part.next_cursor is not None
    if part.format not in {"xlsx", "csv"}:
        if not text.strip():
            return None
        shown = text[:_PREVIEW_CHARS]
        return {"kind": "text", "text": shown, "more": more or len(shown) < len(text)}
    lines = text.split("\n")
    if part.format == "xlsx":
        # The first sheet, without the reader's own lines about it.
        heads = [n for n, line in enumerate(lines) if line.startswith("## Sheet: ")]
        more = more or len(heads) > 1
        lines = lines[1 : heads[1]] if len(heads) > 1 else lines[1:]
        lines = [line for line in lines if not line.startswith("(")]
    return _table([line.split("\t") for line in lines if line], more)


def _table(rows: Iterable[list[str]], more: bool) -> dict[str, Any] | None:
    found = list(rows)
    if not found:
        return None
    shown = found[: _PREVIEW_ROWS + 1]
    wide = max(map(len, shown))
    columns, *body = ([*row, *[""] * (wide - len(row))] for row in shown)
    return {
        "kind": "table",
        "columns": columns,
        "rows": body,
        "more": more or len(shown) < len(found),
    }
