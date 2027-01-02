"""More documents, each built around one way a reader can quietly say something false.

A merged cell that reads as blank, a ticked box that looks like an empty one,
a clause under the wrong number: the text is there, and it is wrong. Every case
here was misread once. Importing this module adds them to the corpus.
"""

from __future__ import annotations

import datetime as dt
import io
import re
import zipfile
from typing import Any

from bench.documents.corpus import (
    _W,
    SCAN_LINES,
    _book,
    _canvas,
    _deck,
    _doc,
    _edit_zip,
    _page_image,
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
    row("Cells", "10⁶"),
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
    ws.write(3, 0, "Cells")
    ws.write_rich_string(3, 1, "10", wb.add_format({"font_script": 1}), "6")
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


@case("memo.docx", line("Price 180 [hidden text: was 240] a month"))
def word_hidden_text() -> bytes:
    hidden = _run("was 240", "<w:vanish/>")
    return _word(_par(_run("Price 180 "), hidden, _run(" a month")))


# ── PowerPoint ───────────────────────────────────────────────────────

_SPACES = (
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:a14="http://schemas.microsoft.com/office/drawing/2010/main"'
)


def _box(i: int, *paragraphs: str, place: str = "") -> str:
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{i}" name="Box {i}"/><p:cNvSpPr/><p:nvPr>{place}</p:nvPr>'
        '</p:nvSpPr><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="9" cy="9"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        f"<p:txBody><a:bodyPr/>{''.join(paragraphs)}</p:txBody></p:sp>"
    )


def _said(text: str, properties: str = "", look: str = "") -> str:
    return f'<a:p>{properties}<a:r><a:rPr lang="en" {look}/><a:t>{text}</a:t></a:r></a:p>'


def _step(text: str, level: int = 0, style: str = "arabicPeriod", start: str = "") -> str:
    numbered = f'<a:buAutoNum type="{style}" {start}/>'
    return _said(text, f'<a:pPr lvl="{level}">{numbered}</a:pPr>')


def _slide(*shapes: str) -> bytes:
    """One slide from raw DrawingML."""
    p = _deck()
    tree = p.slides.add_slide(p.slide_layouts[6]).shapes._spTree
    for shape in _xml(f"<p:x {_SPACES}>{''.join(shapes)}</p:x>"):
        tree.append(shape)
    return _save(p)


@case(
    "steps.pptx",
    line("1. Switch off", "2. Open the case", "  a. Remove four screws", "  b. Lift the lid"),
    line("3. Replace the filter", "Later:", "5. Test the alarm", "6. Sign the log"),
    line("(A) Keep", "(B) Return", "- Tools", "1. Wash", "iv) Dry"),
)
def slides_numbered_steps() -> bytes:
    """Each level counts for itself, from where its list says it starts."""
    from_five = 'startAt="5"'
    return _slide(
        _box(
            2,
            _step("Switch off"),
            _step("Open the case"),
            _step("Remove four screws", 1, "alphaLcPeriod"),
            _step("Lift the lid", 1, "alphaLcPeriod"),
            _step("Replace the filter"),
            _said("Later:"),
            _step("Test the alarm", 0, "arabicPeriod", from_five),
            _step("Sign the log", 0, "arabicPeriod", from_five),
            _step("Keep", 0, "alphaUcParenBoth"),
            _step("Return", 0, "alphaUcParenBoth"),
            _said("Tools", '<a:pPr><a:buChar char="•"/></a:pPr>'),
            _step("Wash"),
            _step("Dry", 0, "romanLcParenR", 'startAt="4"'),
        )
    )


@case(
    "safety.pptx",
    line("# Safety rules", "No lone working after 20:00", "Wear a helmet"),
    line("A shape without a shape"),
    line("Margin must stay above 18 percent"),
    absent("a picture of the formula"),
)
def slides_copied_and_wrapped_shapes() -> bytes:
    """Copied shapes may share an id, and new kinds of shape come with an old twin."""
    return _slide(
        _box(2, _said("Safety rules"), place='<p:ph type="title"/>'),
        _box(2, _said("No lone working after 20:00")),
        _box(3, _said("Wear a helmet")),
        _box(3, _said("A shape without a shape")).replace(
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>', ""
        ),
        '<mc:AlternateContent><mc:Choice Requires="a14">'
        + _box(4, _said("Margin must stay above 18 percent"))
        + "</mc:Choice><mc:Fallback>"
        + _box(4, _said("a picture of the formula"))
        + "</mc:Fallback></mc:AlternateContent>",
    )


