"""What a document to be created looks like, checked before anything is written.

The models double as the tool's schema. Cell values stay plain JSON; what they
mean (money, a percentage, a date) is said once per column.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from robothor.engine.documents.package import DocumentError

#: Cells in one file. Larger data belongs in a CSV export.
MAX_CELLS = 200_000
MAX_BLOCKS = 5_000
MAX_CHARS = 5_000_000
#: Excel's own limit for one cell.
MAX_CELL_CHARS = 32_767
MAX_COLUMNS = 200

_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£"}
_NUMBER = re.compile(r"-?\d{1,15}(\.\d+)?")
#: Control characters, lone surrogates and two code points that XML forbids.
_NOT_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]")
_WINDOWS_NAMES = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)", re.IGNORECASE)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Formula(_Model):
    """A cell Excel calculates. Text that merely starts with ``=`` stays text."""

    formula: str = Field(min_length=2, max_length=8_000)


Cell = Formula | bool | int | float | str | None


class Column(_Model):
    name: str
    format: Literal["text", "integer", "number", "currency", "percent", "date", "datetime"] = "text"
    #: Three-letter code, for ``currency``.
    currency: str = Field("USD", pattern=r"^[A-Z]{3}$")
    #: Digits after the point. Left out, a value keeps all the digits it has.
    decimals: int | None = Field(None, ge=0, le=8)

    def places(self, value: Any) -> int:
        """Digits after the point for one value, as it is printed."""
        if self.decimals is not None:
            return self.decimals
        if isinstance(value, Formula):  # nobody knows its digits yet
            return 0 if self.format == "integer" else 2
        usual = 2 if self.format in {"number", "currency"} else 0
        written = -int(_exact(value, self).as_tuple().exponent)
        return min(max(usual, written), 30)  # what Excel's formats can hold

    @property
    def numeric(self) -> bool:
        return self.format in {"integer", "number", "currency", "percent"}


def _exact(value: Any, column: Column) -> Decimal:
    """The number as a person wrote it: 17.5, not 17.499999999999996."""
    number = Decimal(value) if isinstance(value, int) else Decimal(format(value, ".15g"))
    number = number * 100 if column.format == "percent" else number
    whole = number.to_integral_value()
    return whole if number == whole else number.normalize()


class _Table(_Model):
    columns: list[Column] = Field(min_length=1, max_length=MAX_COLUMNS)
    rows: list[list[Cell]] = []


class Heading(_Model):
    type: Literal["heading"]
    text: str
    level: int = Field(1, ge=1, le=4)


class Paragraph(_Model):
    type: Literal["paragraph"]
    text: str
    bold: bool = False


class ListBlock(_Model):
    type: Literal["list"]
    items: list[str] = Field(min_length=1)
    ordered: bool = False


class Table(_Table):
    type: Literal["table"]


class PageBreak(_Model):
    type: Literal["page_break"]


Block = Annotated[Heading | Paragraph | ListBlock | Table | PageBreak, Field(discriminator="type")]


class Sheet(_Table):
    name: str = Field(min_length=1, max_length=31)


class DocumentRequest(_Model):
    """A Word or PDF file is a list of ``blocks``; an Excel file is a list of ``sheets``."""

    file_name: str = Field(max_length=500)
    title: str = Field("", max_length=300)
    blocks: list[Block] = Field(default=[], max_length=MAX_BLOCKS)
    sheets: list[Sheet] = Field(default=[], max_length=100)


def bad_request(message: str) -> DocumentError:
    return DocumentError("bad_request", message)


def parse_request(data: dict[str, Any], kind: str) -> DocumentRequest:
    """The checked request, or an error that names the field to fix."""
    try:
        request = DocumentRequest.model_validate(_clean(data))
    except ValidationError as exc:
        first = exc.errors(include_url=False, include_input=False)[0]
        where = ".".join(str(p) for p in first["loc"]) or "the request"
        raise bad_request(f"{where}: {first['msg']}") from exc
    wanted, other = ("sheets", "blocks") if kind == "xlsx" else ("blocks", "sheets")
    if not getattr(request, wanted):
        raise bad_request(f"a {kind} file needs {wanted}")
    if getattr(request, other):
        raise bad_request(f"a {kind} file has {wanted}, not {other}")
    tables: list[_Table] = [*request.sheets, *(b for b in request.blocks if isinstance(b, Table))]
    if sum(len(t.columns) * (len(t.rows) + 1) for t in tables) > MAX_CELLS:
        raise DocumentError("too_large", f"the tables have more than {MAX_CELLS} cells")
    for table in tables:
        _check_rows(table, kind)
    return request


def _check_rows(table: _Table, kind: str) -> None:
    for n, row in enumerate(table.rows, start=1):
        if len(row) > len(table.columns):
            raise bad_request(
                f"row {n} has {len(row)} cells but the table has {len(table.columns)} columns"
            )
        for cell in row:
            if isinstance(cell, Formula) and kind != "xlsx":
                raise bad_request(f"row {n} has a formula; only an xlsx file can calculate")
            if isinstance(cell, str) and len(cell) > MAX_CELL_CHARS:
                raise DocumentError(
                    "too_large", f"a cell in row {n} has more than {MAX_CELL_CHARS} characters"
                )
        row += [None] * (len(table.columns) - len(row))


def _clean(value: Any, budget: list[int] | None = None) -> Any:
    """The request without characters that no office file may contain."""
    budget = budget if budget is not None else [MAX_CHARS]
    if isinstance(value, str):
        budget[0] -= len(value)
        if budget[0] < 0:
            raise DocumentError("too_large", f"the text has more than {MAX_CHARS} characters")
        return _NOT_XML.sub("", value)
    if isinstance(value, dict):
        return {k: _clean(v, budget) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_clean(v, budget) for v in value]
    return value


def safe_file_name(asked: str, kind: str) -> str:
    """A plain name with the right extension: no folder, no tricks, no reserved word."""
    name = unicodedata.normalize("NFC", re.split(r"[/\\]", asked)[-1])
    # Letters of every script, with the marks they carry.
    kept = (c if c in "._" or unicodedata.category(c)[0] in "LMN" else "-" for c in name)
    name = re.sub("-+", "-", "".join(kept)).strip(".-_")
    name = name.removesuffix(f".{kind}") or "document"
    if _WINDOWS_NAMES.fullmatch(name.split(".", 1)[0]):
        name = f"file-{name}"
    return f"{name.encode()[:200].decode(errors='ignore')}.{kind}"


#: More columns than this turn the page on its side.
MAX_UPRIGHT_COLUMNS = 7


def column_shares(rows: list[list[str]]) -> list[float]:
    """Shares of the page by what the columns hold, none too thin to read."""
    longest = [max(min(len(t), 60) for t in column) + 3 for column in zip(*rows, strict=True)]
    floor = sum(longest) / len(longest) * 0.4
    shares = [max(n, floor) for n in longest]
    return [s / sum(shares) for s in shares]


def is_wide(request: DocumentRequest) -> bool:
    return any(len(b.columns) > MAX_UPRIGHT_COLUMNS for b in request.blocks if isinstance(b, Table))


# ── Values ───────────────────────────────────────────────────────────


def typed(value: Cell, column: Column) -> Cell | dt.date | dt.datetime:
    """A cell as its column means it. What does not fit the format stays text."""
    if not isinstance(value, str) or column.format == "text":
        return value
    text = value.strip()
    if column.numeric and _NUMBER.fullmatch(text):
        return float(text) if "." in text else int(text)
    try:
        if column.format == "date":
            return dt.date.fromisoformat(text)
        if column.format == "datetime":
            # Excel has no time zones: the clock time is what was asked for.
            return dt.datetime.fromisoformat(text).replace(tzinfo=None)
    except ValueError:
        pass
    return value


def shown(value: Cell, column: Column) -> str:
    """A cell as it is printed in a Word or PDF table."""
    cell = typed(value, column)
    if cell is None or isinstance(cell, Formula):
        return ""
    if isinstance(cell, bool):
        return "Yes" if cell else "No"
    if isinstance(cell, dt.datetime):
        return cell.strftime("%Y-%m-%d %H:%M")
    if isinstance(cell, dt.date):
        return cell.isoformat()
    if isinstance(cell, int | float) and column.numeric:
        with localcontext(rounding=ROUND_HALF_UP):
            digits = f"{abs(_exact(cell, column)):,.{column.places(cell)}f}"
        sign = "-" if cell < 0 else ""
        if column.format == "percent":
            return f"{sign}{digits}%"
        if column.format == "currency":
            return f"{sign}{_SYMBOLS.get(column.currency, f'{column.currency} ')}{digits}"
        return f"{sign}{digits}"
    return str(cell)


def excel_format(column: Column, value: Any) -> str:
    """The Excel number format of a cell."""
    places = column.places(value) if column.numeric and not isinstance(value, str) else 0
    point = f".{'0' * places}" if places else ""
    if column.format == "currency":
        symbol = _SYMBOLS.get(column.currency, f"{column.currency} ")
        return f'"{symbol}"#,##0{point}'
    return {
        "text": "General",
        "integer": f"#,##0{point}",
        "number": f"#,##0{point}",
        "percent": f"0{point}%",
        "date": "yyyy-mm-dd",
        "datetime": "yyyy-mm-dd hh:mm",
    }[column.format]
