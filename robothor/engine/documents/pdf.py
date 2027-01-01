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
from itertools import chain
from typing import TYPE_CHECKING, Any, NamedTuple

from robothor.engine.documents.blocks import (
    Block,
    Section,
    Source,
    count,
    one_line,
    or_else,
    table_row,
)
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
#: Text up to a run of blanks, which some programs draw in place of a column.
_GAP = re.compile(r"\s?(\S(?:\s?\S)*)\s?")
#: Space between two pieces of text, in heights of the letters: a new word, a new cell.
_WORD_GAP = 0.12
_CELL_GAP = 0.7


# ── Tables ───────────────────────────────────────────────────────────


Spans = list[tuple[float, float]]


class _Line:
    """A line of the page: its cells and where each begins and ends, in points."""

    def __init__(self) -> None:
        self.spans: Spans = []
        self.texts: list[str] = []
        self._pieces: list[_Piece] = []

    @property
    def text(self) -> str:
        return " ".join(self.texts)

    @property
    def y(self) -> float:
        return self._pieces[0].y

    def takes(self, piece: _Piece) -> bool:
        """On this line: as high, or less than a line lower and beside what is there."""
        drop = self.y - piece.y
        height = min(self._pieces[0].height, piece.height)
        return drop < 0.1 * height or (
            drop < 0.8 * height
            and len(self._pieces) < 500  # no line of a real page: each is compared below
            and not any(
                min(p.end, piece.end) - max(p.start, piece.start) > 0.3 * height
                for p in self._pieces
            )
        )

    def add(self, piece: _Piece) -> None:
        self._pieces.append(piece)

    def close(self) -> None:
        """Join the pieces into words, and the words into cells where a wide space is."""
        self._words: list[_Piece] = []
        for piece in sorted(self._pieces, key=lambda p: p.start):
            last = self._words[-1] if self._words else None
            if last and piece.start - last.end <= _WORD_GAP * piece.height:
                end = max(last.end, piece.end)
                self._words[-1] = last._replace(text=last.text + piece.text, end=end)
            else:
                self._words.append(piece)
        self.split(set())

    def split(self, starts: set[int]) -> None:
        """A narrow space is between cells too when the next word begins where others do."""
        self.spans, self.texts = [], []
        for word in self._words:
            gap = word.start - self.spans[-1][1] if self.spans else None
            if gap is None or gap > _CELL_GAP * word.height or round(word.start * 2) in starts:
                self.spans.append((word.start, word.end))
                self.texts.append(one_line(word.text))
            else:
                self.spans[-1] = self.spans[-1][0], word.end
                self.texts[-1] += " " + one_line(word.text)

    def cells(self, columns: Spans, *, across: bool = True) -> list[str] | None:
        """The cells, each in the column it overlaps most or is nearest to.

        None when two of them want one column, or, without ``across``, when one
        runs over several.
        """
        cells = [""] * len(columns)
        at = -1
        for (start, end), text in zip(self.spans, self.texts, strict=True):
            shared = [min(end, b) - max(start, a) for a, b in columns]
            best = shared.index(max(shared))
            if best <= at or (not across and sum(n > 0 for n in shared) > 1):
                return None
            cells[best], at = text, best
        return cells

    def row(self, columns: Spans) -> list[str] | None:
        """The cells by column; words one by one where that fills every column,
        as in headings centred close together.
        """
        if len(self.spans) < len(columns) and self.cells(columns, across=False) is None:
            cells: list[list[str]] = [[] for _ in columns]
            for word in self._words:
                shared = [min(word.end, b) - max(word.start, a) for a, b in columns]
                cells[shared.index(max(shared))].append(one_line(word.text))
            if all(cells):
                return [" ".join(c) for c in cells]
        return self.cells(columns)


class _Piece(NamedTuple):
    """Text drawn in one go. ``start`` and ``end`` leave out the blanks around it."""

    text: str
    start: float
    end: float
    y: float
    height: float