@case(
    "prices.pptx",
    row("Region", "2026", "2027"),
    row("North", "40", "55"),
    row("South", "Closed", "Closed"),
    row("South", "3", "4"),
    line("Desk ~~240~~ 180, 24 m²"),
)
def slides_merged_cells_and_struck_text() -> bytes:
    def cell(text: str, shape: str = "") -> str:
        return f"<a:tc {shape}><a:txBody><a:bodyPr/>{_said(text)}</a:txBody><a:tcPr/></a:tc>"

    rows = [
        cell("Region") + cell("2026") + cell("2027"),
        cell("North") + cell("40") + cell("55"),
        cell("South", 'rowSpan="2"') + cell("Closed", 'gridSpan="2"') + cell("", 'hMerge="1"'),
        cell("", 'vMerge="1"') + cell("3") + cell("4"),
    ]
    table = "".join(f'<a:tr h="1">{r}</a:tr>' for r in rows)
    grid = '<a:gridCol w="1"/>' * 3
    price = (
        "<a:p><a:r><a:t>Desk </a:t></a:r><a:r><a:rPr strike='sngStrike'/><a:t>240</a:t></a:r>"
        "<a:r><a:t> 180, 24 m</a:t></a:r><a:r><a:rPr baseline='30000'/><a:t>2</a:t></a:r></a:p>"
    )
    return _slide(
        '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="4" name="T"/><p:cNvGraphicFramePr/>'
        '<p:nvPr/></p:nvGraphicFramePr><p:xfrm><a:off x="0" y="0"/><a:ext cx="1" cy="1"/></p:xfrm>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        f"<a:tbl><a:tblPr/><a:tblGrid>{grid}</a:tblGrid>{table}</a:tbl></a:graphicData></a:graphic>"
        "</p:graphicFrame>",
        _box(5, price),
    )


@case("talk.pptx", line("Year plan", "Notes: Pause here for questions"))
def slides_notes_in_a_plain_box() -> bytes:
    """Some programs write the notes as an ordinary text box."""
    from pptx.util import Inches

    p = _deck()
    s = p.slides.add_slide(p.slide_layouts[6])
    box = s.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    box.text_frame.text = "Year plan"
    shapes = s.notes_slide.shapes
    for shape in list(shapes):
        shape._element.getparent().remove(shape._element)
    written = _box(9, _said("Pause here for questions"))
    shapes._spTree.append(_xml(written.replace("<p:sp>", f"<p:sp {_SPACES}>")))
    return _save(p)


# ── PDF ──────────────────────────────────────────────────────────────


def _grid(c: Any, top: int, columns: list[int], rows: list[list[str]]) -> int:
    """Rows of cells; ``columns`` are left edges, negative for a right edge. The next y."""
    for cells in rows:
        for at, text in zip(columns, cells, strict=True):
            lines = text.split("\n")
            for n, part in enumerate(lines):
                draw = c.drawString if at > 0 else c.drawRightString
                draw(abs(at), top - 12 * n, part)
        top -= 20 + 12 * max(text.count("\n") for text in cells)
    return top


@case(
    "statement-wrapped.pdf",
    row("Date", "Details", "Paid out", "Paid in", "Balance"),
    row("04 Jan", "Card payment", "62.40", "", "937.60"),
    row("", "Garden Centre"),
    row("05 Jan", "Transfer from Bob", "", "250.00", "1,187.60"),
    row("09 Jan", "Rent", "900.00", "", "287.60"),
    line("Questions? Call 555-0100 on any working day before five."),
    line("Fees"),
    row("Card", "2.00"),
    row("Cash", "0.50"),
)
def pdf_wrapped_cells_keep_the_columns() -> bytes:
    """A second line in one cell must not move the amounts of the rows below."""

    def draw(c: Any) -> None:
        rows = [
            ["Date", "Details", "Paid out", "Paid in", "Balance"],
            ["04 Jan", "Card payment\nGarden Centre", "62.40", "", "937.60"],
            ["05 Jan", "Transfer from Bob", "", "250.00", "1,187.60"],
            ["09 Jan", "Rent", "900.00", "", "287.60"],
        ]
        y = _grid(c, 740, [72, 130, -330, -420, -520], rows)
        c.drawString(72, y, "Questions? Call 555-0100 on any working day before five.")
        c.drawString(72, y - 30, "Fees")
        _grid(c, y - 50, [72, -200], [["Card", "2.00"], ["Cash", "0.50"]])

    return _canvas(draw)


@case(
    "services.pdf",
    row("Service", "What it covers", "Fee"),
    row("Basic", "A yearly visit by an engineer who checks the boiler and", "90.00"),
    row("", "every radiator, with a written note afterwards."),
    row("Full", "Everything in basic and all spare parts.", "240.00"),
)
def pdf_table_with_long_descriptions() -> bytes:
    """One column of sentences does not make the page a newspaper."""

    def draw(c: Any) -> None:
        text = (
            "A yearly visit by an engineer who checks the boiler and\n"
            "every radiator, with a written note afterwards."
        )
        rows = [
            ["Service", "What it covers", "Fee"],
            ["Basic", text, "90.00"],
            ["Full", "Everything in basic and all spare parts.", "240.00"],
        ]
        _grid(c, 740, [72, 140, -540], rows)

    return _canvas(draw)


