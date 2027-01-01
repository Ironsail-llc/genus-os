"""Workbooks: every sheet, every row, values the way the sheet shows them."""

from __future__ import annotations

import datetime as dt
import io
import re
import zipfile
from functools import lru_cache, partial
from itertools import repeat
from typing import TYPE_CHECKING, Any, NamedTuple

from robothor.engine.documents.blocks import Block, Section, Source, count, table_row

if TYPE_CHECKING:
    from collections.abc import Iterator

_FORMULA_TAG = re.compile(rb"<(?:\w+:)?f[ >/]")


class _Format(NamedTuple):
    percent: bool
    currency: str
    decimals: int
    zeros: int


@lru_cache(maxsize=512)
def _parse_format(number_format: str) -> _Format:
    """The parts of an Excel number format that change what a number means."""
    first = number_format.split(";", 1)[0]
    bracketed = re.search(r"\[\$([^\]-]+)", first)
    literal = re.sub(r"\\(.)", r'"\1"', first)  # \$ is another way to write "$"
    bare = re.sub(r"\[[^\]]*\]", "", literal)
    quoted = re.findall(r'"([^"]*)"', bare)
    unquoted = re.sub(r'"[^"]*"', "", bare)
    currency = bracketed.group(1).strip() if bracketed else ""
    if not currency:
        symbol = re.search(r"[$€£¥₹]", "".join(quoted) + unquoted)
        currency = symbol.group(0) if symbol else ""
    decimals = re.search(r"\.(0+)", unquoted)
    zeros = len(unquoted) if re.fullmatch(r"0{2,}", unquoted) else 0
    return _Format("%" in unquoted, currency, len(decimals.group(1)) if decimals else 0, zeros)


def _number(value: float, decimals: int = 0) -> str:
    """All the digits that are there, and at least ``decimals`` of them."""
    text = str(value) if isinstance(value, int) else format(value, ".15g")
    if "e" in text or "n" in text:  # 1e+20, nan, inf
        return text
    whole, _, fraction = text.partition(".")
    fraction = fraction.ljust(decimals, "0")
    return f"{whole}.{fraction}" if fraction else whole


def _clock(value: dt.time | dt.datetime) -> str:
    return value.strftime("%H:%M:%S" if value.second else "%H:%M")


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
    if isinstance(value, int | float):
        spec = _parse_format(number_format or "General")
        if spec.percent:
            return _number(value * 100, spec.decimals) + "%"
        if spec.currency:
            sign = "-" if value < 0 else ""
            gap = " " if spec.currency[-1].isalpha() else ""
            return f"{sign}{spec.currency}{gap}{_number(abs(value), spec.decimals)}"
        if spec.zeros and isinstance(value, int):
            return str(value).zfill(spec.zeros)
        return _number(value)
    return str(value)


def _has_formulas(package: zipfile.ZipFile, path: str) -> bool:
    """Whether a worksheet holds a formula, looking at it in small pieces."""
    with package.open(path) as part:
        tail = b""
        while chunk := part.read(1 << 18):
            if _FORMULA_TAG.search(tail + chunk):
                return True
            tail = chunk[-32:]
    return False


def _formula(cell: Any) -> str:
    value = getattr(cell, "value", None)
    text = getattr(value, "text", value)  # an array formula keeps its text inside
    if isinstance(text, str) and text:
        return (text if text.startswith("=") else f"={text}") + " (not calculated)"
    return ""


def open_xlsx(raw: bytes, *, max_rows: int | None = None) -> Source:
    """``max_rows`` cuts each sheet, for callers that cannot ask for the next part."""
    import openpyxl

    values = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    package = zipfile.ZipFile(io.BytesIO(raw))
    formulas: list[Any] = []  # opened once, and only for a sheet that needs it

    def formula_rows(index: int, path: str) -> Iterator[Any]:
        if not _has_formulas(package, path):
            return repeat(())
        if not formulas:
            formulas.append(openpyxl.load_workbook(io.BytesIO(raw), read_only=True))
        sheet = formulas[0].worksheets[index]
        sheet.reset_dimensions()
        return iter(sheet.iter_rows())

    def blocks(index: int) -> Iterator[Block]:
        sheet = values.worksheets[index]
        hidden = "" if sheet.sheet_state == "visible" else " (hidden)"
        where = f"sheet '{sheet.title}'"
        yield Block(f"## Sheet: {sheet.title}{hidden}", sep="\n\n" if index else "", where=where)
        # The declared size is often wrong, and openpyxl would stop there.
        sheet.reset_dimensions()
        kept = 0
        written = formula_rows(index, sheet._worksheet_path)
        for n, (cells, sources) in enumerate(
            zip(sheet.iter_rows(), written, strict=False), start=1
        ):
            shown = [show(c.value, c.number_format) if c.value is not None else "" for c in cells]
            for i, source in enumerate(sources[: len(shown)]):
                if cells[i].value is None:
                    shown[i] = _formula(source)
            text = table_row(shown)
            if not text:
                continue
            if max_rows is not None and kept >= max_rows:
                yield Block(f"[... rows after {max_rows} truncated]", where=where)
                return
            yield Block(text, where=f"{where} row {n}")
            kept += 1

    names = package.namelist()
    notes = []
    for prefix, thing in (("xl/charts/chart", "chart"), ("xl/media/", "picture")):
        found = sum(n.startswith(prefix) for n in names)
        if found:
            notes.append(f"{count(found, thing)} not read")
    if any(n.startswith(("xl/comments", "xl/threadedComments")) for n in names):
        notes.append("cell comments not read")
    sheets = len(values.worksheets)
    return Source(
        [Section(partial(blocks, i)) for i in range(sheets)], count(sheets, "sheet"), notes
    )
