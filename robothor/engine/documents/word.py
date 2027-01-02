"""Word documents: headings, numbered clauses, tables and notes, in reading order."""

from __future__ import annotations

import io
from collections import defaultdict
from dataclasses import dataclass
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
from robothor.engine.documents.markup import (
    SKIPPED,
    child_of,
    int_of,
    is_on,
    maths,
    number_label,
    tag_of,
    value_of,
)
from robothor.engine.documents.package import relabel_as_plain
from robothor.engine.documents.symbols import glyph, is_symbol_font, raised

if TYPE_CHECKING:
    from collections.abc import Iterator

#: What Word allows in one table.
_MAX_COLUMNS = 63


@dataclass(frozen=True)
class _Level:
    start: int
    style: str
    text: str
    #: The level (from 1) whose numbers start this one again; 0 for none.
    restarts_after: int
    #: Written as 2.01 whatever the style of the levels above.
    legal: bool


class _Numbering:
    """List labels. The text of a clause never contains its own number."""

    def __init__(self, root: Any) -> None:
        abstract: dict[str | None, dict[int, _Level]] = {}
        styled: dict[str | None, str | None] = {}  # a list style and where it is defined
        points_at: dict[str | None, str | None] = {}
        self._levels: dict[str, dict[int, _Level]] = {}
        self._group: dict[str, str] = {}
        self._restart: dict[str, dict[int, int]] = {}
        self._counters: dict[str, dict[int, int]] = defaultdict(dict)
        self._started: set[str] = set()
        for element in root:
            if tag_of(element) == "abstractNum":
                number = value_of(element, "abstractNumId")
                abstract[number] = self._read_levels(element)
                styled.setdefault(value_of(child_of(element, "styleLink")), number)
                points_at[number] = value_of(child_of(element, "numStyleLink"))
        for element in root:
            if tag_of(element) != "num":
                continue
            num_id = value_of(element, "numId") or ""
            group = value_of(child_of(element, "abstractNumId"))
            if points_at.get(group):
                group = styled.get(points_at[group], group)
            levels = dict(abstract.get(group, {}))
            restart: dict[int, int] = {}
            for override in element:
                if tag_of(override) != "lvlOverride":
                    continue
                levels.update(self._read_levels(override))
                start = child_of(override, "startOverride")
                if start is not None:
                    restart[int_of(value_of(override, "ilvl"))] = int_of(value_of(start), 1)
            self._levels[num_id] = levels
            self._group[num_id] = group or num_id
            self._restart[num_id] = restart

    @staticmethod
    def _read_levels(parent: Any) -> dict[int, _Level]:
        return {
            int_of(value_of(lvl, "ilvl")): _Level(
                int_of(value_of(child_of(lvl, "start")), 1),
                value_of(child_of(lvl, "numFmt")) or "decimal",
                value_of(child_of(lvl, "lvlText")) or "",
                int_of(value_of(child_of(lvl, "lvlRestart")), 99),
                is_on(child_of(lvl, "isLgl")),
            )
            for lvl in parent
            if tag_of(lvl) == "lvl"
        }

    def label(self, num_id: str, level: int) -> str | None:
        """The next label of this list, or None when it is not a list."""
        levels = self._levels.get(num_id)
        if not levels or level not in levels:
            return None
        counters = self._counters[self._group[num_id]]
        if num_id not in self._started:
            self._started.add(num_id)
            for at, start in self._restart[num_id].items():
                counters[at] = start - 1
        counters[level] = counters.get(level, levels[level].start - 1) + 1
        for deeper in [k for k in counters if k > level]:
            if deeper not in levels or level < levels[deeper].restarts_after:
                del counters[deeper]
        spec = levels[level]
        if spec.style == "bullet":
            return "-"
        if spec.style == "none":
            return ""
        text = spec.text
        for i, other in levels.items():
            shown = counters.get(i, other.start)
            style = "decimal" if spec.legal and other.style != "decimalZero" else other.style
            text = text.replace(f"%{i + 1}", number_label(shown, style))
        return text.strip()