@case(
    "claim.pdf",
    line("trip1.place: Leeds", "trip1.cost: 42.10", "trip2.place: York", "trip2.cost: 18.75"),
)
def pdf_form_with_repeated_field_names() -> bytes:
    """Form builders name the fields of every row alike, under a different parent."""
    import pypdf
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject

    writer = pypdf.PdfWriter()
    fields = ArrayObject()
    writer.add_blank_page(612, 792)[NameObject("/Annots")] = fields
    for trip, place, cost in (("trip1", "Leeds", "42.10"), ("trip2", "York", "18.75")):
        parent = writer._add_object(DictionaryObject({NameObject("/T"): TextStringObject(trip)}))
        for name, value in (("place", place), ("cost", cost)):
            field = {"/Subtype": NameObject("/Widget"), "/Parent": parent}
            field |= {"/T": TextStringObject(name), "/V": TextStringObject(value)}
            entry = DictionaryObject({NameObject(k): v for k, v in field.items()})
            fields.append(writer._add_object(entry))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@case(
    "fax.pdf",
    has("Received by fax", "page 1 of 1"),
    has("scanned"),
    line("[Page 2]", "Caption: the front door in May, taken from the other side of the road"),
    scanned_pages=[1],
)
def scan_under_a_long_fax_header() -> bytes:
    """A picture shaped like the page is the page, whatever a machine typed over it."""
    from reportlab.lib.utils import ImageReader

    def draw(c: Any) -> None:
        c.drawImage(ImageReader(_page_image(SCAN_LINES)), 26, 20, 560, 740)
        c.setFont("Helvetica", 7)
        header = "Received by fax 04 Jan 2027 08:14 from 555-0100 to Example Office, page 1 of 1, "
        c.drawString(40, 775, header + "job 88213, resolution fine, status OK")
        c.showPage()
        c.drawImage(ImageReader(_page_image(["x"], 1200, 500)), 72, 500, 400, 166)
        for i in range(3):
            words = "Caption: the front door in May, taken from the other side of the road"
            c.drawString(72, 480 - 20 * i, words)

    return _canvas(draw)


@case(
    "tight.pdf",
    row("Site", "Jan", "Feb", "Mar"),
    row("Northern warehouse", "1,010.00", "", "1,030.00"),
    row("Mill", "", "2,020.00", "2,030.00"),
)
def pdf_columns_close_together() -> bytes:
    """A large heading must not change where the small columns below it end."""

    def draw(c: Any) -> None:
        rows = [
            ["Site", "Jan", "Feb", "Mar"],
            ["Northern warehouse", "1,010.00", "", "1,030.00"],
            ["Mill", "", "2,020.00", "2,030.00"],
        ]
        c.setFont("Helvetica", 11)
        _grid(c, 740, [72, 180, 232, 284], rows)
        c.setFont("Helvetica", 30)
        c.drawString(72, 765, "WAREHOUSE COSTS BY MONTH")

    return _canvas(draw)


@case(
    "invoice-pieces.pdf",
    row("Item", "Qty", "Unit", "Total"),
    row(
        "Cleaning of first floor windows, inside and outside, with a ladder", "2", "50.00", "100.00"
    ),
    row("Ladder", "", "", "15.00"),
)
def pdf_cell_drawn_in_pieces() -> bytes:
    """Browsers start a new piece of text wherever the font changes, inside a word too."""

    def draw(c: Any) -> None:
        c.setFont("Helvetica", 30)
        c.drawString(72, 750, "INVOICE FOR MAY")
        c.setFont("Helvetica", 12)
        at = 72.0
        for part in (
            "Cleaning of ",
            "fi",
            "rst ",
            "fl",
            "oor windows",
            ", inside and outside, with a",
            " ladder",
        ):
            c.drawString(at, 700, part)
            at += c.stringWidth(part, "Helvetica", 12)
        rows = [["Item", "Qty", "Unit", "Total"], ["", "2", "50.00", "100.00"]]
        rows.append(["Ladder", "", "", "15.00"])
        _grid(c, 720, [72, 450, -510, -570], rows)

    return _canvas(draw)


@case(
    "letter-words.pdf",
    line("Thank you for the long letter that reached us on the second of May."),
    line("We will send an engineer to look at the boiler in the coming week."),
    line("Please leave the side gate open and keep the dog inside the house."),
)
def pdf_letter_placed_word_by_word() -> bytes:
    """Justified text: each word has its own position, and none of them is a column."""

    def draw(c: Any) -> None:
        lines = (
            "Thank you for the long letter that reached us on the second of May.",
            "We will send an engineer to look at the boiler in the coming week.",
            "Please leave the side gate open and keep the dog inside the house.",
        )
        for n, text in enumerate(lines):
            words = text.split()
            free = 440 - sum(c.stringWidth(w, "Helvetica", 12) for w in words)
            at = 72.0
            for word in words:
                c.drawString(at, 700 - 15 * n, word)
                at += c.stringWidth(word, "Helvetica", 12) + free / (len(words) - 1)

    return _canvas(draw)


@case(
    "centred-headings.pdf",
    row("Item", "Qty", "Unit", "Total"),
    row("Paper", "12", "4.50", "54.00"),
    row("Toner", "2", "61.25", "122.50"),
)
def pdf_headings_centred_over_narrow_columns() -> bytes:
    """Headings that nearly touch and line up with nothing below them."""

    def draw(c: Any) -> None:
        for at, text in ((75, "Item"), (120, "Qty"), (145.3, "Unit"), (185, "Total")):
            c.drawCentredString(at, 740, text)
        rows = [["Paper", "12", "4.50", "54.00"], ["Toner", "2", "61.25", "122.50"]]
        _grid(c, 720, [58, 109, 134, 166], rows)

    return _canvas(draw)


@case(
    "payments-words.pdf",
    row("Date", "Details", "Amount"),
    row("4 May", "Card payment", "62.40"),
    row("5 May", "Card payment", "8.10"),
    row("19 May", "Bank transfer", "250.00"),
)
def pdf_table_placed_word_by_word() -> bytes:
    """Words of one cell, placed one by one, stay in it."""

    def draw(c: Any) -> None:
        rows = [["Date", "Details", "Amount"], ["4 May", "Card payment", "62.40"]]
        rows += [["5 May", "Card payment", "8.10"], ["19 May", "Bank transfer", "250.00"]]
        for n, cells in enumerate(rows):
            for at, text in zip((72, 130, 260), cells, strict=True):
                x = float(at)
                for word in text.split():
                    c.drawString(x, 740 - 18 * n, word)
                    x += c.stringWidth(word + " ", "Helvetica", 12)

    return _canvas(draw)


