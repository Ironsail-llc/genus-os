"""The start of a document as a person sees it: tables are drawn, not run together."""

from __future__ import annotations

import io
from typing import Any

import pytest

from robothor.assistant import reading
from robothor.engine.documents import create_document


def made(kind: str, columns: list[str], rows: list[list[Any]]) -> bytes:
    blocks = [
        {"type": "heading", "text": "Late orders", "level": 1},
        {"type": "list", "items": ["one", "two"]},
        {"type": "table", "columns": [{"name": c} for c in columns], "rows": rows},
        {"type": "paragraph", "text": "After the table."},
    ]
    return create_document({"file_name": "x", "blocks": blocks}, kind).data


def shown(data: bytes, name: str) -> str:
    preview = reading.read_start(data, name).preview
    assert preview is not None
    assert (preview["kind"], preview["format"]) == ("text", "markdown")
    return str(preview["text"])


@pytest.mark.parametrize("kind", ["docx", "pdf"])
def test_a_table_is_a_markdown_table(kind) -> None:
    data = made(kind, ["Order", "Days late", "Note"], [["1042", "4.00", "a|b"], ["1043", "", "c"]])
    assert (
        "\n\n| Order | Days late | Note |\n| --- | --- | --- |\n"
        "| 1042 | 4.00 | a\\|b |\n| 1043 |  | c |\n\nAfter the table."
    ) in shown(data, f"a.{kind}")
    # The Assistant reads it as before.
    assert "Order\tDays late\tNote\n1042\t4.00\ta|b\n1043\t\tc" in (
        reading.read_part(data, f"a.{kind}").text
    )


@pytest.mark.parametrize(("ordered", "marks"), [(False, ("-", "-")), (True, ("1.", "2."))])
def test_a_list_above_a_table_in_a_pdf_is_not_part_of_it(ordered, marks) -> None:
    columns = [{"name": "Order"}, {"name": "Cost"}, {"name": "Note"}]
    table = {"columns": columns, "rows": [["1042", "4.00", "late"]]}
    blocks = [
        {"type": "list", "items": ["one", "two"], "ordered": ordered},
        {"type": "table", **table},
    ]
    data = create_document({"file_name": "x", "blocks": blocks}, "pdf").data
    first, second = marks
    assert (
        f"{first} one\n{second} two\n\n| Order | Cost | Note |\n"
        "| --- | --- | --- |\n| 1042 | 4.00 | late |"
    ) in shown(data, "a.pdf")


def test_a_table_of_one_row_is_a_heading_row() -> None:
    text = shown(made("docx", ["Order", "Days late"], []), "a.docx")
    assert "- two\n\n| Order | Days late |\n| --- | --- |\n\nAfter the table." in text


def test_short_rows_wide_rows_and_line_breaks_stay_in_the_table() -> None:
    import docx

    rows = [["Order", ""], ["Total", ""], ["1042", "two\nlines"], ["Sum", ""]]
    d = docx.Document()
    table = d.add_table(len(rows), 2)
    for row, texts in zip(table.rows, rows, strict=True):
        for cell, text in zip(row.cells, texts, strict=True):
            cell.text = text
    d.add_paragraph("End")
    out = io.BytesIO()
    d.save(out)
    text = shown(out.getvalue(), "a.docx")
    assert text.startswith("| Order |  |\n| --- | --- |\n| Total |  |\n| 1042 | two lines |\n")
    assert text.endswith("| Sum |  |\n\nEnd")


def test_a_plain_file_with_tabs_is_shown_as_it_is() -> None:
    preview = reading.read_start(b"a\tb\n1\t2\n", "notes.txt").preview
    assert preview is not None
    assert (preview["format"], preview["text"]) == ("text", "a\tb\n1\t2\n")
