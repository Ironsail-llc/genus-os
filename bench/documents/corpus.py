"""The document test set: generator code, never binaries.

Each :class:`Case` builds one file in memory and states, next to the code that
writes it, what a faithful reader must return. The expectations come from what
was put in, not from what the reader happens to give back.

Several writers are used on purpose (python-docx, raw WordprocessingML,
openpyxl, XlsxWriter, python-pptx, reportlab, Pillow): a reader checked only
against files from one library learns that library's habits.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import zipfile
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Callable

FactKind = Literal["line", "has", "absent"]


@dataclass(frozen=True)
class Fact:
    """One thing that is true of the text read back.

    ``line``: a whole line equals the text. ``has``: the text appears, ignoring
    how whitespace is laid out. ``absent``: it must not appear.
    """

    kind: FactKind
    text: str


def line(*texts: str) -> list[Fact]:
    return [Fact("line", t) for t in texts]


def row(*cells: str) -> list[Fact]:
    """A table row: its cells in order, tab-separated, nothing else on the line."""
    return [Fact("line", "\t".join(cells))]


def has(*texts: str) -> list[Fact]:
    return [Fact("has", t) for t in texts]


def absent(*texts: str) -> list[Fact]:
    return [Fact("absent", t) for t in texts]


@dataclass(frozen=True)
class Case:
    """One document. ``facts`` are listed in reading order."""

    id: str
    filename: str
    build: Callable[[], bytes]
    facts: list[Fact]
    #: 1-based pages that are pictures of text and must be reported as such.
    scanned_pages: list[int] = field(default_factory=list)
    allow_macros: bool = False


CASES: list[Case] = []


def case(
    filename: str,
    *facts: list[Fact],
    scanned_pages: list[int] | None = None,
    allow_macros: bool = False,
) -> Callable[[Callable[[], bytes]], Callable[[], bytes]]:
    def register(build: Callable[[], bytes]) -> Callable[[], bytes]:
        CASES.append(
            Case(
                id=build.__name__,
                filename=filename,
                build=build,
                facts=[f for group in facts for f in group],
                scanned_pages=scanned_pages or [],
                allow_macros=allow_macros,
            )
        )
        return build

    return register


# ── Word ─────────────────────────────────────────────────────────────

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _doc() -> Any:
    import docx

    return docx.Document()


def _save(document: Any) -> bytes:
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _xml(source: str) -> Any:
    from docx.oxml import parse_xml

    return parse_xml(source)


def _append(document: Any, source: str) -> None:
    """Put raw WordprocessingML at the end of the body, before its sectPr."""
    document.element.body.sectPr.addprevious(_xml(source))


def _edit_zip(
    raw: bytes,
    changes: dict[str, Callable[[bytes], bytes]],
    new: dict[str, bytes] | None = None,
) -> bytes:
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(raw)) as src,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst,
    ):
        for item in src.infolist():
            data = src.read(item.filename)
            change = changes.get(item.filename)
            dst.writestr(item.filename, change(data) if change else data)
        for name, data in (new or {}).items():
            dst.writestr(name, data)
    return out.getvalue()


@case(
    "plan.docx",
    line("# Spring plan", "# Goals", "Open two rooms by May.", "## Staff"),
    line("Alice leads the work.", "### Hours", "Nine to five."),
)
def word_headings() -> bytes:
    d = _doc()
    d.add_heading("Spring plan", 0)
    d.add_heading("Goals", 1)
    d.add_paragraph("Open two rooms by May.")
    d.add_heading("Staff", 2)
    d.add_paragraph("Alice leads the work.")
    d.add_heading("Hours", 3)
    d.add_paragraph("Nine to five.")
    return _save(d)


@case(
    "budget.docx",
    line("Costs for the year"),
    row("Item", "Owner", "Cost"),
    row("Chairs", "Bob", "1200"),
    row("Lamps", "", "80"),
    line("All figures include tax."),
)
def word_table() -> bytes:
    d = _doc()
    d.add_paragraph("Costs for the year")
    t = d.add_table(rows=0, cols=3)
    for values in (("Item", "Owner", "Cost"), ("Chairs", "Bob", "1200"), ("Lamps", "", "80")):
        cells = t.add_row().cells
        for cell, value in zip(cells, values, strict=True):
            cell.text = value
    d.add_paragraph("All figures include tax.")
    return _save(d)


@case(
    "merged.docx",
    row("Name", "Contact", "Contact"),
    row("Name", "Phone", "Mail"),
    row("Alice", "555-0100", "alice@example.com"),
)
def word_merged_cells() -> bytes:
    d = _doc()
    t = d.add_table(rows=3, cols=3)
    t.cell(0, 0).merge(t.cell(1, 0)).text = "Name"
    t.cell(0, 1).merge(t.cell(0, 2)).text = "Contact"
    t.cell(1, 1).text, t.cell(1, 2).text = "Phone", "Mail"
    for i, v in enumerate(("Alice", "555-0100", "alice@example.com")):
        t.cell(2, i).text = v
    return _save(d)


@case(
    "nested.docx",
    has("Room A", "Desk", "4", "Shelf", "2"),
    row("Room B", "empty"),
    line("End of list"),
)
def word_nested_table() -> bytes:
    d = _doc()
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text = "Room A"
    inner = t.cell(0, 1).add_table(rows=2, cols=2)
    for i, v in enumerate(("Desk", "4", "Shelf", "2")):
        inner.cell(i // 2, i % 2).text = v
    t.cell(1, 0).text, t.cell(1, 1).text = "Room B", "empty"
    d.add_paragraph("End of list")
    return _save(d)


@case(
    "lists.docx",
    line("Bring:", "- Pens", "- Paper", "Then:", "1. Sit down", "2. Write"),
)
def word_simple_lists() -> bytes:
    d = _doc()
    d.add_paragraph("Bring:")
    d.add_paragraph("Pens", style="List Bullet")
    d.add_paragraph("Paper", style="List Bullet")
    d.add_paragraph("Then:")
    d.add_paragraph("Sit down", style="List Number")
    d.add_paragraph("Write", style="List Number")
    return _save(d)


@case(
    "contract.docx",
    line("1. Scope", "1.1. Work", "1.2. Place", "(a) Main office", "(b) Annex"),
    line("2. Payment", "2.1. Within thirty days"),
)
def word_legal_numbering() -> bytes:
    """Clause numbers exist only in numbering.xml; the text never spells them."""
    d = _doc()
    numbering = d.part.numbering_part.element
    levels = "".join(
        f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/>'
        f'<w:lvlText w:val="{text}"/></w:lvl>'
        for i, (fmt, text) in enumerate(
            (("decimal", "%1."), ("decimal", "%1.%2."), ("lowerLetter", "(%3)"))
        )
    )
    numbering.insert(0, _xml(f'<w:abstractNum {_W} w:abstractNumId="77">{levels}</w:abstractNum>'))
    numbering.append(
        _xml(f'<w:num {_W} w:numId="77"><w:abstractNumId w:val="77"/></w:num>'),
    )
    for level, text in (
        (0, "Scope"),
        (1, "Work"),
        (1, "Place"),
        (2, "Main office"),
        (2, "Annex"),
        (0, "Payment"),
        (1, "Within thirty days"),
    ):
        _append(
            d,
            f'<w:p {_W}><w:pPr><w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="77"/>'
            f"</w:numPr></w:pPr><w:r><w:t>{text}</w:t></w:r></w:p>",
        )
    return _save(d)


@case(
    "tracked.docx",
    line("The fee is 90 dollars a month."),
    absent("100 dollars", "75"),
)
def word_tracked_changes() -> bytes:
    """What the document says with its changes accepted, never both versions."""
    d = _doc()
    _append(
        d,
        f'<w:p {_W}><w:r><w:t xml:space="preserve">The fee is </w:t></w:r>'
        '<w:del w:id="1" w:author="Bob"><w:r><w:delText>100 dollars</w:delText></w:r></w:del>'
        '<w:ins w:id="2" w:author="Bob"><w:r><w:t>90 dollars</w:t></w:r></w:ins>'
        '<w:r><w:t xml:space="preserve"> a month.</w:t></w:r></w:p>',
    )
    return _save(d)


@case(
    "notes.docx",
    has("Rates rose last year", "The park stayed open"),
    has("Source: city survey", "Except on holidays"),
)
def word_footnotes() -> bytes:
    d = _doc()
    d.add_paragraph("Rates rose last year")
    _append(
        d,
        f"<w:p {_W}><w:r><w:t>The park stayed open</w:t></w:r>"
        '<w:r><w:footnoteReference w:id="2"/></w:r><w:r><w:footnoteReference w:id="3"/></w:r></w:p>',
    )
    notes = "".join(
        f'<w:footnote w:id="{i}"><w:p><w:r><w:t>{t}</w:t></w:r></w:p></w:footnote>'
        for i, t in ((2, "Source: city survey"), (3, "Except on holidays"))
    )
    rel = (
        b'<Relationship Id="rIdFn" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        b'relationships/footnotes" Target="footnotes.xml"/></Relationships>'
    )
    kind = (
        b'<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-'
        b'officedocument.wordprocessingml.footnotes+xml"/></Types>'
    )
    body = f"<?xml version='1.0' encoding='UTF-8'?><w:footnotes {_W}>{notes}</w:footnotes>"
    return _edit_zip(
        _save(d),
        {
            "word/_rels/document.xml.rels": lambda b: b.replace(b"</Relationships>", rel),
            "[Content_Types].xml": lambda b: b.replace(b"</Types>", kind),
        },
        {"word/footnotes.xml": body.encode()},
    )


@case(
    "letterhead.docx",
    has("Example Office, second floor"),
    line("Dear Alice,", "Your visit is on Monday."),
    has("Call 555-0100 with questions"),
)
def word_header_footer() -> bytes:
    d = _doc()
    d.sections[0].header.paragraphs[0].text = "Example Office, second floor"
    d.sections[0].footer.paragraphs[0].text = "Call 555-0100 with questions"
    d.add_paragraph("Dear Alice,")
    d.add_paragraph("Your visit is on Monday.")
    return _save(d)


@case(
    "links.docx",
    has("Read the guide", "https://example.com/guide", "before you start."),
)
def word_hyperlink() -> bytes:
    d = _doc()
    rid = d.part.relate_to(
        "https://example.com/guide",
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )
    _append(
        d,
        f'<w:p {_W} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<w:r><w:t xml:space="preserve">Read </w:t></w:r><w:hyperlink r:id="{rid}"><w:r>'
        '<w:t>the guide</w:t></w:r></w:hyperlink><w:r><w:t xml:space="preserve"> before you '
        "start.</w:t></w:r></w:p>",
    )
    return _save(d)


@case(
    "flyer.docx",
    line("Market day"),
    has("Stalls open at eight"),
    line("See you there"),
)
def word_text_box() -> bytes:
    """Word stores a text box twice, once per renderer. It is one box."""
    d = _doc()
    d.add_paragraph("Market day")
    box = "<w:txbxContent><w:p><w:r><w:t>Stalls open at eight</w:t></w:r></w:p></w:txbxContent>"
    _append(
        d,
        f'<w:p {_W} xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
        'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
        'xmlns:v="urn:schemas-microsoft-com:vml"><w:r><mc:AlternateContent>'
        f'<mc:Choice Requires="wps"><w:drawing><wps:txbx>{box}</wps:txbx></w:drawing></mc:Choice>'
        f"<mc:Fallback><w:pict><v:textbox>{box}</v:textbox></w:pict></mc:Fallback>"
        "</mc:AlternateContent></w:r></w:p>",
    )
    d.add_paragraph("See you there")
    return _save(d)


@case(
    "form.docx",
    line("Name: Alice Example", "☒ I agree", "☐ Send me news"),
)
def word_content_controls() -> bytes:
    d = _doc()
    _append(
        d,
        f'<w:p {_W}><w:r><w:t xml:space="preserve">Name: </w:t></w:r><w:sdt><w:sdtPr/>'
        "<w:sdtContent><w:r><w:t>Alice Example</w:t></w:r></w:sdtContent></w:sdt></w:p>",
    )
    for mark, text in (("☒", "I agree"), ("☐", "Send me news")):
        _append(
            d,
            f"<w:sdt {_W}><w:sdtPr/><w:sdtContent><w:p><w:r><w:t>{mark}</w:t></w:r><w:r>"
            f'<w:t xml:space="preserve"> {text}</w:t></w:r></w:p></w:sdtContent></w:sdt>',
        )
    return _save(d)


@case(
    "world.docx",
    line("Zażółć gęślą jaźń", "Καλημέρα κόσμε", "Добрый день", "今日は良い天気です"),
    line("مرحبا بالعالم", "Crème brûlée, 12 €"),
)
def word_languages() -> bytes:
    d = _doc()
    for text in (
        "Zażółć gęślą jaźń",
        "Καλημέρα κόσμε",
        "Добрый день",
        "今日は良い天気です",
        "مرحبا بالعالم",
        "Crème brûlée, 12 €",
    ):
        d.add_paragraph(text)
    return _save(d)


@case(
    "review.docx",
    line("The room seats forty."),
    has("Bob", "Please check the count"),
)
def word_comments() -> bytes:
    d = _doc()
    p = d.add_paragraph("The room seats forty.")
    d.add_comment(p.runs, text="Please check the count", author="Bob", initials="B")
    return _save(d)


@case(
    "long.docx",
    line("# Chapter 1", "Paragraph 1 of the long report."),
    line("Paragraph 200 of the long report.", "# Chapter 21"),
    line("Paragraph 399 of the long report.", "Paragraph 400 of the long report."),
)
def word_long() -> bytes:
    d = _doc()
    for i in range(400):
        if i % 10 == 0:
            d.add_heading(f"Chapter {i // 10 + 1}", 1)
        d.add_paragraph(f"Paragraph {i + 1} of the long report.")
    return _save(d)


@case("macro.docm", line("# Price list"), row("Tea", "3"), allow_macros=True)
def word_macro_enabled() -> bytes:
    d = _doc()
    d.add_heading("Price list", 1)
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Tea", "3"
    plain = b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    macro = b"application/vnd.ms-word.document.macroEnabled.main+xml"
    return _edit_zip(
        _save(d),
        {"[Content_Types].xml": lambda b: b.replace(plain, macro)},
        {"word/vbaProject.bin": b"not a real macro"},
    )


# ── Excel ────────────────────────────────────────────────────────────


def _book(sheets: dict[str, list[list[Any]]]) -> Any:
    import openpyxl

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for values in rows:
            ws.append(values)
    return wb


@case(
    "sales.xlsx",
    line("## Sheet: North"),
    row("Month", "Units", "Price"),
    row("January", "10", "2.5"),
    line("## Sheet: South"),
    row("February", "7", "3"),
)
def excel_two_sheets() -> bytes:
    return _save(
        _book(
            {
                "North": [["Month", "Units", "Price"], ["January", 10, 2.5]],
                "South": [["Month", "Units", "Price"], ["February", 7, 3]],
            }
        )
    )


@case(
    "formats.xlsx",
    row("Start", "2027-03-01"),
    row("Call", "2027-03-01 14:30"),
    row("Opens", "08:15"),
    row("Share", "12.5%"),
    row("Price", "$1234.50"),
    row("Euro", "€99.00"),
    row("Escaped", "$7.50"),
    row("Code", "00042"),
    row("Sum", "0.3"),
    row("Paid", "TRUE"),
)
def excel_number_formats() -> bytes:
    wb = _book({"Data": []})
    ws = wb["Data"]
    for i, (name, value, fmt) in enumerate(
        (
            ("Start", dt.datetime(2027, 3, 1), "yyyy-mm-dd"),  # noqa: DTZ001
            ("Call", dt.datetime(2027, 3, 1, 14, 30), "yyyy-mm-dd hh:mm"),  # noqa: DTZ001
            ("Opens", dt.time(8, 15), "hh:mm"),
            ("Share", 0.125, "0.0%"),
            ("Price", 1234.5, '"$"#,##0.00'),
            ("Euro", 99, "[$€-407]#,##0.00"),
            ("Escaped", 7.5, r"\$#,##0.00"),
            ("Code", 42, "00000"),
            ("Sum", 0.1 + 0.2, "General"),
            ("Paid", True, "General"),
        ),
        start=1,
    ):
        ws.cell(i, 1, name)
        ws.cell(i, 2, value).number_format = fmt
    return _save(wb)


@case(
    "totals.xlsx",
    row("Rent", "900"),
    has("Total", "=SUM(B1:B2)"),
)
def excel_formula_never_calculated() -> bytes:
    """A workbook written by a program: the formula has no stored result."""
    return _save(_book({"Costs": [["Rent", 900], ["Food", 300], ["Total", "=SUM(B1:B2)"]]}))


@case("calculated.xlsx", row("Rent", "900"), row("Total", "1200"))
def excel_formula_with_result() -> bytes:
    import xlsxwriter

    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {"in_memory": True})
    ws = wb.add_worksheet("Costs")
    ws.write_row(0, 0, ["Rent", 900])
    ws.write_row(1, 0, ["Food", 300])
    ws.write(2, 0, "Total")
    ws.write_formula(2, 1, "=SUM(B1:B2)", None, 1200)
    wb.close()
    return out.getvalue()


@case("gaps.xlsx", row("", "", "Third column"), row("Alice", "", "yes"))
def excel_blank_rows_and_columns() -> bytes:
    wb = _book({"Sparse": []})
    ws = wb["Sparse"]
    ws["C4"] = "Third column"
    ws["A9"], ws["C9"] = "Alice", "yes"
    return _save(wb)


@case("merged.xlsx", row("Quarter one"), row("Jan", "Feb", "Mar"), row("1", "2", "3"))
def excel_merged_title() -> bytes:
    wb = _book({"Q1": [["Quarter one"], ["Jan", "Feb", "Mar"], [1, 2, 3]]})
    wb["Q1"].merge_cells("A1:C1")
    return _save(wb)


@case(
    "hidden.xlsx",
    line("## Sheet: Open"),
    row("seen"),
    has("Sheet: Rates", "hidden"),
    row("rate", "4"),
)
def excel_hidden_sheet() -> bytes:
    wb = _book({"Open": [["seen"]], "Rates": [["rate", 4]]})
    wb["Rates"].sheet_state = "hidden"
    return _save(wb)


@case("breaks.xlsx", row("Alice", "Second floor Room 4"), row("Bob", "a b"))
def excel_line_breaks_in_cells() -> bytes:
    """A line break or tab inside a cell must not look like a new row or column."""
    return _save(_book({"People": [["Alice", "Second floor\nRoom 4"], ["Bob", "a\tb"]]}))


@case(
    "wrongsize.xlsx",
    row("first", "1"),
    row("last", "3"),
)
def excel_wrong_dimension() -> bytes:
    """Some exporters declare a one-cell sheet whatever it holds."""
    raw = _save(_book({"Export": [["first", 1], ["middle", 2], ["last", 3]]}))
    return _edit_zip(
        raw,
        {"xl/worksheets/sheet1.xml": lambda b: b.replace(b'ref="A1:B3"', b'ref="A1"')},
    )


@case(
    "big.xlsx",
    row("id", "name", "amount"),
    row("1", "customer 1", "10"),
    row("2500", "customer 2500", "25000"),
    row("5000", "customer 5000", "50000"),
    line("## Sheet: After"),
    row("the end"),
)
def excel_many_rows() -> bytes:
    rows: list[list[Any]] = [["id", "name", "amount"]]
    rows += [[i, f"customer {i}", i * 10] for i in range(1, 5001)]
    return _save(_book({"Big": rows, "After": [["the end"]]}))


@case(
    "writer.xlsx",
    line("## Sheet: Stock & more"),
    row("Łódź", "5 < 6", "=not a formula"),
    row("-3", "1000000", "#N/A"),
)
def excel_from_another_writer() -> bytes:
    import xlsxwriter

    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {"in_memory": True})
    ws = wb.add_worksheet("Stock & more")
    for i, v in enumerate(("Łódź", "5 < 6", "=not a formula")):
        ws.write_string(0, i, v)
    ws.write_row(1, 0, [-3, 1000000])
    ws.write_formula(1, 2, "=NA()", None, "#N/A")
    wb.close()
    return out.getvalue()


@case("ids.xlsx", row("account", "1234567890123456789"), row("phone", "0015550100"))
def excel_long_ids() -> bytes:
    return _save(_book({"Ids": [["account", "1234567890123456789"], ["phone", "0015550100"]]}))


@case(
    "rich.xlsx",
    row("Take two daily", "12 kg"),
)
def excel_rich_text() -> bytes:
    import xlsxwriter

    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {"in_memory": True})
    ws = wb.add_worksheet("Notes")
    bold = wb.add_format({"bold": True})
    ws.write_rich_string(0, 0, "Take ", bold, "two", " daily")
    ws.write(0, 1, "12 kg")
    wb.close()
    return out.getvalue()


# ── PowerPoint ───────────────────────────────────────────────────────


def _deck() -> Any:
    import pptx

    return pptx.Presentation()


@case(
    "kickoff.pptx",
    line("[Slide 1]", "# Kickoff", "- Meet the team", "- Agree the date"),
    has("Notes: Thank everyone first"),
    line("[Slide 2]", "# Roadmap", "- Ship in June"),
)
def slides_with_notes() -> bytes:
    p = _deck()
    for title, points, notes in (
        ("Kickoff", ["Meet the team", "Agree the date"], "Thank everyone first"),
        ("Roadmap", ["Ship in June"], ""),
    ):
        s = p.slides.add_slide(p.slide_layouts[1])
        s.shapes.title.text = title
        frame = s.placeholders[1].text_frame
        frame.text = points[0]
        for extra in points[1:]:
            frame.add_paragraph().text = extra
        if notes:
            s.notes_slide.notes_text_frame.text = notes
    return _save(p)


@case(
    "table.pptx",
    line("# Prices"),
    row("Plan", "Monthly"),
    row("Basic", "10"),
    row("Full", "25"),
)
def slides_table() -> bytes:
    from pptx.util import Inches

    p = _deck()
    s = p.slides.add_slide(p.slide_layouts[5])
    s.shapes.title.text = "Prices"
    shape = s.shapes.add_table(3, 2, Inches(1), Inches(2), Inches(5), Inches(2))
    for r, values in enumerate((("Plan", "Monthly"), ("Basic", "10"), ("Full", "25"))):
        for c, v in enumerate(values):
            shape.table.cell(r, c).text = v
    return _save(p)


@case(
    "chart.pptx",
    line("# Visits"),
    row("", "North", "South"),
    row("Jan", "10", "7"),
    row("Feb", "12", "9"),
)
def slides_chart() -> bytes:
    """A chart's numbers are data on the slide, not decoration."""
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    p = _deck()
    s = p.slides.add_slide(p.slide_layouts[5])
    s.shapes.title.text = "Visits"
    data: Any = CategoryChartData()  # type: ignore[no-untyped-call]
    data.categories = ["Jan", "Feb"]
    data.add_series("North", (10, 12))
    data.add_series("South", (7, 9))
    s.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(2), Inches(5), Inches(4), data
    )
    return _save(p)


