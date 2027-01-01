"""Slide decks: titles, bullets, tables, chart numbers and speaker notes."""

from __future__ import annotations

import io
import re
from functools import partial
from itertools import zip_longest
from typing import TYPE_CHECKING, Any

from robothor.engine.documents.blocks import (
    Block,
    Section,
    Source,
    count,
    merged_row,
    one_line,
    or_else,
    struck,
    table_row,
)
from robothor.engine.documents.excel import show
from robothor.engine.documents.markup import child_of, int_of, maths, number_label, tag_of
from robothor.engine.documents.package import relabel_as_plain
from robothor.engine.documents.symbols import raised

if TYPE_CHECKING:
    from collections.abc import Iterator

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
#: What the library can open; pen ink, for one, it cannot.
_SHAPES = {"sp", "grpSp", "graphicFrame", "cxnSp", "pic"}
#: Points of one chart series that are read: three times what Excel draws.
_MAX_POINTS = 100_000

#: Numbered list styles: the numbers, then what stands around them.
_NUMBERS = {
    "arabic": "decimal", "alphaLc": "lowerLetter", "alphaUc": "upperLetter",
    "romanLc": "lowerRoman", "romanUc": "upperRoman",
}  # fmt: skip
_AROUND = {"ParenBoth": "({})", "ParenR": "{})", "Period": "{}.", "Plain": "{}"}
_NUMBER_STYLE = re.compile(f"({'|'.join(_NUMBERS)})({'|'.join(_AROUND)})")


def _label(numbered: Any, n: int) -> str:
    style = _NUMBER_STYLE.fullmatch(numbered.get("type", ""))
    if style is None:
        return f"{n}."
    return _AROUND[style[2]].format(number_label(n, _NUMBERS[style[1]]))


def _line(paragraph: Any) -> str:
    """A paragraph's words, with the looks that change what they say."""
    out = []
    for child in paragraph:
        tag = tag_of(child)
        if tag == "br":
            out.append(" ")
        elif tag in {"r", "fld"}:
            text = getattr(child_of(child, "t"), "text", "") or ""
            look = child_of(child, "rPr")
            if look is not None and int_of(look.get("baseline")) > 0:
                text = raised(text)
            if look is not None and look.get("strike", "noStrike") != "noStrike":
                text = struck(text)
            out.append(text)
        elif tag == "m":
            out.append(maths(child))
    return one_line("".join(out).replace("~~~~", ""))


def _paragraphs(shape: Any, *, bulleted: bool) -> Iterator[str]:
    counters: dict[int, tuple[tuple[str | None, ...], int]] = {}
    for paragraph in shape.text_frame.paragraphs:
        text = _line(paragraph._p)
        if not text:
            continue
        level = paragraph.level
        properties = paragraph._p.pPr
        marks = {tag_of(c): c for c in properties} if properties is not None else {}
        numbered = marks.get("buAutoNum")
        # A line of its own ends the lists below it, and its own when it has no number.
        ended = [k for k in counters if k > level or (k == level and numbered is None)]
        for k in ended:
            del counters[k]
        indent = "  " * level
        if numbered is not None:
            kind = (numbered.get("type"), numbered.get("startAt"))
            before = counters.get(level)
            n = before[1] + 1 if before and before[0] == kind else int_of(kind[1], 1)
            counters[level] = kind, n
            yield f"{indent}{_label(numbered, n)} {text}"
        elif "buChar" in marks or (bulleted and "buNone" not in marks):
            yield f"{indent}- {text}"
        else:
            yield text


def _table_rows(table: Any) -> Iterator[str]:
    reaching: dict[int, tuple[int, str, int, int]] = {}  # merged cells, by first column
    for r, row in enumerate(table.rows):
        cells = []
        for c, cell in enumerate(row.cells):
            text = "" if cell.is_spanned else " ".join(_paragraphs(cell, bulleted=False))
            if cell.is_merge_origin:
                reaching[c] = c + cell.span_width, text, r, r + cell.span_height
            cells.append(text)
        merges = [(c, end, t, top < r) for c, (end, t, top, last) in reaching.items() if r < last]
        text = table_row(merged_row(cells, merges))
        if text:
            yield text


def _chart_rows(chart: Any) -> Iterator[str]:
    if chart.has_title and chart.chart_title.has_text_frame:
        yield one_line(chart.chart_title.text_frame.text)
    # From the markup: the library knows neither every kind of chart nor X values.
    for plot in chart._chartSpace.chart.plotArea:
        series = [e for e in plot if tag_of(e) == "ser"]
        if any(child_of(s, "xVal") is not None for s in series):
            for s in series:
                points = [_points(s, "xVal"), _points(s, "yVal"), _points(s, "bubbleSize")]
                columns = points if points[2] else points[:2]
                yield table_row(["X", _name(s), "Size" if points[2] else ""])
                yield from _columns(columns)
        elif series:
            yield table_row(["", *(_name(s) for s in series)])
            names = next(filter(None, (_points(s, "cat") for s in series)), [])
            values = [_points(s, "val") for s in series]
            names += [str(n + 1) for n in range(len(names), max(map(len, values)))]
            yield from _columns([names, *values])


