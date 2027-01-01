"""More documents, each built around one way a reader can quietly say something false.

A merged cell that reads as blank, a ticked box that looks like an empty one,
a clause under the wrong number: the text is there, and it is wrong. Every case
here was misread once. Importing this module adds them to the corpus.
"""

from __future__ import annotations

import datetime as dt
import io

from bench.documents.corpus import (
    _W,
    _book,
    _doc,
    _edit_zip,
    _save,
    _xml,
    absent,
    case,
    has,
    line,
    row,
)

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


# ── Word ─────────────────────────────────────────────────────────────

_MATH = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'


def _word(body: str, numbering: str = "", styles: str = "") -> bytes:
    """A document from raw WordprocessingML, with list definitions of its own."""
    d = _doc()
    for definition in _xml(f"<w:x {_W}>{numbering}</w:x>"):
        root = d.part.numbering_part.element
        if definition.tag.endswith("}abstractNum"):
            root.insert(0, definition)  # Word wants these before the lists that use them
        else:
            root.append(definition)
    for style in _xml(f"<w:x {_W}>{styles}</w:x>"):
        d.styles.element.append(style)
    for block in _xml(f"<w:x {_W} {_MATH}>{body}</w:x>"):
        d.element.body.sectPr.addprevious(block)
    return _save(d)


def _run(text: str, look: str = "") -> str:
    return f'<w:r><w:rPr>{look}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'


def _par(*runs: str, properties: str = "") -> str:
    return f"<w:p><w:pPr>{properties}</w:pPr>{''.join(runs)}</w:p>"


def _clause(level: int, text: str, extra: str = "") -> str:
    number = f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="71"/></w:numPr>{extra}'
    return _par(_run(text) if text else "", properties=number)


def _level(i: int, style: str, text: str, more: str = "") -> str:
    return (
        f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="{style}"/>{more}'
        f'<w:lvlText w:val="{text}"/></w:lvl>'
    )


def _list(levels: str) -> str:
    return (
        f'<w:abstractNum w:abstractNumId="71">{levels}</w:abstractNum>'
        '<w:num w:numId="71"><w:abstractNumId w:val="71"/></w:num>'
    )


@case(
    "rules.docx",
    line("Part I General", "1. Definitions", "2. Notices"),
    line("Part II Payment", "3. Invoices", "4. Interest"),
)
def word_clauses_that_never_restart() -> bytes:
    levels = _level(0, "upperRoman", "Part %1")
    levels += _level(1, "decimal", "%2.", '<w:lvlRestart w:val="0"/>')
    clauses = [(0, "General"), (1, "Definitions"), (1, "Notices")]
    clauses += [(0, "Payment"), (1, "Invoices"), (1, "Interest")]
    return _word("".join(_clause(*c) for c in clauses), _list(levels))


@case("access.docx", line("1. Access", "2. Keys", "4. Alarms", "5. Visitors"))
def word_empty_clause() -> bytes:
    """An empty numbered paragraph takes a number; a deleted one does not."""
    gone = "<w:rPr><w:del w:id='8' w:author='Bob'/></w:rPr>"
    body = _clause(0, "Access") + _clause(0, "Keys") + _clause(0, "")
    body += _clause(0, "", gone) + _clause(0, "Alarms") + _clause(0, "Visitors")
    return _word(body, _list(_level(0, "decimal", "%1.")))


@case("lease.docx", line("Article II. Term", "Section 2.01 Two years", "Section 2.02 Renewal"))
def word_legal_style_numbers() -> bytes:
    levels = _level(0, "upperRoman", "Article %1.")
    levels += _level(1, "decimalZero", "Section %1.%2", "<w:isLgl/>")
    clauses = ((0, "Parties"), (0, "Term"), (1, "Two years"), (1, "Renewal"))
    return _word("".join(_clause(*c) for c in clauses), _list(levels))


