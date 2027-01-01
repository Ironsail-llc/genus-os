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
    struck,
    table_row,
)
from robothor.engine.documents.package import relabel_as_plain
from robothor.engine.documents.symbols import glyph, is_symbol_font, raised

if TYPE_CHECKING:
    from collections.abc import Iterator

#: Content that is not part of the document as it stands: text deleted or moved
#: away under tracked changes, field codes, and the second copy of a text box
#: that Word keeps for old programs.
_SKIP = {"del", "moveFrom", "delText", "instrText", "pPr", "rPr", "sdtPr", "Fallback", "tblPr"}

#: What Word allows in one table.
_MAX_COLUMNS = 63


def _tag(element: Any) -> str:
    tag = element.tag
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _child(element: Any, name: str) -> Any:
    return next((c for c in element if _tag(c) == name), None) if element is not None else None


def _val(element: Any, name: str = "val") -> str | None:
    """A ``w:`` attribute by its local name."""
    if element is None:
        return None
    return next((v for k, v in element.attrib.items() if k.rsplit("}", 1)[-1] == name), None)


def _on(element: Any) -> bool:
    """A yes/no property: present means yes, unless it says otherwise."""
    return element is not None and _val(element) not in {"0", "false", "off", "none"}


def _int(text: str | None, default: int = 0) -> int:
    try:
        return int(text) if text is not None else default
    except ValueError:
        return default


