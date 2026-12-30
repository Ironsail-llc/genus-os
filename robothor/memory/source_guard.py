"""Recheck evidence at publication time, after any slow model calls."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from robothor.memory.confirmed import is_retirement_protected

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


class SourceChangedError(Exception):
    """The result describes an obsolete or ineligible set of facts."""


def lock_sources(
    cur: Any,
    tenant_id: str,
    sources: Sequence[Mapping[str, Any]],
    *,
    scope_kind: str = "shared",
    scope_id: str | None = None,
    retiring: bool = False,
) -> None:
    """Keep every source valid through commit, or reject the whole result.

    Lock in a stable order. Compare the values the model actually read, not
    incidental writes such as an access count or an importance score.
    """
    expected = {s["id"]: s for s in sources}
    if not expected or len(expected) != len(sources):
        raise SourceChangedError
    lock = "FOR UPDATE" if retiring else "FOR SHARE"
    cur.execute(
        "SELECT id, fact_text, category, entities, origin, metadata FROM memory_facts "
        "WHERE tenant_id = %s AND id = ANY(%s) AND is_active AND superseded_by IS NULL "
        "AND (valid_from IS NULL OR valid_from <= now()) "
        "AND (valid_to IS NULL OR valid_to > now()) "
        "AND scope_kind = %s AND scope_id IS NOT DISTINCT FROM %s "
        "ORDER BY id " + lock,
        (tenant_id, sorted(expected), scope_kind, scope_id),
    )
    rows = cur.fetchall()
    if len(rows) != len(expected):
        raise SourceChangedError
    for fact_id, text, category, entities, origin, metadata in rows:
        source = expected[fact_id]
        if source.get("fact_text") != text or source.get("category") != category:
            raise SourceChangedError
        if (source.get("entities") or []) != (entities or []):
            raise SourceChangedError
        if retiring and (
            source.get("origin") != origin or is_retirement_protected({"metadata": metadata})
        ):
            raise SourceChangedError