@case("house.docx", line("1. Purpose", "2. Expenses", "2.1 Receipts"))
def word_numbers_from_a_list_style() -> bytes:
    """What Word writes for "Define New List Style": the list points at the style."""
    levels = _level(0, "decimal", "%1.") + _level(1, "decimal", "%1.%2")
    numbering = (
        f'<w:abstractNum w:abstractNumId="72"><w:styleLink w:val="House"/>{levels}</w:abstractNum>'
        '<w:num w:numId="72"><w:abstractNumId w:val="72"/></w:num>'
    )
    style = (
        '<w:style w:type="numbering" w:styleId="House"><w:name w:val="House"/><w:pPr><w:numPr>'
        '<w:numId w:val="72"/></w:numPr></w:pPr></w:style>'
    )
    clauses = ((0, "Purpose"), (0, "Expenses"), (1, "Receipts"))
    body = "".join(_clause(*c) for c in clauses)
    return _word(body, _list('<w:numStyleLink w:val="House"/>') + numbering, style)


def _old_box(ticked: bool) -> str:
    state = "<w:checked/>" if ticked else '<w:default w:val="0"/>'
    return (
        '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="Box"/>'
        f"<w:checkBox><w:sizeAuto/>{state}</w:checkBox></w:ffData></w:fldChar></w:r>"
        "<w:r><w:instrText> FORMCHECKBOX </w:instrText></w:r>"
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
    )


def _symbol(font: str, code: str) -> str:
    return f'<w:r><w:sym w:font="{font}" w:char="{code}"/></w:r>'


@case(
    "starter.docx",
    line("Parking: ☒ Yes ☐ No", "Payment: Bank transfer"),
    line("Fit for work: ☑ Yes ☐ No", "Trained: ☑ Yes ☐ No", "Agreed: ☐ Yes ☑ No"),
    line("Dose 5 μg, ≤ 3 a day"),
)
def word_boxes_and_choices() -> bytes:
    """Three ways to draw a tick box, and a choice kept outside the text."""
    choice = (
        '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:ddList><w:result w:val="1"/>'
        '<w:listEntry w:val="Cash"/><w:listEntry w:val="Bank transfer"/></w:ddList></w:ffData>'
        '</w:fldChar></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
    )
    wingdings = '<w:rFonts w:ascii="Wingdings" w:hAnsi="Wingdings"/>'
    yes, no = _run(" Yes "), _run(" No")
    return _word(
        _par(_run("Parking: "), _old_box(True), yes, _old_box(False), no)
        + _par(_run("Payment: "), choice)
        + _par(
            _run("Fit for work: "),
            _symbol("Wingdings", "F0FE"),
            yes,
            _symbol("Wingdings", "F0A8"),
            no,
        )
        + _par(_run("Trained: "), _run("\uf0fe", wingdings), yes, _run("\uf0a8", wingdings), no)
        + _par(
            _run("Agreed: "),
            _symbol("Wingdings 2", "F0A3"),
            yes,
            _symbol("Wingdings 2", "F052"),
            no,
        )
        + _par(
            _run("Dose 5 "), _symbol("Symbol", "F06D"), _run("g, "), _symbol("Symbol", "F0A3")
        ).replace("</w:p>", _run(" 3 a day") + "</w:p>")
    )


@case(
    "offer.docx",
    line("Desk: ~~240~~ 180", "Limit 10⁶ cells, 24 m², the 1st"),
    line("Mix at 1/2 strength, x² + y_1 = √(a+b)"),
    absent("240 180"),
)
def word_struck_raised_and_maths() -> bytes:
    def m(text: str) -> str:
        return f"<m:r><m:t>{text}</m:t></m:r>"

    raised = '<w:vertAlign w:val="superscript"/>'
    half = f"<m:oMath><m:f><m:num>{m('1')}</m:num><m:den>{m('2')}</m:den></m:f></m:oMath>"
    sums = (
        f"<m:oMath><m:sSup><m:e>{m('x')}</m:e><m:sup>{m('2')}</m:sup></m:sSup>{m(' + ')}"
        f"<m:sSub><m:e>{m('y')}</m:e><m:sub>{m('1')}</m:sub></m:sSub>{m(' = ')}"
        f"<m:rad><m:deg/><m:e>{m('a+b')}</m:e></m:rad></m:oMath>"
    )
    return _word(
        _par(_run("Desk: "), _run("24", "<w:strike/>"), _run("0", "<w:strike/>"), _run(" 180"))
        + _par(
            _run("Limit 10"), _run("6", raised), _run(" cells, 24 m"), _run("2", raised)
        ).replace("</w:p>", _run(", the 1") + _run("st", raised) + "</w:p>")
        + _par(_run("Mix at "), half, _run(" strength, "), sums)
    )