@case(
    "two-tables.pdf",
    row("Bill to", "Invoice no"),
    row("Alice Example", "88"),
    row("Leeds", "Due 3 May"),
    row("Item", "Qty", "Unit", "Total"),
    row("Cleaning of all windows on the ground floor", "2", "50.00", "100.00"),
    row("Ladder", "", "", "15.00"),
)
def pdf_two_tables_with_only_space_between() -> bytes:
    """A wider space and other columns begin another table."""

    def draw(c: Any) -> None:
        rows = [["Bill to", "Invoice no"], ["Alice Example", "88"], ["Leeds", "Due 3 May"]]
        y = _grid(c, 740, [72, 240], rows)
        items = [["Item", "Qty", "Unit", "Total"]]
        items.append(["Cleaning of all windows on the ground floor", "2", "50.00", "100.00"])
        items.append(["Ladder", "", "", "15.00"])
        _grid(c, y - 15, [72, 350, -430, -500], items)

    return _canvas(draw)


# ── First cells, charts and ticks ────────────────────────────────────


def _months(c: Any) -> None:
    rows = [["", "Jan", "Feb"], ["North", "10", "12"], ["South", "7", "9"]]
    _grid(c, 740, [72, 200, 300], rows)


@case("months.pdf", row("", "Jan", "Feb"), row("North", "10", "12"), row("South", "7", "9"))
def pdf_page_begins_with_an_empty_cell() -> bytes:
    """The first heading stands over the second column, also at the top of a page."""
    return _canvas(_months)


@case(
    "months-note.pdf",
    row("", "Jan", "Feb"),
    row("North", "10", "12"),
    has("Ask Bob about May"),
)
def pdf_page_with_a_note_begins_with_an_empty_cell() -> bytes:
    def draw(c: Any) -> None:
        _months(c)
        c.textAnnotation("Ask Bob about May", Rect=[400, 600, 420, 620])

    return _canvas(draw)


@case("months.docx", row("", "Jan", "Feb"), row("North", "10", "12"))
def word_line_begins_with_a_tab() -> bytes:
    """A table made with tabs: its first line has nothing in the first column."""
    return _doc_lines("\tJan\tFeb", "North\t10\t12")


def _doc_lines(*lines: str) -> bytes:
    d = _doc()
    for text in lines:
        d.add_paragraph(text)
    return _save(d)


@case("ticks.docx", line("☑ Agreed", "☐ Refused", "× 2 ≤ 5"))
def word_ticks_set_in_their_own_font() -> bytes:
    """Word names the font twice: on the symbol and on the run around it."""

    def sign(font: str, code: str) -> str:
        fonts = f'<w:rFonts w:ascii="{font}" w:hAnsi="{font}"/>'
        return f'<w:r><w:rPr>{fonts}</w:rPr><w:sym w:font="{font}" w:char="{code}"/></w:r>'

    return _word(
        _par(sign("Wingdings", "F0FE"), _run(" Agreed"))
        + _par(sign("Wingdings", "F0A8"), _run(" Refused"))
        + _par(sign("Symbol", "F0B4"), _run(" 2 "), sign("Symbol", "F0A3"), _run(" 5"))
    )


def _charts(*charts: tuple[str, Any, tuple[str, str] | None]) -> bytes:
    """A slide per chart; the pair renames the kind, for those the library cannot make."""
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    p = _deck()
    for kind, data, rename in charts:
        s = p.slides.add_slide(p.slide_layouts[5])
        s.shapes.title.text = "Sales"
        size = (Inches(1), Inches(2), Inches(5), Inches(4))
        chart = s.shapes.add_chart(XL_CHART_TYPE[kind], *size, data).chart
        for plot in chart._chartSpace.iter():
            if rename and str(plot.tag).endswith("}" + rename[0]):
                plot.tag = plot.tag.replace(*rename)
    return _save(p)


@case(
    "kinds.pptx",
    *(f for n in range(1, 5) for f in (line(f"[Slide {n}]"), row(f"North {n}", str(n)))),
)
def slides_every_kind_of_chart() -> bytes:
    """Three-dimensional, stock and surface charts hold the same numbers as any other."""
    from pptx.chart.data import CategoryChartData

    kinds = [
        ("PIE", ("pieChart", "pie3DChart")),
        ("PIE", ("pieChart", "ofPieChart")),
        ("LINE", ("lineChart", "stockChart")),
        ("COLUMN_CLUSTERED", ("barChart", "surfaceChart")),
    ]
    charts = []
    for n, (kind, rename) in enumerate(kinds, 1):
        data: Any = CategoryChartData()  # type: ignore[no-untyped-call]
        data.categories = [f"North {n}", "South"]
        data.add_series("May", (n, 9))
        charts.append((kind, data, rename))
    return _charts(*charts)


