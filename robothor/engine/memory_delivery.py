"""Lossless model-facing serialization of already authorized memory results."""

from __future__ import annotations

import json
from typing import Any


def compact_memory_results(result: Any, original: str) -> str:
    """Share field names across repeated row shapes without dropping evidence.

    Each result starts with a schema key, then its id, its text, and every
    other value in that schema. Different shapes stay distinct so an absent
    value never becomes null or false. Preserve ranking across shapes and keep
    provenance, conflict and supersession labels on the row they describe.

    Only the message sent to the model changes. The public tool result, step
    ledger, symbolic graph and verbatim offload all use the original object.
    """
    if not isinstance(result, dict) or result.keys() != {"query_class", "results"}:
        return original
    rows = result["results"]
    if not isinstance(rows, list) or len(rows) < 2:
        return original

    labels: dict[frozenset[str], str] = {}
    columns: dict[str, list[str]] = {}
    records: list[list[Any]] = []
    for row in rows:
        if not isinstance(row, dict) or "id" not in row or "fact" not in row:
            return original
        shape = frozenset(row)
        if shape not in labels:
            if not all(isinstance(k, str) for k in shape):
                return original
            key = f"R{len(labels) + 1}"
            labels[shape] = key
            columns[key] = ["id", "fact", *(k for k in row if k not in {"id", "fact"})]
        label = labels[shape]
        records.append([label, *(row[k] for k in columns[label])])
    packed = json.dumps(
        {
            "query_class": result["query_class"],
            "columns_by_first_field": columns,
            "results": records,
        },
        separators=(",", ":"),
        default=str,
    )
    return packed if len(packed) < len(original) else original
