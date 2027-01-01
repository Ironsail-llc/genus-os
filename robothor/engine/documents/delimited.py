"""CSV and its relatives: any common delimiter, any common encoding."""

from __future__ import annotations

import codecs
import csv
import io
from typing import TYPE_CHECKING

from robothor.engine.documents.blocks import Block, Section, Source, table_row
from robothor.engine.documents.package import DocumentError

if TYPE_CHECKING:
    from collections.abc import Iterator

_DELIMITERS = (",", ";", "\t", "|")
_SAMPLE_CHARS = 20_000


def _decode(raw: bytes) -> tuple[str, str]:
    """The text, and a note when the encoding had to be guessed."""
    for mark, encoding in (
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    ):
        if raw.startswith(mark):
            return raw.decode(encoding, errors="replace"), ""
    if b"\x00" in raw[:1000]:
        little = raw[1:1000:2].count(0) >= raw[0:1000:2].count(0)
        return raw.decode("utf-16-le" if little else "utf-16-be", errors="replace"), ""
    try:
        return raw.decode("utf-8"), ""
    except UnicodeDecodeError:
        return (
            raw.decode("cp1252", errors="replace"),
            "the file is not UTF-8; it was read as Windows Western text, "
            "so check any accented letters",
        )


def _delimiter(text: str) -> str:
    """The delimiter that splits the first lines into the most even table."""
    sample = text[:_SAMPLE_CHARS]
    best, best_score = ",", (0.0, 0)
    for candidate in _DELIMITERS:
        try:
            widths = [len(r) for r in csv.reader(io.StringIO(sample), delimiter=candidate) if r]
        except csv.Error:
            continue
        widths = widths[:50]
        if not widths:
            continue
        common = max(set(widths), key=widths.count)
        if common < 2:
            continue
        score = (widths.count(common) / len(widths), common)
        if score > best_score:
            best, best_score = candidate, score
    return best


def open_csv(raw: bytes) -> Source:
    text, note = _decode(raw)
    delimiter = _delimiter(text)

    def blocks() -> Iterator[Block]:
        try:
            for n, cells in enumerate(
                csv.reader(io.StringIO(text, newline=""), delimiter=delimiter), start=1
            ):
                yield Block(table_row(cells), where=f"row {n}")
        except csv.Error as exc:
            raise DocumentError("corrupt", f"the CSV file could not be split: {exc}") from exc

    return Source([Section(blocks)], notes=[note] if note else [])