def _points(series: Any, tag: str) -> list[str]:
    """What a chart keeps of one series: its categories or its numbers."""
    found = child_of(series, tag)
    if found is None:
        return []
    # Names in several levels: the first holds those next to the values.
    level = next((e for e in found.iter() if tag_of(e) == "lvl"), found)
    numbers = any(tag_of(e) in {"numCache", "numLit"} for e in found.iter())
    code = next((e.text or "" for e in found.iter() if tag_of(e) == "formatCode"), "General")
    points = {}
    for point in level.iter():
        if tag_of(point) == "pt" and int_of(point.get("idx")) < _MAX_POINTS:
            text = child_of(point, "v").text or ""
            points[int_of(point.get("idx"))] = _number(text, code) if numbers and text else text
    return [points.get(i, "") for i in range(max(points, default=-1) + 1)]


def _number(text: str, code: str) -> str:
    from openpyxl.styles.numbers import is_date_format
    from openpyxl.utils.datetime import from_excel

    try:
        value = float(text)
    except ValueError:
        return text  # #N/A and the like
    return show(from_excel(value) if is_date_format(code) else value, code)


def _name(series: Any) -> str:
    found = child_of(series, "tx")
    parts = found.iter() if found is not None else []
    return " ".join(e.text or "" for e in parts if tag_of(e) == "v")


def _columns(columns: list[list[str]]) -> Iterator[str]:
    return (table_row(cells) for cells in zip_longest(*columns, fillvalue=""))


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
    """The shape's words, or its name when it cannot be read."""
    named = next((e for e in shape._element.iter() if tag_of(e) == "cNvPr"), None)
    name = one_line(named.get("name") or "") if named is not None else ""
    return or_else(_read_shape(shape), f"[Not read: {name or 'a shape'}]")


def _read_shape(shape: Any) -> Iterator[str]:
    from pptx.enum.shapes import PP_PLACEHOLDER

    if shape.is_placeholder and shape.placeholder_format.type in {
        PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.DATE,
    }:  # fmt: skip
        return
    tag = tag_of(shape._element)
    if tag == "grpSp":
        for inner in shape.shapes:
            yield from _shape_text(inner)
        return
    if getattr(shape, "has_table", False):
        yield from _table_rows(shape.table)
    elif getattr(shape, "has_chart", False):
        yield from _chart_rows(shape.chart)
    elif getattr(shape, "has_text_frame", False):
        kind = shape.placeholder_format.type if shape.is_placeholder else None
        yield from _paragraphs(shape, bulleted=kind in {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT})
    else:
        yield from _diagram_text(shape)
    described = next((e for e in shape._element.iter() if tag_of(e) == "cNvPr"), None)
    if tag == "pic" and described is not None:
        description = one_line(described.get("descr") or "")
        if description:
            yield f"[Picture: {description}]"


def _prefer_new_shapes(root: Any) -> None:
    """A shape that old programs cannot draw is stored twice: keep the real one."""
    for both in [e for e in root.iter() if tag_of(e) == "AlternateContent"]:
        parent = both.getparent()
        for version in ("Choice", "Fallback"):
            found = child_of(both, version)
            shapes = [e for e in found if tag_of(e) in _SHAPES] if found is not None else []
            if shapes and parent is not None:
                for shape in shapes:
                    both.addprevious(shape)
                parent.remove(both)
                break


def _notes(slide: Any) -> str:
    """What the speaker wrote, in the place for it or in a box of its own."""
    from pptx.enum.shapes import PP_PLACEHOLDER

    page = {
        PP_PLACEHOLDER.SLIDE_IMAGE, PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.DATE,
        PP_PLACEHOLDER.HEADER, PP_PLACEHOLDER.FOOTER,
    }  # fmt: skip
    if not slide.has_notes_slide:
        return ""

    def read() -> Iterator[str]:
        for shape in slide.notes_slide.shapes:
            if shape.is_placeholder and shape.placeholder_format.type in page:
                continue
            if getattr(shape, "has_text_frame", False):
                yield from or_else(_paragraphs(shape, bulleted=False), "[Not read: a note]")

    return "\n".join(or_else(read(), "[Not read: the rest of the notes]"))


def open_pptx(raw: bytes) -> Source:
    import pptx

    deck = pptx.Presentation(io.BytesIO(relabel_as_plain(raw, "pptx")))
    slides = list(deck.slides)
    for slide in slides:
        _prefer_new_shapes(slide._element)

    def blocks(index: int) -> Iterator[Block]:
        slide, n = slides[index], index + 1
        where = f"slide {n}"
        hidden = " (hidden)" if slide._element.get("show") in {"0", "false"} else ""
        yield Block(f"[Slide {n}{hidden}]", sep="\n\n" if index else "", where=where)
        yield from or_else(
            content(slide, where), Block(f"[Not read: the rest of {where}]", where=where)
        )

    def content(slide: Any, where: str) -> Iterator[Block]:
        title = slide.shapes.title
        words = _paragraphs(title, bulleted=False) if title is not None else ()
        heading = " ".join(or_else(words, "[Not read: the title]"))
        if heading:
            yield Block(f"# {heading}", where=where)
        for shape in slide.shapes:
            # By the element: a copied shape may carry the title's id.
            if title is not None and shape._element is title._element:
                continue
            for text in _shape_text(shape):
                yield Block(text, where=where)
        notes = _notes(slide)
        if notes:
            yield Block(f"Notes: {notes}", where=f"the notes of {where}")

    pictures = sum(
        1 for s in slides for e in s._element.iter(f"{_A}blip") if e.getparent() is not None
    )
    notes = [f"{count(pictures, 'picture')} not read"] if pictures else []
    if any("comments" in r.reltype for s in slides for r in s.part.rels.values()):
        notes.append("slide comments not read")
    total = count(len(slides), "slide")
    return Source([Section(partial(blocks, i)) for i in range(len(slides))], total, notes)
