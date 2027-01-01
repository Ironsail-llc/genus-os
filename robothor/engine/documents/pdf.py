"""PDF pages: text, tables rebuilt from their layout, filled-in form fields.

A PDF stores words at positions, not rows and columns. The plain text order is
right for prose; only a page whose words line up in columns is rebuilt as a
table, and only when that loses nothing the plain text has.
"""

from __future__ import annotations

import io
import logging
import re
from collections import Counter
from functools import partial
from typing import TYPE_CHECKING, Any

from robothor.engine.documents.blocks import Block, Section, Source, count, one_line, table_row
from robothor.engine.documents.package import DocumentError
from robothor.engine.documents.pictures import scan_block

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

#: A page with less text than this and a large picture is a scan.
_SCAN_MAX_CHARS = 100
#: Pixels that make a picture large: a page at 72 dots per inch.
_SCAN_MIN_PIXELS = 400_000
#: Words per cell above which columns are newspaper columns, not a table.
_PROSE_WORDS = 3.5

#: A bullet or clause number standing in a hanging indent.
_LABEL = re.compile(r"[-–•▪●○]|\(?(?:\d{1,3}|[a-zA-Z]|[ivxIVX]{1,5})(?:\.\d{1,3})*[.)]")
_GAP = re.compile(r"\S(?: ?\S)*")


# ── Tables ───────────────────────────────────────────────────────────


def _columns(lines: list[str]) -> list[tuple[int, int]]:
    """The spans of text left between gaps that run through every line."""
    width = max(map(len, lines))
    used = [any(i < len(text) and text[i] != " " for text in lines) for i in range(width)]
    spans: list[tuple[int, int]] = []
    start = None
    for i, on in enumerate([*used, False, False]):
        if on and start is None:
            start = i
        elif not on and start is not None and not any(used[i : i + 2]):
            spans.append((start, i))
            start = None
    return spans


def _segments(text: str) -> list[tuple[int, int]]:
    """Runs of text separated by two or more spaces."""
    return [m.span() for m in _GAP.finditer(text)]


def _rows_by_order(lines: list[str]) -> list[list[str]] | None:
    """Cells by their place in the line, for columns whose edges overlap.

    A number set to the right often starts after its heading has ended. The
    lines with the most cells say where the columns are; a shorter line puts
    each of its cells in the nearest one.
    """
    found = [_segments(text) for text in lines]
    width = max(map(len, found))
    full = [s for s in found if len(s) == width]
    if len(full) < 2:
        return None
    columns = [(min(s[k][0] for s in full), max(s[k][1] for s in full)) for k in range(width)]
    rows = []
    for text, segments in zip(lines, found, strict=True):
        cells = [""] * width
        at = -1
        for start, end in segments:
            # Most overlap wins; without any, the smallest distance.
            best = max(
                range(width),
                key=lambda k: min(end, columns[k][1]) - max(start, columns[k][0]),
            )
            if best <= at:
                return None
            cells[best], at = text[start:end], best
        rows.append(cells)
    return rows


def _as_rows(lines: list[str]) -> list[list[str]] | None:
    """Aligned lines as table cells; None when they are not a table."""
    if len(lines) < 2:
        return None
    spans = _columns(lines)
    widest = max(len(_segments(text)) for text in lines)
    by_gaps = [[text[a:b].strip() for a, b in spans] for text in lines]
    if len(spans) == widest:
        return by_gaps
    # More gaps than cells: headings and numbers set to different sides.
    return _rows_by_order(lines) or (by_gaps if len(spans) > widest else None)


def _is_prose(rows: list[list[str]]) -> bool:
    words = [len(c.split()) for row in rows for c in row if c]
    return len(rows) >= 3 and sum(words) / len(words) > _PROSE_WORDS


def tables_from_layout(plain: str, layout: str) -> str | None:
    """``layout`` with its aligned lines as tab-separated rows.

    None when there is no table, when the page is set in columns of prose, or
    when the layout lost characters that the plain text has.
    """
    missing = Counter("".join(plain.split())) - Counter("".join(layout.split()))
    if missing:
        return None
    out: list[str] = []
    group: list[str] = []
    found = False

    def close() -> bool:
        """Write the open group. False when it turns out to be prose."""
        nonlocal found
        rows = _as_rows(group) if group else None
        if rows and all(len(r) == 2 and _LABEL.fullmatch(r[0]) for r in rows):
            rows = None  # a numbered list
        if rows and _is_prose(rows):
            return False
        if rows:
            found = True
            out.extend(table_row(r) for r in rows)
        else:
            out.extend(one_line(text) for text in group)
        group.clear()
        return True

    for text in layout.split("\n"):
        if not text.strip():
            continue
        if len(_segments(text)) >= 2:
            group.append(text)
            continue
        if not close():
            return None
        out.append(one_line(text))
    return "\n".join(out) if close() and found else None