class _Styles:
    """What a paragraph's style says: a heading level, a list."""

    def __init__(self, root: Any) -> None:
        self._by_id = {value_of(s, "styleId"): s for s in root if tag_of(s) == "style"}
        self.default = next(
            (k for k, s in self._by_id.items() if value_of(s, "default") in {"1", "true"}
             and value_of(s, "type") == "paragraph"), None,
        )  # fmt: skip
        self._heading: dict[str | None, int] = {}

    def chain(self, style_id: str | None) -> Iterator[Any]:
        """The style and the ones it is based on."""
        seen: set[str | None] = set()
        while style_id in self._by_id and style_id not in seen:
            seen.add(style_id)
            style = self._by_id[style_id]
            yield style
            style_id = value_of(child_of(style, "basedOn"))

    def heading(self, style_id: str | None) -> int:
        if style_id not in self._heading:
            self._heading[style_id] = self._find_heading(style_id)
        return self._heading[style_id]

    def list_depth(self, style_id: str | None) -> int:
        """Word's styles List Bullet 2 to 5 are deeper levels, each a list of its own."""
        for style in self.chain(style_id):
            name = (value_of(child_of(style, "name")) or "").lower()
            if name.startswith("list ") and name[-1:].isdigit():
                return int(name[-1]) - 1
        return 0

    def _find_heading(self, style_id: str | None) -> int:
        for style in self.chain(style_id):
            name = (value_of(child_of(style, "name")) or "").lower()
            if name == "title":
                return 1
            if name.startswith("heading ") and name[8:].isdigit():
                return int(name[8:])
            outline = child_of(child_of(style, "pPr"), "outlineLvl")
            if outline is not None and int_of(value_of(outline), 9) < 9:
                return int_of(value_of(outline)) + 1
        return 0


