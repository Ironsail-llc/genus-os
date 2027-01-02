"""Word files with real headings, lists and tables, so that they can be edited."""

from __future__ import annotations

import io
import unicodedata
from typing import Any

from robothor.engine.documents.request import (
    DocumentRequest,
    Heading,
    ListBlock,
    PageBreak,
    Paragraph,
    Table,
    column_shares,
    is_wide,
    shown,
)


def _restart_numbering(document: Any, paragraph: Any) -> Any:
    """A new list with the look of ``paragraph``'s style that starts at 1."""
    numbering = document.part.numbering_part.element
    style_num = paragraph.style.element.pPr.numPr.numId.val
    abstract = numbering.num_having_numId(style_num).abstractNumId.val
    num = numbering.add_num(abstract)
    num.add_lvlOverride(ilvl=0).add_startOverride(1)
    return num.numId


#: What the schema puts after ``w:bidi`` in a paragraph's properties.
_AFTER_BIDI = (
    "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind", "w:contextualSpacing",
    "w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection", "w:textAlignment",
    "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr",
    "w:pPrChange",
)  # fmt: skip


def _set_direction(paragraph: Any) -> None:
    """Arabic, Hebrew and the like run from the right, by their first letter."""
    from docx.oxml import OxmlElement

    strong = (unicodedata.bidirectional(c) for c in paragraph.text)
    if next((d for d in strong if d in {"L", "R", "AL"}), "L") == "L":
        return
    properties = paragraph._p.get_or_add_pPr()
    properties.insert_element_before(OxmlElement("w:bidi"), *_AFTER_BIDI)
    for run in paragraph.runs:
        run.font.rtl = True


def _add_list(document: Any, block: ListBlock) -> None:
    num_id = None
    for item in block.items:
        style = "List Number" if block.ordered else "List Bullet"
        paragraph = document.add_paragraph(item, style=style)
        if block.ordered:
            num_id = num_id or _restart_numbering(document, paragraph)
            properties = paragraph._p.get_or_add_pPr().get_or_add_numPr()
            properties.get_or_add_ilvl().val = 0
            properties.get_or_add_numId().val = num_id


def _add_table(document: Any, block: Table) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement

    rows = [[c.name for c in block.columns]]
    rows += [[shown(v, c) for v, c in zip(r, block.columns, strict=True)] for r in block.rows]
    table = document.add_table(rows=len(rows), cols=len(block.columns), style="Table Grid")
    table.autofit = False
    width = document._block_width  # between the margins
    widths = [int(width * share) for share in column_shares(rows)]
    for column, wide in zip(table.columns, widths, strict=True):
        column.width = wide
    for n, (row, texts) in enumerate(zip(table.rows, rows, strict=True)):
        for cell, text, column, wide in zip(row.cells, texts, block.columns, widths, strict=True):
            cell.width = wide
            paragraph = cell.paragraphs[0]
            paragraph.add_run(text).bold = True if n == 0 else None
            if column.numeric:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    # The heading row comes back on every page the table runs over.
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    document.add_paragraph()


def write_docx(request: DocumentRequest) -> bytes:
    import docx
    from docx.enum.section import WD_ORIENT
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph as WordParagraph

    document = docx.Document()
    properties = document.core_properties
    properties.author = properties.comments = ""
    properties.title = request.title
    if is_wide(request):
        page = document.sections[0]
        page.orientation = WD_ORIENT.LANDSCAPE
        page.page_width, page.page_height = page.page_height, page.page_width
    if request.title:
        document.add_heading(request.title, 0)
    for block in request.blocks:
        if isinstance(block, Heading):
            document.add_heading(block.text, block.level)
        elif isinstance(block, Paragraph):
            document.add_paragraph().add_run(block.text).bold = block.bold or None
        elif isinstance(block, ListBlock):
            _add_list(document, block)
        elif isinstance(block, Table):
            _add_table(document, block)
        elif isinstance(block, PageBreak):
            document.add_page_break()  # type: ignore[no-untyped-call]
    for paragraph in document.element.body.iter(qn("w:p")):
        _set_direction(WordParagraph(paragraph, document))
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()