@case(
    "scatter.pptx",
    row("X", "Run"),
    row("0.5", "10"),
    row("2.5", "40"),
    row("X", "Walk"),
    row("1.5", "7"),
    row("X", "Site", "Size"),
    row("7", "20", "9"),
)
def slides_scatter_and_bubble() -> bytes:
    """Each point has a place of its own on both axes."""
    from pptx.chart.data import BubbleChartData, XyChartData

    points: Any = XyChartData()  # type: ignore[no-untyped-call]
    run = points.add_series("Run")
    run.add_data_point(0.5, 10)
    run.add_data_point(2.5, 40)
    points.add_series("Walk").add_data_point(1.5, 7)
    bubbles: Any = BubbleChartData()  # type: ignore[no-untyped-call]
    bubbles.add_series("Site").add_data_point(7, 20, 9)
    return _charts(("XY_SCATTER", points, None), ("BUBBLE", bubbles, None))


@case(
    "broken-parts.pptx",
    line("[Slide 1]", "Before", "[Not read: Chart 3]"),
    line("[Not read: Diagram 4]", "After"),
)
def slides_with_parts_that_cannot_be_read() -> bytes:
    """One damaged drawing costs its own words, not the deck."""

    def frame(n: int, name: str, kind: str, inner: str) -> str:
        space = "http://schemas.openxmlformats.org/drawingml/2006/"
        return (
            f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{n}" name="{name}"/>'
            "<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>"
            '<p:xfrm><a:off x="0" y="0"/><a:ext cx="9" cy="9"/></p:xfrm>'
            f'<a:graphic><a:graphicData uri="{space}{kind}"><k:{inner} xmlns:k="{space}{kind}" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'r:id="rId77" r:dm="rId78"/></a:graphicData></a:graphic></p:graphicFrame>'
        )

    return _slide(
        _box(2, _said("Before")),
        frame(3, "Chart 3", "chart", "chart"),
        frame(4, "Diagram 4", "diagram", "relIds"),
        _box(5, _said("After")),
    )


@case("dates.pptx", row("2026-05-04", "40%"), row("2026-05-11", "55%"))
def slides_chart_over_dates() -> bytes:
    """A chart stores days as numbers, and says in which format they are shown."""
    from pptx.chart.data import CategoryChartData

    data: Any = CategoryChartData(number_format="0%")  # type: ignore[no-untyped-call]
    data.categories = [dt.date(2026, 5, 4), dt.date(2026, 5, 11)]
    data.add_series("Done", (0.4, 0.55))
    return _charts(("LINE", data, None))


@case("gaps.pptx", row("", "Typed name"), row("North", "#N/A"), row("South", "5"))
def slides_chart_with_an_error_value() -> bytes:
    """A missing value is stored as a word; a name may be typed into the chart."""
    from pptx.chart.data import CategoryChartData

    data: Any = CategoryChartData()  # type: ignore[no-untyped-call]
    data.categories = ["North", "South"]
    data.add_series("May", (3, 5))
    space = "http://schemas.openxmlformats.org/drawingml/2006/chart"

    def change(xml: bytes) -> bytes:
        name = re.compile(rb"<c:tx>.*?</c:tx>", re.DOTALL)
        xml = name.sub(f'<c:tx xmlns:c="{space}"><c:v>Typed name</c:v></c:tx>'.encode(), xml, 1)
        return re.sub(rb"<c:v>3(\.0)?</c:v>", b"<c:v>#N/A</c:v>", xml, count=1)

    raw = _charts(("COLUMN_CLUSTERED", data, None))
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        part = next(n for n in z.namelist() if re.fullmatch(r"ppt/charts/chart\w*\.xml", n))
    return _edit_zip(raw, {part: change})


# ── One bad part costs only itself ───────────────────────────────────


@case(
    "signed.pdf",
    line("[Page 1]"),
    has("Agreement", "Approval: signed by Alice Example on 2026-05-04"),
    line("[Page 2]", "Second page"),
    absent("deadbeef", "0000"),
)
def pdf_signed() -> bytes:
    """A signature is a field whose value is a certificate, not words."""
    import pypdf
    from pypdf.generic import (
        ArrayObject,
        ByteStringObject,
        DictionaryObject,
        NameObject,
        TextStringObject,
    )

    def draw(c: Any) -> None:
        c.drawString(72, 740, "Agreement")
        c.showPage()
        c.drawString(72, 740, "Second page")

    writer = pypdf.PdfWriter(clone_from=io.BytesIO(_canvas(draw)))
    signature = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Sig"),
            NameObject("/Name"): TextStringObject("Alice Example"),
            NameObject("/M"): TextStringObject("D:20260504101500+02'00'"),
            NameObject("/Contents"): ByteStringObject(bytes.fromhex("deadbeef") + bytes(60_000)),
        }
    )
    field = DictionaryObject(
        {
            NameObject("/Subtype"): NameObject("/Widget"),
            NameObject("/FT"): NameObject("/Sig"),
            NameObject("/T"): TextStringObject("Approval"),
            NameObject("/V"): writer._add_object(signature),
        }
    )
    writer.pages[0][NameObject("/Annots")] = ArrayObject([writer._add_object(field)])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@case("ink.pptx", line("[Slide 1]", "Before", "[Picture: a circle drawn by hand]", "After"))