class _Reader:
    def __init__(self, document: Any) -> None:
        self._document = document.part
        self._rels = document.part.rels
        self._styles = _Styles(document.styles.element)
        self._numbering = _Numbering(self._read_part("numbering"))
        self._boxes: list[Any] = []
        self._heading = ""
        self._in_list = False

    def _parts(self, kind: str) -> Iterator[Any]:
        """The document's parts of a kind: ``footnotes``, ``comments``, ``header``."""
        for rel in self._document.rels.values():
            if not rel.is_external and rel.reltype.endswith(f"/{kind}"):
                yield rel.target_part

    def _open(self, part: Any) -> Any:
        """The XML of a part, whose own links are followed from here on."""
        from lxml import etree

        self._rels = part.rels
        element = getattr(part, "element", None)
        if element is not None:
            return element
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        return etree.fromstring(part.blob, parser)

    def _read_part(self, kind: str) -> Any:
        return next((self._open(part) for part in self._parts(kind)), ())

    # ── Text inside a paragraph ──────────────────────────────────────

    def inline(self, element: Any) -> str:
        out: list[str] = []
        for child in element:
            tag = tag_of(child)
            if tag in SKIPPED or not tag:
                continue
            if tag == "t":
                out.append(_in_font(element, child.text or ""))
            elif tag in {"tab", "ptab"}:
                out.append("\t")
            elif tag in {"br", "cr"}:
                out.append("\n")
            elif tag == "noBreakHyphen":
                out.append("-")
            elif tag == "footnoteReference":
                out.append(f"[^{value_of(child, 'id')}]")
            elif tag == "endnoteReference":
                out.append(f"[^e{value_of(child, 'id')}]")
            elif tag == "sym":
                code = _int_hex(value_of(child, "char"))
                out.append(glyph(value_of(child, "font") or "", code) if code else "")
            elif tag == "r":
                out.append(self._run(child))
            elif tag == "fldChar":
                out.append(_form_field(child_of(child, "ffData")))
            elif tag == "oMath":
                out.append(maths(child))
            elif tag == "txbxContent":
                self._boxes.append(child)
            elif tag == "docPr":
                description = child.get("descr")
                if description:
                    out.append(f"[Picture: {one_line(description)}]")
            elif tag == "hyperlink":
                out.append(self._link(child))
            else:
                out.append(self.inline(child))
        return "".join(out).replace("~~~~", "")  # one struck text in several runs

    def _run(self, element: Any) -> str:
        """Text with the looks that change what it says."""
        text = self.inline(element)
        look = child_of(element, "rPr")
        if look is None or not text:
            return text
        if value_of(child_of(look, "vertAlign")) == "superscript":
            text = raised(text)
        if is_on(child_of(look, "strike")) or is_on(child_of(look, "dstrike")):
            text = struck(text)
        if is_on(child_of(look, "vanish")):
            text = f"[hidden text: {text}]"
        return text

    def _link(self, element: Any) -> str:
        text = self.inline(element)
        rel = self._rels.get(value_of(element, "id") or "")
        if rel is None or not rel.is_external or rel.target_ref in text:
            return text
        target = str(rel.target_ref).removeprefix("mailto:")
        return text if target in text else f"{text} ({target})"

    def _paragraph(self, element: Any) -> tuple[str, int, bool]:
        """Text, heading level (0 for none) and whether it is a list item."""
        text = self.inline(element).rstrip().lstrip("\n ")  # a tab is an empty first column
        properties = child_of(element, "pPr")
        style_id = value_of(child_of(properties, "pStyle")) or self._styles.default
        outline = child_of(properties, "outlineLvl")
        level = self._styles.heading(style_id)
        if outline is not None:
            level = int_of(value_of(outline), 9) + 1 if int_of(value_of(outline), 9) < 9 else 0
        # An empty numbered paragraph takes a number too, unless it was deleted.
        gone = not text and child_of(child_of(properties, "rPr"), "del") is not None
        label, depth = (None, 0) if gone else self._label(properties, style_id)
        if not text:
            return "", 0, False
        if level:
            shown = f"{label} {text}" if label and label != "-" else text
            return f"{'#' * min(level, 6)} {one_line(shown)}", level, False
        if label is None:
            return text, 0, False
        text = text.lstrip()
        indent = "  " * depth if label == "-" else ""
        return f"{indent}{label} {text}".rstrip() if label else text, 0, True

    def _label(self, properties: Any, style_id: str | None) -> tuple[str | None, int]:
        sources = [properties, *(child_of(s, "pPr") for s in self._styles.chain(style_id))]
        num_id = depth = None
        for source in sources:
            numbered = child_of(source, "numPr")
            if numbered is None:
                continue
            num_id = num_id if num_id is not None else value_of(child_of(numbered, "numId"))
            depth = depth if depth is not None else value_of(child_of(numbered, "ilvl"))
            if num_id is not None:
                break
        if num_id in {None, "0"}:
            return None, 0
        label = self._numbering.label(num_id or "", int_of(depth))
        return label, int_of(depth) or self._styles.list_depth(style_id)

    # ── Tables ───────────────────────────────────────────────────────

    def _rows(self, table: Any, above: dict[int, tuple[int, str]] | None = None) -> Iterator[Any]:
        """Each row's cells. ``above`` holds the cells that reach down into the next row."""
        above = {} if above is None else above
        for child in table:
            tag = tag_of(child)
            if tag in {"sdt", "sdtContent", "ins", "customXml"}:
                yield from self._rows(child, above)
            if tag != "tr" or child_of(child_of(child, "trPr"), "del") is not None:
                continue
            properties = child_of(child, "trPr")
            cells = [""] * min(int_of(value_of(child_of(properties, "gridBefore"))), _MAX_COLUMNS)
            merges = []
            for cell in self._cells(child):
                shape = child_of(cell, "tcPr")
                at = len(cells)
                end = at + min(
                    max(int_of(value_of(child_of(shape, "gridSpan")), 1), 1), _MAX_COLUMNS
                )
                merge = child_of(shape, "vMerge")
                covered = merge is not None and value_of(merge) != "restart" and at in above
                text = above[at][1] if covered else self._cell_text(cell)
                if merge is None:
                    above.pop(at, None)
                else:
                    above[at] = end, text
                if end > at + 1 or covered:
                    merges.append((at, end, text, covered))
                cells += ["" if covered else text, *[""] * (end - at - 1)]
            yield merged_row(cells, merges)

    def _cells(self, parent: Any) -> Iterator[Any]:
        for child in parent:
            if tag_of(child) == "tc":
                yield child
            elif tag_of(child) in {"sdt", "sdtContent", "customXml"}:
                yield from self._cells(child)

    def _cell_text(self, parent: Any) -> str:
        parts: list[str] = []
        for child in parent:
            tag = tag_of(child)
            if tag == "p":
                parts.append(self._paragraph(child)[0])
                while self._boxes:
                    parts.append(self._cell_text(self._boxes.pop(0)))
            elif tag == "tbl":
                rows = (" | ".join(one_line(c) for c in row) for row in self._rows(child))
                parts.append("; ".join(rows))
            elif tag in {"sdt", "sdtContent", "customXml", "ins"}:
                parts.append(self._cell_text(child))
        return one_line(" ".join(parts))

    # ── The document ─────────────────────────────────────────────────

    def _where(self) -> str:
        return f"under the heading '{self._heading}'" if self._heading else "the start"

    def _flow(self, parent: Any) -> Iterator[Block]:
        for child in parent:
            what = "a table" if tag_of(child) == "tbl" else "a paragraph"
            yield from or_else(self._piece(child), self._lost(what))

    def _lost(self, what: str) -> Block:
        return Block(f"[Not read: {what}]", sep="\n\n", where=self._where())

    def _piece(self, child: Any) -> Iterator[Block]:
        tag = tag_of(child)
        in_list, self._in_list = self._in_list, False
        if tag == "p":
            text, level, self._in_list = self._paragraph(child)
            if text:
                if level:
                    self._heading = text.lstrip("# ")
                sep = "\n" if self._in_list and in_list else "\n\n"
                yield Block(text, sep=sep, where=self._where())
            else:
                self._in_list = in_list
            boxes, self._boxes = self._boxes, []
            for box in boxes:
                yield from self._flow(box)
        elif tag == "tbl":
            sep = "\n\n"
            for cells in self._rows(child):
                text = table_row(cells)
                if text:
                    yield Block(text, sep=sep, where=self._where())
                    sep = "\n"
        elif tag in {"sdt", "sdtContent", "customXml", "ins", "moveTo"}:
            yield from self._flow(child)
        else:
            self._in_list = in_list

    def _edges(self, kind: str) -> Iterator[Block]:
        """Each different page header or footer once."""
        seen: set[str] = set()
        for part in self._parts(kind):
            read = (b.text for p in (part,) for b in self._flow(self._open(p)))
            text = one_line(" ".join(or_else(read, "[Not read: this part]")))
            if text and text not in seen:
                seen.add(text)
                yield Block(f"[Page {kind}] {text}", sep="\n\n", where=f"the page {kind}")

    def _notes(self, kind: str, mark: str) -> Iterator[Block]:
        for note in self._read_part(kind):
            if value_of(note, "type") not in {
                "separator", "continuationSeparator", "continuationNotice",
            }:  # fmt: skip
                yield from self._note(note, f"[^{mark}{value_of(note, 'id')}]:", "the notes")

    def _comments(self) -> Iterator[Block]:
        for comment in self._read_part("comments"):
            author = value_of(comment, "author") or "someone"
            yield from self._note(comment, f"[Comment by {author}]", "the comments")

    def _note(self, element: Any, label: str, where: str) -> Iterator[Block]:
        text = "".join(or_else((self._cell_text(e) for e in [element]), "[Not read: this text]"))
        if text:
            yield Block(f"{label} {text}", sep="\n\n", where=where)

    def blocks(self) -> Iterator[Block]:
        yield from self._edges("header")
        yield from self._flow(self._open(self._document).body)
        yield from or_else(self._notes("footnotes", ""), self._lost("the footnotes"))
        yield from or_else(self._notes("endnotes", "e"), self._lost("the endnotes"))
        yield from or_else(self._comments(), self._lost("the comments"))
        yield from self._edges("footer")


