"""Slide decks: titles, bullets, tables, chart numbers and speaker notes."""

from __future__ import annotations

import io
from functools import partial
from typing import TYPE_CHECKING, Any

from robothor.engine.documents.blocks import Block, Section, Source, count, one_line, table_row
from robothor.engine.documents.excel import show
from robothor.engine.documents.package import relabel_as_plain

if TYPE_CHECKING:
    from collections.abc import Iterator

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def _paragraphs(shape: Any, *, bulleted: bool) -> Iterator[str]:
    number = 0
    for paragraph in shape.text_frame.paragraphs:
        text = one_line(paragraph.text)
        if not text:
            continue
        properties = paragraph._p.pPr
        marks = {child.tag for child in properties} if properties is not None else set()
        indent = "  " * paragraph.level
        if f"{_A}buAutoNum" in marks:
            number += 1
            yield f"{indent}{number}. {text}"
        elif f"{_A}buChar" in marks or (bulleted and f"{_A}buNone" not in marks):
            yield f"{indent}- {text}"
        else:
            yield text


def _chart_rows(chart: Any) -> Iterator[str]:
    if chart.has_title and chart.chart_title.has_text_frame:
        yield one_line(chart.chart_title.text_frame.text)
    for plot in chart.plots:
        series = list(plot.series)
        yield table_row(["", *(s.name or "" for s in series)])
        categories = [str(c) for c in plot.categories]
        values = [list(s.values) for s in series]
        for i in range(max([len(categories), *map(len, values)], default=0)):
            label = categories[i] if i < len(categories) else str(i + 1)
            yield table_row([label, *(show(v[i]) if i < len(v) else "" for v in values)])


def _diagram_text(shape: Any) -> Iterator[str]:
    """SmartArt keeps its words in a part of their own."""
    ids = next((e for e in shape._element.iter() if str(e.tag).endswith("}relIds")), None)
    if ids is None:
        return
    rid = next((v for k, v in ids.attrib.items() if k.endswith("}dm")), None)
    if rid is None:
        return
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    root = etree.fromstring(shape.part.related_part(rid).blob, parser)
    for paragraph in root.iter(f"{_A}p"):
        text = one_line("".join(t.text or "" for t in paragraph.iter(f"{_A}t")))
        if text:
            yield f"- {text}"


def _shape_text(shape: Any) -> Iterator[str]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER

    if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
        for inner in shape.shapes:
            yield from _shape_text(inner)
        return
    if getattr(shape, "has_table", False):
        for row in shape.table.rows:
            text = table_row(cell.text for cell in row.cells)
            if text:
                yield text
    elif getattr(shape, "has_chart", False):
        yield from _chart_rows(shape.chart)
    elif getattr(shape, "has_text_frame", False):
        kind = shape.placeholder_format.type if shape.is_placeholder else None
        yield from _paragraphs(shape, bulleted=kind in {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT})
    else:
        yield from _diagram_text(shape)
    described = next((e for e in shape._element.iter() if str(e.tag).endswith("}cNvPr")), None)
    if shape.shape_type == MSO_SHAPE_TYPE.PICTURE and described is not None:
        description = one_line(described.get("descr") or "")
        if description:
            yield f"[Picture: {description}]"


def open_pptx(raw: bytes) -> Source:
    import pptx
    from pptx.enum.shapes import PP_PLACEHOLDER

    deck = pptx.Presentation(io.BytesIO(relabel_as_plain(raw, "pptx")))
    slides = list(deck.slides)
    furniture = {PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.DATE}

    def blocks(index: int) -> Iterator[Block]:
        slide, n = slides[index], index + 1
        where = f"slide {n}"
        hidden = " (hidden)" if slide._element.get("show") in {"0", "false"} else ""
        yield Block(f"[Slide {n}{hidden}]", sep="\n\n" if index else "", where=where)
        title = slide.shapes.title
        if title is not None and title.text_frame.text.strip():
            yield Block(f"# {one_line(title.text_frame.text)}", where=where)
        for shape in slide.shapes:
            if title is not None and shape.shape_id == title.shape_id:
                continue
            if shape.is_placeholder and shape.placeholder_format.type in furniture:
                continue
            for text in _shape_text(shape):
                yield Block(text, where=where)
        frame = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        if frame is not None and frame.text.strip():
            yield Block(f"Notes: {frame.text.strip()}", where=f"the notes of {where}")

    pictures = sum(
        1 for s in slides for e in s._element.iter(f"{_A}blip") if e.getparent() is not None
    )
    notes = [f"{count(pictures, 'picture')} not read"] if pictures else []
    if any("comments" in r.reltype for s in slides for r in s.part.rels.values()):
        notes.append("slide comments not read")
    total = count(len(slides), "slide")
    return Source([Section(partial(blocks, i)) for i in range(len(slides))], total, notes)
