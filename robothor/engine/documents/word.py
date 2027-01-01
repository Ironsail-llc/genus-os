"""Word documents: headings, numbered clauses, tables and notes, in reading order."""

from __future__ import annotations

import io
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from robothor.engine.documents.blocks import Block, Section, Source, count, one_line, table_row
from robothor.engine.documents.package import relabel_as_plain

if TYPE_CHECKING:
    from collections.abc import Iterator

#: Content that is not part of the document as it stands: text deleted or moved
#: away under tracked changes, field codes, and the second copy of a text box
#: that Word keeps for old programs.
_SKIP = {"del", "moveFrom", "delText", "instrText", "pPr", "rPr", "sdtPr", "Fallback", "tblPr"}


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


class _Numbering:
    """List labels. The text of a clause never contains its own number."""

    def __init__(self, root: Any) -> None:
        abstract: dict[str | None, dict[int, _Level]] = {}
        self._levels: dict[str, dict[int, _Level]] = {}
        self._group: dict[str, str] = {}
        self._restart: dict[str, dict[int, int]] = {}
        self._counters: dict[str, dict[int, int]] = defaultdict(dict)
        self._started: set[str] = set()
        if root is None:
            return
        for element in root:
            if _tag(element) == "abstractNum":
                abstract[_val(element, "abstractNumId")] = self._read_levels(element)
        for element in root:
            if _tag(element) != "num":
                continue
            num_id = _val(element, "numId") or ""
            group = _val(_child(element, "abstractNumId"))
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
            del counters[deeper]
        spec = levels[level]
        if spec.style == "bullet":
            return "-"
        if spec.style == "none":
            return ""
        text = spec.text
        for i, other in levels.items():
            shown = counters.get(i, other.start)
            text = text.replace(f"%{i + 1}", number_label(shown, other.style))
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
                # Symbol fonts use a private range; the character has no meaning alone.
                out.append(chr(code) if code and not 0xE000 <= code <= 0xF8FF else "•")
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
        return "".join(out)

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
        label, depth = self._label(properties, style_id) if text else (None, 0)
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

    def _rows(self, table: Any) -> Iterator[list[str]]:
        for child in table:
            tag = _tag(child)
            if tag in {"sdt", "sdtContent", "ins", "customXml"}:
                yield from self._rows(child)
            if tag != "tr" or _child(_child(child, "trPr"), "del") is not None:
                continue
            properties = _child(child, "trPr")
            cells = [""] * _int(_val(_child(properties, "gridBefore")))
            for cell in self._cells(child):
                shape = _child(cell, "tcPr")
                merge = _child(shape, "vMerge")
                # A cell merged into the one above holds nothing of its own.
                covered = merge is not None and _val(merge) != "restart"
                cells.append("" if covered else self._cell_text(cell))
                cells += [""] * (_int(_val(_child(shape, "gridSpan")), 1) - 1)
            yield cells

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
    # A new reader each time: list numbers are counted while reading.
    return Source([Section(lambda: _Reader(document).blocks())], notes=notes)
