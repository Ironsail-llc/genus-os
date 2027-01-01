"""Excel files with typed cells, and formulas that can only look inside the file."""

from __future__ import annotations

import io
import re
from typing import TYPE_CHECKING, Any

from robothor.engine.documents.request import Formula, bad_request, excel_format, shown, typed

if TYPE_CHECKING:
    from robothor.engine.documents.request import DocumentRequest, Sheet

#: Functions that reach outside the workbook, or hide what they refer to.
_BLOCKED = {
    "CALL", "CELL", "CUBEKPIMEMBER", "CUBEMEMBER", "CUBEMEMBERPROPERTY", "CUBERANKEDMEMBER",
    "CUBESET", "CUBESETCOUNT", "CUBEVALUE", "GETPIVOTDATA", "HYPERLINK", "INDIRECT", "INFO",
    "OFFSET", "REGISTER.ID", "RTD", "SQL.REQUEST", "WEBSERVICE",
}  # fmt: skip

_REFERENCE = re.compile(
    r"\$?[A-Z]{1,3}\$?\d{1,7}(:\$?[A-Z]{1,3}\$?\d{1,7})?"
    r"|\$?[A-Z]{1,3}:\$?[A-Z]{1,3}|\$?\d{1,7}:\$?\d{1,7}",
    re.IGNORECASE,
)
_BAD_SHEET_NAME = re.compile(r"[\[\]:*?/\\]|^'|'$|^history$", re.IGNORECASE)

#: Excel keeps 15 digits of a number. Longer ones are account numbers, not amounts.
_MAX_EXACT = 10**15


def check_formula(formula: str, sheets: set[str]) -> None:
    """Refuse a formula that leaves the workbook, or that Excel could not open."""
    from openpyxl.formula import Tokenizer
    from openpyxl.utils import FORMULAE

    start = formula[:80]
    if not formula.startswith("=") or not formula[1:].strip():
        raise bad_request(f"a formula starts with = and says something: {start}")
    try:
        tokens = Tokenizer(formula).items
    except Exception as exc:  # noqa: BLE001 - the tokenizer raises several types
        raise bad_request(f"this formula cannot be read: {start}") from exc
    depth = 0
    for token in tokens:
        depth += {"OPEN": 1, "CLOSE": -1}.get(token.subtype, 0)
        if token.type == "FUNC" and token.subtype == "OPEN":
            name = token.value.rstrip("(").upper()
            if name in _BLOCKED or name not in FORMULAE:
                raise bad_request(f"the function {name} is not allowed in a formula: {start}")
        elif token.type == "OPERAND" and token.subtype == "RANGE":
            _check_reference(token.value, sheets, start)
    if depth:
        raise bad_request(f"a bracket is not closed in this formula: {start}")


def _check_reference(reference: str, sheets: set[str], formula: str) -> None:
    sheet, mark, cells = reference.rpartition("!")
    if mark:
        name = sheet[1:-1].replace("''", "'") if sheet.startswith("'") else sheet
        if name.lower() not in sheets:
            raise bad_request(f"there is no sheet {name!r} in this file: {formula}")
    if not _REFERENCE.fullmatch(cells):
        raise bad_request(f"{reference!r} is not a cell in this file: {formula}")


def _check_names(sheets: list[Sheet]) -> set[str]:
    seen: set[str] = set()
    for sheet in sheets:
        if not sheet.name.strip() or _BAD_SHEET_NAME.search(sheet.name):
            raise bad_request(f"Excel does not allow the sheet name {sheet.name!r}")
        if sheet.name.lower() in seen:
            raise bad_request(f"the sheet name {sheet.name!r} is used twice")
        seen.add(sheet.name.lower())
    return seen


def _write_text(cell: Any, text: str) -> None:
    """Text that stays text, also when somebody edits the cell or saves it as CSV."""
    cell.value = text
    cell.data_type = "s"  # openpyxl would read "=..." as a formula, "#N/A" as an error
    if text.lstrip()[:1] in {"=", "+", "-", "@"}:
        cell.quotePrefix = True


def _write_sheet(ws: Any, sheet: Sheet, sheets: set[str]) -> int:
    """Fill one worksheet; how many formulas it got."""
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    formulas = 0
    widths = [len(c.name) for c in sheet.columns]
    for i, column in enumerate(sheet.columns, start=1):
        head = ws.cell(1, i)
        _write_text(head, column.name)
        head.font = Font(name="Calibri", size=11, bold=True)
        if column.numeric:
            head.alignment = Alignment(horizontal="right")
    formats = [excel_format(c) for c in sheet.columns]
    for r, row in enumerate(sheet.rows, start=2):
        for i, (raw, column) in enumerate(zip(row, sheet.columns, strict=True)):
            value = typed(raw, column)
            if value is None:
                continue
            cell = ws.cell(r, i + 1)
            if isinstance(value, Formula):
                check_formula(value.formula, sheets)
                cell.value = value.formula
                widths[i] = max(widths[i], 14)
                formulas += 1
            elif isinstance(value, str):
                _write_text(cell, value)
            elif isinstance(value, int) and abs(value) >= _MAX_EXACT:
                _write_text(cell, str(value))
            else:
                cell.value = value
            if not isinstance(value, str):
                cell.number_format = formats[i]
            if not isinstance(value, Formula):
                widths[i] = max(widths[i], min(len(shown(raw, column)), 60))
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 8), 60)
    ws.freeze_panes = "A2"
    return formulas


def write_xlsx(request: DocumentRequest) -> tuple[bytes, int]:
    """The workbook, and how many formulas are in it."""
    import openpyxl

    names = _check_names(request.sheets)
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    wb.properties.creator = None
    wb.properties.title = request.title or None
    formulas = 0
    for sheet in request.sheets:
        formulas += _write_sheet(wb.create_sheet(sheet.name), sheet, names)
    wb.calculation.fullCalcOnLoad = True
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue(), formulas
