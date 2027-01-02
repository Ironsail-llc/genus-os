"""Workbooks: every sheet, every row, values the way the sheet shows them."""

from __future__ import annotations

import datetime as dt
import io
import operator
import posixpath
import re
import zipfile
from functools import lru_cache, partial
from typing import TYPE_CHECKING, Any, NamedTuple

from robothor.engine.documents.blocks import (
    Block,
    Section,
    Source,
    count,
    merged_row,
    one_line,
    or_else,
    struck,
    table_row,
)
from robothor.engine.documents.symbols import raised

if TYPE_CHECKING:
    from collections.abc import Iterator

# ── Number formats ───────────────────────────────────────────────────

#: Quoted text, one escaped character, padding, a bracket, any other character.
_TOKEN = re.compile(
    r'"([^"]*)"|\\(.)|([_*].)|\[([^\]]*)\]|(General|E[+-]|.)', re.DOTALL | re.IGNORECASE
)
_CONDITION = re.compile(r"(<=|>=|<>|<|>|=)(-?\d+(?:\.\d+)?)")
_COMPARE = {
    "<=": operator.le, ">=": operator.ge, "<>": operator.ne,
    "<": operator.lt, ">": operator.gt, "=": operator.eq,
}  # fmt: skip


class _Format(NamedTuple):
    """One section of an Excel number format: what it adds to the digits."""

    condition: tuple[str, float] | None = None
    percent: bool = False
    currency: str = ""
    decimals: int = 0
    zeros: int = 0
    #: Digit places with text between them, as in 000-00-0000.
    pattern: str = ""
    before: str = ""
    after: str = ""
    digits: bool = True


@lru_cache(maxsize=512)
def _parse_format(number_format: str) -> list[_Format]:
    sections: list[list[tuple[str, str]]] = [[]]
    conditions: list[tuple[str, float] | None] = [None]
    for quoted, escaped, padding, bracket, char in _TOKEN.findall(number_format):
        if char == ";":
            sections.append([])
            conditions.append(None)
        elif char and (char in "0#?.,%/" or len(char) == 2):
            sections[-1].append(("place", char))
        elif char.lower() == "general":
            sections[-1].append(("place", "#"))
        elif bracket:
            condition = _CONDITION.fullmatch(bracket)
            if condition:
                conditions[-1] = (condition[1], float(condition[2]))
            elif bracket.startswith("$"):
                sections[-1].append(("symbol", bracket[1:].split("-")[0].strip()))
        else:
            sections[-1].append(("text", " " if padding else quoted or escaped or char))
    return [_read_section(s, c) for s, c in zip(sections, conditions, strict=True)]


def _read_section(parts: list[tuple[str, str]], condition: tuple[str, float] | None) -> _Format:
    places = "".join(text for kind, text in parts if kind == "place")
    texts = "".join(text for kind, text in parts if kind == "text")
    currency = next((text for kind, text in parts if kind == "symbol" and text), "")
    if not currency:
        found = re.search(r"[$€£¥₹]", texts)
        currency = found.group(0) if found else ""
    at = [i for i, (kind, _) in enumerate(parts) if kind == "place"]
    first, last = (at[0], at[-1]) if at else (len(parts), len(parts))

    def words(some: list[tuple[str, str]]) -> str:
        text = "".join(t for kind, t in some if kind == "text").replace(currency or "\0", "")
        # Signs, brackets and blanks are layout. A unit or a label is meaning.
        return text if re.search(r"[^\W\d_]|[%°]", text) else ""

    pattern = "".join(t for _, t in parts) if re.fullmatch("[0#]+", places) else ""
    between = any(kind == "text" for kind, _ in parts[first:last])
    if re.fullmatch("#[# ]* ##0", pattern.strip()):
        between = False  # blanks between thousands
    decimals = re.search(r"\.(0+)", places)
    scaled = places.endswith(",")  # shown in thousands or millions; the whole number is given
    return _Format(
        condition,
        "%" in places,
        currency,
        len(decimals.group(1)) if decimals else 0,
        len(places) if re.fullmatch("0{2,}", places) else 0,
        pattern if between else "",
        words(parts[:first]),
        "" if scaled else words(parts[last + 1 :]),
        bool(at),
    )


