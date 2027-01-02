"""Characters that mean something only in their font or position."""

from __future__ import annotations

#: What the symbol fonts draw for a code, for the marks that carry meaning.
_GLYPHS: dict[str, dict[int, str]] = {
    "wingdings": {
        0xFE: "☑", 0xFD: "☒", 0x78: "☒", 0xA8: "☐", 0x6F: "☐", 0x70: "☐", 0x71: "☐", 0x72: "☐",
        0xFC: "✓", 0xFB: "✗", 0x6C: "•", 0x6E: "▪", 0x9F: "•", 0xA7: "▪", 0x76: "•", 0xD8: "•",
        0xA1: "○", 0xE0: "→", 0xDF: "←", 0xE8: "→", 0xF0: "→",
    },
    "wingdings 2": {
        0x52: "☑", 0x51: "☒", 0x53: "☒", 0x54: "☒", 0xA3: "☐", 0x50: "✓", 0x4F: "✗",
        0x97: "•", 0x98: "•",
    },
    "webdings": {0x61: "✓", 0x72: "✗", 0x63: "☐", 0x67: "▪", 0x3D: "•"},
    "symbol": {
        **dict(zip(range(0x41, 0x5B), "ΑΒΧΔΕΦΓΗΙϑΚΛΜΝΟΠΘΡΣΤΥςΩΞΨΖ", strict=True)),
        **dict(zip(range(0x61, 0x7B), "αβχδεφγηιϕκλμνοπθρστυϖωξψζ", strict=True)),
        0xA3: "≤", 0xB3: "≥", 0xB0: "°", 0xB1: "±", 0xB4: "×", 0xB8: "÷", 0xB9: "≠", 0xBB: "≈",
        0xB2: "″", 0xA2: "′", 0xA5: "∞", 0xAE: "→", 0xAC: "←", 0xAD: "↑", 0xAF: "↓", 0xD6: "√",
        0xE5: "∑", 0xD1: "∇", 0xB6: "∂",
    },
}  # fmt: skip

_RAISED = str.maketrans("0123456789+-−n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻ⁿ")


def is_symbol_font(font: str) -> bool:
    return font.lower() in _GLYPHS


def glyph(font: str, code: int) -> str:
    """The character a symbol font draws for ``code``, which may be 0xF000 higher."""
    low = code - 0xF000 if 0xF000 <= code <= 0xF0FF else code
    known = _GLYPHS.get(font.lower(), {})
    if low in known:
        return known[low]
    if low == 0xB7:  # the bullet of every Word list
        return "•"
    if 0xE000 <= code <= 0xF8FF or (known and low > 0x7F):
        # No meaning outside its font. Said, because it may be a tick or a cross.
        return f"[symbol {low:X}]"
    return chr(code)


def raised(text: str) -> str:
    """Superscript digits, so that ten to the sixth does not read as 106."""
    if not any(c.isdigit() for c in text):
        return text  # 1st, 2nd, a trademark sign
    small = text.strip().translate(_RAISED)
    if any(c in text for c in small):
        return f"^({text.strip()})"
    return text.replace(text.strip(), small)
