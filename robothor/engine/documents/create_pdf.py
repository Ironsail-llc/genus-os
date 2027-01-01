"""PDF files laid out with reportlab: headings, lists and tables that cross pages."""

from __future__ import annotations

import io
import logging
import unicodedata
from functools import lru_cache
from itertools import zip_longest
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from robothor.engine.documents.package import DocumentError
from robothor.engine.documents.request import (
    DocumentRequest,
    Heading,
    ListBlock,
    PageBreak,
    Paragraph,
    Table,
    bad_request,
    shown,
)

logger = logging.getLogger(__name__)

#: Fonts with letters beyond Western Europe, regular and bold, where systems
#: install them. The first that has every letter of the text is embedded.
FONT_FILES: tuple[tuple[str, str], ...] = (
    (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ),
    (
        "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
    ),
    (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ),
    (
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    ),
)

#: Most columns that stay readable across a landscape page.
MAX_PDF_COLUMNS = 20
_BUILT_IN = ("Helvetica", "Helvetica-Bold")


@lru_cache(maxsize=8)
def _load_font(regular: str, bold: str) -> tuple[str, str, frozenset[int]] | None:
    """Register a font pair; its two names and the characters it can draw."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    if not Path(regular).is_file() or not Path(bold).is_file():
        return None
    name = f"doc-{Path(regular).stem.replace(' ', '')}"
    try:
        fonts = (TTFont(name, regular), TTFont(f"{name}-bold", bold))
    except Exception as exc:  # noqa: BLE001 - try the next font
        logger.warning("font %s cannot be used: %s", regular, exc)
        return None
    for font in fonts:
        pdfmetrics.registerFont(font)
    return name, f"{name}-bold", frozenset(fonts[0].face.charToGlyph)


def unicode_font(text: str) -> tuple[str, str] | None:
    """Names of an installed font pair that has every letter of ``text``."""
    needed = {ord(c) for c in text if not c.isspace()}
    for files in FONT_FILES:
        font = _load_font(*files)
        if font is not None and needed <= font[2]:
            return font[0], font[1]
    return None


def _needs_shaping(char: str) -> bool:
    """Written right to left, or with letters that join: reportlab draws those wrong."""
    return (
        unicodedata.bidirectional(char) in {"R", "AL"}
        or 0x0900 <= ord(char) <= 0x0DFF  # the scripts of India
        or 0x0E00 <= ord(char) <= 0x109F  # Thai, Lao, Tibetan, Burmese
        or 0x1780 <= ord(char) <= 0x17FF  # Khmer
    )


def _fonts_for(text: str) -> tuple[str, str]:
    unshaped = sorted({c for c in text if _needs_shaping(c)})
    if unshaped:
        raise bad_request(
            f"a PDF with this script ({''.join(unshaped[:5])}) would be drawn wrong; "
            "create a Word file instead"
        )
    missing = sorted({c for c in text if not c.isspace() and not _western(c)})
    if not missing:
        return _BUILT_IN
    font = unicode_font(text)
    if font is None:
        raise bad_request(
            f"no installed font can draw {' '.join(missing[:10])} in a PDF; create a Word file "
            "instead, or install the DejaVu fonts on the server"
        )
    return font


def _western(char: str) -> bool:
    try:
        char.encode("cp1252")
    except UnicodeEncodeError:
        return False
    return True


def _all_text(request: DocumentRequest) -> str:
    parts = [request.title]
    for block in request.blocks:
        if isinstance(block, Heading | Paragraph):
            parts.append(block.text)
        elif isinstance(block, ListBlock):
            parts += block.items
        elif isinstance(block, Table):
            parts += [c.name for c in block.columns]
            for row in block.rows:
                parts += [shown(v, c) for v, c in zip(row, block.columns, strict=True)]
    return "".join(parts)


class _Layout:
    def __init__(self, regular: str, bold: str, width: float) -> None:
        from reportlab.lib.styles import ParagraphStyle

        self._bold = bold
        self._width = width
        self._body = ParagraphStyle(
            "body", fontName=regular, fontSize=10.5, leading=14.5, spaceAfter=7
        )
        self._strong = ParagraphStyle("strong", self._body, fontName=bold)
        self._item = ParagraphStyle("item", self._body, spaceAfter=3)
        self._cell = ParagraphStyle("cell", self._body, fontSize=9, leading=11.5, spaceAfter=0)
        self._cell_right = ParagraphStyle("cell-right", self._cell, alignment=2)
        self._head = ParagraphStyle("head", self._cell, fontName=bold)
        self._head_right = ParagraphStyle("head-right", self._cell_right, fontName=bold)
        self._regular = regular

    def text(self, text: str, style: Any) -> Any:
        """A paragraph of plain text: reportlab's own markup is escaped."""
        from reportlab.platypus import Paragraph as Flowable

        return Flowable(escape(text).replace("\n", "<br/>"), style)

    def heading(self, text: str, level: int) -> Any:
        from reportlab.lib.styles import ParagraphStyle

        size = {0: 21, 1: 16, 2: 13.5, 3: 12, 4: 11}[level]
        style = ParagraphStyle(
            f"heading-{level}",
            fontName=self._bold,
            fontSize=size,
            leading=size * 1.25,
            spaceBefore=0 if level == 0 else 10,
            spaceAfter=10 if level == 0 else 5,
        )
        return self.text(text, style)

    def block(self, block: Any) -> list[Any]:
        from reportlab.platypus import ListFlowable
        from reportlab.platypus import PageBreak as Break

        if isinstance(block, Heading):
            return [self.heading(block.text, block.level)]
        if isinstance(block, Paragraph):
            return [self.text(block.text, self._strong if block.bold else self._body)]
        if isinstance(block, ListBlock):
            items = [self.text(i, self._item) for i in block.items]
            kind: dict[str, Any] = (
                {"bulletType": "1", "bulletFormat": "%s."}
                if block.ordered
                else {"bulletType": "bullet", "start": "•"}
            )
            return [
                ListFlowable(
                    items,
                    leftIndent=20,
                    bulletFontName=self._regular,
                    bulletFontSize=10.5,
                    spaceAfter=7,
                    **kind,
                )
            ]
        if isinstance(block, Table):
            return self.table(block)
        if isinstance(block, PageBreak):
            return [Break()]
        raise bad_request(f"a PDF cannot hold a {block.type}")

    def table(self, block: Table) -> list[Any]:
        from reportlab.lib import colors
        from reportlab.platypus import LongTable

        if len(block.columns) > MAX_PDF_COLUMNS:
            raise bad_request(
                f"a PDF table can have {MAX_PDF_COLUMNS} columns; create an xlsx file instead"
            )
        styles = [self._cell_right if c.numeric else self._cell for c in block.columns]
        texts = [[shown(v, c) for v, c in zip(r, block.columns, strict=True)] for r in block.rows]
        head = [c.name for c in block.columns]
        heads = [self._head_right if c.numeric else self._head for c in block.columns]
        rows = [[self.text(t, s) for t, s in zip(head, heads, strict=True)]]
        rows += [[self.text(t, s) for t, s in zip(r, styles, strict=True)] for r in texts]
        table = LongTable(
            rows,
            colWidths=self._widths([head, *texts]),
            repeatRows=1,
            splitInRow=1,
            style=[
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#9aa0a6")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eceff1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ],
        )
        # Not a Spacer: after a table that fills its page, that alone makes a new page.
        table.spaceAfter = 12
        return [table]

    def _widths(self, rows: list[list[str]]) -> list[float]:
        """Shares of the page by what the columns hold, none too thin to read."""
        longest = [max(min(len(t), 60) for t in column) + 3 for column in zip(*rows, strict=True)]
        floor = sum(longest) / len(longest) * 0.4
        shares = [max(n, floor) for n in longest]
        return [self._width * s / sum(shares) for s in shares]


def write_pdf(request: DocumentRequest) -> bytes:
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.platypus import SimpleDocTemplate
    from reportlab.platypus.doctemplate import LayoutError

    regular, bold = _fonts_for(_all_text(request))
    widest = max((len(b.columns) for b in request.blocks if isinstance(b, Table)), default=0)
    page = landscape(A4) if widest > 7 else A4
    margin = 56
    layout = _Layout(regular, bold, page[0] - 2 * margin - 12)
    story = [layout.heading(request.title, 0)] if request.title else []
    for block, under in zip_longest(request.blocks, request.blocks[1:]):
        story += layout.block(block)
        # Only a heading with something under it: reportlab waits for ever otherwise.
        if isinstance(block, Heading) and under and not isinstance(under, PageBreak):
            story[-1].keepWithNext = 1

    def number(canvas: Any, document: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.drawCentredString(page[0] / 2, 30, f"Page {document.page}")
        canvas.restoreState()

    out = io.BytesIO()
    document = SimpleDocTemplate(
        out,
        pagesize=page,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
        title=request.title,
        author="",
        invariant=1,  # no dates and no random id in the file
    )
    try:
        document.build(story, onFirstPage=number, onLaterPages=number)
    except LayoutError as exc:
        raise DocumentError("too_large", "one piece of the content does not fit on a page") from exc
    return out.getvalue()