@case(
    "grouped.pptx",
    line("[Slide 1]", "Step one", "Step two", "[Slide 2]", "Last words"),
)
def slides_grouped_shapes() -> bytes:
    from pptx.util import Inches

    p = _deck()
    s = p.slides.add_slide(p.slide_layouts[6])
    group = s.shapes.add_group_shape()
    for i, t in enumerate(("Step one", "Step two")):
        box = group.shapes.add_textbox(Inches(1 + 2 * i), Inches(1), Inches(2), Inches(1))
        box.text_frame.text = t
    s2 = p.slides.add_slide(p.slide_layouts[6])
    s2.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1)).text_frame.text = "Last words"
    return _save(p)


@case(
    "hidden.pptx",
    line("[Slide 1]", "# Shown"),
    has("Slide 2", "hidden"),
    line("# Backup numbers"),
)
def slides_hidden() -> bytes:
    p = _deck()
    for t in ("Shown", "Backup numbers"):
        p.slides.add_slide(p.slide_layouts[5]).shapes.title.text = t
    p.slides[1]._element.set("show", "0")
    return _save(p)


@case(
    "nested.pptx",
    line("- Fruit", "  - Apples", "  - Pears", "- Bread"),
)
def slides_nested_bullets() -> bytes:
    p = _deck()
    s = p.slides.add_slide(p.slide_layouts[1])
    s.shapes.title.text = "Shopping"
    frame = s.placeholders[1].text_frame
    frame.text = "Fruit"
    for text, level in (("Apples", 1), ("Pears", 1), ("Bread", 0)):
        para = frame.add_paragraph()
        para.text, para.level = text, level
    return _save(p)