def _lines(page: Any) -> list[_Line]:
    """The page's upright text by position, from the top down."""
    from pypdf._text_extraction._layout_mode import _fixed_width_page as layout
    from pypdf._text_extraction._layout_mode._text_state_manager import TextStateManager
    from pypdf.generic import ContentStream

    content = ContentStream(page["/Contents"].get_object(), page.pdf, "bytes")
    operations = chain(content.operations, [([], b"Q")])
    fonts = page._layout_mode_fonts()
    _, shown = layout.recurse_to_target_op(operations, TextStateManager(), b"Q", fonts)
    pieces = []
    for op in shown:
        if op.rotated or not op.font.interpretable:
            continue
        width = (op.displaced_tx - op.tx) / max(len(op.text), 1)
        for m in _GAP.finditer(op.text):
            start, end = op.tx + width * m.start(1), op.tx + width * m.end(1)
            pieces.append(_Piece(m.group(), start, end, op.ty, op.font_height))
    lines: list[_Line] = []
    for piece in sorted(pieces, key=lambda p: (-p.y, p.start)):
        if not lines or not lines[-1].takes(piece):
            lines.append(_Line())
        lines[-1].add(piece)
    for line in lines:
        line.close()
    tabular = [line for line in lines if len(line.spans) > 1]
    starts = {round(start * 2) for line in tabular for start, _ in line.spans[1:]}
    for line in tabular:
        line.split(starts)
    return lines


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

    def _after_a_space(self, line: _Line) -> bool:
        if len(self.lines) < 2:
            return False
        above, last = self.lines[-2:]
        return last.y - line.y > 1.4 * (above.y - last.y)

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
        if (self.left_over or self._after_a_space(line)) and not self._fits(line):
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
        rows = [r for r in (line.row(columns) for line in self._full) if r]
        if len(rows) * 2 <= len(self._full):
            return None
        if all(len(r) == 2 and _LABEL.fullmatch(r[0]) for r in rows):
            return None  # a numbered list
        if _is_prose(rows):
            raise _NewspaperError
        return [table_row(line.row(columns) or [line.text]) for line in self.lines]


class _NewspaperError(Exception):
    """The page is set in columns of prose, to be read one after the other."""


def _is_prose(rows: list[list[str]]) -> bool:
    """Sentences in every column. A table has a column of names or numbers."""
    words = [[len(c.split()) for c in column if c] for column in zip(*rows, strict=True)]
    every = [n for column in words for n in column]
    shortest = min(sum(column) / len(column) for column in words if column)
    return len(rows) >= 3 and sum(every) / len(every) > _PROSE_WORDS and shortest > 2


def _with_tables(plain: str, lines: list[_Line]) -> str | None:
    """``lines`` with the aligned ones as tab-separated rows.

    None when there is no table, when the page is set in columns of prose, or
    when the lines lost characters that the plain text has.
    """
    found_text = "".join("".join(line.text.split()) for line in lines)
    if Counter("".join(plain.split())) - Counter(found_text):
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
        for line in lines:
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
        return _with_tables(plain, _lines(page)) or plain
    except Exception as exc:  # noqa: BLE001 - the plain text is already in hand
        logger.debug("no layout for this pdf page: %s", type(exc).__name__)
        return plain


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
        yield from or_else(_annotation(reference, seen), "[Not read: a form field or comment]")


def _annotation(reference: Any, seen: set[str]) -> Iterator[str]:
    item = reference.get_object()
    if item.get("/Subtype") == "/Widget":
        # Rows of a form repeat the short names: only the whole one is unique.
        name = ".".join(reversed([one_line(str(f["/T"])) for f in _lineage(item) if "/T" in f]))
        value = _inherited(item, "/V")
        if hasattr(value, "get_object"):
            value = value.get_object()
        if not name or value is None or hasattr(value, "get_data") or name in seen:
            return
        seen.add(name)
        if hasattr(value, "keys"):
            # A signature: a certificate, and who signed when.
            if value.get("/Type") == "/Sig" or "/ByteRange" in value:
                yield f"{name}: {_signature(value)}"
            return
        values = value if isinstance(value, list) else [value]
        shown = one_line(", ".join(str(v).removeprefix("/") for v in values))
        if shown:
            yield f"{name}: {shown}"
    elif item.get("/Subtype") in {"/FreeText", "/Text"} and item.get("/Contents"):
        yield f"[Comment] {one_line(str(item['/Contents']))}"


def _signature(value: Any) -> str:
    day = re.match(r"D:(\d{4})(\d\d)(\d\d)", str(value.get("/M", "")))
    by = f" by {one_line(str(value['/Name']))}" if value.get("/Name") else ""
    return f"signed{by}" + (f" on {'-'.join(day.groups())}" if day else "")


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
        text = _page_text(page).rstrip().lstrip("\n ")  # a tab is an empty first cell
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
        text = "\n".join(filter(None, (text, extra)))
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