def _page_text(page: Any) -> str:
    plain = str(page.extract_text() or "")
    if plain.count("\n") < 1:
        return plain
    try:
        layout = str(
            page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False)
        )
    except Exception as exc:  # noqa: BLE001 - the plain text is already in hand
        logger.debug("no layout for this pdf page: %s", type(exc).__name__)
        return plain
    return tables_from_layout(plain, layout) or plain


# ── Forms, comments and pictures ─────────────────────────────────────


def _inherited(field: Any, key: str) -> Any:
    """A form field's value, which may be stored on a parent."""
    for _ in range(20):
        if field is None:
            return None
        if key in field:
            return field[key]
        parent = field.get("/Parent")
        field = parent.get_object() if parent is not None else None
    return None


def _annotations(page: Any) -> Iterator[str]:
    """What people typed into form fields or wrote on top of the page."""
    seen: set[str] = set()
    for reference in page.get("/Annots") or ():
        item = reference.get_object()
        if item.get("/Subtype") == "/Widget":
            name, value = _inherited(item, "/T"), _inherited(item, "/V")
            if hasattr(value, "get_object"):
                value = value.get_object()
            if not name or value is None or hasattr(value, "get_data") or str(name) in seen:
                continue
            seen.add(str(name))
            values = value if isinstance(value, list) else [value]
            shown = one_line(", ".join(str(v).removeprefix("/") for v in values))
            if shown:
                yield f"{one_line(str(name))}: {shown}"
        elif item.get("/Subtype") in {"/FreeText", "/Text"} and item.get("/Contents"):
            yield f"[Comment] {one_line(str(item['/Contents']))}"


def page_pictures(resources: Any) -> Iterator[Any]:
    """Every picture a page can draw, once, without decoding any."""
    waiting = [resources]
    seen: dict[int, Any] = {}  # forms may share one list, or point at each other
    while waiting:
        found = waiting.pop()
        found = found.get_object() if found is not None else {}
        objects = found.get("/XObject", {})
        objects = objects.get_object() if hasattr(objects, "get_object") else objects
        if id(objects) in seen:
            continue
        seen[id(objects)] = objects
        for reference in objects.values():
            item = reference.get_object()
            if id(item) in seen:
                continue
            seen[id(item)] = item
            if item.get("/Subtype") == "/Image":
                yield item
            elif item.get("/Subtype") == "/Form":
                waiting.append(item.get("/Resources"))


def picture_pixels(resources: Any) -> int:
    return sum(int(p.get("/Width", 0)) * int(p.get("/Height", 0)) for p in page_pictures(resources))


def _page_block(page: Any, number: int) -> Block:
    from pypdf.errors import LimitReachedError

    try:
        text = _page_text(page).strip()
    except LimitReachedError as exc:
        raise DocumentError("too_large", f"page {number} is too large once unpacked") from exc
    where = f"page {number}"
    pixels = 0
    if hasattr(page, "get"):
        try:
            extra = "\n".join(_annotations(page))
            pixels = picture_pixels(page.get("/Resources"))
        except LimitReachedError as exc:
            raise DocumentError("too_large", f"page {number} is too large once unpacked") from exc
        except Exception as exc:  # noqa: BLE001 - a broken annotation must not cost the page text
            logger.debug("pdf page %d extras not read: %s", number, type(exc).__name__)
            extra = ""
        text = f"{text}\n{extra}".strip() if extra else text
    if len(text) < _SCAN_MAX_CHARS and pixels >= _SCAN_MIN_PIXELS:
        return scan_block(number, text)
    if not text:
        return Block(f"[Page {number}]\n(blank page)", sep="\n\n", where=where, kind="blank")
    return Block(f"[Page {number}]\n{text}", sep="\n\n", where=where)


def open_reader(raw: bytes) -> Any:
    """A pypdf reader that may read the file, or :class:`DocumentError`."""
    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(raw))
    # An owner password only restricts printing and copying: such a file opens
    # with an empty one. Anything else needs a password nobody gave.
    if getattr(reader, "is_encrypted", False) and not reader.decrypt(""):
        raise DocumentError(
            "encrypted", "the PDF is password-protected; ask for a copy without a password"
        )
    return reader


def open_pdf(raw: bytes) -> Source:
    pages = open_reader(raw).pages
    total = len(pages)
    if not total:
        raise DocumentError("corrupt", "the PDF has no pages; it is damaged")

    def blocks(index: int) -> Iterator[Block]:
        number = index + 1
        try:
            yield _page_block(pages[index], number)
        except DocumentError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad page must not hide the others
            logger.debug("pdf page %d not read", number, exc_info=True)
            yield Block(
                f"[Page {number}]\n(this page is damaged and could not be read: "
                f"{type(exc).__name__})",
                sep="\n\n",
                where=f"page {number}",
                kind="blank",
            )

    return Source([Section(partial(blocks, i)) for i in range(total)], count(total, "page"))