@case(
    "picture.pptx",
    line("# Our building"),
    has("Front door with a ramp"),
)
def slides_picture_description() -> bytes:
    from pptx.util import Inches

    p = _deck()
    s = p.slides.add_slide(p.slide_layouts[5])
    s.shapes.title.text = "Our building"
    picture = s.shapes.add_picture(io.BytesIO(_page_png(["x"], 200, 100)), Inches(1), Inches(2))
    picture._element.nvPicPr.cNvPr.set("descr", "Front door with a ramp")
    return _save(p)


@case(
    "long.pptx",
    line("[Slide 1]", "# Topic 1", "[Slide 40]", "# Topic 40"),
    has("Notes: remark 40"),
)
def slides_long() -> bytes:
    p = _deck()
    for i in range(1, 41):
        s = p.slides.add_slide(p.slide_layouts[1])
        s.shapes.title.text = f"Topic {i}"
        s.placeholders[1].text = f"Point about topic {i} " * 10
        s.notes_slide.notes_text_frame.text = f"remark {i}"
    return _save(p)


# ── CSV ──────────────────────────────────────────────────────────────


def _csv(rows: list[list[str]], *, delimiter: str = ",", encoding: str = "utf-8") -> bytes:
    out = io.StringIO()
    csv.writer(out, delimiter=delimiter).writerows(rows)
    return out.getvalue().encode(encoding)