def slides_with_pen_ink() -> bytes:
    """Pen strokes are stored in a way the library cannot open, next to a picture of them."""
    office = "http://schemas.openxmlformats.org/"
    ink = (
        f'<mc:AlternateContent xmlns:mc="{office}markup-compatibility/2006">'
        '<mc:Choice Requires="p14" xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main">'
        f'<p:contentPart xmlns:r="{office}officeDocument/2006/relationships" r:id="rId9">'
        '<p14:nvContentPartPr><p14:cNvPr id="3" name="Ink 3"/></p14:nvContentPartPr>'
        "</p:contentPart></mc:Choice><mc:Fallback><p:pic><p:nvPicPr>"
        '<p:cNvPr id="3" name="Ink 3" descr="a circle drawn by hand"/><p:cNvPicPr/><p:nvPr/>'
        "</p:nvPicPr><p:blipFill/><p:spPr/></p:pic></mc:Fallback></mc:AlternateContent>"
    )
    return _slide(_box(2, _said("Before")), ink, _box(5, _said("After")))


@case(
    "linked-note.docx",
    has("the page (https://example.com/header)"),
    has("the site (https://example.com/body)", "the rules (https://example.com/note)"),
    absent("the rules (https://example.com/body)"),
)
def word_links_outside_the_body() -> bytes:
    """Every part numbers its links for itself, so the same number means another address."""
    office = "http://schemas.openxmlformats.org/"
    kinds = f"{office}officeDocument/2006/relationships"

    def link(text: str) -> str:
        return f'<w:hyperlink xmlns:r="{kinds}" r:id="rId91"><w:r><w:t>{text}</w:t></w:r></w:hyperlink>'

    def address(name: str) -> str:
        where = f'Target="https://example.com/{name}" TargetMode="External"'
        return f'<Relationship Id="rId91" Type="{kinds}/hyperlink" {where}/>'

    def sheet(name: str) -> bytes:
        space = f"{office}package/2006/relationships"
        return f'<Relationships xmlns="{space}">{address(name)}</Relationships>'.encode()

    def parts(xml: bytes) -> bytes:
        more = f'<Relationship Id="rId92" Type="{kinds}/footnotes" Target="footnotes.xml"/>'
        more += f'<Relationship Id="rId93" Type="{kinds}/header" Target="header9.xml"/>'
        end = b"</Relationships>"
        return xml.replace(end, (address("body") + more).encode() + end)

    def types(xml: bytes) -> bytes:
        word = "application/vnd.openxmlformats-officedocument.wordprocessingml"
        more = "".join(
            f'<Override PartName="/word/{name}.xml" ContentType="{word}.{kind}+xml"/>'
            for name, kind in (("footnotes", "footnotes"), ("header9", "header"))
        )
        return xml.replace(b"</Types>", more.encode() + b"</Types>")

    note = f'<w:footnote w:id="2"><w:p>{link("the rules")}</w:p></w:footnote>'
    return _edit_zip(
        _word(_par(link("the site"), '<w:r><w:footnoteReference w:id="2"/></w:r>')),
        {"word/_rels/document.xml.rels": parts, "[Content_Types].xml": types},
        {
            "word/footnotes.xml": f"<w:footnotes {_W}>{note}</w:footnotes>".encode(),
            "word/_rels/footnotes.xml.rels": sheet("note"),
            "word/header9.xml": f"<w:hdr {_W}><w:p>{link('the page')}</w:p></w:hdr>".encode(),
            "word/_rels/header9.xml.rels": sheet("header"),
        },
    )


@case(
    "bad-cells.xlsx",
    row("Name", "Cost"),
    row("Alice", "[not read]"),
    row("Bob", "20"),
    row("Carol", "30 [format not read]"),
    line("## Sheet: Second"),
    row("Dan", "40"),
)
def excel_cells_that_cannot_be_read() -> bytes:
    """A number that is none, and a style that does not exist."""

    def change(xml: bytes) -> bytes:
        xml = re.sub(rb'<c r="B2"[^>]*><v>10</v>', b'<c r="B2" t="n"><v>ten</v>', xml)
        return re.sub(rb'<c r="B4"[^>]*><v>30</v>', b'<c r="B4" s="999" t="n"><v>30</v>', xml)

    first: list[list[Any]] = [["Name", "Cost"], ["Alice", 10], ["Bob", 20], ["Carol", 30]]
    raw = _save(_book({"First": first, "Second": [["Dan", 40]]}))
    return _edit_zip(raw, {"xl/worksheets/sheet1.xml": change})


# ── What stands around a table, and what only looks like one ─────────


@case(
    "bank.pdf",
    has("Account 7714-2209", "Period 1 October 2026", "Sort code 10-20-30"),
    row("Date", "Details", "Money out", "Money in", "Balance"),
    row("1 Oct", "Opening balance", "", "", "2,310.44"),
    row("2 Oct", "Card payment", "62.18", "", "2,248.26"),
    row("5 Oct", "Transfer", "", "400.00", "2,648.26"),
)
def pdf_facts_above_a_table() -> bytes:
    """Lines of two facts above the headings are not rows of the table."""

    def draw(c: Any) -> None:
        for n, pair in enumerate((("Account 7714-2209", "Period 1 October 2026"),
                                  ("Sort code 10-20-30", "Branch Example Street"))):  # fmt: skip
            c.drawString(68, 740 - 16 * n, pair[0])
            c.drawString(185, 740 - 16 * n, pair[1])
        rows = [
            ["Date", "Details", "Money out", "Money in", "Balance"],
            ["1 Oct", "", "", "", "2,310.44"],
            ["2 Oct", "Card payment", "62.18", "", "2,248.26"],
            ["5 Oct", "Transfer", "", "400.00", "2,648.26"],
        ]
        _grid(c, 706, [72, 135, -400, -480, -560], rows)
        c.drawString(135, 686, "Opening")
        c.drawString(185, 686, "balance")

    return _canvas(draw)


