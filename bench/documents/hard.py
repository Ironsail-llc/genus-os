"""More documents, each built around one way a reader can quietly say something false.

A merged cell that reads as blank, a ticked box that looks like an empty one,
a clause under the wrong number: the text is there, and it is wrong. Every case
here was misread once. Importing this module adds them to the corpus.
"""

from __future__ import annotations

import datetime as dt
import io

from bench.documents.corpus import _book, _edit_zip, _save, absent, case, has, line, row

# ── Excel ────────────────────────────────────────────────────────────


@case(
    "rota.xlsx",
    line("Week 3"),
    row("Name", "Mon", "Tue", "Wed", "Thu"),
    row("Alice", "Early", "Late", "Late", "Late"),
    row("Carol", "Training", "", "Early", "Off"),
    row("Dan", "Training", "Late", "Late", "Off"),
)
def excel_merged_cells() -> bytes:
    """A merged cell says its value for every row and column it covers."""
    wb = _book(
        {
            "Week 3": [
                ["Week 3"],
                ["Name", "Mon", "Tue", "Wed", "Thu"],
                ["Alice", "Early", "Late"],
                ["Carol", "Training", None, "Early", "Off"],
                ["Dan", None, "Late", "Late", "Off"],
            ]
        }
    )
    for cells in ("A1:E1", "C3:E3", "B4:B5"):
        wb["Week 3"].merge_cells(cells)
    return _save(wb)


@case(
    "tracker.xlsx",
    has("Owner"),
    row("T1", "Alice", "open"),
    row("T2", "Bob", "closed", "(hidden row)"),
    row("T3", "Bob", "open"),
)
def excel_hidden_rows() -> bytes:
    """Rows filtered away are in the file, not in the sheet a person sees."""
    wb = _book(
        {
            "Open": [
                ["Ref", "Owner", "State"],
                ["T1", "Alice", "open"],
                ["T2", "Bob", "closed"],
                ["T3", "Bob", "open"],
            ]
        }
    )
    wb["Open"].row_dimensions[3].hidden = True
    return _save(wb)


@case("private.xlsx", has("hidden columns: B"), row("Alice", "31000", "Stores"))
def excel_hidden_column() -> bytes:
    wb = _book({"Staff": [["Name", "Salary", "Team"], ["Alice", 31000, "Stores"]]})
    wb["Staff"].column_dimensions["B"].hidden = True
    return _save(wb)


@case(
    "custom-formats.xlsx",
    row("Euro spacing", "1200"),
    row("Euro", "€12.90"),
    row("Tax number", "012-34-5678"),
    row("Phone", "555-0100"),
    row("Long code", "1234/5678/90"),
    row("Hours", "37:30"),
    row("Minutes", "90:05"),
    row("Weight", "25 kg"),
    row("Ticket", "No. 7"),
    row("Rate", "$20.00 per hour"),
    row("Quoted percent", "12.5%"),
    row("Millions", "$1250000"),
    row("Loss", "-$340.50"),
    row("Change", "-3 down"),
    row("Nothing", "$0.00"),
    row("Flag", "No"),
    row("Spaced", "1200"),
)
def excel_custom_formats() -> bytes:
    accounting = '_-* #,##0.00\\ "€"_-;\\-* #,##0.00\\ "€"_-'
    short_or_long = r"[<=9999999]###-####;####\/####\/##"
    wb = _book({"Data": []})
    for i, (name, value, fmt) in enumerate(
        (
            ("Euro spacing", 1200, '_-* #,##0.00\\ _€_-;_-* "-"??\\ _€_-;_-@_-'),
            ("Euro", 12.9, accounting),
            ("Tax number", 12345678, r"000\-00\-0000"),
            ("Phone", 5550100, short_or_long),
            ("Long code", 1234567890, short_or_long),
            ("Hours", dt.timedelta(hours=37, minutes=30), "[h]:mm"),
            ("Minutes", dt.timedelta(minutes=90, seconds=5), "[mm]:ss"),
            ("Weight", 25, '0" kg"'),
            ("Ticket", 7, '"No. "0'),
            ("Rate", 20, '$0.00" per hour"'),
            ("Quoted percent", 12.5, '0.0"%"'),
            ("Millions", 1250000, '$#,##0,,"M"'),
            ("Loss", -340.5, "$#,##0.00_);($#,##0.00)"),
            ("Change", -3, '0" up";0" down"'),
            ("Nothing", 0, '$#,##0.00;-$#,##0.00;_("$"* "-"??_)'),
            ("Flag", 0, '"Yes";"Yes";"No"'),
            ("Spaced", 1200, "# ##0"),
        ),
        start=1,
    ):
        wb["Data"].cell(i, 1, name)
        wb["Data"].cell(i, 2, value).number_format = fmt
    return _save(wb)


@case(
    "struck.xlsx",
    row("Alice", "~~Early~~ Late"),
    row("Bob", "~~Late~~"),
    row("Carol", "Off"),
)
def excel_struck_text() -> bytes:
    import xlsxwriter

    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {"in_memory": True})
    ws = wb.add_worksheet("Team")
    struck = wb.add_format({"font_strikeout": True})
    ws.write(0, 0, "Alice")
    ws.write_rich_string(0, 1, struck, "Early", " Late")
    ws.write(1, 0, "Bob")
    ws.write(1, 1, "Late", struck)
    ws.write_row(2, 0, ["Carol", "Off"])
    wb.close()
    return out.getvalue()


@case("far.xlsx", row("first", "1"), row("last", "2"))
def excel_last_possible_row() -> bytes:
    """Nobody waits for the rows in between."""
    raw = _save(_book({"Far": [["first", 1], ["last", 2]]}))
    return _edit_zip(
        raw,
        {
            "xl/worksheets/sheet1.xml": lambda b: (
                b.replace(b'"2"', b'"999999999"')
                .replace(b"A2", b"A999999999")
                .replace(b"B2", b"B999999999")
            )
        },
    )


@case("blank-result.xlsx", row("Alice", "", "ok"), absent("IF("))
def excel_formula_that_gives_nothing() -> bytes:
    """A formula whose answer is an empty text has been calculated."""
    import xlsxwriter

    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {"in_memory": True})
    ws = wb.add_worksheet("Check")
    ws.write(0, 0, "Alice")
    ws.write_formula(0, 1, '=IF(A1="Bob","late","")', None, "")
    ws.write(0, 2, "ok")
    wb.close()
    # Excel marks the answer as text; this writer leaves that out.
    return _edit_zip(
        out.getvalue(),
        {"xl/worksheets/sheet1.xml": lambda b: b.replace(b'r="B1"', b'r="B1" t="str"')},
    )


# ── CSV ──────────────────────────────────────────────────────────────


@case("bank.csv", row("02.01.2027", "-12,50"), row("05.01.2027", "-900,00"))
def csv_semicolons_and_decimal_commas() -> bytes:
    """Both marks split every line in two. Only one of them is the separator."""
    return b"02.01.2027;-12,50\n03.01.2027;250,00\n05.01.2027;-900,00\n"


@case("stock.csv", row("Nut", "0,08"), absent("sep="))
def csv_that_names_its_separator() -> bytes:
    return b"sep=;\r\nPart;Price\r\nNut;0,08\r\n"


@case("names.csv", row("Alice; Bob", "3"), row("Carol; Dan", "4"))
def csv_semicolons_inside_the_cells() -> bytes:
    return b"Team,Count\nAlice; Bob,3\nCarol; Dan,4\n"