@case("plain.csv", row("name", "city"), row("Alice", "Paris"), row("Bob", "Rome"))
def csv_plain() -> bytes:
    return _csv([["name", "city"], ["Alice", "Paris"], ["Bob", "Rome"]])


@case("quoted.csv", row("name", "note"), row("Smith, Alice", 'said "yes" twice'))
def csv_quotes_and_line_breaks() -> bytes:
    return _csv([["name", "note"], ["Smith, Alice", 'said "yes"\ntwice']])


@case("semicolon.csv", row("Name", "Betrag"), row("Jürgen", "1.234,50"))
def csv_semicolon_windows_encoding() -> bytes:
    return _csv([["Name", "Betrag"], ["Jürgen", "1.234,50"]], delimiter=";", encoding="cp1252")


@case("excel.csv", row("город", "число"), row("Москва", "5"))
def csv_utf16_tab() -> bytes:
    return _csv([["город", "число"], ["Москва", "5"]], delimiter="\t", encoding="utf-16")


@case("bom.csv", row("id", "value"), row("007", "ok"))
def csv_byte_order_mark() -> bytes:
    return _csv([["id", "value"], ["007", "ok"]], encoding="utf-8-sig")


@case("long.csv", row("n", "square"), row("3000", "9000000"), row("6000", "36000000"))
def csv_many_rows() -> bytes:
    return _csv([["n", "square"], *([str(i), str(i * i)] for i in range(1, 6001))])


