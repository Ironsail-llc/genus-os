"""Name a CRM record by a unique short id; refuse a garbled long one.

A model keeps the first characters of a record id and drops or invents the
rest. So the CRM tools that take a task, note, person or company id accept:

- **a full id**, exactly as before (no extra query when it exists);
- **a prefix** of at least :data:`MIN_PREFIX` hex characters (dashes where a
  full id has them), when exactly one live record of that type in the tenant
  starts with it. :func:`resolve` rewrites the argument to the full id before
  the call is admitted, so a short and a full id are the same action to the
  effect journal.

Several matches or none are refused, listing at most :data:`MAX_CANDIDATES`
candidates from the same tenant. A full id that does not exist, but whose first
:data:`MIN_PREFIX` characters match a live record, is refused naming it
(:func:`name_missing`): never replaced silently. Every refusal is a definite
"nothing was done", so it fences nothing.

Delete and merge tools keep demanding the full id (:data:`FULL_ID_ONLY`): a
short id must never choose what is deleted or merged. Conversations have
integer ids and are not covered.

The prefix lookup is a range scan on the primary key (``id BETWEEN lo AND hi``
over the uuid ordering), so it stays cheap on a large tenant without a new
index.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from robothor.crm.tool_ids import CRM_TOOLS, UUID_ID_ARGS, id_subject
from robothor.db.connection import get_connection, tenant_scope

MIN_PREFIX = 8
MAX_CANDIDATES = 5

#: subject -> (table, label expression). Fixed SQL fragments, never input.
_TABLES: dict[str, tuple[str, str]] = {
    "task": ("crm_tasks", "title"),
    "note": ("crm_notes", "title"),
    "person": ("crm_people", "concat_ws(' ', first_name, last_name)"),
    "company": ("crm_companies", "name"),
}

#: Tools that never take a short id: what they act on is gone or folded away.
FULL_ID_ONLY: frozenset[str] = frozenset(
    tool for tool in CRM_TOOLS if tool.startswith(("delete_", "merge_"))
)

_PREFIX = re.compile(r"[0-9a-f-]+")


def _table(tool: str, arg: str) -> tuple[str, str, str] | None:
    """``(subject, table, label)`` for an id argument this module covers."""
    if tool not in CRM_TOOLS or tool in FULL_ID_ONLY or arg not in UUID_ID_ARGS:
        return None
    subject, _finder = id_subject(tool, arg)
    spec = _TABLES.get(subject)
    return (subject, *spec) if spec else None


def _canonical(hexes: str) -> str:
    """32 hex characters as a uuid string."""
    return f"{hexes[:8]}-{hexes[8:12]}-{hexes[12:16]}-{hexes[16:20]}-{hexes[20:]}"


def _prefix_hex(value: Any) -> str | None:
    """The hex digits of a short id, or None when ``value`` is not one."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not _PREFIX.fullmatch(text):
        return None
    hexes = text.replace("-", "")
    if not MIN_PREFIX <= len(hexes) < 32:
        return None
    # Dashes only where a full id has them.
    if not _canonical(hexes.ljust(32, "0")).startswith(text):
        return None
    return hexes


