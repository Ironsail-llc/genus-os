"""What Word and PowerPoint markup have in common: small readers for XML elements."""

from __future__ import annotations

from typing import Any

from robothor.engine.documents.symbols import raised

#: Content that is not part of the document as it stands: text deleted or moved
#: away under tracked changes, field codes, and the second copy of a text box
#: that Word keeps for old programs.
SKIPPED = {"del", "moveFrom", "delText", "instrText", "pPr", "rPr", "sdtPr", "Fallback", "tblPr"}


def tag_of(element: Any) -> str:
    tag = element.tag
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def child_of(element: Any, name: str) -> Any:
    return next((c for c in element if tag_of(c) == name), None) if element is not None else None


def value_of(element: Any, name: str = "val") -> str | None:
    """A ``w:`` attribute by its local name."""
    if element is None:
        return None
    return next((v for k, v in element.attrib.items() if k.rsplit("}", 1)[-1] == name), None)


def is_on(element: Any) -> bool:
    """A yes/no property: present means yes, unless it says otherwise."""
    return element is not None and value_of(element) not in {"0", "false", "off", "none"}


def int_of(text: str | None, default: int = 0) -> int:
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


def maths(element: Any) -> str:
    """A formula on one line: 1/2, x², √(a+b)."""

    def part(name: str) -> str:
        found = child_of(element, name)
        return maths(found) if found is not None else ""

    def grouped(name: str) -> str:
        text = part(name)
        return text if text.isalnum() else f"({text})" if text else ""

    tag = tag_of(element)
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
        sign = value_of(child_of(child_of(element, "naryPr"), "chr")) or "∫"
        low, high = grouped("sub"), grouped("sup")
        return sign + (f"_{low}" if low else "") + (f"^{high}" if high else "") + " " + part("e")
    if tag == "d":
        shape = child_of(element, "dPr")
        first, last = (value_of(child_of(shape, k)) for k in ("begChr", "endChr"))
        inside = ", ".join(maths(e) for e in element if tag_of(e) == "e")
        return f"{'(' if first is None else first}{inside}{')' if last is None else last}"
    return "".join(maths(child) for child in element if tag_of(child) not in SKIPPED)
