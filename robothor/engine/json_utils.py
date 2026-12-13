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
_SOLE_JSON_FENCE_RE = re.compile(r"(?is)\A```(?:json)?[ \t]*\r?\n(.*?)```\Z")


def strip_llm_wrappers(text: str) -> str:
    """Remove reasoning scratchpad tags and a single outer markdown code fence."""
    cleaned = _THINK_BLOCK_RE.sub("", text).strip()
    return _WHOLE_FENCE_RE.sub(r"\1", cleaned).strip()


def _matches_expect(value: Any, expect: type[Any] | tuple[type[Any], ...] | None) -> bool:
    return expect is None or isinstance(value, expect)


def parse_llm_json(
    raw: str,
    *,
    expect: type[Any] | tuple[type[Any], ...] | None = None,
) -> Any:
    """Parse JSON from an LLM response, stripping think tags, fences, and prose.

    Extraction order:
    1. Strip ``<think>``/``<thinking>``/``<reasoning>`` blocks and try direct ``json.loads``.
    2. Extract fenced code blocks (preferring ``json`` or untagged blocks) and try ``json.loads``.
    3. Scan non-overlapping top-level ``{...}`` / ``[...]`` spans via
       :meth:`json.JSONDecoder.raw_decode`. When ``expect`` is ``None`` or
       accepts ``dict``, top-level JSON objects are preferred over prose-level
       bracket spans (such as ``[3]`` citations).

    Args:
        raw: Raw LLM response text.
        expect: Optional expected Python type(s) (e.g. ``dict`` or ``list``).
            Candidates not matching ``isinstance(value, expect)`` are skipped.

    Raises:
        json.JSONDecodeError: If no valid matching JSON value can be extracted.
    """
    if not isinstance(raw, str):
        raise json.JSONDecodeError("Expected string input", str(raw), 0)

    cleaned = _THINK_BLOCK_RE.sub("", raw).strip()
    if not cleaned:
        raise json.JSONDecodeError("Empty LLM JSON response", raw, 0)

    try:
        direct = json.loads(cleaned)
        if _matches_expect(direct, expect):
            return direct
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
                value = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if _matches_expect(value, expect):
                return value

    # Non-overlapping top-level span scan: advance past each decoded span so an
    # object inside a top-level array is never misread as a standalone object.
    decoder = json.JSONDecoder()
    top_level: list[Any] = []
    idx = 0
    length = len(cleaned)
    while idx < length:
        ch = cleaned[idx]
        if ch not in "{[":
            idx += 1
            continue
        try:
            value, end = decoder.raw_decode(cleaned, idx)
        except json.JSONDecodeError:
            idx += 1
            continue
        if _matches_expect(value, expect):
            top_level.append(value)
        idx = max(end, idx + 1)

    if top_level:
        if expect is None:
            for item in top_level:
                if isinstance(item, dict):
                    return item
        return top_level[0]

    raise json.JSONDecodeError("No valid JSON found in LLM response", cleaned, 0)


def parse_sole_json_object(text: str) -> dict[str, Any] | None:
    """The JSON object ``text`` consists of, or ``None``.

    Strict, unlike :func:`parse_llm_json`: after surrounding whitespace is
    removed, ``text`` must be exactly one JSON object, or exactly one fenced
    code block (tagged ``json`` or untagged) holding exactly one. Prose around
    it, a second object or block, an array, a scalar or invalid JSON all
    answer ``None``, and so does an object holding ``NaN`` or ``Infinity``.
    """
    if not isinstance(text, str):
        return None
    body = text.strip()
    fenced = _SOLE_JSON_FENCE_RE.match(body)
    if fenced:
        body = fenced.group(1).strip()
    try:
        # NaN / Infinity are not JSON, and JSONB rejects them: not an object.
        value = json.loads(body, parse_constant=_reject_constant)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite constant {name}")