_CANTEEN = [
    "From June the canteen opens earlier and",
    "closes later. Hot food is served until two,",
    "and prices stay as they are until autumn.",
    "Please tell the chef about any allergy now.",
]
_BIKES = [
    "The bicycle scheme closes on Friday and",
    "repayments run over twelve whole months.",
    "Ask the payroll office for the right form.",
    "Three people joined the team in April, too.",
]


@case("staff-news.pdf", has(*_CANTEEN, "Cycle scheme", *_CANTEEN, *_BIKES, "front desk."))
def pdf_two_columns_out_of_step() -> bytes:
    """Columns whose lines meet by chance here and there are read one after the other."""

    def draw(c: Any) -> None:
        left = [(700 - 12 * n, text) for n, text in enumerate(_CANTEEN)]
        left += [(640, "Cycle scheme")]
        left += [(617 - 12 * n, text) for n, text in enumerate(_CANTEEN)]
        # The heading and the last line have a neighbour at their height; no other line has.
        right = [(652, _BIKES[0]), (640, _BIKES[1]), (632, _BIKES[2]), (624, _BIKES[3])]
        for at, lines in ((40, left), (320, [*right, (617, "front desk.")])):
            for top, text in lines:
                c.drawString(at, top, text)

    return _canvas(draw)


@case("news-and-prices.pdf", has(*_CANTEEN, *_BIKES), has("Soup", "2.10", "Stew", "4.40"))
def pdf_two_columns_out_of_step_and_a_table() -> bytes:
    """A real table further down does not mix the columns above it."""

    def draw(c: Any) -> None:
        c.setFont("Helvetica", 9)
        for at, top, lines in ((40, 700, _CANTEEN), (320, 692, _BIKES)):
            for n, text in enumerate(lines):
                c.drawString(at, top - 16 * n, text)
        rows = [["Dish", "May", "June"], ["Soup", "2.10", "2.20"], ["Stew", "4.40", "4.50"]]
        _grid(c, 600, [40, -200, -260], rows)

    return _canvas(draw)


@case(
    "terms.pdf",
    has("Name of the new tenant", "Alice Example of Leeds"),
    has("Address of the flat let", "Second floor of the mill"),
    row("Month", "Rent", "Paid"),
    row("May", "900.00", ""),
    row("June", "", "900.00"),
)
def pdf_two_pairs_of_phrases_and_a_table() -> bytes:
    """Two lines of phrases side by side are no reason to give up a table below."""

    def draw(c: Any) -> None:
        pairs = [["Name of the new tenant", "Alice Example of Leeds"]]
        pairs += [["Address of the flat let", "Second floor of the mill"]]
        y = _grid(c, 740, [72, 300], pairs)
        c.drawString(72, y - 10, "What is owed and what has been paid so far this year:")
        rows = [["Month", "Rent", "Paid"], ["May", "900.00", ""], ["June", "", "900.00"]]
        _grid(c, y - 40, [72, -250, -350], rows)

    return _canvas(draw)


@case(
    "one-line-between.pdf",
    has("Account 7714-2209", "Branch: Example", "Date"),
    row("2 Oct", "Card payment", "62.18", "", "2,248.26"),
)
def pdf_one_line_between_facts_and_table() -> bytes:
    def draw(c: Any) -> None:
        c.drawString(68, 740, "Account 7714-2209")
        c.drawString(185, 740, "Period 1 October 2026")
        c.drawString(68, 724, "Branch: Example")
        rows = [
            ["Date", "Details", "Money out", "Money in", "Balance"],
            ["2 Oct", "Card payment", "62.18", "", "2,248.26"],
            ["5 Oct", "Transfer", "", "400.00", "2,648.26"],
        ]
        _grid(c, 706, [72, 135, -400, -480, -560], rows)

    return _canvas(draw)


@case(
    "once-per-day.pdf",
    row("Date", "Details", "Money out", "Money in", "Balance"),
    row("2 Oct", "Card payment", "62.18", "", "3,148.26"),
    row("3 Oct", "Refund", "", "20.00", "3,168.26"),
)
def pdf_statement_with_the_date_once_per_day() -> bytes:
    def draw(c: Any) -> None:
        rows = [
            ["Date", "Details", "Money out", "Money in", "Balance"],
            ["1 Oct", "Opening balance", "", "", "2,310.44"],
            ["", "Salary", "", "900.00", "3,210.44"],
            ["2 Oct", "Card payment", "62.18", "", "3,148.26"],
            ["3 Oct", "Refund", "", "20.00", "3,168.26"],
        ]
        _grid(c, 740, [72, 135, -400, -480, -560], rows)

    return _canvas(draw)


@case(
    "delivery.pdf",
    row("F102", "Chopped tomatoes 2.5 kg", "24", "24", "0"),
    row("D011", "Blue roll", "8", "0", "8"),
)
def pdf_headings_over_a_line_of_dashes() -> bytes:
    """One line of headings, parted from its rows by text, is still their headings."""

    def draw(c: Any) -> None:
        columns = [72, 130, -360, -420, -520]
        y = _grid(c, 740, columns, [["Code", "Item", "Ordered", "Sent", "Back order"]])
        c.drawString(72, y, "-" * 110)
        rows = [["F102", "Chopped tomatoes 2.5 kg", "24", "24", "0"]]
        _grid(c, y - 20, columns, [*rows, ["D011", "Blue roll", "8", "0", "8"]])

    return _canvas(draw)