# ── PDF ──────────────────────────────────────────────────────────────


def _pdf_flow(*story: Any, **kw: Any) -> bytes:
    from reportlab.platypus import SimpleDocTemplate

    out = io.BytesIO()
    SimpleDocTemplate(out, invariant=1, **kw).build(list(story))
    return out.getvalue()


def _para(text: str, style: str = "BodyText") -> Any:
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph

    return Paragraph(text, getSampleStyleSheet()[style])


def _canvas(draw: Callable[[Any], None], **kw: Any) -> bytes:
    from reportlab.pdfgen.canvas import Canvas

    out = io.BytesIO()
    c = Canvas(out, invariant=1, pagesize=(612, 792), **kw)
    draw(c)
    c.save()
    return out.getvalue()


@case(
    "report.pdf",
    line("[Page 1]"),
    has("Annual report", "The year went well for everyone involved."),
    line("[Page 2]"),
    has("Outlook", "Next year starts in March."),
)
def pdf_two_pages() -> bytes:
    from reportlab.platypus import PageBreak

    return _pdf_flow(
        _para("Annual report", "Heading1"),
        _para("The year went well for everyone involved."),
        PageBreak(),
        _para("Outlook", "Heading1"),
        _para("Next year starts in March."),
    )


_PRICES = [["Item", "Size", "Price"], ["Blue chair", "Large", "120.00"], ["Lamp", "S", "35.50"]]


