"""The untrusted-content boundary that external text reaches the model inside.

One helper, used by the session (external tool output), by hooks (event
payloads) and by workflow agent steps (rendered event and step values), so
all of them neutralise the boundary's closing tag the same way.
"""

from __future__ import annotations

import re

__all__ = ["neutralise_boundary", "wrap_untrusted"]

_BOUNDARY_CLOSE = re.compile(r"</\s*(untrusted_content)", re.IGNORECASE)


def neutralise_boundary(text: str) -> str:
    """Stop external text from closing the untrusted-content boundary early."""
    return _BOUNDARY_CLOSE.sub(r"<\\/\1", text)


def wrap_untrusted(text: str, source: str, *, inline: bool = False) -> str:
    """``text`` inside an untrusted-content boundary labelled ``source``.

    The block form puts the text on its own lines; ``inline`` keeps it in the
    surrounding sentence. Either way the text cannot close the boundary.
    """
    sep = "" if inline else "\n"
    return (
        f'<untrusted_content source="{source}">{sep}'
        f"{neutralise_boundary(text)}{sep}</untrusted_content>"
    )
