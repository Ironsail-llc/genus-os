"""Word, Excel and PDF files made from a request, checked by readers other than the writer."""

from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

import pytest

from robothor.engine.documents import DocumentError, read_document

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

REPORT: dict[str, Any] = {
    "file_name": "Spring report",
    "title": "Spring report",
    "blocks": [
        {"type": "heading", "text": "Results", "level": 1},
        {"type": "paragraph", "text": "Visits rose & costs fell <again>."},
        {"type": "list", "items": ["Open on Monday", "Call Alice"]},
        {"type": "list", "ordered": True, "items": ["Sign", "Send"]},
        {"type": "paragraph", "text": "Then:"},
        {"type": "list", "ordered": True, "items": ["Archive"]},
        {
            "type": "table",
            "columns": [
                {"name": "Item"},
                {"name": "Units", "format": "integer"},
                {"name": "Price", "format": "currency", "currency": "USD"},
                {"name": "Share", "format": "percent", "decimals": 1},
                {"name": "Due", "format": "date"},
            ],
            "rows": [
                ["Chair", 1200, 1234.5, 0.125, "2027-03-01"],
                ["Lamp", 3, -2, 1, None],
            ],
        },
        {"type": "page_break"},
        {"type": "heading", "text": "Next steps", "level": 2},
    ],
}

BOOK: dict[str, Any] = {
    "file_name": "costs.xlsx",
    "sheets": [
        {
            "name": "Costs",
            "columns": [
                {"name": "Item"},
                {"name": "Amount", "format": "currency", "currency": "EUR"},
                {"name": "Share", "format": "percent"},
                {"name": "Paid on", "format": "date"},
            ],
            "rows": [
                ["Rent", 900, 0.75, "2027-03-01"],
                ["Food", 300, 0.25, "2027-03-02"],
                ["Total", {"formula": "=SUM(B2:B3)"}, {"formula": "=SUM(C2:C3)"}, None],
            ],
        },
        {
            "name": "Summary",
            "columns": [{"name": "Total"}],
            "rows": [[{"formula": "=Costs!B4*2"}]],
        },
    ],
}


def create(request: dict[str, Any], kind: str) -> Any:
    from robothor.engine.documents import create_document

    return create_document(request, kind)


def book(*rows: list[Any], columns: int = 3) -> dict[str, Any]:
    return {
        "file_name": "a",
        "sheets": [
            {
                "name": "Data",
                "columns": [{"name": f"c{i}"} for i in range(columns)],
                "rows": [list(r) for r in rows],
            }
        ],
    }


def text_request(*texts: str) -> dict[str, Any]:
    return {"file_name": "a", "blocks": [{"type": "paragraph", "text": t} for t in texts]}


def part(data: bytes, name: str) -> ET.Element:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return ET.fromstring(z.read(name))