@case(
    "prices.pdf",
    has("Price list"),
    row("Item", "Size", "Price"),
    row("Blue chair", "Large", "120.00"),
    row("Lamp", "S", "35.50"),
    has("Prices hold until May."),
)
def pdf_ruled_table() -> bytes:
    from reportlab.platypus import Table

    grid = [("GRID", (0, 0), (-1, -1), 0.5, "black")]
    return _pdf_flow(
        _para("Price list", "Heading1"),
        Table(_PRICES, style=grid, colWidths=[150, 100, 100]),
        _para("Prices hold until May."),
    )


@case(
    "plain-table.pdf",
    row("Name", "Visits", "Last seen"),
    row("Alice Example", "12", "3 May"),
    row("Bob Sample", "4", "9 June"),
)
def pdf_table_without_lines() -> bytes:
    def draw(c: Any) -> None:
        c.setFont("Helvetica", 11)
        for r, cells in enumerate(
            (
                ("Name", "Visits", "Last seen"),
                ("Alice Example", "12", "3 May"),
                ("Bob Sample", "4", "9 June"),
            )
        ):
            for x, v in zip((72, 240, 360), cells, strict=True):
                c.drawString(x, 700 - 18 * r, v)

    return _canvas(draw)


@case(
    "columns.pdf",
    has("The left column tells the first story and it ends here on the left."),
    has("The right column tells another story and it ends here on the right."),
)
def pdf_two_columns() -> bytes:
    """Columns of prose are read one after the other, not line by line across."""

    def draw(c: Any) -> None:
        c.setFont("Helvetica", 10)
        left = ["The left column tells the first", "story and it ends here", "on the left."]
        right = ["The right column tells another", "story and it ends here", "on the right."]
        for x, lines in ((72, left), (330, right)):
            for i, text in enumerate(lines):
                c.drawString(x, 700 - 14 * i, text)

    return _canvas(draw)