def _roman(n: int) -> str:
    out = ""
    for value, mark in (
        (1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"),
        (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"),
    ):  # fmt: skip
        out += mark * (n // value)
        n %= value
    return out


def number_label(n: int, style: str) -> str:
    """``3`` as Word writes it in a list of this style."""
    if style.endswith("Letter"):
        # Word repeats the letter after z: aa, bb, cc.
        text = chr(ord("a") + (n - 1) % 26) * ((n - 1) // 26 + 1) if 0 < n < 1_000 else str(n)
    elif style.endswith("Roman"):
        text = _roman(n) if 0 < n < 5_000 else str(n)
    elif style == "decimalZero":
        return f"{n:02d}"
    else:
        return str(n)
    return text.upper() if style.startswith("upper") else text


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
        if root is None:
            return
        for element in root:
            if _tag(element) == "abstractNum":
                number = _val(element, "abstractNumId")
                abstract[number] = self._read_levels(element)
                styled.setdefault(_val(_child(element, "styleLink")), number)
                points_at[number] = _val(_child(element, "numStyleLink"))
        for element in root:
            if _tag(element) != "num":
                continue
            num_id = _val(element, "numId") or ""
            group = _val(_child(element, "abstractNumId"))
            if points_at.get(group):
                group = styled.get(points_at[group], group)
            levels = dict(abstract.get(group, {}))
            restart: dict[int, int] = {}
            for override in element:
                if _tag(override) != "lvlOverride":
                    continue
                levels.update(self._read_levels(override))
                start = _child(override, "startOverride")
                if start is not None:
                    restart[_int(_val(override, "ilvl"))] = _int(_val(start), 1)
            self._levels[num_id] = levels
            self._group[num_id] = group or num_id
            self._restart[num_id] = restart

    @staticmethod
    def _read_levels(parent: Any) -> dict[int, _Level]:
        return {
            _int(_val(lvl, "ilvl")): _Level(
                _int(_val(_child(lvl, "start")), 1),
                _val(_child(lvl, "numFmt")) or "decimal",
                _val(_child(lvl, "lvlText")) or "",
                _int(_val(_child(lvl, "lvlRestart")), 99),
                _on(_child(lvl, "isLgl")),
            )
            for lvl in parent
            if _tag(lvl) == "lvl"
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
        self._by_id = {_val(s, "styleId"): s for s in root if _tag(s) == "style"}
        self.default = next(
            (k for k, s in self._by_id.items() if _val(s, "default") in {"1", "true"}
             and _val(s, "type") == "paragraph"), None,
        )  # fmt: skip
        self._heading: dict[str | None, int] = {}

    def chain(self, style_id: str | None) -> Iterator[Any]:
        """The style and the ones it is based on."""
        seen: set[str | None] = set()
        while style_id in self._by_id and style_id not in seen:
            seen.add(style_id)
            style = self._by_id[style_id]
            yield style
            style_id = _val(_child(style, "basedOn"))

    def heading(self, style_id: str | None) -> int:
        if style_id not in self._heading:
            self._heading[style_id] = self._find_heading(style_id)
        return self._heading[style_id]

    def _find_heading(self, style_id: str | None) -> int:
        for style in self.chain(style_id):
            name = (_val(_child(style, "name")) or "").lower()
            if name == "title":
                return 1
            if name.startswith("heading ") and name[8:].isdigit():
                return int(name[8:])
            outline = _child(_child(style, "pPr"), "outlineLvl")
            if outline is not None and _int(_val(outline), 9) < 9:
                return _int(_val(outline)) + 1
        return 0


class _Reader:
    def __init__(self, document: Any) -> None:
        self._rels = document.part.rels
        self._styles = _Styles(document.styles.element)
        self._numbering = _Numbering(self._part_root("numbering"))
        self._body = document.element.body
        self._boxes: list[Any] = []
        self._heading = ""

    def _part_root(self, kind: str) -> Any:
        """The XML of a related part: ``footnotes``, ``comments``, ``numbering``."""
        from lxml import etree

        for rel in self._rels.values():
            if not rel.is_external and rel.reltype.endswith(f"/{kind}"):
                element = getattr(rel.target_part, "element", None)
                if element is not None:
                    return element
                parser = etree.XMLParser(resolve_entities=False, no_network=True)
                return etree.fromstring(rel.target_part.blob, parser)
        return None

    # ── Text inside a paragraph ──────────────────────────────────────

    def inline(self, element: Any) -> str:
        out: list[str] = []
        for child in element:
            tag = _tag(child)
            if tag in _SKIP or not tag:
                continue
            if tag == "t":
                out.append(child.text or "")
            elif tag in {"tab", "ptab"}:
                out.append("\t")
            elif tag in {"br", "cr"}:
                out.append("\n")
            elif tag == "noBreakHyphen":
                out.append("-")
            elif tag == "footnoteReference":
                out.append(f"[^{_val(child, 'id')}]")
            elif tag == "endnoteReference":
                out.append(f"[^e{_val(child, 'id')}]")
            elif tag == "sym":
                code = _int_hex(_val(child, "char"))
                out.append(glyph(_val(child, "font") or "", code) if code else "")
            elif tag == "r":
                out.append(self._run(child))
            elif tag == "fldChar":
                out.append(_form_field(_child(child, "ffData")))
            elif tag == "oMath":
                out.append(_maths(child))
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
        look = _child(element, "rPr")
        if look is None or not text:
            return text
        font = _val(_child(look, "rFonts"), "ascii") or ""
        if is_symbol_font(font) or any("\uf000" <= c <= "\uf0ff" for c in text):
            text = "".join(c if c.isspace() else glyph(font, ord(c)) for c in text)
        if _val(_child(look, "vertAlign")) == "superscript":
            text = raised(text)
        if _on(_child(look, "strike")) or _on(_child(look, "dstrike")):
            text = struck(text)
        return text

    def _link(self, element: Any) -> str:
        text = self.inline(element)
        rel = self._rels.get(_val(element, "id") or "")
        if rel is None or not rel.is_external or rel.target_ref in text:
            return text
        target = str(rel.target_ref).removeprefix("mailto:")
        return text if target in text else f"{text} ({target})"

    def _paragraph(self, element: Any) -> tuple[str, int, bool]:
        """Text, heading level (0 for none) and whether it is a list item."""
        text = self.inline(element).strip()
        properties = _child(element, "pPr")
        style_id = _val(_child(properties, "pStyle")) or self._styles.default
        outline = _child(properties, "outlineLvl")
        level = self._styles.heading(style_id)
        if outline is not None:
            level = _int(_val(outline), 9) + 1 if _int(_val(outline), 9) < 9 else 0
        # An empty numbered paragraph takes a number too, unless it was deleted.
        gone = not text and _child(_child(properties, "rPr"), "del") is not None
        label, depth = (None, 0) if gone else self._label(properties, style_id)
        if not text:
            return "", 0, False
        if level:
            shown = f"{label} {text}" if label and label != "-" else text
            return f"{'#' * min(level, 6)} {one_line(shown)}", level, False
        if label is None:
            return text, 0, False
        indent = "  " * depth if label == "-" else ""
        return f"{indent}{label} {text}".rstrip() if label else text, 0, True

    def _label(self, properties: Any, style_id: str | None) -> tuple[str | None, int]:
        sources = [properties, *(_child(s, "pPr") for s in self._styles.chain(style_id))]
        num_id = depth = None
        for source in sources:
            numbered = _child(source, "numPr")
            if numbered is None:
                continue
            num_id = num_id if num_id is not None else _val(_child(numbered, "numId"))
            depth = depth if depth is not None else _val(_child(numbered, "ilvl"))
            if num_id is not None:
                break
        if num_id in {None, "0"}:
            return None, 0
        return self._numbering.label(num_id or "", _int(depth)), _int(depth)

    # ── Tables ───────────────────────────────────────────────────────

    def _rows(self, table: Any, above: dict[int, tuple[int, str]] | None = None) -> Iterator[Any]:
        """Each row's cells. ``above`` holds the cells that reach down into the next row."""
        above = {} if above is None else above
        for child in table:
            tag = _tag(child)
            if tag in {"sdt", "sdtContent", "ins", "customXml"}:
                yield from self._rows(child, above)
            if tag != "tr" or _child(_child(child, "trPr"), "del") is not None:
                continue
            properties = _child(child, "trPr")
            cells = [""] * min(_int(_val(_child(properties, "gridBefore"))), _MAX_COLUMNS)
            merges = []
            for cell in self._cells(child):
                shape = _child(cell, "tcPr")
                at = len(cells)
                end = at + min(max(_int(_val(_child(shape, "gridSpan")), 1), 1), _MAX_COLUMNS)
                merge = _child(shape, "vMerge")
                covered = merge is not None and _val(merge) != "restart" and at in above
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
            if _tag(child) == "tc":
                yield child
            elif _tag(child) in {"sdt", "sdtContent", "customXml"}:
                yield from self._cells(child)

    def _cell_text(self, parent: Any) -> str:
        parts: list[str] = []
        for child in parent:
            tag = _tag(child)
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
        in_list = False
        for child in parent:
            tag = _tag(child)
            if tag == "p":
                text, level, listed = self._paragraph(child)
                if text:
                    if level:
                        self._heading = text.lstrip("# ")
                    yield Block(
                        text, sep="\n" if listed and in_list else "\n\n", where=self._where()
                    )
                    in_list = listed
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
                in_list = False
            elif tag in {"sdt", "sdtContent", "customXml", "ins", "moveTo"}:
                yield from self._flow(child)
                in_list = False

    def _edges(self, kind: str) -> Iterator[Block]:
        """Each different page header or footer once."""
        seen: set[str] = set()
        for rel in self._rels.values():
            if rel.is_external or not rel.reltype.endswith(f"/{kind}"):
                continue
            text = one_line(" ".join(b.text for b in self._flow(rel.target_part.element)))
            if text and text not in seen:
                seen.add(text)
                yield Block(f"[Page {kind}] {text}", sep="\n\n", where=f"the page {kind}")

    def _notes(self, kind: str, mark: str) -> Iterator[Block]:
        root = self._part_root(kind)
        for note in root if root is not None else ():
            if _val(note, "type") in {"separator", "continuationSeparator", "continuationNotice"}:
                continue
            text = self._cell_text(note)
            if text:
                yield Block(f"[^{mark}{_val(note, 'id')}]: {text}", sep="\n\n", where="the notes")

    def _comments(self) -> Iterator[Block]:
        root = self._part_root("comments")
        for comment in root if root is not None else ():
            text = self._cell_text(comment)
            if text:
                author = _val(comment, "author") or "someone"
                yield Block(f"[Comment by {author}] {text}", sep="\n\n", where="the comments")

    def blocks(self) -> Iterator[Block]:
        yield from self._edges("header")
        yield from self._flow(self._body)
        yield from self._notes("footnotes", "")
        yield from self._notes("endnotes", "e")
        yield from self._comments()
        yield from self._edges("footer")


def _form_field(data: Any) -> str:
    """A tick box or a choice of the older kind, which is not in the text."""
    box, choice = _child(data, "checkBox"), _child(data, "ddList")
    if box is not None:
        state = _child(box, "checked")
        return "☒" if _on(state if state is not None else _child(box, "default")) else "☐"
    if choice is not None:
        entries = [_val(e) or "" for e in choice if _tag(e) == "listEntry"]
        picked = _child(choice, "result")
        at = _int(_val(picked if picked is not None else _child(choice, "default")))
        return entries[at] if 0 <= at < len(entries) else ""
    return ""


def _maths(element: Any) -> str:
    """A formula on one line: 1/2, x², √(a+b)."""

    def part(name: str) -> str:
        found = _child(element, name)
        return _maths(found) if found is not None else ""

    def grouped(name: str) -> str:
        text = part(name)
        return text if text.isalnum() else f"({text})" if text else ""

    tag = _tag(element)
    if tag == "t":
        return element.text or ""
    if tag == "f":
        return f"{grouped('num')}/{grouped('den')}"
    if tag in {"sSup", "sSub", "sSubSup"}:
        low, high = grouped("sub"), part("sup")
        power = raised(high)
        power = f"^{grouped('sup')}" if power == high and high else power
        return grouped("e") + (f"_{low}" if low else "") + power
    if tag == "rad":
        return f"{raised(part('deg'))}√{grouped('e')}"
    if tag == "nary":
        sign = _val(_child(_child(element, "naryPr"), "chr")) or "∫"
        low, high = grouped("sub"), grouped("sup")
        return sign + (f"_{low}" if low else "") + (f"^{high}" if high else "") + " " + part("e")
    if tag == "d":
        shape = _child(element, "dPr")
        first, last = (_val(_child(shape, k)) for k in ("begChr", "endChr"))
        inside = ", ".join(_maths(e) for e in element if _tag(e) == "e")
        return f"{'(' if first is None else first}{inside}{')' if last is None else last}"
    return "".join(_maths(child) for child in element if _tag(child) not in _SKIP)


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
    pictures = sum(1 for e in body.iter() if _tag(e) in {"blip", "imagedata"})
    if pictures:
        notes.append(f"{count(pictures, 'picture')} not read")
    charts = sum(1 for r in document.part.rels.values() if r.reltype.endswith("/chart"))
    if charts:
        notes.append(f"{count(charts, 'chart')} not read")
    if any(_tag(e) in {"del", "moveFrom"} for e in body.iter()):
        notes.append("text deleted under tracked changes is left out")
    if any(_tag(e) in {"vMerge", "gridSpan"} for e in body.iter()):
        notes.append("the value of a merged table cell is repeated in each cell it covers")
    # A new reader each time: list numbers are counted while reading.
    return Source([Section(lambda: _Reader(document).blocks())], notes=notes)