def _form_field(data: Any) -> str:
    """A tick box or a choice of the older kind, which is not in the text."""
    box, choice = child_of(data, "checkBox"), child_of(data, "ddList")
    if box is not None:
        state = child_of(box, "checked")
        return "☒" if is_on(state if state is not None else child_of(box, "default")) else "☐"
    if choice is not None:
        entries = [value_of(e) or "" for e in choice if tag_of(e) == "listEntry"]
        picked = child_of(choice, "result")
        at = int_of(value_of(picked if picked is not None else child_of(choice, "default")))
        return entries[at] if 0 <= at < len(entries) else ""
    return ""


def _in_font(run: Any, text: str) -> str:
    """Letters of a symbol font as the signs they draw."""
    font = value_of(child_of(child_of(run, "rPr"), "rFonts"), "ascii") or ""
    if is_symbol_font(font) or any("\uf000" <= c <= "\uf0ff" for c in text):
        return "".join(c if c.isspace() else glyph(font, ord(c)) for c in text)
    return text


def _int_hex(text: str | None) -> int:
    try:
        return int(text or "", 16)
    except ValueError:
        return 0


def open_docx(raw: bytes) -> Source:
    import docx

    document = docx.Document(io.BytesIO(relabel_as_plain(raw, "docx")))
    notes = []
    body = document.element.body
    pictures = sum(1 for e in body.iter() if tag_of(e) in {"blip", "imagedata"})
    if pictures:
        notes.append(f"{count(pictures, 'picture')} not read")
    charts = sum(1 for r in document.part.rels.values() if r.reltype.endswith("/chart"))
    if charts:
        notes.append(f"{count(charts, 'chart')} not read")
    if any(tag_of(e) in {"del", "moveFrom"} for e in body.iter()):
        notes.append("text deleted under tracked changes is left out")
    if any(tag_of(e) in {"vMerge", "gridSpan"} for e in body.iter()):
        notes.append("the value of a merged table cell is repeated in each cell it covers")
    # A new reader each time: list numbers are counted while reading.
    return Source([Section(lambda: _Reader(document).blocks())], notes=notes)