@case(
    "filled.pdf",
    has("Registration"),
    has("full_name: Alice Example"),
    has("agree: Yes"),
)
def pdf_filled_form() -> bytes:
    """What someone typed into a form lives outside the page's own text."""

    def draw(c: Any) -> None:
        c.drawString(72, 720, "Registration")
        c.acroForm.textfield(name="full_name", value="Alice Example", x=72, y=680, width=200)
        c.acroForm.checkbox(name="agree", checked=True, x=72, y=640)

    return _canvas(draw)


@case(
    "landscape.pdf",
    has("Sideways page with normal words"),
)
def pdf_rotated_page() -> bytes:
    def draw(c: Any) -> None:
        c.setPageRotation(90)
        c.saveState()
        c.translate(300, 200)
        c.rotate(90)
        c.drawString(0, 0, "Sideways page with normal words")
        c.restoreState()

    return _canvas(draw)


@case("accents.pdf", has("Crème brûlée à la carte", "Señor Muñoz, 12 €"))
def pdf_western_accents() -> bytes:
    return _pdf_flow(_para("Crème brûlée à la carte"), _para("Señor Muñoz, 12 €"))


@case(
    "locked.pdf",
    has("Printing is not allowed"),
)
def pdf_restricted_but_readable() -> bytes:
    """An owner password limits printing; anyone may still open the file."""
    from reportlab.lib.pdfencrypt import StandardEncryption

    lock = StandardEncryption("", ownerPassword="owner", canPrint=0, strength=128)
    return _canvas(lambda c: c.drawString(72, 700, "Printing is not allowed"), encrypt=lock)


@case(
    "long.pdf",
    line("[Page 1]"),
    has("Line 1 of page 1."),
    line("[Page 30]"),
    has("Line 40 of page 30."),
)
def pdf_thirty_pages() -> bytes:
    def draw(c: Any) -> None:
        for p in range(1, 31):
            for i in range(1, 41):
                c.drawString(72, 760 - 17 * i, f"Line {i} of page {p}.")
            c.showPage()

    return _canvas(draw)


@case(
    "statement.pdf",
    has("Statement for Alice"),
    row("3 May", "Consultation", "90.00"),
    row("9 June", "Follow-up visit", "45.00"),
    row("", "Total", "135.00"),
)
def pdf_table_with_gaps() -> bytes:
    def draw(c: Any) -> None:
        c.drawString(72, 740, "Statement for Alice")
        for r, cells in enumerate(
            (
                ("Date", "Service", "Amount"),
                ("3 May", "Consultation", "90.00"),
                ("9 June", "Follow-up visit", "45.00"),
                ("", "Total", "135.00"),
            )
        ):
            y = 700 - 18 * r
            c.drawString(72, y, cells[0])
            c.drawString(180, y, cells[1])
            c.drawRightString(440, y, cells[2])

    return _canvas(draw)