def _is_full(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return len(value.strip().replace("-", "")) == 32 and bool(uuid.UUID(value.strip()))
    except ValueError:
        return False


def _short(full: str, hex_length: int) -> str:
    """The first ``hex_length`` hex digits of ``full``, written as in the full id."""
    hexes = full.replace("-", "")
    if hex_length >= 32:
        return full
    return _canonical(hexes.ljust(32, "0"))[
        : hex_length + sum(1 for p in (8, 12, 16, 20) if p < hex_length)
    ]


def _matches(cur: Any, table: str, label: str, tenant_id: str, hexes: str) -> list[tuple[str, str]]:
    low, high = _canonical(hexes.ljust(32, "0")), _canonical(hexes.ljust(32, "f"))
    cur.execute(
        f"SELECT id::text, {label} FROM {table} "  # noqa: S608 - fixed table and label
        "WHERE tenant_id=%s AND deleted_at IS NULL AND id BETWEEN %s::uuid AND %s::uuid "
        "ORDER BY id LIMIT %s",
        (tenant_id, low, high, MAX_CANDIDATES + 1),
    )
    return [(row[0], row[1] or "") for row in cur.fetchall()]


def _candidates(rows: list[tuple[str, str]]) -> list[dict[str, str]]:
    """At most MAX_CANDIDATES, each with the shortest id that tells it apart."""
    listed = rows[:MAX_CANDIDATES]
    out = []
    for full, title in listed:
        if len(rows) > MAX_CANDIDATES:
            short = full  # not every match was read: only the full id is safe
        else:
            others = [other.replace("-", "") for other, _ in rows if other != full]
            hexes = full.replace("-", "")
            length = MIN_PREFIX
            while length < 32 and any(o.startswith(hexes[:length]) for o in others):
                length += 1
            short = _short(full, length)
        out.append({"id": full, "short_id": short, "title": title})
    return out


def _refusal(message: str, candidates: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "error": message,
        "candidates": candidates,
        "applied": False,
        "outcome_unknown": False,
        "retryable": False,
    }


def resolve(
    tool: str, args: dict[str, Any], tenant_id: str
) -> tuple[dict[str, dict[str, str]], dict[str, Any] | None]:
    """Rewrite short ids in ``args`` to full ids, **in place**.

    Returns ``(resolved, refusal)``: ``resolved`` maps each rewritten argument
    to ``{"given", "used"}``; ``refusal`` is set when a short id matches several
    records or none. Full ids and anything else are left as they are.
    """
    pending = [
        (arg, spec, hexes)
        for arg, value in args.items()
        if (spec := _table(tool, arg)) and (hexes := _prefix_hex(value))
    ]
    if not pending:
        return {}, None
    resolved: dict[str, dict[str, str]] = {}
    with tenant_scope(tenant_id), get_connection() as conn:
        cur = conn.cursor()
        for arg, (subject, table, label), hexes in pending:
            given = str(args[arg]).strip()
            rows = _matches(cur, table, label, tenant_id, hexes)
            if len(rows) == 1:
                args[arg] = rows[0][0]
                resolved[arg] = {"given": given, "used": rows[0][0]}
                continue
            _, finder = id_subject(tool, arg)
            if not rows:
                return resolved, _refusal(
                    f"No {subject} id starts with {given!r}; nothing was done. "
                    f"Use {finder} to find real {subject} ids.",
                    [],
                )
            more = " (showing 5)" if len(rows) > MAX_CANDIDATES else ""
            return resolved, _refusal(
                f"{subject} id {given!r} matches more than one {subject}{more}; nothing was "
                f"done. Call again with one of these ids.",
                _candidates(rows),
            )
    return resolved, None


def name_missing(tool: str, args: dict[str, Any], tenant_id: str) -> dict[str, Any] | None:
    """For a full id that does not exist, the refusal naming what its prefix matches.

    Called only after the call failed, so a full id that exists costs nothing.
    None when every full id exists, or no live record shares a missing one's
    first :data:`MIN_PREFIX` characters.
    """
    pending = [
        (arg, spec, str(value).strip().lower())
        for arg, value in args.items()
        if (spec := _table(tool, arg)) and _is_full(value)
    ]
    if not pending:
        return None
    with tenant_scope(tenant_id), get_connection() as conn:
        cur = conn.cursor()
        for arg, (subject, table, label), value in pending:
            cur.execute(
                f"SELECT 1 FROM {table} WHERE tenant_id=%s AND id=%s::uuid",  # noqa: S608
                (tenant_id, value),
            )
            if cur.fetchone():
                continue
            rows = _matches(cur, table, label, tenant_id, value.replace("-", "")[:MIN_PREFIX])
            if not rows:
                continue
            if len(rows) == 1:
                full, title = rows[0]
                head = (
                    f"No {subject} has id {value}; nothing was done. Its first "
                    f"{MIN_PREFIX} characters match {subject} {full} ({title!r}). "
                    "If that is the one you mean, call again with that id."
                )
            else:
                head = (
                    f"No {subject} has id {value}; nothing was done. Its first "
                    f"{MIN_PREFIX} characters match more than one {subject}. "
                    "Call again with the right id."
                )
            return _refusal(f"{arg}: {head}", _candidates(rows))
    return None