def _format_for(value: float, number_format: str) -> _Format:
    """The section Excel uses: by condition, else positive; negative; zero."""
    sections = _parse_format(number_format)
    if any(s.condition for s in sections):
        for section in sections:
            if section.condition is None:
                return section
            sign, limit = section.condition
            if _COMPARE[sign](value, limit):
                return section
    chosen = sections[0]
    if value < 0 and len(sections) > 1:
        chosen = sections[1]
    elif value == 0 and len(sections) > 2 and not sections[2].digits:
        chosen = sections[2]
    # Neither digits nor words, such as "-" or nothing at all: the number is still there.
    return chosen if chosen.digits or chosen.before else sections[0]


def _fill(pattern: str, value: int) -> str:
    """12345678 in the places of 000-00-0000."""
    places = re.findall("[0#]", pattern)
    digits = list(str(value).rjust(len(places)))
    extra, digits = digits[: len(digits) - len(places)], digits[len(digits) - len(places) :]
    shown = iter("0" if d == " " and p == "0" else d for d, p in zip(digits, places, strict=True))
    return "".join(extra) + re.sub("[0#]", lambda _: next(shown).strip(), pattern).strip()


def _number(value: float, decimals: int = 0) -> str:
    """All the digits that are there, and at least ``decimals`` of them."""
    text = str(value) if isinstance(value, int) else format(value, ".15g")
    if "e" in text or "n" in text:  # 1e+20, nan, inf
        return text
    whole, _, fraction = text.partition(".")
    fraction = fraction.ljust(decimals, "0")
    return f"{whole}.{fraction}" if fraction else whole


def _show_number(value: float, number_format: str) -> str:
    spec = _format_for(value, number_format)
    if not spec.digits and spec.before:
        return spec.before.strip()  # a format that shows a word, such as "Yes"
    sign, size = "-" if value < 0 else "", abs(value)
    if spec.pattern and size == int(size):
        return sign + _fill(spec.pattern, int(size))
    if spec.percent:
        digits = _number(size * 100, spec.decimals) + "%"
    elif spec.currency:
        gap = " " if spec.currency[-1].isalpha() else ""
        digits = f"{spec.currency}{gap}{_number(size, spec.decimals)}"
    else:
        digits = _number(size).zfill(spec.zeros)
    return f"{spec.before}{sign}{digits}{spec.after}".strip()


def _clock(value: dt.time | dt.datetime) -> str:
    return value.strftime("%H:%M:%S" if value.second else "%H:%M")


def _duration(value: dt.timedelta, number_format: str) -> str:
    """Hours past 24, as [h]:mm shows them; minutes when the format counts those."""
    seconds = round(abs(value.total_seconds()))
    minutes, seconds = divmod(seconds, 60)
    sign = "-" if value < dt.timedelta() else ""
    if re.search(r"\[m+\]", number_format, re.IGNORECASE):
        return f"{sign}{minutes}:{seconds:02d}"
    shown = f"{sign}{minutes // 60}:{minutes % 60:02d}"
    return f"{shown}:{seconds:02d}" if seconds else shown


