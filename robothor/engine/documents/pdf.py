"""PDF pages: text, tables rebuilt from their layout, filled-in form fields.

A PDF stores words at positions, not rows and columns. The plain text order is
right for prose; only a page whose words line up in columns is rebuilt as a
table, and only when that loses nothing the plain text has.
"""

from __future__ import annotations

import io
import logging
import re
from collections import Counter
from functools import partial
from typing import TYPE_CHECKING, Any

from robothor.engine.documents.blocks import Block, Section, Source, count, one_line, table_row
from robothor.engine.documents.package import DocumentError
from robothor.engine.documents.pictures import scan_block

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

#: A page with less text than this and a large picture is a scan.
_SCAN_MAX_CHARS = 100
#: The same for a picture in the shape of the page: a scan with a stamp or a fax header.
_FULL_PAGE_MAX_CHARS = 600
#: Pixels that make a picture large: a page at 72 dots per inch.
_SCAN_MIN_PIXELS = 400_000
#: Words per cell above which columns are newspaper columns, not a table.
_PROSE_WORDS = 3.5

#: A bullet or clause number standing in a hanging indent.
_LABEL = re.compile(r"[-–•▪●○]|\(?(?:\d{1,3}|[a-zA-Z]|[ivxIVX]{1,5})(?:\.\d{1,3})*[.)]")
_GAP = re.compile(r"\S(?: ?\S)*")


# ── Tables ───────────────────────────────────────────────────────────


Spans = list[tuple[int, int]]