@case(
    "export.pdf",
    row("Month", "Units", "Price"),
    row("January", "10", "2.5"),
    row("February", "", "13.25"),
    has("Checked by Bob"),
)
def pdf_numbers_right_headers_left() -> bytes:
    """How a spreadsheet prints: a number ends where its heading does not start."""

    def draw(c: Any) -> None:
        for r, cells in enumerate(
            (("Month", "Units", "Price"), ("January", "10", "2.5"), ("February", "", "13.25"))
        ):
            y = 700 - 14 * r
            c.drawString(72, y, cells[0])
            for left, right, text in ((130, 190, cells[1]), (194, 254, cells[2])):
                if r:
                    c.drawRightString(right, y, text)
                else:
                    c.drawString(left, y, text)
        c.drawString(72, 600, "Checked by Bob")

    return _canvas(draw)


@case(
    "letter.pdf",
    has("we are writing to tell you that the office moves in May and that every"),
    has("visit booked before then stays at the old place."),
    absent("office\tmoves"),
)
def pdf_justified_paragraph() -> bytes:
    """Stretched spaces in justified text are not table columns."""
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph

    style = ParagraphStyle("j", fontName="Helvetica", fontSize=12, leading=15, alignment=4)
    text = (
        "Dear Alice, we are writing to tell you that the office moves in May and that every "
        "visit booked before then stays at the old place. Nothing else changes, and the "
        "telephone number is the same as before."
    )
    return _pdf_flow(Paragraph(text, style), rightMargin=250)


@case(
    "clauses.pdf",
    line("1. Scope", "1.1. Work", "(a) Main office", "2. Payment"),
)
def pdf_numbered_clauses() -> bytes:
    """A number and its clause are one line, however wide the indent."""

    def draw(c: Any) -> None:
        for i, (label, text) in enumerate(
            (("1.", "Scope"), ("1.1.", "Work"), ("(a)", "Main office"), ("2.", "Payment"))
        ):
            c.drawString(72, 700 - 16 * i, label)
            c.drawString(120, 700 - 16 * i, text)

    return _canvas(draw)


# ── Scans and pictures ───────────────────────────────────────────────


def _page_image(lines: list[str], width: int = 850, height: int = 1100) -> Any:
    """A page of text as pixels, in Pillow's own bundled font."""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (width, height), "white")
    pen = ImageDraw.Draw(image)
    font = ImageFont.load_default(28)
    for i, text in enumerate(lines):
        pen.text((70, 80 + 50 * i), text, fill="black", font=font)
    return image


def _page_png(lines: list[str], width: int = 850, height: int = 1100) -> bytes:
    out = io.BytesIO()
    _page_image(lines, width, height).save(out, format="PNG")
    return out.getvalue()


SCAN_LINES = ["Cover letter", "Name: Alice Example", "Please call 555-0100"]


def _draw_scan(c: Any, lines: list[str]) -> None:
    from reportlab.lib.utils import ImageReader

    c.drawImage(ImageReader(_page_image(lines)), 0, 0, 612, 792)


@case("scan.pdf", has("[Page 1", "scanned"), scanned_pages=[1])
def scan_one_page() -> bytes:
    return _canvas(lambda c: _draw_scan(c, SCAN_LINES))


@case(
    "mixed.pdf",
    has("Typed cover page"),
    has("[Page 2", "scanned"),
    line("[Page 3]"),
    has("Typed last page"),
    scanned_pages=[2],
)
def scan_between_typed_pages() -> bytes:
    def draw(c: Any) -> None:
        c.drawString(72, 700, "Typed cover page")
        c.showPage()
        _draw_scan(c, SCAN_LINES)
        c.showPage()
        c.drawString(72, 700, "Typed last page")

    return _canvas(draw)


@case(
    "stamped.pdf",
    has("Received 3 May"),
    has("scanned"),
    scanned_pages=[1],
)
def scan_with_typed_stamp() -> bytes:
    """One typed stamp over a scan must not pass for the whole page's text."""

    def draw(c: Any) -> None:
        _draw_scan(c, SCAN_LINES)
        c.drawString(400, 770, "Received 3 May")

    return _canvas(draw)


@case("photo.png", has("scanned"), scanned_pages=[1])
def picture_png() -> bytes:
    return _page_png(SCAN_LINES)


@case("fax.tiff", has("[Page 1", "[Page 2"), scanned_pages=[1, 2])
def picture_multi_page_tiff() -> bytes:
    out = io.BytesIO()
    _page_image(SCAN_LINES).save(
        out, format="TIFF", save_all=True, append_images=[_page_image(["Second sheet"])]
    )
    return out.getvalue()
