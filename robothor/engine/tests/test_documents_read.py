"""Reading Word, Excel, PowerPoint, CSV and PDF files without losing anything silently.

The corpus (``bench/documents``) says how faithful the text is. This file says
what happens at the edges: long files in parts, and files that are encrypted,
broken, hostile or too large.
"""

from __future__ import annotations

import io
import json
import subprocess
import time
import tracemalloc
import zipfile
import zlib
from typing import Any

import pytest

from bench.documents.corpus import CASES
from bench.documents.score import check, run_case
from robothor.engine import file_extract

BY_ID = {c.id: c for c in CASES}


def docs() -> Any:
    from robothor.engine import documents

    return documents


def built(case_id: str) -> tuple[bytes, str]:
    case = BY_ID[case_id]
    return case.build(), case.filename


def zip_bytes(parts: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)
    return out.getvalue()


# ── The score ────────────────────────────────────────────────────────


class TestCorpus:
    @pytest.mark.timeout(120)  # a reader that never ends fails one document, not the run
    @pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
    def test_every_fact_is_read_right(self, case) -> None:
        """95% is the target for documents never seen before. These have been."""
        assert run_case(case).failures == []

    def test_the_scorer_notices_missing_misplaced_and_forbidden_text(self) -> None:
        case = BY_ID["word_table"]
        good = "Costs for the year\n\nItem\tOwner\tCost\nChairs\tBob\t1200\nLamps\t\t80\n\nAll figures include tax."
        assert check(good, case.facts) == []
        assert check(good.replace("1200", "120"), case.facts)
        assert check("\n".join(reversed(good.split("\n"))), case.facts)
        assert check("The fee is 100 dollars", BY_ID["word_tracked_changes"].facts)

    def test_a_reader_that_raises_scores_nothing(self, monkeypatch) -> None:
        def broken(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("no")

        monkeypatch.setattr(docs(), "read_document", broken)
        assert run_case(CASES[0]).right == 0


# ── Long files, in parts ─────────────────────────────────────────────


class TestParts:
    @pytest.mark.parametrize(
        "case_id",
        ["word_long", "excel_many_rows", "slides_long", "csv_many_rows", "pdf_thirty_pages"],
    )
    def test_the_parts_join_into_exactly_the_whole(self, case_id) -> None:
        raw, name = built(case_id)
        whole = docs().read_document(raw, name, max_chars=10_000_000)
        assert whole.next_cursor is None
        assert whole.omitted == ""
        joined, cursor, parts = "", None, 0
        while True:
            part = docs().read_document(raw, name, cursor=cursor, max_chars=5_000)
            assert 0 < len(part.text) <= 5_000
            joined += part.text
            parts += 1
            cursor = part.next_cursor
            if cursor is None:
                break
            assert part.omitted
        assert parts > 1
        assert joined == whole.text

    def test_a_part_says_where_it_starts_ends_and_what_is_left(self) -> None:
        raw, name = built("pdf_thirty_pages")
        part = docs().read_document(raw, name, max_chars=5_000)
        assert part.starts_at == "page 1"
        assert part.ends_at.startswith("page ")
        assert part.total == "30 pages"
        assert "30" in part.omitted
        assert "cursor" in part.omitted

    def test_a_sheet_names_the_row_it_stopped_at(self) -> None:
        raw, name = built("excel_many_rows")
        part = docs().read_document(raw, name, max_chars=5_000)
        assert "Big" in part.ends_at
        assert "row " in part.ends_at
        assert part.total == "2 sheets"

    def test_the_row_it_names_is_the_row_of_the_sheet(self) -> None:
        import openpyxl

        wb = openpyxl.Workbook()
        for n in range(1, 401):
            wb.active.append([f"line-{n}"])
        out = io.BytesIO()
        wb.save(out)
        part = docs().read_document(out.getvalue(), "a.xlsx", max_chars=1_000)
        last = part.text.rstrip().split("\n")[-1]
        assert part.ends_at.endswith(" row " + last.removeprefix("line-"))

    def test_one_paragraph_longer_than_a_part_is_split_not_cut(self) -> None:
        import docx

        d = docx.Document()
        text = " ".join(f"word{i}" for i in range(3_000))
        d.add_paragraph(text)
        out = io.BytesIO()
        d.save(out)
        first = docs().read_document(out.getvalue(), "a.docx", max_chars=1_000)
        assert first.next_cursor
        joined, cursor = first.text, first.next_cursor
        while cursor:
            part = docs().read_document(out.getvalue(), "a.docx", cursor=cursor, max_chars=1_000)
            joined, cursor = joined + part.text, part.next_cursor
        assert joined == text

    def test_a_cursor_from_another_file_is_refused(self) -> None:
        raw, name = built("csv_many_rows")
        cursor = docs().read_document(raw, name, max_chars=500).next_cursor
        other, other_name = built("word_long")
        with pytest.raises(docs().DocumentError, match="another file"):
            docs().read_document(other, other_name, cursor=cursor)

    @pytest.mark.parametrize("cursor", ["", "x", "1:2", "a:b:c:d", "00000000:9999:0:0"])
    def test_a_made_up_cursor_is_refused(self, cursor) -> None:
        raw, name = built("csv_plain")
        with pytest.raises(docs().DocumentError, match="cursor"):
            docs().read_document(raw, name, cursor=cursor)

    def test_later_pdf_pages_do_not_read_the_earlier_ones(self, monkeypatch) -> None:
        import pypdf

        raw, name = built("pdf_thirty_pages")
        cursor = docs().read_document(raw, name, max_chars=20_000).next_cursor
        seen: list[int] = []
        real = pypdf.PageObject.extract_text

        def counting(self: Any, *a: Any, **k: Any) -> str:
            seen.append(self.page_number)
            return real(self, *a, **k)

        monkeypatch.setattr(pypdf.PageObject, "extract_text", counting)
        docs().read_document(raw, name, cursor=cursor, max_chars=2_000)
        assert min(seen) > 10


# ── Files that cannot or must not be read ────────────────────────────


def encrypted_pdf() -> bytes:
    import pypdf

    writer = pypdf.PdfWriter(clone_from=io.BytesIO(BY_ID["pdf_two_pages"].build()))
    writer.encrypt("secret", algorithm="AES-256")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 504


class TestTextThatBeginsLikeAnotherFormat:
    """Two letters are no signature: BMI and PK are headings too."""

    @pytest.mark.parametrize("raw", [b"BMI,Weight\n22,70\n", b"PK,Name\n1,A\n"])
    def test_a_csv_is_a_csv(self, raw) -> None:
        first, second = raw.decode().split()
        part = docs().read_document(raw, "a.csv")
        assert part.text.splitlines()[-2:] == [x.replace(",", "\t") for x in (first, second)]

    @pytest.mark.parametrize("raw", [b"BMI is a number.", b"PK stands for primary key.", b"BM"])
    def test_a_note_is_not_damaged(self, raw) -> None:
        from robothor.assistant.reading import read_part

        assert read_part(raw, "a.txt").text == raw.decode()

    def test_a_bitmap_and_an_empty_zip_are_still_known(self) -> None:
        from PIL import Image

        from robothor.engine.documents.package import detect_format

        out = io.BytesIO()
        Image.new("RGB", (4, 4)).save(out, "BMP")
        assert detect_format(out.getvalue(), "a") == "image"
        with pytest.raises(docs().DocumentError, match="zip archive"):
            detect_format(zip_bytes({}), "a.docx")


class TestRefusals:
    def code(self, raw: bytes, name: str, **kw: Any) -> str:
        with pytest.raises(docs().DocumentError) as err:
            docs().read_document(raw, name, **kw)
        assert str(err.value)
        # The callers of file_extract already handle this type.
        assert isinstance(err.value, file_extract.ExtractionError)
        return str(err.value.code)

    def test_encrypted_pdf(self) -> None:
        assert self.code(encrypted_pdf(), "a.pdf") == "encrypted"

    def test_encrypted_office_file(self) -> None:
        raw = _OLE + "EncryptedPackage".encode("utf-16-le") + b"\x00" * 100
        assert self.code(raw, "a.xlsx") == "encrypted"

    def test_old_binary_office_file_says_what_to_do(self) -> None:
        with pytest.raises(docs().DocumentError, match="docx") as err:
            docs().read_document(_OLE, "old.doc")
        assert err.value.code == "unsupported"

    @pytest.mark.parametrize(
        ("case_id", "name"),
        [("word_long", "a.docx"), ("excel_many_rows", "a.xlsx"), ("slides_long", "a.pptx")],
    )
    def test_half_an_office_file(self, case_id, name) -> None:
        raw, _ = built(case_id)
        assert self.code(raw[: len(raw) // 2], name) == "corrupt"

    def test_a_pdf_that_is_not_one(self) -> None:
        assert self.code(b"%PDF-1.7\nnothing here", "a.pdf") == "corrupt"

    def test_damaged_xml_inside_a_good_package(self) -> None:
        raw, _ = built("word_table")
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        parts["word/document.xml"] = parts["word/document.xml"][:-40]
        assert self.code(zip_bytes(parts), "a.docx") == "corrupt"

    @pytest.mark.parametrize("raw", [b"", b"   "])
    def test_empty_file(self, raw) -> None:
        assert self.code(raw, "a.docx") == "empty"

    def test_macro_file_is_refused_unless_asked_for(self) -> None:
        raw, name = built("word_macro_enabled")
        assert self.code(raw, name) == "macros"
        # Renaming it does not hide the macros.
        assert self.code(raw, "harmless.docx") == "macros"
        part = docs().read_document(raw, name, allow_macros=True)
        assert "Price list" in part.text
        assert any("macro" in n for n in part.notes)

    def test_zip_bomb_is_refused_before_it_is_unpacked(self) -> None:
        raw, _ = built("word_table")
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            for n, data in parts.items():
                if n != "word/document.xml":
                    z.writestr(n, data)
            with z.open("word/document.xml", "w", force_zip64=True) as big:
                block = b" " * (1 << 20)
                for _ in range(300):
                    big.write(block)
        bomb = out.getvalue()
        tracemalloc.start()
        started = time.monotonic()
        assert self.code(bomb, "a.docx") == "too_large"
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert peak < 20_000_000
        assert time.monotonic() - started < 5

    def test_too_many_parts(self) -> None:
        parts = {f"junk/{i}": b"" for i in range(20_001)}
        parts["[Content_Types].xml"] = b"<Types/>"
        assert self.code(zip_bytes(parts), "a.docx") == "too_large"

    def test_pdf_stream_bomb_is_bounded(self) -> None:
        packer = zlib.compressobj(9)
        block = b"\x00" * (1 << 20)
        stream = b"".join(packer.compress(block) for _ in range(300)) + packer.flush()
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 "
            b"/BaseFont /Helvetica >> >> >> >>",
            b"<< /Filter /FlateDecode /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        ]
        out, offsets = io.BytesIO(), []
        out.write(b"%PDF-1.4\n")
        for i, body in enumerate(objects, start=1):
            offsets.append(out.tell())
            out.write(b"%d 0 obj\n%s\nendobj\n" % (i, body))
        xref = out.tell()
        out.write(b"xref\n0 5\n0000000000 65535 f \n")
        out.writelines(b"%010d 00000 n \n" % o for o in offsets)
        out.write(b"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref)
        tracemalloc.start()
        assert self.code(out.getvalue(), "a.pdf") in {"too_large", "corrupt"}
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert peak < 250_000_000

    def test_file_over_the_size_limit(self, monkeypatch) -> None:
        from robothor.engine.documents import package

        monkeypatch.setattr(package, "MAX_FILE_BYTES", 1_000)
        raw, name = built("word_table")
        assert self.code(raw, name) == "too_large"

    def test_xml_with_its_own_entities_is_refused(self) -> None:
        raw, _ = built("word_table")
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        parts["word/document.xml"] = (
            b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a SYSTEM "file:///etc/hosts">]>'
            b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            b"<w:body><w:p><w:r><w:t>&a;</w:t></w:r></w:p></w:body></w:document>"
        )
        assert self.code(zip_bytes(parts), "a.docx") == "corrupt"

    def test_unknown_format(self) -> None:
        assert self.code(b"\x7fELF\x00\x00\x00\x00", "a.bin") == "unsupported"

    def test_huge_picture_is_refused_before_it_is_decoded(self) -> None:
        import struct

        ihdr = struct.pack(">IIBBBBB", 60_000, 60_000, 8, 2, 0, 0, 0)
        png = b"\x89PNG\r\n\x1a\n"
        for tag, data in ((b"IHDR", ihdr), (b"IDAT", zlib.compress(b"\x00")), (b"IEND", b"")):
            body = tag + data
            png += struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))
        assert self.code(png, "a.png") == "too_large"

    def test_work_stops_at_the_deadline(self) -> None:
        raw, name = built("excel_many_rows")
        assert self.code(raw, name, max_chars=10_000_000, max_seconds=0.0) == "timeout"

    def test_pictures_shared_by_every_form_of_a_pdf_are_counted_once(self) -> None:
        """Forms that share one resource list point at each other without end."""
        import pypdf
        from pypdf.generic import (
            DecodedStreamObject,
            DictionaryObject,
            NameObject,
            NumberObject,
        )

        writer = pypdf.PdfWriter(clone_from=io.BytesIO(built("pdf_two_pages")[0]))
        objects = DictionaryObject()
        shared = writer._add_object(DictionaryObject({NameObject("/XObject"): objects}))
        for i in range(60):
            form = DecodedStreamObject()
            form.set_data(b"q Q")
            form[NameObject("/Subtype")] = NameObject("/Form")
            form[NameObject("/Resources")] = shared
            objects[NameObject(f"/X{i}")] = writer._add_object(form)
        picture = DecodedStreamObject()
        picture.set_data(b"")
        picture[NameObject("/Subtype")] = NameObject("/Image")
        picture[NameObject("/Width")] = picture[NameObject("/Height")] = NumberObject(100)
        objects[NameObject("/Im")] = writer._add_object(picture)
        from robothor.engine.documents.pdf import picture_pixels

        reads = 0

        class Counting(DictionaryObject):
            def values(self) -> Any:
                nonlocal reads
                reads += 1
                assert reads < 5, "the same resources were walked again"
                return super().values()

        shared.get_object()[NameObject("/XObject")] = Counting(objects)
        assert picture_pixels(shared) == 10_000


class TestWhatItIs:
    def test_the_content_decides_not_the_name(self) -> None:
        raw, _ = built("word_table")
        assert docs().read_document(raw, "wrong.pdf").format == "docx"
        pdf, _ = built("pdf_two_pages")
        assert docs().read_document(pdf, "no-extension").format == "pdf"

    def test_what_was_not_read_is_said(self) -> None:
        raw, name = built("slides_picture_description")
        part = docs().read_document(raw, name)
        assert any("1 picture" in n for n in part.notes)

    def test_a_guessed_encoding_is_said(self) -> None:
        raw = "Name,Town\nJürgen,Köln\n"
        guessed = docs().read_document(raw.encode("cp1252"), "a.csv")
        assert "Jürgen\tKöln" in guessed.text
        assert any("Windows" in n or "1252" in n for n in guessed.notes)
        assert docs().read_document(raw.encode(), "a.csv").notes == []

    def test_a_hidden_sheet_is_marked_in_its_heading(self) -> None:
        raw, name = built("excel_hidden_sheet")
        headings = [t for t in docs().read_document(raw, name).text.split("\n") if "Sheet:" in t]
        assert [("Rates" in t, "(hidden)" in t) for t in headings].count((True, True)) == 1
        assert sum("(hidden)" in t for t in headings) == 1

    def test_an_empty_document_says_so(self) -> None:
        import docx

        out = io.BytesIO()
        docx.Document().save(out)
        part = docs().read_document(out.getvalue(), "blank.docx")
        assert part.text == ""
        assert any("no text" in n for n in part.notes)


class TestIsolated:
    """The same answers from a child process that can be stopped."""

    def test_same_result(self) -> None:
        raw, name = built("word_table")
        alone = docs().read_document_isolated(raw, name)
        assert alone == docs().read_document(raw, name)

    def test_same_error(self) -> None:
        with pytest.raises(docs().DocumentError) as err:
            docs().read_document_isolated(encrypted_pdf(), "a.pdf")
        assert err.value.code == "encrypted"

    def test_it_is_stopped_at_the_time_limit(self) -> None:
        raw, name = built("word_table")
        with pytest.raises(docs().DocumentError) as err:
            docs().read_document_isolated(raw, name, max_seconds=0.01)
        assert err.value.code == "timeout"

    def test_it_goes_on_from_a_cursor(self) -> None:
        raw, name = built("csv_many_rows")
        first = docs().read_document_isolated(raw, name, max_chars=500)
        again = {"cursor": first.next_cursor, "max_chars": 500}
        second = docs().read_document_isolated(raw, name, **again)
        assert second == docs().read_document(raw, name, **again)
        assert second.text != first.text

    def test_the_child_is_killed_not_trusted_to_stop(self, monkeypatch) -> None:
        """A parser that is stuck inside one page never looks at the clock."""
        from robothor.engine.documents import isolated

        seen: dict[str, Any] = {}

        def run(*args: Any, **kwargs: Any) -> Any:
            seen.update(kwargs)
            raise subprocess.TimeoutExpired("reader", kwargs.get("timeout", 0))

        monkeypatch.setenv("EXAMPLE_API_KEY", "secret")
        monkeypatch.setattr(isolated.subprocess, "run", run)
        with pytest.raises(docs().DocumentError, match="was stopped"):
            docs().read_document_isolated(b"a,b", "a.csv", max_seconds=7)
        assert seen["timeout"] == 7
        assert seen["env"] == isolated.child_env()

    def test_the_child_limits_its_memory_before_it_reads(self, monkeypatch) -> None:
        import resource

        from robothor.engine.documents import isolated

        done: list[Any] = []
        monkeypatch.setattr(isolated.sys, "platform", "linux")
        monkeypatch.setattr(resource, "setrlimit", lambda _, limit: done.append(limit))
        monkeypatch.setattr(
            isolated, "read_document", lambda *_, **__: done.append("read") or 1 / 0
        )
        request = json.dumps({"name": "a.csv"}).encode() + b"\na,b"
        monkeypatch.setattr(isolated.sys, "stdin", io.TextIOWrapper(io.BytesIO(request)))
        with pytest.raises(ZeroDivisionError):
            isolated.main()
        assert done == [(isolated.MAX_MEMORY_BYTES, isolated.MAX_MEMORY_BYTES), "read"]

    def test_it_gets_none_of_the_engines_secrets(self, monkeypatch) -> None:
        from robothor.engine.documents import isolated

        monkeypatch.setenv("EXAMPLE_API_KEY", "secret")
        assert "EXAMPLE_API_KEY" not in isolated.child_env()


def test_a_page_in_arabic_letters_says_that_columns_may_be_lost() -> None:
    from robothor.engine.documents import pdf

    class Page:
        text = "\u062a\u0627\u0631\u064a\u062e 14\nDate 14"

        def extract_text(self) -> str:
            return self.text

    assert "right to left; columns may be lost" in pdf._page_text(Page())
    Page.text = "Date\n14"
    assert pdf._page_text(Page()) == Page.text


def test_an_answer_that_no_option_shows_is_still_said() -> None:
    from pypdf.generic import DictionaryObject, NameObject, TextStringObject

    from robothor.engine.documents import pdf

    def name(text: str) -> Any:
        return NameObject(f"/{text}")

    group = {name("T"): TextStringObject("status"), name("TU"): TextStringObject("Marital status")}
    parent = DictionaryObject({**group, name("V"): name("Married")})
    option = DictionaryObject(
        {name("Subtype"): name("Widget"), name("AS"): name("Off"), name("Parent"): parent}
    )
    lines = list(pdf._annotation(option, set(), dict))
    assert lines == ["Marital status (status): Married", "☐ status: Off"]


def test_a_number_between_two_columns_is_in_neither() -> None:
    from robothor.engine.documents.pdf import _nearest

    columns = [(0.0, 50.0), (100.0, 150.0)]
    assert _nearest((60, 90), "12.50", columns) is None
    assert _nearest((110, 140), "12.50", columns) == 1
    assert _nearest((60, 90), "see below", columns) is not None


@pytest.mark.parametrize("kind", ["statements", "forms"])
def test_nothing_is_wrong_in_generated_files(generated, kind) -> None:
    """No amount under another heading, no tick given to another option, no answer lost."""
    counts, wrong = generated[kind]
    assert wrong == []
    # Giving up on tabs or labels altogether would be no answer either.
    enough = {"statements": ("right", "plain", 3), "forms": ("with label", "no label", 1)}[kind]
    good, bare, times = enough
    assert counts[good] > times * counts[bare]


@pytest.fixture(scope="module")
def generated() -> Any:
    from bench.documents.generated import run

    return run(
        [*range(40), 508, 1788, 2796, 3728, 100492, 400085]
    )  # six that were hard to get right


class TestOneBadPart:
    """Whatever a part raises, the rest of the file is read and the part is named."""

    @staticmethod
    def spoil(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, word: str) -> None:
        """Make ``owner.name`` raise when what it is given holds ``word``."""
        real = getattr(owner, name)

        def broken(*args: Any, **kwargs: Any) -> Any:
            element = getattr(args[-1], "_element", args[-1])
            if word in "".join(element.itertext()):
                raise KeyError("rId9")
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, broken)

    def test_a_form_field_keeps_its_value_when_the_page_has_no_layout(self, monkeypatch) -> None:
        from robothor.engine.documents import pdf

        monkeypatch.setattr(pdf, "_lines", lambda shown: 1 / 0)
        text = docs().read_document(BY_ID["pdf_form_fields_by_their_labels"].build()).text
        assert "Text1: Alice Example" in text

    @pytest.mark.parametrize(
        ("name", "word"),
        [
            ("_paragraph", "Body two"),
            ("_rows", "In a table"),
            ("_cell_text", "A note"),
            ("_cell_text", "A remark"),
            ("_paragraph", "On top"),
        ],
    )
    def test_word(self, monkeypatch, name, word) -> None:
        import docx

        from robothor.engine.documents.word import _Reader

        d = docx.Document()
        d.sections[0].header.paragraphs[0].text = "On top"
        for text in ("Body one", "Body two", "Body three"):
            body = d.add_paragraph(text)
        d.add_table(1, 1).cell(0, 0).text = "In a table"
        d.add_comment(body.runs, text="A remark", author="Bob")
        d.add_comment(body.runs, text="A note", author="Alice")
        out = io.BytesIO()
        d.save(out)
        whole = docs().read_document(out.getvalue(), "a.docx").text
        words = ["On top", "Body one", "Body two", "Body three", "In a table", "A remark", "A note"]
        assert all(w in whole for w in words)
        self.spoil(monkeypatch, _Reader, name, word)
        text = docs().read_document(out.getvalue(), "a.docx").text
        assert [w for w in words if w not in text] == [word]
        assert text.count("[Not read: ") == 1

    @pytest.mark.parametrize("word", ["The title", "A point", "Say hello"])
    def test_slides(self, monkeypatch, word) -> None:
        import pptx

        from robothor.engine.documents import powerpoint

        deck = pptx.Presentation()
        for _ in range(2):
            slide = deck.slides.add_slide(deck.slide_layouts[1])
            slide.shapes.title.text = "Another"
        slide = deck.slides[0]
        slide.shapes.title.text = "The title"
        slide.placeholders[1].text = "A point"
        slide.notes_slide.notes_text_frame.text = "Say hello"
        out = io.BytesIO()
        deck.save(out)
        self.spoil(monkeypatch, powerpoint, "_line", word)
        text = docs().read_document(out.getvalue(), "a.pptx").text
        words = ["The title", "A point", "Say hello", "[Slide 2]", "Another"]
        assert [w for w in words if w not in text] == [word]
        assert text.count("[Not read: ") == 1

    def test_a_sheet(self, monkeypatch) -> None:
        import openpyxl

        wb = openpyxl.Workbook()
        wb.active.append(["First"])
        wb.active.append(["Lost"])
        wb.create_sheet("Two").append(["Second"])
        out, cut = io.BytesIO(), io.BytesIO()
        wb.save(out)
        with zipfile.ZipFile(out) as src, zipfile.ZipFile(cut, "w") as dst:
            for name in src.namelist():
                data = src.read(name)
                if name.endswith("sheet1.xml"):
                    data = data[: data.index(b'<row r="2"')] + b"<row <"
                dst.writestr(name, data)
        text = docs().read_document(cut.getvalue(), "a.xlsx").text
        assert "First" in text
        assert "[Not read: the rest of the sheet]" in text
        assert "Second" in text

    def test_a_remark_on_a_pdf_page(self) -> None:
        import pypdf
        from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject

        def remark(text: str, **more: Any) -> DictionaryObject:
            fields = {"Subtype": NameObject("/FreeText"), "Contents": TextStringObject(text)}
            return DictionaryObject({NameObject(f"/{k}"): v for k, v in (fields | more).items()})

        bad = remark("x", Subtype=NameObject("/Widget"), T=TextStringObject("t"))
        bad[NameObject("/Parent")] = TextStringObject("not a field")
        writer = pypdf.PdfWriter(clone_from=io.BytesIO(built("pdf_two_pages")[0]))
        writer.pages[0][NameObject("/Annots")] = ArrayObject([remark("One"), bad, remark("Three")])
        out = io.BytesIO()
        writer.write(out)
        text = docs().read_document(out.getvalue(), "a.pdf").text
        assert all(w in text for w in ("Annual report", "[Comment] One", "[Comment] Three"))
        assert text.count("[Not read: ") == 1