class _Line:
    """A line of the layout and where its cells are: runs of text two blanks apart."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.spans: Spans = [m.span() for m in _GAP.finditer(text)]

    def cells(self, columns: Spans, *, across: bool = True) -> list[str] | None:
        """The cells, each in the column it overlaps most or is nearest to.

        None when two of them want one column, or, without ``across``, when one
        runs over several.
        """
        cells = [""] * len(columns)
        at = -1
        for start, end in self.spans:
            shared = [min(end, b) - max(start, a) for a, b in columns]
            best = max(range(len(columns)), key=shared.__getitem__)
            if best <= at or (not across and sum(n > 0 for n in shared) > 1):
                return None
            cells[best], at = self.text[start:end], best
        return cells


def _columns(lines: list[_Line]) -> Spans | None:
    """Where the columns of these lines are; None when they are not a table."""
    if len(lines) < 2:
        return None
    # The spans of text left between gaps that run through every line.
    gaps: Spans = []
    for start, end in sorted(span for line in lines for span in line.spans):
        if gaps and start - gaps[-1][1] < 2:
            gaps[-1] = gaps[-1][0], max(end, gaps[-1][1])
        else:
            gaps.append((start, end))
    widest = max(len(line.spans) for line in lines)
    if len(gaps) == widest:
        return gaps
    # Headings and numbers set to different sides leave no gap through every line,
    # or too many. The lines with the most cells say where the columns are.
    full = [line.spans for line in lines if len(line.spans) == widest]
    if len(full) > 1:
        return [(min(s[k][0] for s in full), max(s[k][1] for s in full)) for k in range(widest)]
    return gaps if len(gaps) > widest else None


class _Table:
    """Lines of one table, in page order; a wrapped cell makes a line of its own."""

    def __init__(self, line: _Line) -> None:
        self.lines = [line]
        self._full = [line]  # those with two cells or more
        #: Single lines after the last row: nothing says yet that they belong to it.
        self.left_over: list[_Line] = []

    def _fits(self, line: _Line) -> bool:
        near = [self._full[0], *self._full[1:][-20:]]  # enough to know the columns
        return line.cells(_columns(near) or near[0].spans, across=False) is not None

    def add(self, line: _Line) -> bool:
        """Take the line, or say that it does not belong to this table."""
        if len(line.spans) < 2:
            if not self._fits(line):
                return False
            self.left_over.append(line)
            return True
        if self.left_over and not self._fits(line):
            return False
        self.lines += [*self.left_over, line]
        self._full.append(line)
        self.left_over = []
        return True

    def rows(self) -> list[str] | None:
        """Tab-separated rows, or None when the lines are only lines."""
        columns = _columns(self._full)
        if columns is None:
            return None
        rows = [r for r in (line.cells(columns) for line in self._full) if r]
        if len(rows) * 2 <= len(self._full):
            return None
        if all(len(r) == 2 and _LABEL.fullmatch(r[0]) for r in rows):
            return None  # a numbered list
        if _is_prose(rows):
            raise _NewspaperError
        return [table_row(line.cells(columns) or [line.text]) for line in self.lines]


class _NewspaperError(Exception):
    """The page is set in columns of prose, to be read one after the other."""


def _is_prose(rows: list[list[str]]) -> bool:
    """Sentences in every column. A table has a column of names or numbers."""
    words = [[len(c.split()) for c in column if c] for column in zip(*rows, strict=True)]
    every = [n for column in words for n in column]
    shortest = min(sum(column) / len(column) for column in words if column)
    return len(rows) >= 3 and sum(every) / len(every) > _PROSE_WORDS and shortest > 2


def tables_from_layout(plain: str, layout: str) -> str | None:
    """``layout`` with its aligned lines as tab-separated rows.

    None when there is no table, when the page is set in columns of prose, or
    when the layout lost characters that the plain text has.
    """
    missing = Counter("".join(plain.split())) - Counter("".join(layout.split()))
    if missing:
        return None
    out: list[str] = []
    table: _Table | None = None
    found = False

    def close() -> None:
        nonlocal found
        if table is not None:
            rows = table.rows()
            found = found or rows is not None
            out.extend(rows or [one_line(line.text) for line in table.lines])
            out.extend(one_line(line.text) for line in table.left_over)

    try:
        for line in map(_Line, filter(str.strip, layout.split("\n"))):
            if table is not None and table.add(line):
                continue
            close()
            table = _Table(line) if len(line.spans) > 1 else None
            if table is None:
                out.append(one_line(line.text))
        close()
    except _NewspaperError:
        return None
    return "\n".join(out) if found else None


def _page_text(page: Any) -> str:
    plain = str(page.extract_text() or "")
    if plain.count("\n") < 1:
        return plain
    try:
        layout = str(
            page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False)
        )
    except Exception as exc:  # noqa: BLE001 - the plain text is already in hand
        logger.debug("no layout for this pdf page: %s", type(exc).__name__)
        return plain
    return tables_from_layout(plain, layout) or plain


# ── Forms, comments and pictures ─────────────────────────────────────


def _inherited(field: Any, key: str) -> Any:
    """A form field's value, which may be stored on a parent."""
    return next((f[key] for f in _lineage(field) if key in f), None)


def _lineage(field: Any) -> Iterator[Any]:
    """A form field and the groups it is in."""
    for _ in range(20):
        if field is None:
            return
        yield field
        parent = field.get("/Parent")
        field = parent.get_object() if parent is not None else None


def _annotations(page: Any) -> Iterator[str]:
    """What people typed into form fields or wrote on top of the page."""
    seen: set[str] = set()
    for reference in page.get("/Annots") or ():
        item = reference.get_object()
        if item.get("/Subtype") == "/Widget":
            # Rows of a form repeat the short names: only the whole one is unique.
            name = ".".join(reversed([one_line(str(f["/T"])) for f in _lineage(item) if "/T" in f]))
            value = _inherited(item, "/V")
            if hasattr(value, "get_object"):
                value = value.get_object()
            if not name or value is None or hasattr(value, "get_data") or name in seen:
                continue
            seen.add(name)
            values = value if isinstance(value, list) else [value]
            shown = one_line(", ".join(str(v).removeprefix("/") for v in values))
            if shown:
                yield f"{name}: {shown}"
        elif item.get("/Subtype") in {"/FreeText", "/Text"} and item.get("/Contents"):
            yield f"[Comment] {one_line(str(item['/Contents']))}"


