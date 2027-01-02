"""PDF pages: text, tables rebuilt from their layout, filled-in form fields.

A PDF stores words at positions, not rows and columns. The plain text order is
right for prose; only a page whose words line up in columns is rebuilt as a
table, and only when that loses nothing the plain text has.
"""

from __future__ import annotations

import io
import logging
import math
import re
import unicodedata
from collections import Counter
from functools import cache, partial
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
from robothor.engine.documents.symbols import raised

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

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
_RIGHT_TO_LEFT = re.compile("[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]")
_AMOUNT = re.compile(r"\S?\d[\d.,]*[.,]\d\d")
_TWO_NUMBERS = re.compile(r"^\S*\d[.,]\d\d\s+\S?\d")  # of two columns, set close together
#: More cells in a line than this are no table, and would take very long to compare.
_MOST_COLUMNS = 200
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
        self.raised: list[tuple[str, str]] = []  # words as drawn, and with a raised number

    @property
    def text(self) -> str:
        return " ".join(self.texts)

    @property
    def y(self) -> float:
        return self._pieces[0].y

    @property
    def height(self) -> float:
        return self._pieces[0].height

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
                end, text = max(last.end, piece.end), piece.text
                higher = piece.y - last.y > 0.2 * last.height > 0
                if higher and piece.height < 0.9 * last.height and text.strip().isdigit():
                    text = raised(text)  # a footnote's number, not one more digit
                    self.raised.append((last.text + piece.text, last.text + text))
                self._words[-1] = last._replace(text=last.text + text, end=end)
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

        None when two of them want one column, when a number has no column of its
        own or, without ``across``, when one runs over several.
        """
        cells = [""] * len(columns)
        at = -1
        for (start, end), text in zip(self.spans, self.texts, strict=True):
            best = _nearest((start, end), text, columns)
            if best is None or best <= at:
                return None
            if not across and sum(min(end, b) > max(start, a) for a, b in columns) > 1:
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
                best = _nearest((word.start, word.end), word.text, columns)
                if best is None:
                    return None
                cells[best].append(one_line(word.text))
            if all(cells):
                return [" ".join(c) for c in cells]
        return self.cells(columns)


def _is_number(text: str) -> bool:
    return any(c.isdigit() for c in text) and not any(c.isalpha() for c in text)


def _words_and_amount(text: str) -> bool:
    words, _, last = text.rpartition(" ")
    return _AMOUNT.fullmatch(last) is not None and any(c.isalpha() for c in words)


def _nearest(span: tuple[float, float], text: str, columns: Spans) -> int | None:
    """The column a cell stands in. A number has to stand in one and only one."""
    shared = [min(span[1], b) - max(span[0], a) for a, b in columns]
    best = max(shared)
    if _words_and_amount(text):
        return None  # perhaps of two columns, set close together
    if (
        _TWO_NUMBERS.search(text)
        or _is_number(text)
        and (best <= 0 or sum(n > best / 2 for n in shared) > 1)
    ):
        return None
    return shared.index(best)


class _Piece(NamedTuple):
    """Text drawn in one go. ``start`` and ``end`` leave out the blanks around it."""

    text: str
    start: float
    end: float
    y: float
    height: float


def _shown(page: Any) -> list[Any]:
    """Every piece of text the page draws, with its place and size."""
    from pypdf._text_extraction._layout_mode import _fixed_width_page as layout
    from pypdf._text_extraction._layout_mode._text_state_manager import TextStateManager
    from pypdf.generic import ContentStream

    content = ContentStream(page["/Contents"].get_object(), page.pdf, "bytes")
    operations = chain(content.operations, [([], b"Q")])
    fonts = page._layout_mode_fonts()
    return list(layout.recurse_to_target_op(operations, TextStateManager(), b"Q", fonts)[1])


def _lines(shown: list[Any]) -> list[_Line]:
    """The upright text by position, from the top down."""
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
    # Lines with fewer cells cannot say where this one runs two together.
    starts: dict[int, set[int]] = {}
    for line in tabular:
        found = starts.setdefault(len(line.spans), set())
        found.update(round(start * 2) for start, _ in line.spans[1:])
    for line in tabular:
        line.split(set().union(*(s for n, s in starts.items() if n >= len(line.spans))))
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
    if len(gaps) != widest:
        # Headings and numbers set to different sides leave no gap through every line,
        # or too many. The lines with the most cells say where the columns are.
        full = [line.spans for line in lines if len(line.spans) == widest]
        gaps = [(min(s[k][0] for s in full), max(s[k][1] for s in full)) for k in range(widest)]
    return gaps if _numbers_agree(lines, gaps) else None


def _numbers_agree(lines: list[_Line], columns: Spans) -> bool:
    """Numbers of one column stand over one another: others are two columns in one."""
    numbers: dict[int | None, Spans] = {}
    for line in lines:
        for span, text in zip(line.spans, line.texts, strict=True):
            if _is_number(text):
                numbers.setdefault(_nearest(span, text, columns), []).append(span)
    numbers.pop(None, None)
    return all(max(a for a, _ in n) < min(b for _, b in n) for n in numbers.values())


class _Table:
    """Lines of one table, in page order; a wrapped cell makes a line of its own."""

    def __init__(self, line: _Line, before: Spans | None = None) -> None:
        self._before = before  # the columns of the table above; none when uncertain
        self._parted = False  # from lines right above it
        self.lines = [line]
        self._full = [line]  # those with two cells or more
        #: Single lines after the last row: nothing says yet that they belong to it.
        self.left_over: list[_Line] = []

    def lead(self, line: _Line) -> _Table | None:
        """Lines of a few facts that stand above the table ``line`` is in, parted from it."""
        cut = 0
        for n, above in enumerate(self._full[:3], 1):
            if len(above.spans) >= len(line.spans):
                break  # the headings, or a row like this one
            if above.cells(line.spans, across=False) is None and not all(
                above.row(line.spans) or [""]
            ):
                cut = n
        if not cut or len(self._full) > 3:
            return None
        lead = _Table(self._full[0], self._before)
        lead._full, self._full = self._full[:cut], self._full[cut:]
        at = self.lines.index(lead._full[-1]) + 1
        lead.lines, self.lines = self.lines[:at], self.lines[at:]
        self._before, self._parted = lead.headings(), True
        return lead

    def _after_a_space(self, line: _Line) -> bool:
        if len(self.lines) < 2:
            return False
        above, last = self.lines[-2:]
        return last.y - line.y > 1.4 * (above.y - last.y)

    def _fits(self, line: _Line) -> bool:
        near = [self._full[0], *self._full[1:][-20:]]  # enough to know the columns
        return line.cells(_columns(near) or near[0].spans, across=False) is not None

    def takes(self, line: _Line) -> bool:
        """Whether the line belongs to this table."""
        if len(line.spans) > 1 and not self.left_over and not self._after_a_space(line):
            return True
        return self._fits(line)

    def add(self, line: _Line) -> None:
        if len(line.spans) < 2:
            self.left_over.append(line)
            return
        self.lines += [*self.left_over, line]
        self._full.append(line)
        self.left_over = []

    def columns(self) -> Spans | None:
        """Where its columns are. Rows that go on after a line of text have no headings:
        theirs are those of the table above, when that is where their numbers stand.
        """
        if self._before is not None and re.search(r"\d", self._full[0].text):
            over = [
                any(min(end, b) > max(start, a) for a, b in self._before)
                for line in self._full
                for (start, end), text in zip(line.spans, line.texts, strict=True)
                if _is_number(text)
            ]
            if any(over) or self._parted or not self._before:
                sure = all(over) and _numbers_agree(self._full, self._before)
                return self._before if self._before and sure else None
        return _columns(self._full)

    def is_headings(self) -> bool:
        return len(self._full) == 1 and not re.search(r"\d", self._full[0].text)

    def headings(self) -> Spans:
        """The columns for rows further down; none when they are not certain."""
        return self._full[0].spans if self.is_headings() else self.columns() or []

    def rows(self) -> list[str] | None:
        """Tab-separated rows, or None when the lines are only lines."""
        columns = self.columns()
        if columns is None:
            return None
        rows = [r for r in (line.row(columns) for line in self._full) if r]
        if len(rows) * 2 <= len(self._full):
            return None
        if all(len(r) == 2 and _LABEL.fullmatch(r[0]) for r in rows):
            return None  # a numbered list
        if _is_prose(rows):
            if len(rows) < 3:
                return None  # two lines that happen to meet say nothing about the page
            raise _NewspaperError
        return [table_row(line.row(columns) or [line.text]) for line in self.lines]


class _NewspaperError(Exception):
    """The page is set in columns of prose, to be read one after the other."""


def _is_prose(rows: list[list[str]]) -> bool:
    """Sentences in every column. A table has a column of names or numbers."""
    words = [[len(c.split()) for c in column if c] for column in zip(*rows, strict=True)]
    every = [n for column in words for n in column]
    shortest = min(sum(column) / len(column) for column in words if column)
    return sum(every) / len(every) > _PROSE_WORDS and shortest > 2


def _side_by_side(lines: list[_Line]) -> bool:
    """Columns of prose out of step: sentences at the margin, others beside them."""
    alone = [x for x in lines if len(x.spans) == 1 and x.text.count(" ") >= 4]
    margin = min((span[0] for x in lines for span in x.spans), default=0)
    left = [x for x in alone if x.spans[0][0] < margin + 6]
    starts = Counter(round(x.spans[0][0]) for x in alone)
    for start in (start for start, times in starts.items() if times >= 3):
        right = [x.y for x in alone if round(x.spans[0][0]) == start]
        beside = (x for x in left if x.spans[0][1] < start and right[-1] < x.y < right[0])
        if sum(1 for _ in beside) >= 3:
            return True
    return False


def _letters(text: str) -> Counter[str]:
    return Counter("".join(unicodedata.normalize("NFKC", text).split()))


def _with_tables(plain: str, lines: list[_Line]) -> str | None:
    """``lines`` with the aligned ones as tab-separated rows.

    None when there is no table, when the page is set in columns of prose, or
    when the lines lost characters that the plain text has.
    """
    if _letters(plain) - _letters(" ".join(line.text for line in lines)):
        return None
    if any(len(line.spans) > _MOST_COLUMNS for line in lines) or _side_by_side(lines):
        return None
    out: list[str] = []
    table: _Table | None = None
    found = False
    before: Spans | None = None

    def close(table: _Table | None) -> None:
        nonlocal found
        if table is not None:
            rows = table.rows()
            found = found or rows is not None
            if rows is None and table.is_headings():
                out.extend(table_row(line.texts) for line in table.lines)
            else:
                out.extend(rows or [one_line(line.text) for line in table.lines])
            out.extend(one_line(line.text) for line in table.left_over)

    try:
        for line in lines:
            if table is not None and table.takes(line):
                close(table.lead(line))
                table.add(line)
                continue
            if table is not None:
                before = table.headings()
                close(table)
            table = _Table(line, before) if len(line.spans) > 1 else None
            if table is None:
                out.append(one_line(line.text))
        close(table)
    except _NewspaperError:
        return None
    return "\n".join(out) if found else None


def _page_text(page: Any) -> str:
    plain = str(page.extract_text() or "")
    if plain.count("\n") < 1:
        return plain
    turned = False
    try:
        shown = _shown(page)
        turned = any(op.rotated for op in shown)
        lines = _lines(shown)
        for line in lines:
            for drawn, meant in line.raised:
                plain = plain.replace(drawn, meant, 1)
        # By position the letters of Arabic and Hebrew would come in reverse.
        text = (not _RIGHT_TO_LEFT.search(plain) and _with_tables(plain, lines)) or plain
    except Exception as exc:  # noqa: BLE001 - the plain text is already in hand
        logger.debug("no layout for this pdf page: %s", type(exc).__name__)
        text = plain
    if turned or _RIGHT_TO_LEFT.search(plain):
        text += "\n(text on this page is set sideways or right to left; columns may be lost)"
    return text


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

    @cache  # once for all the fields of a page, and only when it has any
    def beside() -> dict[Box, str]:
        try:
            return _words_beside(page)
        except Exception:  # noqa: BLE001 - a field without its label is still read
            return {}

    for reference in page.get("/Annots") or ():
        read = _annotation(reference.get_object(), seen, beside)
        yield from or_else(read, "[Not read: a form field or comment]")


Box = tuple[float, ...]  # left, bottom, right, top


def _distance(one: Box, other: Box) -> float:
    """Between two boxes on one line or one above the other; without end otherwise."""
    across = max(one[0] - other[2], other[0] - one[2])
    up = max(one[1] - other[3], other[1] - one[3])
    half = min(one[3] - one[1], other[3] - other[1]) / 2
    return math.inf if across > 0 and up > -half else max(across, up, 0)


def _words_beside(page: Any) -> dict[Box, str]:
    """The words that surely name a field: near it, nearer to no other field, and all
    others at least twice as far. Options in one row have such words all or none.
    """
    words = [
        ((start, line.y, end, line.y + 0.7 * line.height), text)
        for line in _lines(_shown(page))
        for (start, end), text in zip(line.spans, line.texts, strict=True)
    ]
    widgets = [w for w in (a.get_object() for a in page["/Annots"]) if "/Rect" in w]
    fields = {tuple(float(n) for n in w["/Rect"]): _inherited(w, "/FT") for w in widgets}
    found: dict[Box, str] = {}
    for field, kind in fields.items():
        far = []
        for box, text in words:
            distance = _distance(field, box)
            if kind != "/Btn" and distance < 250 and box[2] <= field[0]:
                distance = min(distance, 6)  # before a blank to fill in, however long
            if distance <= 12:
                far.append((distance, box, text))
        far.sort()
        if not far or (len(far) > 1 and far[1][0] < 2 * far[0][0] + 1):
            continue
        box = far[0][1]
        if kind != "/Btn" and box[2] > field[0]:
            continue  # above a blank there may be its label or just a heading
        if min(fields, key=lambda f: _distance(f, box)) == field:
            found[field] = far[0][2].rstrip(" :")
    options = [f for f, kind in fields.items() if kind == "/Btn"]
    bare = [f for f in options if f not in found]
    return {
        f: text
        for f, text in found.items()
        if f not in options or not any(o[1] < f[3] and f[1] < o[3] for o in bare)
    }


def _annotation(item: Any, seen: set[str], beside: Callable[[], dict[Box, str]]) -> Iterator[str]:
    if item.get("/Subtype") == "/Widget":
        # Rows of a form repeat the short names: only the whole one is unique.
        name = ".".join(reversed([one_line(str(f["/T"])) for f in _lineage(item) if "/T" in f]))
        value = _inherited(item, "/V")
        if hasattr(value, "get_object"):
            value = value.get_object()

        def label() -> str:
            described = item.get("/TU") or beside().get(tuple(map(float, item.get("/Rect", ()))))
            return one_line(str(described or ""))

        if "/AS" in item:
            yield from _option(item, name, value, seen, label())
            return
        if not name or value is None or hasattr(value, "get_data") or name in seen:
            return
        seen.add(name)
        if hasattr(value, "keys"):
            # A signature: a certificate, and who signed when.
            if value.get("/Type") == "/Sig" or "/ByteRange" in value:
                yield f"{name}: {_signature(value)}"
            return
        values = value if isinstance(value, list) else [value]
        shown = one_line(", ".join(_plain_name(v) for v in values))
        if shown:
            words = label()
            yield f"{words} ({name}): {shown}" if words not in {"", name} else f"{name}: {shown}"
    elif item.get("/Subtype") in {"/FreeText", "/Text"} and item.get("/Contents"):
        yield f"[Comment] {one_line(str(item['/Contents']))}"


def _plain_name(value: Any) -> str:
    return one_line(str(value).removeprefix("/"))


def _option(item: Any, name: str, value: Any, seen: set[str], label: str) -> Iterator[str]:
    """A tick box or a round button, always with the answer that is stored for it."""
    shared = "/T" not in item and item.get("/Parent") is not None
    if shared and name not in seen:
        seen.add(name)
        question = one_line(str(_inherited(item["/Parent"].get_object(), "/TU") or ""))
        if value is not None:
            yield (
                f"{question} ({name}): {_plain_name(value)}"
                if question
                else f"{name}: {_plain_name(value)}"
            )
    looks = item["/AP"].get_object().get("/N", {}).get_object() if "/AP" in item else {}
    own = next((state for state in looks if state != "/Off"), None)
    stored = item["/AS"] if value is None or own is None else value
    ticked = stored != "/Off" and own in {None, stored}
    state = _plain_name(own if shared and own else stored)
    answer = f"{name}: {state}" if name else state
    yield f"{'☑' if ticked else '☐'} " + (f"{label} ({answer})" if label else answer)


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