# ── read_file and the channels get the same text ─────────────────────


class TestSharedExtractor:
    def test_headings_lists_and_formulas_reach_the_old_entry_point(self) -> None:
        raw, _ = built("word_legal_numbering")
        assert "1.1. Work" in file_extract.extract_bytes(raw, "docx")
        raw, _ = built("word_headings")
        assert "## Staff" in file_extract.extract_bytes(raw, "docx")
        raw, _ = built("excel_formula_never_calculated")
        assert "=SUM(B1:B2)" in file_extract.extract_bytes(raw, "xlsx")
        raw, _ = built("slides_chart")
        assert "Jan\t10\t7" in file_extract.extract_bytes(raw, "pptx")

    def test_a_scanned_page_among_typed_ones_is_mentioned(self) -> None:
        raw, _ = built("scan_between_typed_pages")
        text = file_extract.extract_bytes(raw, "pdf")
        assert "[Page 2" in text
        assert "scanned" in text

    def test_a_damaged_page_is_named_not_skipped(self, monkeypatch) -> None:
        from robothor.engine.documents import pdf

        real = pdf._page_block

        def broken(page: Any, number: int) -> Any:
            if number == 2:
                raise ValueError("bad stream")
            return real(page, number)

        monkeypatch.setattr(pdf, "_page_block", broken)
        raw, _ = built("pdf_two_pages")
        text = file_extract.extract_bytes(raw, "pdf")
        assert "Annual report" in text
        assert "[Page 2]\n(this page is damaged and could not be read: ValueError)" in text
        part = docs().read_document(raw, "a.pdf")
        assert "(this page is damaged and could not be read: ValueError)" in part.text

    def test_a_page_without_text_is_said_to_have_none(self) -> None:
        """A page whose content cannot be unpacked comes back empty, not as an error."""
        import pypdf
        from pypdf.generic import NameObject, StreamObject

        writer = pypdf.PdfWriter(clone_from=io.BytesIO(built("pdf_two_pages")[0]))
        spoilt = StreamObject()
        spoilt._data = b"\x00" * 200
        spoilt[NameObject("/Filter")] = NameObject("/FlateDecode")
        writer.pages[1][NameObject("/Contents")] = writer._add_object(spoilt)
        out = io.BytesIO()
        writer.write(out)
        text = file_extract.extract_bytes(out.getvalue(), "pdf")
        assert "Annual report" in text
        assert text.endswith("[Page 2]\n(no text on this page)")

    def test_the_typed_words_over_a_scan_are_kept(self) -> None:
        raw, _ = built("scan_with_typed_stamp")
        text = file_extract.extract_bytes(raw, "pdf")
        assert "Received 3 May" in text
        assert "scanned" in text

    @pytest.mark.timeout(60)
    def test_a_pile_of_dots_does_not_hold_up_the_reader(self) -> None:
        from reportlab.pdfgen.canvas import Canvas

        out = io.BytesIO()
        canvas = Canvas(out)
        for i in range(20_000):
            canvas.drawString(72 + i * 0.0001, 700 - i % 7, ".")
        canvas.save()
        started = time.monotonic()
        file_extract.extract_bytes(out.getvalue(), "pdf", max_chars=1000)
        assert time.monotonic() - started < 30

    @pytest.mark.parametrize("words", ["ab ", "a", "a 1.2 ", "12 ", "1.1,", "a  b "])
    def test_a_very_long_line_does_not_hold_up_the_reader(self, words: str) -> None:
        from reportlab.pdfgen.canvas import Canvas

        def page(long: str) -> bytes:
            out = io.BytesIO()
            canvas = Canvas(out)
            for y, left, right in (700, "Order", "Cost"), (680, long, ""), (660, "1", "2.00"):
                canvas.drawString(50, y, left)
                canvas.drawString(300, y, right)
            canvas.save()
            return out.getvalue()

        raw = page(words * (60_000 // len(words)))
        file_extract.extract_bytes(page(words), "pdf")  # loading the libraries is not timed
        started = time.monotonic()
        file_extract.extract_bytes(raw, "pdf", max_chars=1000)
        assert time.monotonic() - started < 5

    def test_a_password_is_asked_for_not_called_damage(self) -> None:
        raw = _OLE + "EncryptedPackage".encode("utf-16-le") + b"\x00" * 100
        for kind in ("docx", "xlsx", "pptx"):
            with pytest.raises(file_extract.ExtractionError, match="password-protected"):
                file_extract.extract_bytes(raw, kind)
        with pytest.raises(file_extract.ExtractionError, match="old binary Office"):
            file_extract.extract_bytes(_OLE, "docx")

    def test_a_cut_sheet_says_so(self, monkeypatch) -> None:
        monkeypatch.setattr(file_extract, "XLSX_MAX_ROWS_PER_SHEET", 5)
        text = file_extract.extract_bytes(built("excel_many_rows")[0], "xlsx")
        assert "[... rows after 5 truncated]" in text

    def test_a_package_is_checked_before_it_is_opened(self) -> None:
        parts = {f"junk/{i}": b"" for i in range(20_001)}
        parts["[Content_Types].xml"] = b"<Types/>"
        for kind in ("docx", "xlsx", "pptx"):
            with pytest.raises(docs().DocumentError) as err:
                file_extract.extract_bytes(zip_bytes(parts), kind)
            assert err.value.code == "too_large"

    def test_what_was_not_read_is_said_at_the_end(self) -> None:
        raw, _ = built("slides_picture_description")
        text = file_extract.extract_bytes(raw, "pptx")
        assert text.endswith("\n\n[Note: 1 picture not read]")
        assert "[Note:" not in file_extract.extract_bytes(built("word_table")[0], "docx")

    def test_a_note_is_not_lost_when_the_text_is_cut(self) -> None:
        raw, _ = built("slides_picture_description")
        text = file_extract.extract_bytes(raw, "pptx", max_chars=20)
        assert file_extract.STOPPED_EARLY in text
        assert "1 picture not read" in text