@case(
    "agree.pdf",
    has("☑ Yes (first: Yes)", "☐ No (second: Off)"),
    absent("☑ No"),
    has("☑ unsure: Yes"),
)
def pdf_tick_boxes_after_their_words() -> bytes:
    """The words of a box are the nearer ones; between two it has none."""

    def draw(c: Any) -> None:
        c.drawString(60, 704, "Yes")
        c.drawString(110, 704, "No")
        c.acroForm.checkbox(name="first", checked=True, x=84, y=702, size=10)
        c.acroForm.checkbox(name="second", x=130, y=702, size=10)
        c.drawString(60, 604, "Yes")
        c.acroForm.checkbox(name="unsure", checked=True, x=90, y=602, size=10)
        c.drawString(108, 604, "No")

    return _canvas(draw)


@case(
    "notes-and-works.pdf",
    row("Roof", "", "900.00"),
    row("Gate", "New hinges and a lock", ""),
)
def pdf_short_notes_above_wrapped_cells() -> bytes:
    """Sentences on the left and, further down, sentences on the right are no newspaper."""

    def draw(c: Any) -> None:
        for n in range(4):
            c.drawString(72, 740 - 14 * n, "Ask us if it is late")
        rows = [["Work", "Details", "Price"], ["Roof", "", "900.00"]]
        y = _grid(c, 660, [72, 250, -520], rows)
        rows = [["Gate", "New hinges and a lock", ""]]
        y = _grid(c, y, [72, 250, -520], rows)
        for n in range(4):
            c.drawString(250, y - 14 * n, "and all that goes with it")

    return _canvas(draw)


@case(
    "permit.pdf",
    has("Account holder (Text1): Alice Example", "Daily limit (Text2): 300"),
    has("Branch of the bank (Text3): Leeds"),
    has("☐ Send paper statements", "☑ Allow overdraft"),
)
def pdf_form_fields_by_their_labels() -> bytes:
    """Nobody knows what Text1 is: the words beside the field say it."""

    def draw(c: Any) -> None:
        for n, (label, value) in enumerate(
            (("Account holder", "Alice Example"), ("Daily limit", "300"))
        ):
            c.drawString(60, 740 - 30 * n, label)
            where = {"x": 180, "y": 732 - 30 * n, "width": 200, "height": 20}
            c.acroForm.textfield(name=f"Text{n + 1}", value=value, **where)
        where = {"x": 180, "y": 660, "width": 200, "height": 20}
        c.acroForm.textfield(name="Text3", value="Leeds", tooltip="Branch of the bank", **where)
        for n, label in enumerate(("Send paper statements", "Allow overdraft")):
            name = f"Check Box{n + 1}"
            c.acroForm.checkbox(name=name, checked=n == 1, x=60, y=590 - 24 * n, size=14)
            c.drawString(84, 594 - 24 * n, label)

    return _canvas(draw)


@case("target.pdf", has("18 tonnes by 2028³ at the latest"), absent("20283"))
def pdf_raised_footnote_number() -> bytes:
    def draw(c: Any) -> None:
        c.drawString(72, 700, "Our target is 18 tonnes by 2028")
        at = 72 + c.stringWidth("Our target is 18 tonnes by 2028", "Helvetica", 12)
        c.setFont("Helvetica", 7)
        c.drawString(at, 704, "3")
        c.setFont("Helvetica", 12)
        c.drawString(at + 5, 700, " at the latest")
        c.drawString(72, 670, "3 Measured at the gate.")

    return _canvas(draw)


@case("turned.pdf", has("Lathe", "Oil", "columns may be lost"))
def pdf_turned_table() -> bytes:
    """A table set sideways cannot be laid out yet, and that is said."""

    def draw(c: Any) -> None:
        c.translate(300, 100)
        c.rotate(90)
        _grid(c, 0, [72, 200, 300], [["Machine", "May", "June"], ["Lathe", "", "Oil"]])

    return _canvas(draw)


@case(
    "checklist.docx",
    line("- Before the day", "  - Order a laptop", "    - Ask for a bag", "- On the day"),
)
def word_bullets_nested_by_style() -> bytes:
    """Word's own styles List Bullet 2 and 3 are a level each."""
    d = _doc()
    for text, style in (
        ("Before the day", "List Bullet"),
        ("Order a laptop", "List Bullet 2"),
        ("Ask for a bag", "List Bullet 3"),
        ("On the day", "List Bullet"),
    ):
        d.add_paragraph(text, style=style)
    return _save(d)


@case(
    "remarks.xlsx",
    row("Rent", "900"),
    line("[Comment on B1 by Alice] until May", "## Sheet: Second"),
    line("[Comment on A1 by Bob] ask again"),
)
def excel_comments() -> bytes:
    from openpyxl.comments import Comment

    wb = _book({"First": [["Rent", 900]], "Second": [["Heat", 40]]})
    wb["First"]["B1"].comment = Comment("until\nMay", "Alice")
    wb["Second"]["A1"].comment = Comment("ask again", "Bob")
    return _save(wb)