def names(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return z.namelist()


def pdf_text(data: bytes) -> list[str]:
    import pypdf

    return [p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages]


# ── Word ─────────────────────────────────────────────────────────────


class TestWord:
    def test_the_xml_holds_what_was_asked_for(self) -> None:
        made = create(REPORT, "docx")
        assert made.file_name == "Spring-report.docx"
        assert made.mime_type.endswith("wordprocessingml.document")
        body = part(made.data, "word/document.xml")
        paragraphs = ["".join(t.text or "" for t in p.iter(f"{_W}t")) for p in body.iter(f"{_W}p")]
        for text in ("Spring report", "Results", "Visits rose & costs fell <again>.", "Next steps"):
            assert text in paragraphs
        rows = [
            ["".join(t.text or "" for t in c.iter(f"{_W}t")) for c in r.iter(f"{_W}tc")]
            for r in body.iter(f"{_W}tr")
        ]
        assert rows == [
            ["Item", "Units", "Price", "Share", "Due"],
            ["Chair", "1,200", "$1,234.50", "12.5%", "2027-03-01"],
            ["Lamp", "3", "-$2.00", "100.0%", ""],
        ]

    def test_our_own_reader_sees_the_structure(self) -> None:
        text = read_document(create(REPORT, "docx").data).text
        assert text.startswith("# Spring report\n\n# Results")
        assert "- Open on Monday\n- Call Alice" in text
        assert "## Next steps" in text

    def test_each_numbered_list_starts_at_one(self) -> None:
        text = read_document(create(REPORT, "docx").data).text
        assert "1. Sign\n2. Send" in text
        assert "1. Archive" in text

    def test_it_links_to_nothing_outside(self) -> None:
        request = text_request("See https://example.com/x", 'HYPERLINK "https://example.com"')
        data = create(request, "docx").data
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            joined = b"".join(z.read(n) for n in z.namelist() if n.endswith(".rels"))
            document = z.read("word/document.xml")
        assert b'TargetMode="External"' not in joined
        assert b"instrText" not in document
        assert b"fldSimple" not in document


# ── Excel ────────────────────────────────────────────────────────────


def _wide(columns: int) -> dict[str, Any]:
    names = [{"name": "Name"}, *({"name": f"Course {n}"} for n in range(1, columns))]
    rows = [["Alice Example", *["Done"] * (columns - 1)]]
    return {"file_name": "a", "blocks": [{"type": "table", "columns": names, "rows": rows}]}


class TestWordPage:
    @pytest.mark.parametrize(("columns", "turned"), [(7, False), (8, True)])
    def test_a_wide_table_turns_the_page(self, columns, turned) -> None:
        size = part(create(_wide(columns), "docx").data, "word/document.xml").find(f".//{_W}pgSz")
        assert size is not None
        assert (int(size.attrib[f"{_W}w"]) > int(size.attrib[f"{_W}h"])) is turned

    def test_a_column_is_as_wide_as_what_it_holds_needs(self) -> None:
        long = "Get three quotes for the roof, with scaffolding and waste removal"
        columns = [{"name": "No."}, {"name": "Action"}]
        block = {"type": "table", "columns": columns, "rows": [["1", long]]}
        root = part(create({"file_name": "a", "blocks": [block]}, "docx").data, "word/document.xml")
        narrow, wide = (int(c.attrib[f"{_W}w"]) for c in root.iter(f"{_W}gridCol"))
        assert wide > 3 * narrow
        cells = [int(c.attrib[f"{_W}w"]) for c in root.iter(f"{_W}tcW")]
        assert cells == [narrow, wide] * 2

    def test_arabic_and_hebrew_run_from_the_right(self) -> None:
        blocks = [
            {"type": "paragraph", "text": "يرجى الحضور يوم الأحد"},
            {"type": "paragraph", "text": "Bring the badge"},
        ]
        root = part(create({"file_name": "a", "blocks": blocks}, "docx").data, "word/document.xml")
        first, second = list(root.iter(f"{_W}p"))[:2]
        assert first.find(f".//{_W}bidi") is not None
        assert first.find(f".//{_W}rtl") is not None
        assert second.find(f".//{_W}bidi") is None


def cells(data: bytes, sheet: int = 1) -> dict[str, ET.Element]:
    root = part(data, f"xl/worksheets/sheet{sheet}.xml")
    return {c.attrib["r"]: c for c in root.iter(f"{_S}c")}


class TestExcel:
    def test_numbers_dates_and_formulas_are_real(self) -> None:
        import openpyxl

        made = create(BOOK, "xlsx")
        assert made.file_name == "costs.xlsx"
        assert any("calculated when" in n for n in made.notes)
        wb = openpyxl.load_workbook(io.BytesIO(made.data))
        assert wb.sheetnames == ["Costs", "Summary"]
        ws = wb["Costs"]
        assert [c.value for c in ws[1]] == ["Item", "Amount", "Share", "Paid on"]
        assert ws["B2"].value == 900
        assert "€" in ws["B2"].number_format
        assert ws["C2"].number_format == "0%"
        assert ws["D2"].value.isoformat().startswith("2027-03-01")
        assert ws["D2"].is_date
        assert ws["B4"].value == "=SUM(B2:B3)"
        assert "€" in ws["B4"].number_format
        assert wb["Summary"]["A2"].value == "=Costs!B4*2"
        assert ws.freeze_panes == "A2"

    @pytest.mark.parametrize(
        "text",
        [
            "=1+1",
            '=HYPERLINK("https://example.com","x")',
            "+1+1",
            "-1+1",
            "@SUM(1)",
            "=cmd|' /C calc'!A0",
            "\t=1+1",
            "#REF!",
        ],
    )
    def test_data_never_becomes_a_formula(self, text) -> None:
        data = create(book([text, "x", 1]), "xlsx").data
        cell = cells(data)["A2"]
        assert cell.find(f"{_S}f") is None
        assert cell.attrib["t"] in {"s", "inlineStr"}
        styles = part(data, "xl/styles.xml")
        formats = styles.find(f"{_S}cellXfs")
        assert formats is not None
        if text[0] in "=+-@":
            # Typing in the cell, or saving it as CSV, keeps it text.
            assert formats[int(cell.attrib["s"])].attrib.get("quotePrefix") == "1"

    @pytest.mark.parametrize(
        "formula",
        [
            '=HYPERLINK("https://example.com","x")',
            '=WEBSERVICE("https://example.com")',
            '=_xlfn.WEBSERVICE("https://example.com")',
            "=cmd|'/C calc'!A0",
            "=[other.xlsx]Sheet1!A1",
            "='/tmp/[other.xlsx]Sheet1'!A1",
            '=INDIRECT("A1")',
            '=RTD("x","y","z")',
            '=CALL("x","y")',
            "=Missing!A1",
            "=SOMENAME+1",
            "=SUM(A1",
            "SUM(A1)",
            "=",
        ],
    )
    def test_a_formula_that_reaches_out_or_cannot_work_is_refused(self, formula) -> None:
        with pytest.raises(DocumentError) as err:
            create(book([{"formula": formula}]), "xlsx")
        assert err.value.code == "bad_request"

    @pytest.mark.parametrize(
        "formula",
        ["=IF(A2>0,A2*2,0)", '=SUMIFS(A2:A9,B2:B9,"x")', "=ROUND($A$2/3,2)", '=Data!A2&" kg"'],
    )
    def test_ordinary_formulas_are_kept(self, formula) -> None:
        import openpyxl

        data = create(book([1, 2, {"formula": formula}]), "xlsx").data
        assert openpyxl.load_workbook(io.BytesIO(data))["Data"]["C2"].value == formula

    def test_long_account_numbers_keep_every_digit(self) -> None:
        cell = cells(create(book([1234567890123456789, 123456, "007"]), "xlsx").data)
        assert cell["A2"].attrib["t"] in {"s", "inlineStr"}
        assert cell["B2"].attrib.get("t", "n") == "n"
        text = read_document(create(book([1234567890123456789, 1, "007"]), "xlsx").data).text
        assert "1234567890123456789\t1\t007" in text

    @pytest.mark.parametrize("name", ["", "a/b", "x" * 32, "[a]", "'a", "History"])
    def test_a_sheet_name_excel_refuses(self, name) -> None:
        request = book([1])
        request["sheets"][0]["name"] = name
        with pytest.raises(DocumentError):
            create(request, "xlsx")

    def test_two_sheets_of_one_name(self) -> None:
        request = book([1])
        request["sheets"].append({**request["sheets"][0], "name": "DATA"})
        with pytest.raises(DocumentError, match="twice"):
            create(request, "xlsx")


# ── PDF ──────────────────────────────────────────────────────────────


class TestPdf:
    def test_another_library_reads_it_back(self) -> None:
        made = create(REPORT, "pdf")
        assert made.file_name == "Spring-report.pdf"
        assert made.mime_type == "application/pdf"
        pages = pdf_text(made.data)
        assert len(pages) == 2
        for text in (
            "Spring report",
            "Visits rose & costs fell <again>.",
            "Call Alice",
            "1,234.50",
        ):
            assert text in pages[0]
        assert "Next steps" in pages[1]
        assert "Page 2" in pages[1]

    def test_the_table_is_read_back_as_a_table(self) -> None:
        text = read_document(create(REPORT, "pdf").data).text
        assert "Chair\t1,200\t$1,234.50\t12.5%\t2027-03-01" in text

    def test_markup_in_the_text_is_text(self) -> None:
        hostile = '<a href="https://example.com">x</a><img src="file:///etc/hosts"/>'
        data = create(text_request(hostile), "pdf").data
        assert "<img" in "".join(pdf_text(data))
        assert b"/URI" not in data

    def test_a_long_table_repeats_its_heading(self) -> None:
        request = {
            "file_name": "a",
            "blocks": [
                {
                    "type": "table",
                    "columns": [{"name": "Number"}, {"name": "Word"}],
                    "rows": [[i, f"word {i}"] for i in range(200)],
                }
            ],
        }
        pages = pdf_text(create(request, "pdf").data)
        assert len(pages) > 2
        assert all("Number" in p for p in pages)
        assert "word 199" in pages[-1]

    def test_a_cell_longer_than_a_page(self) -> None:
        request = {
            "file_name": "a",
            "blocks": [
                {
                    "type": "table",
                    "columns": [{"name": "A"}, {"name": "B"}],
                    "rows": [["x", "word " * 6_000 + "END"]],
                }
            ],
        }
        assert "END" in "".join(pdf_text(create(request, "pdf").data))

    @pytest.mark.parametrize("after", [[], [{"type": "page_break"}]])
    def test_a_heading_longer_than_a_page_with_nothing_under_it(self, after) -> None:
        """reportlab keeps such a heading waiting for its text for ever."""
        import signal

        def stop(*_a: Any) -> None:
            raise TimeoutError("still laying out the heading")

        long = {"type": "heading", "text": "word " * 900 + "END"}
        old = signal.signal(signal.SIGALRM, stop)
        signal.alarm(10)
        try:
            data = create({"file_name": "a", "blocks": [long, *after]}, "pdf").data
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
        assert "END" in "".join(pdf_text(data))

    def test_a_heading_stays_with_the_text_under_it(self) -> None:
        for lines in range(40, 50):
            blocks = [{"type": "paragraph", "text": "line\n" * lines}]
            blocks += [
                {"type": "heading", "text": "Costs"},
                {"type": "heading", "text": "Rent", "level": 2},
                {"type": "paragraph", "text": "It went up."},
            ]
            pages = pdf_text(create({"file_name": "a", "blocks": blocks}, "pdf").data)
            assert any("Costs" in p and "Rent" in p and "It went up." in p for p in pages)

    def test_letters_outside_western_europe(self) -> None:
        from robothor.engine.documents import create_pdf

        if create_pdf.unicode_font("Zażółć Καλημέρα Добрый") is None:
            pytest.skip("no Unicode font on this machine")
        text = "".join(pdf_text(create(text_request("Zażółć Καλημέρα Добрый"), "pdf").data))
        assert "Zażółć Καλημέρα Добрый" in text

    def test_letters_no_font_has_are_refused_not_drawn_as_boxes(self, monkeypatch) -> None:
        from robothor.engine.documents import create_pdf

        monkeypatch.setattr(create_pdf, "FONT_FILES", ())
        with pytest.raises(DocumentError, match="Word") as err:
            create(text_request("Zażółć"), "pdf")
        assert "ż" in str(err.value)

    @pytest.mark.parametrize("text", ["مرحبا بالعالم", "שלום", "नमस्ते"])
    def test_scripts_that_need_shaping_are_refused(self, text) -> None:
        with pytest.raises(DocumentError, match="Word"):
            create(text_request(text), "pdf")


# ── All three ────────────────────────────────────────────────────────


def request_for(kind: str) -> dict[str, Any]:
    return BOOK if kind == "xlsx" else REPORT


CHARGES: dict[str, Any] = {
    "columns": [
        {"name": "Rate", "format": "percent"},
        {"name": "Price", "format": "currency"},
        {"name": "Hours", "format": "integer"},
        {"name": "Length", "format": "number"},
        {"name": "Rounded", "format": "percent", "decimals": 0},
    ],
    "rows": [[0.175, 0.0125, 2.5, 1.2345, 0.175], [0.07, 9, 3, 2, 0.07], [1 / 3, 1, 1, 1, 1]],
}


class TestDigits:
    """Without ``decimals`` a value keeps its digits; only a number asked for rounds."""

    @pytest.mark.parametrize("kind", ["docx", "pdf"])
    def test_printed(self, kind) -> None:
        request = {"file_name": "a", "blocks": [{"type": "table", **CHARGES}]}
        text = read_document(create(request, kind).data).text
        assert "17.5%\t$0.0125\t2.5\t1.2345\t18%" in text
        assert "7%\t$9.00\t3\t2.00\t7%" in text
        assert "33.3333333333333%" in text

    def test_in_a_workbook(self) -> None:
        import openpyxl

        rows = [*CHARGES["rows"], [{"formula": "=A2/3"}, None, None, None, None]]
        request = {"file_name": "a", "sheets": [{"name": "x", **CHARGES, "rows": rows}]}
        sheet = openpyxl.load_workbook(io.BytesIO(create(request, "xlsx").data)).active
        formats = [[c.number_format for c in r] for r in sheet.iter_rows(min_row=2)]
        assert formats[0] == ["0.0%", '"$"#,##0.0000', "#,##0.0", "#,##0.0000", "0%"]
        assert formats[1] == ["0%", '"$"#,##0.00', "#,##0", "#,##0.00", "0%"]
        # Nobody knows yet what a formula gives: two digits rather than none.
        assert formats[3][0] == "0.00%"


@pytest.mark.parametrize("kind", ["docx", "xlsx", "pdf"])
class TestEveryFormat:
    def test_the_same_request_gives_the_same_bytes(self, kind, monkeypatch) -> None:
        import time

        first = create(request_for(kind), kind).data
        real = time.time
        monkeypatch.setattr(time, "time", lambda: real() + 100_000)
        assert create(request_for(kind), kind).data == first

    @pytest.mark.parametrize(
        ("asked", "got"),
        [
            ("../../etc/passwd", "passwd"),
            ("C:\\Windows\\x.exe", "x.exe"),
            ("a\u202exslx.exe", "a-xslx.exe"),
            ("CON", "file-CON"),
            (".env", "env"),
            ("", "document"),
            ("a\x00b\nc", "ab-c"),
            ("مذكرة داخلية", "مذكرة-داخلية"),
            ("报告 2027", "报告-2027"),
            ("हिन्दी", "हिन्दी"),
            ("报" * 120, "报" * 66),
        ],
    )
    def test_the_file_name_is_only_a_name(self, kind, asked, got) -> None:
        made = create({**request_for(kind), "file_name": asked}, kind)
        assert made.file_name == f"{got}.{kind}"

    def test_control_characters_do_not_break_the_file(self, kind) -> None:
        request = (
            book(["a\x00b\x0bc\ud800\ufffe\uffffd", 1])
            if kind == "xlsx"
            else text_request("a\x00b\x0bc\ud800\ufffe\uffffd")
        )
        assert "abcd" in read_document(create(request, kind).data).text

    def test_a_wrong_request_says_where(self, kind) -> None:
        for bad in (
            {"file_name": "a"},
            {**request_for(kind), "surprise": 1},
            {"file_name": "a", "blocks": [{"type": "video"}]},
            {"file_name": "a", "sheets": [{"name": "x", "columns": [], "rows": []}]},
        ):
            with pytest.raises(DocumentError) as err:
                create(bad, kind)
            assert err.value.code == "bad_request"

    def test_a_row_longer_than_the_table(self, kind) -> None:
        columns = [{"name": "one"}]
        bad: dict[str, Any] = {"file_name": "a"}
        if kind == "xlsx":
            bad["sheets"] = [{"name": "x", "columns": columns, "rows": [[1, 2]]}]
        else:
            bad["blocks"] = [{"type": "table", "columns": columns, "rows": [[1, 2]]}]
        with pytest.raises(DocumentError, match="row 1"):
            create(bad, kind)

    def test_too_much_is_refused(self, kind, monkeypatch) -> None:
        from robothor.engine.documents import request as requests

        monkeypatch.setattr(requests, "MAX_CELLS", 3)
        with pytest.raises(DocumentError) as err:
            create(request_for(kind), kind)
        assert err.value.code == "too_large"


def test_an_unknown_format_is_refused() -> None:
    with pytest.raises(DocumentError, match="docx"):
        create(REPORT, "odt")


def test_a_formula_needs_a_spreadsheet() -> None:
    request = {
        "file_name": "a",
        "blocks": [{"type": "table", "columns": [{"name": "x"}], "rows": [[{"formula": "=1+1"}]]}],
    }
    with pytest.raises(DocumentError, match="xlsx"):
        create(request, "docx")


@pytest.mark.slow
@pytest.mark.timeout(180)
@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice is not installed")
class TestLibreOffice:
    """A full office program opens the files and sees the same content."""

    def convert(self, data: bytes, name: str, to: str, tmp_path: Any) -> bytes:
        (tmp_path / name).write_bytes(data)
        subprocess.run(
            [
                "soffice",
                f"-env:UserInstallation=file://{tmp_path}/profile",
                "--headless",
                "--convert-to",
                to,
                "--outdir",
                str(tmp_path / "out"),
                str(tmp_path / name),
            ],
            check=True,
            capture_output=True,
            timeout=150,
        )
        return next((tmp_path / "out").iterdir()).read_bytes()

    def test_word(self, tmp_path) -> None:
        text = self.convert(create(REPORT, "docx").data, "a.docx", "txt:Text", tmp_path).decode()
        for expected in ("Spring report", "Visits rose & costs fell <again>.", "$1,234.50"):
            assert expected in text
        assert re.search(r"1\. Archive", text)

    def test_excel_calculates_the_formulas(self, tmp_path) -> None:
        raw = self.convert(create(BOOK, "xlsx").data, "a.xlsx", "csv", tmp_path)
        rows = list(csv.reader(io.StringIO(raw.decode())))
        assert rows[0] == ["Item", "Amount", "Share", "Paid on"]
        assert rows[3][:3] == ["Total", "1200", "100%"]

    def test_pdf(self, tmp_path) -> None:
        raw = self.convert(create(REPORT, "pdf").data, "a.pdf", "png", tmp_path)
        assert raw.startswith(b"\x89PNG")
