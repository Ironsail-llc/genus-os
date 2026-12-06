"""Text helpers."""

from __future__ import annotations

import re
import unicodedata

_NON_ALNUM_RUN = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    """Lowercase, strip diacritics, replace non-alphanumeric runs with a single hyphen, trim hyphens."""
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    return _NON_ALNUM_RUN.sub("-", ascii_text.lower()).strip("-")