def page_pictures(resources: Any) -> Iterator[Any]:
    """Every picture a page can draw, once, without decoding any."""
    waiting = [resources]
    seen: dict[int, Any] = {}  # forms may share one list, or point at each other
    while waiting:
        found = waiting.pop()
        found = found.get_object() if found is not None else {}
        objects = found.get("/XObject", {})
        objects = objects.get_object() if hasattr(objects, "get_object") else objects
        if id(objects) in seen:
            continue
        seen[id(objects)] = objects
        for reference in objects.values():
            item = reference.get_object()
            if id(item) in seen:
                continue
            seen[id(item)] = item
            if item.get("/Subtype") == "/Image":
                yield item
            elif item.get("/Subtype") == "/Form":
                waiting.append(item.get("/Resources"))


def picture_pixels(resources: Any) -> int:
    return sum(int(p.get("/Width", 0)) * int(p.get("/Height", 0)) for p in page_pictures(resources))


def _is_scan(page: Any, text: str) -> bool:
    pictures = [
        (int(p.get("/Width", 0)), int(p.get("/Height", 0)))
        for p in page_pictures(page.get("/Resources"))
    ]
    if sum(w * h for w, h in pictures) < _SCAN_MIN_PIXELS:
        return False
    if len(text) < _SCAN_MAX_CHARS:
        return True
    shape = float(page.mediabox.width / page.mediabox.height)
    return len(text) < _FULL_PAGE_MAX_CHARS and any(
        w * h >= _SCAN_MIN_PIXELS and 0.85 < w / h / shape < 1.18 for w, h in pictures
    )


def _page_block(page: Any, number: int) -> Block:
    from pypdf.errors import LimitReachedError

    try:
        text = _page_text(page).strip()
    except LimitReachedError as exc:
        raise DocumentError("too_large", f"page {number} is too large once unpacked") from exc
    where = f"page {number}"
    scanned = False
    if hasattr(page, "get"):
        try:
            extra = "\n".join(_annotations(page))
            scanned = _is_scan(page, text)
        except LimitReachedError as exc:
            raise DocumentError("too_large", f"page {number} is too large once unpacked") from exc
        except Exception as exc:  # noqa: BLE001 - a broken annotation must not cost the page text
            logger.debug("pdf page %d extras not read: %s", number, type(exc).__name__)
            extra = ""
        text = f"{text}\n{extra}".strip() if extra else text
    if scanned:
        return scan_block(number, text)
    if not text:
        return Block(
            f"[Page {number}]\n(no text on this page)", sep="\n\n", where=where, kind="blank"
        )
    return Block(f"[Page {number}]\n{text}", sep="\n\n", where=where)


def open_reader(raw: bytes) -> Any:
    """A pypdf reader that may read the file, or :class:`DocumentError`."""
    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(raw))
    # An owner password only restricts printing and copying: such a file opens
    # with an empty one. Anything else needs a password nobody gave.
    if getattr(reader, "is_encrypted", False) and not reader.decrypt(""):
        raise DocumentError(
            "encrypted", "the PDF is password-protected; ask for a copy without a password"
        )
    return reader


def open_pdf(raw: bytes) -> Source:
    pages = open_reader(raw).pages
    total = len(pages)
    if not total:
        raise DocumentError("corrupt", "the PDF has no pages; it is damaged")

    def blocks(index: int) -> Iterator[Block]:
        number = index + 1
        try:
            yield _page_block(pages[index], number)
        except DocumentError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad page must not hide the others
            logger.debug("pdf page %d not read", number, exc_info=True)
            yield Block(
                f"[Page {number}]\n(this page is damaged and could not be read: "
                f"{type(exc).__name__})",
                sep="\n\n",
                where=f"page {number}",
                kind="damaged",
            )

    return Source([Section(partial(blocks, i)) for i in range(total)], count(total, "page"))
