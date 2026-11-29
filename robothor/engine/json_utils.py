"""Resilient JSON extraction for LLM responses.

Models frequently wrap JSON payloads in reasoning blocks (``<think>...</think>``),
markdown code fences (````json ... ````), or leading/trailing prose even when
``response_format`` is set. All LLM JSON callers should route through
:func:`parse_llm_json` rather than calling ``json.loads`` directly.
"""

from __future__ import annotations

import json
import re
from typing import Any

_THINK_BLOCK_RE = re.compile(r"(?is)<(think|thinking|reasoning)>.*?</\1>")
_FENCE_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_-]*)[ \t]*\r?\n?(.*?)```", re.DOTALL)
_WHOLE_FENCE_RE = re.compile(r"(?s)\A\s*```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?\s*```\s*\Z")


def strip_llm_wrappers(text: str) -> str:
    """Remove reasoning scratchpad tags and a single outer markdown code fence."""
    cleaned = _THINK_BLOCK_RE.sub("", text).strip()
    return _WHOLE_FENCE_RE.sub(r"\1", cleaned).strip()


def parse_llm_json(raw: str) -> Any:
    """Parse JSON from an LLM response, stripping think tags, fences, and prose.

    Extraction order:
    1. Strip ``<think>``/``<thinking>``/``<reasoning>`` blocks and try direct ``json.loads``.
    2. Extract fenced code blocks (preferring ``json`` or untagged blocks) and try ``json.loads``.
    3. Scan for balanced ``{...}`` or ``[...]`` spans via :meth:`json.JSONDecoder.raw_decode`.

    Raises:
        json.JSONDecodeError: If no valid JSON value can be extracted.
    """
    if not isinstance(raw, str):
        raise json.JSONDecodeError("Expected string input", str(raw), 0)

    cleaned = _THINK_BLOCK_RE.sub("", raw).strip()
    if not cleaned:
        raise json.JSONDecodeError("Empty LLM JSON response", raw, 0)

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Try markdown fenced code blocks, preferring ```json and bare ``` blocks first.
    fences = _FENCE_BLOCK_RE.findall(cleaned)
    if fences:
        preferred = [body for lang, body in fences if lang.lower() in ("json", "")]
        others = [body for lang, body in fences if lang.lower() not in ("json", "")]
        for body in preferred + others:
            candidate = body.strip()
            if not candidate:
                continue
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue

    # Balanced span scanning using JSONDecoder.raw_decode across every '{' or '[' start.
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch not in "{[":
            continue
        try:
            value, _ = decoder.raw_decode(cleaned, idx)
            return value
        except json.JSONDecodeError:
            continue

    raise json.JSONDecodeError("No valid JSON found in LLM response", cleaned, 0)
