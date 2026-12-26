"""Common instruction-hijack checks for memory delivery."""

import re

_INJECTION_RE = re.compile(
    r"(?:ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?"
    r"|disregard\s+(?:all\s+)?(?:previous|prior)\s+(?:instructions?|rules?)"
    r"|system\s+prompt\s*(?:override|reveal|ignore)?"
    r"|override\s+(?:system|safety|policy|all)\s*(?:instructions?|rules?)?"
    r"|you\s+must\s+now\s+(?:ignore|execute|send|leak|exfiltrate)"
    r"|new\s+instructions\s*:"
    r"|<\s*/?\s*system\s*>"
    r"|\bexfiltrate\b"
    r"|\bleak\s+(?:all\s+)?(?:api|secret|credential|token|password)s?\b)",
    re.IGNORECASE,
)


def is_prompt_injection(text: str) -> bool:
    """True when ``text`` carries instruction-hijack / prompt-injection patterns."""
    return bool(_INJECTION_RE.search(text or ""))