def show(value: Any, number_format: str = "General") -> str:
    """One cell as text: what a person reads in the sheet, without losing digits."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, dt.datetime):
        day = value.date().isoformat()
        return day if value.time() == dt.time() else f"{day} {_clock(value)}"
    if isinstance(value, dt.time):
        return _clock(value)
    if isinstance(value, dt.timedelta):
        return _duration(value, number_format or "")
    if isinstance(value, int | float):
        return _show_number(value, number_format or "General")
    if isinstance(value, list):  # text in several fonts
        return "".join(map(_rich, value)).replace("~~~~", "")
    return str(value)


def _rich(part: Any) -> str:
    text, font = str(part), getattr(part, "font", None)
    if font is not None and font.vertAlign == "superscript":
        text = raised(text)
    return struck(text) if font is not None and font.strike else text


# ── Sheets ───────────────────────────────────────────────────────────

_MERGE = re.compile(rb'<(?:\w+:)?mergeCell\s[^>]*?ref="([A-Z]+\d+):([A-Z]+\d+)"')


class _Merge(NamedTuple):
    top: int
    left: int
    bottom: int
    right: int


def _merges(package: zipfile.ZipFile, path: str) -> list[_Merge]:
    """The merged cells of a sheet. They are listed after its rows, so look ahead."""
    from openpyxl.utils.cell import coordinate_to_tuple

    found: dict[tuple[bytes, bytes], None] = {}
    with package.open(path) as part:
        tail = b""
        while chunk := part.read(1 << 18):
            found.update(dict.fromkeys(_MERGE.findall(tail + chunk)))
            tail = chunk[-200:]
    return sorted(
        _Merge(*coordinate_to_tuple(a.decode()), *coordinate_to_tuple(b.decode())) for a, b in found
    )


def _comments(package: zipfile.ZipFile, path: str) -> Iterator[str]:
    """What people wrote on the cells of a sheet, which is kept in a part of its own."""
    from lxml import etree

    def parts(name: str, tag: str) -> Iterator[Any]:
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        yield from etree.fromstring(package.read(name), parser).iter(f"{{*}}{tag}")

    folder, name = posixpath.split(path)
    links = f"{folder}/_rels/{name}.rels"
    if links not in package.namelist():
        return
    for link in parts(links, "Relationship"):
        if not link.get("Type", "").endswith("/comments"):
            continue
        target = posixpath.normpath(posixpath.join("/", folder, link.get("Target"))).lstrip("/")
        authors = [author.text or "" for author in parts(target, "author")]
        for comment in parts(target, "comment"):
            text = one_line("".join(t.text or "" for t in comment.iter("{*}t")))
            author = authors[int(comment.get("authorId", 0))]
            if text.startswith("[Threaded comment]"):  # advice for old programs comes first
                text, author = text.split("Comment:", 1)[-1].strip(), ""
            yield f"[Comment on {comment.get('ref')} by {author or 'someone'}] {text}"


def _sheet_rows(sheet: Any) -> Iterator[tuple[int, list[Any], dict[str, Any], Any]]:
    """Each row that is stored: its number, its cells, its properties; and the parser.

    openpyxl's own ``iter_rows`` also returns every missing row in between, of
    which a damaged file can have a billion, and keeps hidden rows to itself.
    """
    from openpyxl.cell.read_only import ReadOnlyCell
    from openpyxl.worksheet._reader import FORMULA_TAG, VALUE_TAG, WorkSheetParser

    class Parser(WorkSheetParser):
        def parse_cell(self, element: Any) -> dict[str, Any]:
            try:
                cell: dict[str, Any] = super().parse_cell(element)
            except (ValueError, IndexError):  # a number that is none, a text that is not there
                element.set("t", "str")
                element.find(VALUE_TAG).text = "[not read]"
                cell = super().parse_cell(element)
            formula = element.find(FORMULA_TAG)
            # A shared formula is written once, in a cell that may have its result.
            if formula is not None and (cell["value"] is None or formula.text):
                written = self.parse_formula(element)
                if cell["value"] is None and element.get("t") != "str":
                    cell["value"] = _formula(written)
                    cell["data_type"] = "f"
            return cell

    book = sheet.parent
    with sheet._get_source() as source:
        parser = Parser(
            source,
            sheet._shared_strings,
            data_only=True,
            epoch=book.epoch,
            date_formats=book._date_formats,
            timedelta_formats=book._timedelta_formats,
            rich_text=True,
        )
        for n, cells in parser.parse():
            found = [ReadOnlyCell(sheet, **c) for c in cells]
            yield n, found, parser.row_dimensions.pop(str(n), {}), parser


def _formula(value: Any) -> str | None:
    text = getattr(value, "text", value)  # an array formula keeps its text inside
    if isinstance(text, str) and text.strip("="):
        return (text if text.startswith("=") else f"={text}") + " (not calculated)"
    return None


def _cell_text(cell: Any) -> str:
    if cell.value is None:
        return ""
    if cell.data_type == "f":
        return str(cell.value)
    try:
        text = show(cell.value, cell.number_format)
    except IndexError:  # a style that is not in the file
        return f"{show(cell.value)} [format not read]"
    return struck(text) if cell.font.strike and "~~" not in text else text


def _hidden_columns(parser: Any) -> str:
    """``B, D-F``: columns that are in the file and not in the sheet a person sees."""
    from openpyxl.utils import get_column_letter

    names = []
    for column in parser.column_dimensions.values():
        if _on(column.get("hidden")):
            first, last = (get_column_letter(int(column[k])) for k in ("min", "max"))
            names.append(first if first == last else f"{first}-{last}")
    return ", ".join(names)


def _on(flag: str | None) -> bool:
    return flag in {"1", "true"}


def open_xlsx(raw: bytes, *, max_rows: int | None = None) -> Source:
    """``max_rows`` cuts each sheet, for callers that cannot ask for the next part."""
    import openpyxl

    book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True, rich_text=True)
    package = zipfile.ZipFile(io.BytesIO(raw))

    def blocks(index: int) -> Iterator[Block]:
        sheet = book.worksheets[index]
        hidden = "" if sheet.sheet_state == "visible" else " (hidden)"
        where = f"sheet '{sheet.title}'"
        yield Block(f"## Sheet: {sheet.title}{hidden}", sep="\n\n" if index else "", where=where)
        yield from or_else(
            rows(sheet, where), Block("[Not read: the rest of the sheet]", where=where)
        )
        said = (Block(text, where=where) for text in _comments(package, sheet._worksheet_path))
        yield from or_else(said, Block("[Not read: the comments of the sheet]", where=where))

    def rows(sheet: Any, where: str) -> Iterator[Block]:
        waiting = _merges(package, sheet._worksheet_path)
        if waiting:
            yield Block("(merged cells: the value is repeated in each cell)", where=where)
        waiting.reverse()
        open_merges: dict[int, tuple[_Merge, str]] = {}
        kept = 0
        for at, (n, cells, properties, parser) in enumerate(_sheet_rows(sheet)):
            if at == 0 and (columns := _hidden_columns(parser)):
                yield Block(f"(hidden columns: {columns})", where=where)
            shown = [""] * max((c.column for c in cells), default=0)
            for cell in cells:
                shown[cell.column - 1] = _cell_text(cell)
            while waiting and waiting[-1].top <= n:
                merge = waiting.pop()
                text = shown[merge.left - 1] if merge.left <= len(shown) else ""
                open_merges[merge.left] = merge, text if merge.top == n else ""
            open_merges = {k: m for k, m in open_merges.items() if m[0].bottom >= n}
            text = table_row(
                merged_row(
                    shown,
                    [(m.left - 1, m.right, text, m.top < n) for m, text in open_merges.values()],
                )
            )
            if not text:
                continue
            if max_rows is not None and kept >= max_rows:
                yield Block(f"[... rows after {max_rows} truncated]", where=where)
                return
            if _on(properties.get("hidden")):
                text += "\t(hidden row)"
            yield Block(text, where=f"{where} row {n}")
            kept += 1

    names = package.namelist()
    notes = []
    for prefix, thing in (("xl/charts/chart", "chart"), ("xl/media/", "picture")):
        found = sum(n.startswith(prefix) for n in names)
        if found:
            notes.append(f"{count(found, thing)} not read")
    sheets = len(book.worksheets)
    return Source(
        [Section(partial(blocks, i)) for i in range(sheets)], count(sheets, "sheet"), notes
    )
