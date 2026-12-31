"""Generic Review List workspaces (``rooms.kind = 'review'``).

A review list workspace holds structured items that require human judgment.
Layout, editable fields, and decision buttons come from the workspace's
fixed ``review_schema`` (versioned in ``room_revisions``). Agents may upsert
items, suggest field values, read items, and dynamically adjust the user's
filter/sort view — they may NEVER invoke ``decide_item`` or invent buttons.

Sync, like the rest of ``robothor.rooms``; async callers use ``asyncio.to_thread``.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from psycopg2.extras import Json, RealDictCursor

from robothor.db.connection import get_connection
from robothor.events import bus
from robothor.operations.store import Conflict, NotPermitted, Operations
from robothor.rooms import access, dal
from robothor.rooms.errors import RevisionConflict, RoomForbidden, RoomNotFound
from robothor.rooms.keys import canonical_uuid
from robothor.rooms.models import room_link

if TYPE_CHECKING:
    from collections.abc import Callable

    from robothor.rooms.access import Actor

logger = logging.getLogger(__name__)

__all__ = [
    "ALLOWED_ACTION_STYLES",
    "ALLOWED_COLUMN_TYPES",
    "ALLOWED_EDITABLE_TYPES",
    "ALLOWED_FILTER_OPS",
    "ALLOWED_SECTION_KINDS",
    "DEFAULT_ACTION_EXPIRY_SECONDS",
    "MAX_ACTION_EXPIRY_SECONDS",
    "MAX_BULK_DECIDE_ITEMS",
    "MIN_ACTION_EXPIRY_SECONDS",
    "DraftNotUndoable",
    "ReviewItem",
    "ReviewPage",
    "ReviewRefused",
    "ReviewView",
    "action_expiry_seconds",
    "apply_query",
    "bulk_decide_items",
    "clear_suggested_view",
    "create_view",
    "decide_item",
    "decision_json",
    "delete_view",
    "get_item",
    "get_linked_action",
    "get_suggested_view",
    "inbox_summaries",
    "item_json",
    "list_items",
    "list_views",
    "page_items",
    "refusal_text",
    "review_linked_action_ids",
    "review_room_ids",
    "save_suggested_view",
    "update_view",
    "upsert_item",
    "validate_action_expiry",
    "validate_filters",
    "validate_member_decidable_action_kinds",
    "validate_review_schema",
    "validate_sections",
    "validate_sort",
    "view_json",
]

ALLOWED_COLUMN_TYPES = frozenset({"text", "number", "badge", "date", "link", "boolean"})
ALLOWED_EDITABLE_TYPES = frozenset({"text", "number", "select", "boolean"})
ALLOWED_ACTION_STYLES = frozenset({"primary", "secondary", "destructive"})
ALLOWED_SECTION_KINDS = frozenset(
    {"summary", "reasons", "evidence_links", "draft_email", "metrics", "key_value", "markdown"}
)
ALLOWED_FILTER_OPS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte", "in", "contains", "is_null"})
MIN_ACTION_EXPIRY_SECONDS = 300
DEFAULT_ACTION_EXPIRY_SECONDS = 172800  # 48 hours
MAX_ACTION_EXPIRY_SECONDS = 604800  # 7 days
MAX_BULK_DECIDE_ITEMS = 100

_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_KIND_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,79}$")
_OPERATOR_ROLES = frozenset({"owner", "admin"})
_UNSET: Any = object()
#: A linked draft that is going out, went out, or may have.
_DRAFT_LIVE = frozenset({"approved", "executing", "completed", "unknown"})


class ReviewRefused(ValueError):  # noqa: N818 - a refusal the person can act on
    """A decision that lacks something. The text is written for the person."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


class DraftNotUndoable(Conflict):
    """The decision would contradict a draft that is approved or past recall."""


@dataclass(frozen=True)
class ReviewItem:
    tenant_id: str
    id: str
    room_id: str
    external_key: str
    item_kind: str
    title: str
    subtitle: str = ""
    status: str = "new"
    needs_decision: bool = True
    priority_score: float | None = None
    fields: dict[str, Any] = field(default_factory=dict)
    suggested_fields: dict[str, Any] = field(default_factory=dict)
    sections: list[dict[str, Any]] = field(default_factory=list)
    crm_person_id: str | None = None
    crm_company_id: str | None = None
    operation_action_id: str | None = None
    rev: int = 1
    decided_by: str | None = None
    decided_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class ReviewView:
    tenant_id: str
    id: str
    room_id: str
    name: str
    created_by: str
    filters: list[dict[str, Any]] = field(default_factory=list)
    sort: list[dict[str, Any]] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    shared: bool = False
    is_default: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def item_json(item: ReviewItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "roomId": item.room_id,
        "externalKey": item.external_key,
        "itemKind": item.item_kind,
        "title": item.title,
        "subtitle": item.subtitle,
        "status": item.status,
        "needsDecision": item.needs_decision,
        "priorityScore": item.priority_score,
        "fields": dict(item.fields),
        "suggestedFields": dict(item.suggested_fields),
        "sections": list(item.sections),
        "crmPersonId": item.crm_person_id,
        "crmCompanyId": item.crm_company_id,
        "operationActionId": item.operation_action_id,
        "rev": item.rev,
        "decidedBy": item.decided_by,
        "decidedAt": _iso(item.decided_at),
        "createdAt": _iso(item.created_at),
        "updatedAt": _iso(item.updated_at),
    }


def decision_json(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "itemId": str(row["item_id"]),
        "itemRev": int(row["item_rev"]),
        "actionId": str(row["action_id"]),
        "fromStatus": str(row["from_status"]),
        "toStatus": str(row["to_status"]),
        "decidedBy": str(row["decided_by"]),
        "reason": str(row.get("reason") or ""),
        "fieldChanges": dict(row.get("field_changes") or {}),
        "operationActionId": str(row["operation_action_id"])
        if row.get("operation_action_id")
        else None,
        "createdAt": _iso(row.get("created_at")),
    }


def view_json(view: ReviewView) -> dict[str, Any]:
    return {
        "id": view.id,
        "roomId": view.room_id,
        "name": view.name,
        "filters": list(view.filters),
        "sort": list(view.sort),
        "columns": list(view.columns),
        "shared": view.shared,
        "isDefault": view.is_default,
        "createdBy": view.created_by,
        "createdAt": _iso(view.created_at),
        "updatedAt": _iso(view.updated_at),
    }


# ─── validation ──────────────────────────────────────────────────────────


def validate_action_expiry(seconds: Any) -> int:
    if isinstance(seconds, bool) or not isinstance(seconds, int):
        raise ValueError("default_action_expiry_seconds must be an integer")
    if not MIN_ACTION_EXPIRY_SECONDS <= seconds <= MAX_ACTION_EXPIRY_SECONDS:
        raise ValueError(
            f"default_action_expiry_seconds must be between {MIN_ACTION_EXPIRY_SECONDS} "
            f"and {MAX_ACTION_EXPIRY_SECONDS}"
        )
    return seconds


def validate_review_schema(schema: Any) -> dict[str, Any]:
    """Validate and normalize a review workspace's fixed schema."""
    if not isinstance(schema, Mapping):
        raise ValueError("review_schema must be an object")

    item_kind = str(schema.get("item_kind") or "").strip()
    if not _KIND_RE.match(item_kind):
        raise ValueError("review_schema.item_kind must be a valid identifier (e.g. plugin.item)")

    raw_columns = schema.get("columns")
    if not isinstance(raw_columns, list) or not raw_columns:
        raise ValueError("review_schema.columns must be a non-empty list")
    columns: list[dict[str, Any]] = []
    col_keys: set[str] = set()
    for col in raw_columns:
        if not isinstance(col, Mapping):
            raise ValueError("each column definition must be an object")
        key = str(col.get("key") or "").strip()
        label = str(col.get("label") or "").strip()
        col_type = str(col.get("type") or "").strip()
        if not _KEY_RE.match(key):
            raise ValueError(f"invalid column key: {key!r}")
        if key in col_keys:
            raise ValueError(f"duplicate column key: {key!r}")
        if not label:
            raise ValueError(f"column {key!r} requires a label")
        if col_type not in ALLOWED_COLUMN_TYPES:
            raise ValueError(f"invalid column type {col_type!r} for {key!r}")
        col_keys.add(key)
        columns.append(
            {
                "key": key,
                "label": label,
                "type": col_type,
                "sortable": bool(col.get("sortable", True)),
                "filterable": bool(col.get("filterable", True)),
                "default_visible": bool(col.get("default_visible", True)),
                **({"format": str(col["format"])} if col.get("format") else {}),
            }
        )

    raw_statuses = schema.get("statuses")
    if not isinstance(raw_statuses, list) or not raw_statuses:
        raise ValueError("review_schema.statuses must be a non-empty list")
    statuses: list[dict[str, Any]] = []
    status_ids: set[str] = set()
    for st in raw_statuses:
        if not isinstance(st, Mapping):
            raise ValueError("each status definition must be an object")
        sid = str(st.get("id") or "").strip()
        label = str(st.get("label") or "").strip()
        if not _KEY_RE.match(sid) or not label:
            raise ValueError(f"invalid status definition: {st!r}")
        if sid in status_ids:
            raise ValueError(f"duplicate status id: {sid!r}")
        status_ids.add(sid)
        statuses.append(
            {"id": sid, "label": label, "needs_decision": bool(st.get("needs_decision", False))}
        )
    if not any(st["needs_decision"] for st in statuses):
        raise ValueError(
            "review_schema.statuses must include at least one status with needs_decision=true"
        )

    raw_editable = schema.get("editable_fields") or []
    if not isinstance(raw_editable, list):
        raise ValueError("review_schema.editable_fields must be a list")
    editable_fields: list[dict[str, Any]] = []
    edit_keys: set[str] = set()
    for ef in raw_editable:
        if not isinstance(ef, Mapping):
            raise ValueError("each editable field definition must be an object")
        key = str(ef.get("key") or "").strip()
        label = str(ef.get("label") or "").strip()
        ef_type = str(ef.get("type") or "").strip()
        if not _KEY_RE.match(key) or not label:
            raise ValueError(f"invalid editable field: {ef!r}")
        if key in edit_keys:
            raise ValueError(f"duplicate editable field key: {key!r}")
        if ef_type not in ALLOWED_EDITABLE_TYPES:
            raise ValueError(f"invalid editable field type {ef_type!r}")
        edit_keys.add(key)
        entry: dict[str, Any] = {"key": key, "label": label, "type": ef_type}
        if "options" in ef and ef["options"] is not None:
            if not isinstance(ef["options"], list) or not ef["options"]:
                raise ValueError(f"editable field {key!r} options must be a non-empty list")
            entry["options"] = list(ef["options"])
        editable_fields.append(entry)

    raw_actions = schema.get("actions")
    if not isinstance(raw_actions, list) or not raw_actions:
        raise ValueError("review_schema.actions must be a non-empty list")
    actions: list[dict[str, Any]] = []
    action_ids: set[str] = set()
    for act in raw_actions:
        if not isinstance(act, Mapping):
            raise ValueError("each action definition must be an object")
        aid = str(act.get("id") or "").strip()
        label = str(act.get("label") or "").strip()
        style = str(act.get("style") or "secondary").strip()
        next_status = str(act.get("next_status") or "").strip()
        if not _KEY_RE.match(aid) or not label:
            raise ValueError(f"invalid action definition: {act!r}")
        if aid in action_ids:
            raise ValueError(f"duplicate action id: {aid!r}")
        if style not in ALLOWED_ACTION_STYLES:
            raise ValueError(f"invalid action style {style!r} for {aid!r}")
        if next_status not in status_ids:
            raise ValueError(f"action {aid!r} references unknown status {next_status!r}")
        req_fields = list(act.get("requires_fields") or [])
        for fk in req_fields:
            if fk not in edit_keys and fk not in col_keys:
                raise ValueError(f"action {aid!r} requires unknown field {fk!r}")
        action_ids.add(aid)
        actions.append(
            {
                "id": aid,
                "label": label,
                "style": style,
                "next_status": next_status,
                "requires_reason": bool(act.get("requires_reason", False)),
                "requires_fields": req_fields,
                "approves_action": bool(act.get("approves_action", False)),
                "cancels_action": bool(act.get("cancels_action", False)),
            }
        )

    return {
        "item_kind": item_kind,
        "columns": columns,
        "statuses": statuses,
        "editable_fields": editable_fields,
        "actions": actions,
    }


def _is_safe_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    u = value.strip()
    return u.startswith(("https://", "http://", "/"))


def validate_member_decidable_action_kinds(raw: Any) -> list[str]:
    """Validate an operator-configured list of ``operation_actions.kind`` names
    that shared non-operator members of a review room may decide."""
    if not isinstance(raw, list) or len(raw) > 16:
        raise ValueError("member_decidable_action_kinds must be a list of at most 16 action kinds")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not _KIND_RE.fullmatch(item.strip()):
            raise ValueError(f"invalid action kind {item!r}")
        k = item.strip()
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def validate_sections(sections: Any) -> list[dict[str, Any]]:
    """Validate structured display sections and each kind's required shape;
    refuses arbitrary HTML/scripts and malformed section payloads that could
    break UI rendering."""
    if sections is None:
        return []
    if not isinstance(sections, list):
        raise ValueError("sections must be a list")
    out: list[dict[str, Any]] = []
    for idx, sec in enumerate(sections):
        if not isinstance(sec, Mapping):
            raise ValueError(f"section {idx} must be an object")
        kind = str(sec.get("kind") or "").strip()
        if kind not in ALLOWED_SECTION_KINDS:
            raise ValueError(f"section {idx} has unsupported kind {kind!r}")
        title = sec.get("title")
        if title is not None and not isinstance(title, str):
            raise ValueError(f"section {idx} title must be a string")
        clean: dict[str, Any] = {"kind": kind}
        if title is not None:
            clean["title"] = title
        if kind == "summary":
            text = sec.get("text")
            if not isinstance(text, str):
                raise ValueError(f"section {idx} (summary) requires string 'text'")
            clean["text"] = text
        elif kind == "markdown":
            content = sec.get("content")
            if not isinstance(content, str):
                raise ValueError(f"section {idx} (markdown) requires string 'content'")
            clean["content"] = content
        elif kind == "reasons":
            items = sec.get("items")
            if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
                raise ValueError(f"section {idx} (reasons) requires string list 'items'")
            clean["items"] = list(items)
        elif kind == "evidence_links":
            links = sec.get("links")
            if not isinstance(links, list):
                raise ValueError(
                    f"section {idx} (evidence_links) requires list 'links' of {{label, url}}"
                )
            clean_links: list[dict[str, Any]] = []
            for li, link in enumerate(links):
                if (
                    not isinstance(link, Mapping)
                    or not isinstance(link.get("label"), str)
                    or not _is_safe_url(link.get("url"))
                ):
                    raise ValueError(
                        f"section {idx} (evidence_links) link {li} requires string 'label' "
                        "and http(s) or relative 'url'"
                    )
                entry: dict[str, Any] = {
                    "label": link["label"],
                    "url": str(link["url"]).strip(),
                }
                if isinstance(link.get("note"), str):
                    entry["note"] = link["note"]
                clean_links.append(entry)
            clean["links"] = clean_links
        elif kind == "metrics":
            items = sec.get("items")
            if not isinstance(items, list):
                raise ValueError(
                    f"section {idx} (metrics) requires list 'items' of {{label, value}}"
                )
            clean_metrics: list[dict[str, Any]] = []
            for mi, item in enumerate(items):
                if (
                    not isinstance(item, Mapping)
                    or not isinstance(item.get("label"), str)
                    or item.get("value") is None
                    or isinstance(item.get("value"), (dict, list))
                ):
                    raise ValueError(
                        f"section {idx} (metrics) item {mi} requires string 'label' and scalar 'value'"
                    )
                entry = {"label": item["label"], "value": str(item["value"])}
                if isinstance(item.get("note"), str):
                    entry["note"] = item["note"]
                clean_metrics.append(entry)
            clean["items"] = clean_metrics
        elif kind == "key_value":
            rows = sec.get("rows")
            if not isinstance(rows, list):
                raise ValueError(
                    f"section {idx} (key_value) requires list 'rows' of {{label, value}}"
                )
            clean_rows: list[dict[str, Any]] = []
            for ri, row in enumerate(rows):
                if (
                    not isinstance(row, Mapping)
                    or not isinstance(row.get("label"), str)
                    or row.get("value") is None
                    or isinstance(row.get("value"), (dict, list))
                ):
                    raise ValueError(
                        f"section {idx} (key_value) row {ri} requires string 'label' and scalar 'value'"
                    )
                clean_rows.append({"label": row["label"], "value": str(row["value"])})
            clean["rows"] = clean_rows
        elif kind == "draft_email":
            body = sec.get("body")
            if not isinstance(body, str):
                raise ValueError(f"section {idx} (draft_email) requires string 'body'")
            clean["body"] = body
            for opt_str in ("from", "reply_to", "subject", "expires_at"):
                if sec.get(opt_str) is not None:
                    if not isinstance(sec[opt_str], str):
                        raise ValueError(
                            f"section {idx} (draft_email) '{opt_str}' must be a string"
                        )
                    clean[opt_str] = sec[opt_str]
            if sec.get("to") is not None:
                to_val = sec["to"]
                if not isinstance(to_val, list) or not all(isinstance(x, str) for x in to_val):
                    raise ValueError(f"section {idx} (draft_email) 'to' must be a list of strings")
                clean["to"] = list(to_val)
        out.append(clean)
    return out


def _filterable_fields(schema: Mapping[str, Any]) -> set[str]:
    base = {"status", "needs_decision", "priority_score", "title", "subtitle"}
    for col in schema.get("columns", ()):
        if col.get("filterable", True):
            base.add(str(col["key"]))
    for ef in schema.get("editable_fields", ()):
        base.add(str(ef["key"]))
    return base


def _sortable_fields(schema: Mapping[str, Any]) -> set[str]:
    base = {"priority_score", "status", "title", "created_at", "updated_at"}
    for col in schema.get("columns", ()):
        if col.get("sortable", True):
            base.add(str(col["key"]))
    return base


def validate_filters(filters: Any, schema: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not filters:
        return []
    if not isinstance(filters, list):
        raise ValueError("filters must be a list")
    allowed = _filterable_fields(schema)
    clean: list[dict[str, Any]] = []
    for flt in filters:
        if not isinstance(flt, Mapping):
            raise ValueError("each filter must be an object")
        field_name = str(flt.get("field") or "").strip()
        op = str(flt.get("op") or "eq").strip()
        if field_name not in allowed:
            raise ValueError(f"unknown or non-filterable filter field {field_name!r}")
        if op not in ALLOWED_FILTER_OPS:
            raise ValueError(f"unsupported filter op {op!r}")
        clean.append({"field": field_name, "op": op, "value": flt.get("value")})
    return clean


def validate_sort(sort: Any, schema: Mapping[str, Any]) -> list[dict[str, str]]:
    if not sort:
        return []
    if not isinstance(sort, list):
        raise ValueError("sort must be a list")
    allowed = _sortable_fields(schema)
    clean: list[dict[str, str]] = []
    for spec in sort:
        if not isinstance(spec, Mapping):
            raise ValueError("each sort entry must be an object")
        field_name = str(spec.get("field") or "").strip()
        direction = str(spec.get("dir") or "desc").strip().lower()
        if field_name not in allowed:
            raise ValueError(f"unknown or non-sortable field {field_name!r}")
        if direction not in ("asc", "desc"):
            raise ValueError(f"sort dir must be 'asc' or 'desc', got {direction!r}")
        clean.append({"field": field_name, "dir": direction})
    return clean


def _item_value(item: ReviewItem, field_name: str) -> Any:
    if field_name == "status":
        return item.status
    if field_name == "needs_decision":
        return item.needs_decision
    if field_name == "priority_score":
        return item.priority_score
    if field_name == "title":
        return item.title
    if field_name == "subtitle":
        return item.subtitle
    if field_name == "created_at":
        return item.created_at
    if field_name == "updated_at":
        return item.updated_at
    return item.fields.get(field_name)


def _matches_filter(item: ReviewItem, flt: Mapping[str, Any]) -> bool:
    val = _item_value(item, str(flt["field"]))
    op = str(flt["op"])
    target = flt.get("value")
    if op == "is_null":
        want_null = bool(target) if target is not None else True
        return (val is None) is want_null
    if val is None:
        return False
    if op == "eq":
        return bool(val == target)
    if op == "neq":
        return bool(val != target)
    if op == "in":
        return isinstance(target, list | tuple | set) and val in target
    if op == "contains":
        return str(target or "").lower() in str(val).lower()
    if op in ("gt", "gte", "lt", "lte"):
        try:
            left, right = float(val), float(target)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return False
        if op == "gt":
            return left > right
        if op == "gte":
            return left >= right
        if op == "lt":
            return left < right
        return left <= right
    return False


def apply_query(
    items: Iterable[ReviewItem],
    schema: Mapping[str, Any],
    *,
    filters: list[dict[str, Any]] | None = None,
    sort: list[dict[str, Any]] | None = None,
    search: str | None = None,
) -> list[ReviewItem]:
    """Filter, search, and sort review items safely against ``schema``."""
    clean_filters = validate_filters(filters, schema)
    clean_sort = validate_sort(sort, schema)
    needle = (search or "").strip().lower()

    result: list[ReviewItem] = []
    for item in items:
        if (
            needle
            and needle not in item.title.lower()
            and needle not in item.subtitle.lower()
            and not any(needle in str(v).lower() for v in item.fields.values() if v is not None)
        ):
            continue
        if all(_matches_filter(item, flt) for flt in clean_filters):
            result.append(item)

    if not clean_sort:
        clean_sort = [{"field": "priority_score", "dir": "desc"}]

    # Stable multi-key sort from least significant to most significant; None always last.
    for spec in reversed(clean_sort):
        field_name = spec["field"]
        reverse = spec["dir"] == "desc"
        present = [it for it in result if _item_value(it, field_name) is not None]
        missing = [it for it in result if _item_value(it, field_name) is None]
        present.sort(key=lambda it: _sort_key(_item_value(it, field_name)), reverse=reverse)
        result = present + missing
    return result


def _sort_key(value: Any) -> Any:
    if isinstance(value, bool):
        return (0, int(value))
    if isinstance(value, int | float):
        return (1, float(value))
    if isinstance(value, datetime):
        return (2, value.timestamp())
    return (3, str(value).lower())


# ─── persistence helpers (isolated for clean unit testing) ───────────────


def _row_to_item(row: Mapping[str, Any]) -> ReviewItem:
    return ReviewItem(
        tenant_id=str(row["tenant_id"]),
        id=str(row["id"]),
        room_id=str(row["room_id"]),
        external_key=str(row["external_key"]),
        item_kind=str(row["item_kind"]),
        title=str(row["title"]),
        subtitle=str(row.get("subtitle") or ""),
        status=str(row["status"]),
        needs_decision=bool(row["needs_decision"]),
        priority_score=float(row["priority_score"])
        if row.get("priority_score") is not None
        else None,
        fields=dict(row.get("fields") or {}),
        suggested_fields=dict(row.get("suggested_fields") or {}),
        sections=list(row.get("sections") or []),
        crm_person_id=str(row["crm_person_id"]) if row.get("crm_person_id") else None,
        crm_company_id=str(row["crm_company_id"]) if row.get("crm_company_id") else None,
        operation_action_id=str(row["operation_action_id"])
        if row.get("operation_action_id")
        else None,
        rev=int(row["rev"]),
        decided_by=str(row["decided_by"]) if row.get("decided_by") else None,
        decided_at=row.get("decided_at"),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
    )


def _row_to_view(row: Mapping[str, Any]) -> ReviewView:
    return ReviewView(
        tenant_id=str(row["tenant_id"]),
        id=str(row["id"]),
        room_id=str(row["room_id"]),
        name=str(row["name"]),
        created_by=str(row["created_by"]),
        filters=list(row.get("filters") or []),
        sort=list(row.get("sort") or []),
        columns=list(row.get("columns") or []),
        shared=bool(row.get("shared", False)),
        is_default=bool(row.get("is_default", False)),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
    )


def _fetch_item(tenant_id: str, room_id: str, item_id: str) -> ReviewItem | None:
    cid = canonical_uuid(item_id)
    rid = canonical_uuid(room_id)
    if cid is None or rid is None:
        return None
    with get_connection(read_only=True) as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT * FROM room_review_items WHERE tenant_id = %s AND room_id = %s AND id = %s",
            (tenant_id, rid, cid),
        )
        row = cur.fetchone()
    return _row_to_item(row) if row else None


def _fetch_item_by_key(tenant_id: str, room_id: str, external_key: str) -> ReviewItem | None:
    rid = canonical_uuid(room_id)
    if rid is None:
        return None
    with get_connection(read_only=True) as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT * FROM room_review_items "
            "WHERE tenant_id = %s AND room_id = %s AND external_key = %s",
            (tenant_id, rid, external_key),
        )
        row = cur.fetchone()
    return _row_to_item(row) if row else None


def _list_room_items(tenant_id: str, room_id: str) -> list[ReviewItem]:
    rid = canonical_uuid(room_id)
    if rid is None:
        return []
    with get_connection(read_only=True) as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT * FROM room_review_items WHERE tenant_id = %s AND room_id = %s "
            "ORDER BY priority_score DESC NULLS LAST, updated_at DESC, id",
            (tenant_id, rid),
        )
        return [_row_to_item(r) for r in cur.fetchall()]


def _save_item(item: ReviewItem, *, expected_rev: int | None = None) -> ReviewItem:
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        if expected_rev is not None:
            cur.execute(
                """UPDATE room_review_items SET
                     title = %s,
                     subtitle = %s,
                     status = %s,
                     needs_decision = %s,
                     priority_score = %s,
                     fields = %s,
                     suggested_fields = %s,
                     sections = %s,
                     crm_person_id = %s,
                     crm_company_id = %s,
                     operation_action_id = %s,
                     rev = %s,
                     decided_by = %s,
                     decided_at = %s,
                     updated_at = now()
                   WHERE tenant_id = %s AND id = %s AND rev = %s
                   RETURNING *""",
                (
                    item.title,
                    item.subtitle,
                    item.status,
                    item.needs_decision,
                    item.priority_score,
                    Json(item.fields),
                    Json(item.suggested_fields),
                    Json(item.sections),
                    item.crm_person_id,
                    item.crm_company_id,
                    item.operation_action_id,
                    item.rev,
                    item.decided_by,
                    item.decided_at,
                    item.tenant_id,
                    item.id,
                    expected_rev,
                ),
            )
            row = cur.fetchone()
            if row is None:
                raise RevisionConflict(expected_rev)
            saved = _row_to_item(row)
        else:
            cur.execute(
                """INSERT INTO room_review_items
                   (tenant_id, id, room_id, external_key, item_kind, title, subtitle, status,
                    needs_decision, priority_score, fields, suggested_fields, sections,
                    crm_person_id, crm_company_id, operation_action_id, rev, decided_by, decided_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (tenant_id, id) DO UPDATE SET
                     title = EXCLUDED.title,
                     subtitle = EXCLUDED.subtitle,
                     status = EXCLUDED.status,
                     needs_decision = EXCLUDED.needs_decision,
                     priority_score = EXCLUDED.priority_score,
                     fields = EXCLUDED.fields,
                     suggested_fields = EXCLUDED.suggested_fields,
                     sections = EXCLUDED.sections,
                     crm_person_id = EXCLUDED.crm_person_id,
                     crm_company_id = EXCLUDED.crm_company_id,
                     operation_action_id = EXCLUDED.operation_action_id,
                     rev = EXCLUDED.rev,
                     decided_by = EXCLUDED.decided_by,
                     decided_at = EXCLUDED.decided_at,
                     updated_at = now()
                   RETURNING *""",
                (
                    item.tenant_id,
                    item.id,
                    item.room_id,
                    item.external_key,
                    item.item_kind,
                    item.title,
                    item.subtitle,
                    item.status,
                    item.needs_decision,
                    item.priority_score,
                    Json(item.fields),
                    Json(item.suggested_fields),
                    Json(item.sections),
                    item.crm_person_id,
                    item.crm_company_id,
                    item.operation_action_id,
                    item.rev,
                    item.decided_by,
                    item.decided_at,
                ),
            )
            saved = _row_to_item(cur.fetchone())
        conn.commit()
    return saved


def _record_decision(
    item: ReviewItem,
    *,
    action_id: str,
    from_status: str,
    to_status: str,
    decided_by: str,
    reason: str,
    field_changes: dict[str, Any],
    operation_action_id: str | None,
    cur: Any = None,
) -> dict[str, Any]:
    decision_id = str(uuid.uuid4())
    if cur is None:
        with get_connection() as conn:
            own_cur = conn.cursor(cursor_factory=RealDictCursor)
            row = _record_decision(
                item,
                action_id=action_id,
                from_status=from_status,
                to_status=to_status,
                decided_by=decided_by,
                reason=reason,
                field_changes=field_changes,
                operation_action_id=operation_action_id,
                cur=own_cur,
            )
            conn.commit()
            return row

    cur.execute(
        """UPDATE room_review_items
           SET status = %s, needs_decision = %s, fields = %s, rev = %s,
               decided_by = %s, decided_at = now(), updated_at = now()
           WHERE tenant_id = %s AND id = %s AND rev = %s
           RETURNING *""",
        (
            item.status,
            item.needs_decision,
            Json(item.fields),
            item.rev,
            decided_by,
            item.tenant_id,
            item.id,
            item.rev - 1,
        ),
    )
    if cur.fetchone() is None:
        cur.execute(
            "SELECT rev FROM room_review_items WHERE tenant_id = %s AND id = %s",
            (item.tenant_id, item.id),
        )
        current = cur.fetchone()
        raise RevisionConflict(int(current["rev"]) if current else 0)
    cur.execute(
        """INSERT INTO room_review_decisions
           (tenant_id, id, room_id, item_id, item_rev, action_id, from_status, to_status,
            decided_by, reason, field_changes, operation_action_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           RETURNING *""",
        (
            item.tenant_id,
            decision_id,
            item.room_id,
            item.id,
            item.rev,
            action_id,
            from_status,
            to_status,
            decided_by,
            reason,
            Json(field_changes),
            operation_action_id,
        ),
    )
    return dict(cur.fetchone())


def _record_history(
    cur: Any, item: ReviewItem, schema: Mapping[str, Any], decision_id: str
) -> None:
    """The decision, in the history of the person the item is about.

    More people may read that history than the list, so it says only what was
    decided and by whom, and names the item for the screen to link to: the
    list's title and the reason stay behind the list's own access check.
    """
    if not item.crm_person_id:
        return
    label = next((st["label"] for st in schema["statuses"] if st["id"] == item.status), "Decided")
    cur.execute(
        """INSERT INTO timeline_activity
               (tenant_id, person_id, occurred_at, activity_type, source_table, source_id,
                title, metadata)
           SELECT p.tenant_id, p.id, now(), 'note', 'room_review_decisions', %s,
                  %s || coalesce(' by ' || (SELECT nullif(btrim(u.display_name), '')
                                              FROM user_accounts u
                                             WHERE u.id::text = %s), ''), %s
             FROM crm_people p
            WHERE p.tenant_id = %s AND p.id = %s AND p.deleted_at IS NULL
           ON CONFLICT (tenant_id, source_table, source_id) DO NOTHING""",
        (
            decision_id,
            label,
            item.decided_by,
            Json({"room_id": item.room_id, "item_id": item.id}),
            item.tenant_id,
            item.crm_person_id,
        ),
    )


def _list_decisions(tenant_id: str, room_id: str, item_id: str) -> list[dict[str, Any]]:
    with get_connection(read_only=True) as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT * FROM room_review_decisions "
            "WHERE tenant_id = %s AND room_id = %s AND item_id = %s "
            "ORDER BY created_at DESC",
            (tenant_id, room_id, item_id),
        )
        return [dict(r) for r in cur.fetchall()]


def _validate_linked_action(tenant_id: str, room_id: str, action_id: str) -> None:
    """Require any linked ``operation_action_id`` to belong to this review workspace.

    Prevents a prompt-injected or buggy agent from attaching an unrelated
    tenant action (e.g. an admin action or another user's draft) to a shared
    review item.
    """
    with get_connection(read_only=True) as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT room_id FROM operation_actions WHERE tenant_id = %s AND id = %s",
            (tenant_id, action_id),
        )
        row = cur.fetchone()
    if row is None or str(row.get("room_id") or "") != room_id:
        raise ValueError(
            "linked operation_action_id must exist in this tenant and belong to this review workspace"
        )


def _member_rule(
    tenant_id: str, room_id: str, item_id: str, member_uid: str
) -> Callable[[Any, dict[str, Any]], dict[str, Any] | None]:
    """Whether this member may decide the draft linked to this item, asked under its row lock."""

    def _check_review_member(lock_cur: Any, row: dict[str, Any]) -> dict[str, Any] | None:
        from robothor.rooms.approvals import MEMBER_DECIDABLE_KINDS

        if str(row.get("room_id") or "") != room_id:
            return None
        lock_cur.execute(
            "SELECT r.settings FROM room_review_items i "
            "JOIN rooms r ON r.tenant_id = i.tenant_id AND r.id = i.room_id "
            "JOIN room_members m ON m.tenant_id = r.tenant_id AND m.room_id = r.id "
            "WHERE i.tenant_id = %s AND i.id = %s AND i.room_id = %s "
            "AND i.operation_action_id = %s "
            "AND r.kind = 'review' AND r.archived_at IS NULL "
            "AND m.user_id = %s",
            (tenant_id, item_id, room_id, row["id"], member_uid),
        )
        r_row = lock_cur.fetchone()
        if r_row is None:
            return None
        settings = r_row.get("settings") or {}
        room_allowed_kinds = settings.get("member_decidable_action_kinds") or ()
        kind = str(row.get("kind") or "")
        is_default_member_kind = kind in MEMBER_DECIDABLE_KINDS and row.get("proposed_by") is None
        is_operator_allowed_kind = kind in room_allowed_kinds
        if not (is_default_member_kind or is_operator_allowed_kind):
            return None
        return {"review_workspace": True, "room_id": room_id, "item_id": item_id}

    return _check_review_member


def _settle_linked_action(
    tenant_id: str,
    room_id: str,
    item: ReviewItem,
    schema: Mapping[str, Any],
    action_spec: Mapping[str, Any],
    reason: str,
    actor_str: str,
    *,
    cur: Any,
) -> dict[str, Any] | None:
    """Carry a decision on ``item`` to its linked draft, or refuse the decision.

    Everything here runs under the draft's row lock, in the transaction that
    changes the item, so a refusal leaves both as they were. Returns the
    approval to announce, if any.
    """
    action_id = str(item.operation_action_id)
    if action_spec.get("approves_action"):
        return _decide_linked_action(
            tenant_id, room_id, item.id, action_id, True, actor_str, cur=cur
        )
    cancels = bool(action_spec.get("cancels_action"))
    cur.execute(
        "SELECT id, kind, status, proposed_by, room_id FROM operation_actions "
        "WHERE tenant_id = %s AND id = %s FOR UPDATE",
        (tenant_id, action_id),
    )
    draft = cur.fetchone()
    status = draft["status"] if draft else None
    if status in _DRAFT_LIVE and (cancels or _takes_back(schema, action_spec)):
        if status != "approved":
            gone = "is being carried out" if status == "executing" else "has already gone out"
            raise DraftNotUndoable(
                f"This draft {gone}, so it can no longer be taken back. Nothing was changed."
            )
        if not cancels:
            raise DraftNotUndoable(
                "This draft is already approved. Reject it first if it should not go out. "
                "Nothing was changed."
            )
        if actor_str.startswith("member:"):
            rule = _member_rule(tenant_id, room_id, item.id, actor_str.partition(":")[2])
            if rule(cur, dict(draft)) is None:
                raise NotPermitted("The member rule does not allow undoing this approval")
    if cancels:
        _cancel_linked_action(
            tenant_id,
            action_id,
            reason,
            actor_str,
            room_id=room_id,
            item_id=item.id,
            cur=cur,
            for_decision=True,
        )
    return None


def _takes_back(schema: Mapping[str, Any], action_spec: Mapping[str, Any]) -> bool:
    """Whether the action leaves the item undecided again, or where a refusal would."""
    target = action_spec["next_status"]
    return _status_needs_decision(schema, str(target)) or any(
        a.get("cancels_action") and a["next_status"] == target for a in schema.get("actions", ())
    )


def _decide_linked_action(
    tenant_id: str,
    room_id: str,
    item_id: str,
    action_id: str,
    approved: bool,
    actor_str: str,
    *,
    cur: Any = None,
) -> dict[str, Any] | None:
    ops = Operations(tenant_id)
    if cur is not None:
        cur.execute(
            "SELECT room_id FROM operation_actions WHERE tenant_id = %s AND id = %s FOR UPDATE",
            (tenant_id, action_id),
        )
        bound_row = cur.fetchone()
        if bound_row is None or str(bound_row.get("room_id") or "") != room_id:
            raise NotPermitted(
                "Linked action is not bound to this review workspace and cannot be decided here"
            )
    if actor_str.startswith("member:"):
        return ops.decide(
            action_id,
            approved,
            actor_str,
            member_check=_member_rule(tenant_id, room_id, item_id, actor_str.partition(":")[2]),
            shared_workspace_member=True,
            cur=cur,
            announce=cur is None,
        )
    return ops.decide(action_id, approved, actor_str, cur=cur, announce=cur is None)


def _cancel_linked_action(
    tenant_id: str,
    action_id: str,
    reason: str,
    actor_str: str,
    *,
    room_id: str | None = None,
    item_id: str | None = None,
    cur: Any = None,
    for_decision: bool = False,
) -> None:
    ops = Operations(tenant_id)
    if cur is not None:
        cur.execute(
            "SELECT status, proposed_by, room_id, expires_at FROM operation_actions "
            "WHERE tenant_id = %s AND id = %s FOR UPDATE",
            (tenant_id, action_id),
        )
        row = cur.fetchone()
    else:
        row = ops.get_action(action_id)
    if row is None or row.get("status") not in {"review", "approved"}:
        return
    if not for_decision and row.get("status") != "review":
        # Automated refreshes may never cancel a draft a human has already approved.
        return
    if room_id is not None and str(row.get("room_id") or "") != room_id:
        if for_decision:
            raise NotPermitted(
                "Linked action is not bound to this review workspace and cannot be cancelled here"
            )
        return
    expires_at = row.get("expires_at")
    is_expired = False
    if isinstance(expires_at, datetime):
        exp = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=UTC)
        is_expired = exp <= datetime.now(UTC)
    # For a review decision rejecting a still-pending, unexpired draft, settle via
    # Operations.decide(approved=False) so member authorization, room binding, and audit match
    # Approve symmetrically. Already-expired drafts fall through to cancel_action (no expiry check)
    # so reviewers can always close items whose drafts timed out.
    if for_decision and row.get("status") == "review" and room_id and item_id and not is_expired:
        _decide_linked_action(tenant_id, room_id, item_id, action_id, False, actor_str, cur=cur)
        return
    proposed_by = row.get("proposed_by")
    if for_decision and room_id:
        ops.cancel_action(action_id, reason, actor=actor_str, cur=cur, room_id=room_id)
    elif proposed_by:
        ops.cancel_action(action_id, reason, proposed_by=proposed_by, cur=cur, room_id=room_id)
    else:
        ops.cancel_action(action_id, reason, actor=actor_str, cur=cur, room_id=room_id)


def _publish_event(stream: str, event_type: str, payload: dict[str, Any], tenant_id: str) -> None:
    try:
        bus.publish(stream, event_type, payload, tenant_id=tenant_id)
    except Exception:  # noqa: BLE001 — best-effort real-time notification
        logger.debug("failed publishing %s for room %s", event_type, payload.get("room_id"))


# ─── public domain operations ────────────────────────────────────────────


def action_expiry_seconds(room: Any) -> int:
    """Default expiry (seconds) for pending actions proposed in a review room."""
    settings = getattr(room, "settings", None) or {}
    raw = settings.get("default_action_expiry_seconds")
    if (
        isinstance(raw, int)
        and not isinstance(raw, bool)
        and MIN_ACTION_EXPIRY_SECONDS <= raw <= MAX_ACTION_EXPIRY_SECONDS
    ):
        return raw
    return DEFAULT_ACTION_EXPIRY_SECONDS


def _require_review_room(tenant_id: str, room_id: str) -> tuple[Any, dict[str, Any]]:
    room = dal.get_room(tenant_id, room_id)
    if room is None or room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    schema = room.settings.get("review_schema")
    if not isinstance(schema, Mapping):
        raise ValueError("review workspace has no review_schema configured")
    return room, dict(schema)


def _status_needs_decision(schema: Mapping[str, Any], status: str) -> bool:
    for st in schema.get("statuses", ()):
        if st["id"] == status:
            return bool(st.get("needs_decision", False))
    raise ValueError(f"unknown review status {status!r}")


def _default_initial_status(schema: Mapping[str, Any]) -> str:
    for st in schema.get("statuses", ()):
        if st.get("needs_decision"):
            return str(st["id"])
    return str(schema["statuses"][0]["id"])


def _action_next_statuses(schema: Mapping[str, Any]) -> set[str]:
    return {
        str(a["next_status"])
        for a in schema.get("actions", ())
        if isinstance(a, Mapping) and a.get("next_status")
    }


def upsert_item(
    tenant_id: str,
    room_id: str,
    *,
    external_key: str,
    title: str,
    subtitle: str = "",
    status: str | None = None,
    priority_score: float | None = None,
    fields: Mapping[str, Any] | None = None,
    suggested_fields: Mapping[str, Any] | None = None,
    sections: list[dict[str, Any]] | None = None,
    crm_person_id: str | None = None,
    crm_company_id: str | None = None,
    operation_action_id: str | None | Any = _UNSET,
    preserve_human_fields: bool = True,
    allow_editable_fields: bool = False,
    allow_terminal_status: bool = False,
) -> ReviewItem:
    """Create or refresh an item in a review workspace.

    Preserves human-confirmed editable fields and already-recorded human
    decisions across automated refreshes, refuses agent attempts to write
    editable fields (unless ``allow_editable_fields=True``) or decision-only
    statuses on undecided items, verifies any linked ``operation_action_id``
    belongs to this review workspace, keeps an existing linked action when
    ``operation_action_id`` is omitted, and uses an optimistic ``rev`` guard
    with retry so refreshes never clobber concurrent human decisions.
    """
    if not isinstance(external_key, str) or not external_key.strip():
        raise ValueError("external_key is required")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("title is required")

    room, schema = _require_review_room(tenant_id, room_id)
    clean_sections = validate_sections(sections)
    person_id = canonical_uuid(crm_person_id) if crm_person_id else None
    company_id = canonical_uuid(crm_company_id) if crm_company_id else None

    explicit_action = operation_action_id is not _UNSET
    if explicit_action and operation_action_id is not None:
        parsed_action = canonical_uuid(operation_action_id)
        if parsed_action is None:
            raise ValueError("operation_action_id must be a valid UUID")
        _validate_linked_action(tenant_id, room.id, parsed_action)
        requested_action_id: str | None = parsed_action
    else:
        requested_action_id = None

    initial_status = _default_initial_status(schema)
    decision_targets = _action_next_statuses(schema)
    editable_keys = {ef["key"] for ef in schema.get("editable_fields", ())}

    for attempt in range(3):
        existing = _fetch_item_by_key(tenant_id, room.id, external_key.strip())

        upstream_override = False
        if existing is not None and existing.decided_at is not None:
            # Preserve the human reviewer's recorded decision across automated refreshes,
            # except when a trusted adapter (`allow_terminal_status=True`) projects a terminal
            # upstream outcome (needs_decision=False) over a non-terminal Hold so settled
            # records clear from "Needs decision" and the Inbox rollup.
            incoming_status = (
                str(status).strip() if status is not None and str(status).strip() else None
            )
            if (
                allow_terminal_status
                and existing.needs_decision
                and incoming_status is not None
                and not _status_needs_decision(schema, incoming_status)
            ):
                effective_status = incoming_status
                needs_decision = False
                upstream_override = True
            else:
                effective_status = existing.status
                needs_decision = existing.needs_decision
        else:
            if status is None or not str(status).strip():
                effective_status = existing.status if existing is not None else initial_status
            else:
                effective_status = str(status).strip()
            needs_decision = _status_needs_decision(schema, effective_status)
            if not allow_terminal_status and (
                not needs_decision
                or (effective_status in decision_targets and effective_status != initial_status)
            ):
                raise ValueError(
                    f"agents cannot set decision status {effective_status!r}; "
                    "decisions must be recorded by a human reviewer"
                )

        merged_fields = dict(fields or {})
        if not allow_editable_fields:
            for key in editable_keys:
                merged_fields.pop(key, None)
        if existing is not None and preserve_human_fields:
            for key in editable_keys:
                if key in existing.fields and (
                    not allow_editable_fields or key not in merged_fields
                ):
                    merged_fields[key] = existing.fields[key]

        item_closed = (
            existing is not None and existing.decided_at is not None and not existing.needs_decision
        )
        if item_closed and existing is not None:
            # Never detach or supersede the linked action on a closed (non-pending) decided item.
            effective_action_id = existing.operation_action_id
        else:
            effective_action_id = (
                requested_action_id
                if explicit_action
                else (existing.operation_action_id if existing else None)
            )

        item = ReviewItem(
            tenant_id=tenant_id,
            id=existing.id if existing else str(uuid.uuid4()),
            room_id=room.id,
            external_key=external_key.strip(),
            item_kind=str(schema["item_kind"]),
            title=title.strip(),
            subtitle=(subtitle or "").strip(),
            status=effective_status,
            needs_decision=needs_decision,
            priority_score=float(priority_score) if priority_score is not None else None,
            fields=merged_fields,
            suggested_fields=dict(suggested_fields or {}),
            sections=clean_sections,
            crm_person_id=person_id
            if person_id is not None
            else (existing.crm_person_id if existing else None),
            crm_company_id=company_id
            if company_id is not None
            else (existing.crm_company_id if existing else None),
            operation_action_id=effective_action_id,
            rev=(existing.rev + 1) if existing else 1,
            decided_by=None if upstream_override else (existing.decided_by if existing else None),
            decided_at=None if upstream_override else (existing.decided_at if existing else None),
        )
        try:
            saved = (
                _save_item(item, expected_rev=existing.rev)
                if existing is not None
                else _save_item(item)
            )
        except RevisionConflict:
            if attempt == 2:
                raise
            continue

        if (
            explicit_action
            and existing is not None
            and not item_closed
            and existing.operation_action_id
            and effective_action_id != existing.operation_action_id
        ):
            try:
                _cancel_linked_action(
                    tenant_id,
                    existing.operation_action_id,
                    "superseded by updated review item",
                    "system:review_refresh",
                    room_id=room.id,
                )
            except Conflict:
                logger.debug(
                    "superseded linked action %s already settled", existing.operation_action_id
                )

        _publish_event(
            "agent",
            "room.review_item",
            {
                "room_id": room.id,
                "tenant_id": tenant_id,
                "item_id": saved.id,
                "external_key": saved.external_key,
                "status": saved.status,
                "rev": saved.rev,
            },
            tenant_id=tenant_id,
        )
        return saved
    raise RevisionConflict(0)


@dataclass(frozen=True)
class ReviewPage:
    """Some of a list's items, with what the whole list holds."""

    items: list[ReviewItem]
    #: Every item that matches, on this page or not.
    total: int
    #: The same, by status.
    counts: dict[str, int]


def list_items(actor: Actor, room_id: str, **query: Any) -> list[ReviewItem]:
    """The items of one :func:`page_items`."""
    return page_items(actor, room_id, **query).items


def page_items(
    actor: Actor,
    room_id: str,
    *,
    filters: list[dict[str, Any]] | None = None,
    sort: list[dict[str, Any]] | None = None,
    search: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> ReviewPage:
    """One page of the matching items, with true totals.

    With no ``sort`` asked for, items that still need a decision come first.
    """
    room = access.require(actor, room_id, "read")
    if room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    schema = dict(room.settings.get("review_schema") or {})
    items = _list_room_items(actor.tenant_id, room.id)
    matching = apply_query(items, schema, filters=filters, sort=sort, search=search)
    if not sort:
        matching.sort(key=lambda it: not it.needs_decision)
    start = max(0, offset)
    return ReviewPage(
        items=matching[start : start + max(1, min(limit, 500))],
        total=len(matching),
        counts=dict(Counter(it.status for it in matching)),
    )


def get_item(actor: Actor, room_id: str, item_id: str) -> tuple[ReviewItem, list[dict[str, Any]]]:
    room = access.require(actor, room_id, "read")
    if room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    item = _fetch_item(actor.tenant_id, room.id, item_id)
    if item is None:
        raise RoomNotFound(f"review item {item_id!r} not found")
    decisions = _list_decisions(actor.tenant_id, room.id, item.id)
    return item, decisions


def _execute_decision_tx(
    *,
    actor: Actor,
    room_id: str,
    item_id: str,
    schema: Mapping[str, Any],
    action_spec: Mapping[str, Any],
    action_id: str,
    expected_rev: int,
    clean_reason: str,
    field_updates: Mapping[str, Any] | None,
    actor_str: str,
    allow_linked_action_approval: bool = True,
) -> tuple[ReviewItem, ReviewItem, dict[str, Any], dict[str, Any] | None]:
    """Lock the item row, validate revision/fields, update item + decision + linked action in one transaction."""
    iid = canonical_uuid(item_id)
    if iid is None:
        raise RoomNotFound(f"review item {item_id!r} not found")
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT set_config('app.tenant_id', %s, true)", (actor.tenant_id,))
        cur.execute(
            "SELECT * FROM room_review_items "
            "WHERE tenant_id = %s AND room_id = %s AND id = %s FOR UPDATE",
            (actor.tenant_id, room_id, iid),
        )
        row = cur.fetchone()
        if row is None:
            raise RoomNotFound(f"review item {item_id!r} not found")
        item = _row_to_item(row)
        if item.rev != expected_rev:
            raise RevisionConflict(item.rev)
        if (
            not allow_linked_action_approval
            and action_spec.get("approves_action")
            and item.operation_action_id
        ):
            raise ReviewRefused(
                "Items with a linked draft must be approved individually after reviewing "
                "the exact action payload"
            )

        updated, field_changes = _build_updated_item(
            item,
            schema=schema,
            action_spec=action_spec,
            action_id=action_id,
            actor_user_id=actor.user_id,
            field_updates=field_updates,
        )

        decision_row = _record_decision(
            updated,
            action_id=action_id,
            from_status=item.status,
            to_status=updated.status,
            decided_by=actor.user_id,
            reason=clean_reason,
            field_changes=field_changes,
            operation_action_id=item.operation_action_id,
            cur=cur,
        )
        _record_history(cur, updated, schema, str(decision_row["id"]))

        approval_notice = (
            _settle_linked_action(
                actor.tenant_id,
                room_id,
                item,
                schema,
                action_spec,
                clean_reason or f"review action {action_id}",
                actor_str,
                cur=cur,
            )
            if item.operation_action_id
            else None
        )
        conn.commit()
    return item, updated, decision_row, approval_notice


def _build_updated_item(
    item: ReviewItem,
    *,
    schema: Mapping[str, Any],
    action_spec: Mapping[str, Any],
    action_id: str,
    actor_user_id: str,
    field_updates: Mapping[str, Any] | None,
) -> tuple[ReviewItem, dict[str, Any]]:
    editable_by_key = {ef["key"]: ef for ef in schema.get("editable_fields", ())}
    new_fields = dict(item.fields)
    field_changes: dict[str, Any] = {}
    for key, val in (field_updates or {}).items():
        if key not in editable_by_key:
            raise ValueError(f"field {key!r} is not human-editable in this workspace")
        spec = editable_by_key[key]
        if "options" in spec and val is not None and val not in spec["options"]:
            raise ReviewRefused(f"{spec['label']} is not one of its options.", field=key)
        if new_fields.get(key) != val:
            field_changes[key] = {"from": new_fields.get(key), "to": val}
            new_fields[key] = val

    for req_key in action_spec.get("requires_fields", ()):
        if new_fields.get(req_key) is None or new_fields.get(req_key) == "":
            label = editable_by_key.get(req_key, {}).get("label") or req_key
            raise ReviewRefused(f"{label} is required.", field=str(req_key))

    next_status = str(action_spec["next_status"])
    needs_decision = _status_needs_decision(schema, next_status)
    updated = ReviewItem(
        tenant_id=item.tenant_id,
        id=item.id,
        room_id=item.room_id,
        external_key=item.external_key,
        item_kind=item.item_kind,
        title=item.title,
        subtitle=item.subtitle,
        status=next_status,
        needs_decision=needs_decision,
        priority_score=item.priority_score,
        fields=new_fields,
        suggested_fields=item.suggested_fields,
        sections=item.sections,
        crm_person_id=item.crm_person_id,
        crm_company_id=item.crm_company_id,
        operation_action_id=item.operation_action_id,
        rev=item.rev + 1,
        decided_by=actor_user_id,
        decided_at=datetime.now(UTC),
        created_at=item.created_at,
        updated_at=datetime.now(UTC),
    )
    return updated, field_changes


def decide_item(
    actor: Actor,
    room_id: str,
    item_id: str,
    *,
    action_id: str,
    expected_rev: int,
    reason: str = "",
    field_updates: Mapping[str, Any] | None = None,
    allow_linked_action_approval: bool = True,
) -> tuple[ReviewItem, dict[str, Any]]:
    """Record a human decision on a review item.

    Enforces: human actor with ``decide_review`` access on the room, fixed
    ``action_id`` from ``review_schema``, optimistic ``expected_rev`` lock
    checked under ``SELECT ... FOR UPDATE``, required human-confirmed fields
    (never AI ``suggested_fields``), required reason, and single-transaction
    atomic approval/cancellation of any linked room-bound ``operation_action``.
    """
    if actor.is_service:
        raise RoomNotFound("review decisions require a signed-in human")
    room = access.require(actor, room_id, "decide_review")
    if room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    schema = room.settings.get("review_schema")
    if not isinstance(schema, Mapping):
        raise ValueError("review workspace has no review_schema configured")

    action_spec = next((a for a in schema.get("actions", ()) if a["id"] == action_id), None)
    if action_spec is None:
        raise ValueError(f"unknown review action {action_id!r}")
    if isinstance(expected_rev, bool) or not isinstance(expected_rev, int):
        raise ValueError("expected_rev must be an integer")

    clean_reason = (reason or "").strip()
    if action_spec.get("requires_reason") and not clean_reason:
        raise ReviewRefused("A reason is required.", field="reason")

    actor_str = (
        f"operator:{actor.user_id}" if actor.role in _OPERATOR_ROLES else f"member:{actor.user_id}"
    )

    item, updated, decision_row, approval_notice = _execute_decision_tx(
        actor=actor,
        room_id=room.id,
        item_id=item_id,
        schema=schema,
        action_spec=action_spec,
        action_id=action_id,
        expected_rev=expected_rev,
        clean_reason=clean_reason,
        field_updates=field_updates,
        actor_str=actor_str,
        allow_linked_action_approval=allow_linked_action_approval,
    )

    if approval_notice is not None:
        Operations(actor.tenant_id)._announce_approval(
            approval_notice["action_id"],
            approval_notice["kind"],
            approval_notice["proposed_by"],
            actor_str,
        )

    field_changes = dict(decision_row.get("field_changes") or {})
    event_payload = {
        "room_id": room.id,
        "tenant_id": actor.tenant_id,
        "item_id": updated.id,
        "external_key": updated.external_key,
        "item_kind": updated.item_kind,
        "action_id": action_id,
        "from_status": item.status,
        "to_status": updated.status,
        "decided_by": actor.user_id,
        "actor": actor_str,
        "reason": clean_reason,
        "fields": updated.fields,
        "field_changes": field_changes,
        "operation_action_id": updated.operation_action_id,
        "rev": updated.rev,
    }
    _publish_event("agent", "room.review_decision", event_payload, tenant_id=actor.tenant_id)
    _publish_event("agent", "room.review_item", event_payload, tenant_id=actor.tenant_id)
    return updated, decision_row


def refusal_text(exc: Exception) -> str:
    """Why a decision was refused, in fixed words: an exception's own never leave here."""
    if isinstance(exc, ReviewRefused | DraftNotUndoable):
        return str(exc.args[0])
    if isinstance(exc, NotPermitted):
        return "Deciding this draft needs an owner or admin, or a workspace that allows it."
    if isinstance(exc, Conflict):
        return "The linked draft is missing, expired, or already decided."
    if isinstance(exc, RoomNotFound):
        return "This item was not found."
    return "This item could not be decided."


def bulk_decide_items(
    actor: Actor,
    room_id: str,
    *,
    items: list[dict[str, Any]],
    action_id: str,
    reason: str = "",
    field_updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record a human decision across up to ``MAX_BULK_DECIDE_ITEMS`` items.

    Human-only: service/agent actors and viewers are refused with
    ``RoomForbidden``. Delegates every entry to ``decide_item`` so each item
    retains its optimistic ``rev`` lock, required-field and reason checks,
    atomic linked-action settlement, and immutable decision audit row.
    Per-item revision conflicts and validation errors are returned without
    aborting the remaining items in the batch.
    """
    if actor.is_service or actor.role in {"service", "agent"}:
        raise RoomForbidden("review decisions require a signed-in human")
    room = access.require(actor, room_id, "decide_review")
    if room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    schema = room.settings.get("review_schema")
    if not isinstance(schema, Mapping):
        raise ValueError("review workspace has no review_schema configured")
    if not isinstance(items, list) or not items:
        raise ValueError("items must be a non-empty list")
    if len(items) > MAX_BULK_DECIDE_ITEMS:
        raise ValueError(f"cannot bulk decide more than {MAX_BULK_DECIDE_ITEMS} items per request")
    if not any(a["id"] == action_id for a in schema.get("actions", ())):
        raise ValueError(f"unknown review action {action_id!r}")

    decided: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for entry in items:
        if not isinstance(entry, Mapping):
            errors.append({"item_id": "", "error": "each entry must be an object"})
            continue
        raw_id = entry.get("item_id")
        item_id = str(raw_id).strip() if isinstance(raw_id, str) else ""
        expected_rev = entry.get("expected_rev")
        if not item_id or isinstance(expected_rev, bool) or not isinstance(expected_rev, int):
            errors.append(
                {
                    "item_id": item_id,
                    "error": "each entry requires item_id and integer expected_rev",
                }
            )
            continue
        try:
            updated, decision_row = decide_item(
                actor,
                room_id,
                item_id,
                action_id=action_id,
                expected_rev=expected_rev,
                reason=reason,
                field_updates=field_updates,
                allow_linked_action_approval=False,
            )
        except RevisionConflict as exc:
            conflicts.append(
                {
                    "item_id": item_id,
                    "expected_rev": expected_rev,
                    "current_rev": int(exc.current_rev),
                }
            )
        except (RoomNotFound, ValueError) as exc:
            errors.append({"item_id": item_id, "error": refusal_text(exc)})
        else:
            decided.append({"item_id": updated.id, "item": updated, "decision": decision_row})

    return {"decided": decided, "conflicts": conflicts, "errors": errors}


# ─── saved views ─────────────────────────────────────────────────────────


def list_views(actor: Actor, room_id: str) -> list[ReviewView]:
    room = access.require(actor, room_id, "read")
    if room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    with get_connection(read_only=True) as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT * FROM room_review_views "
            "WHERE tenant_id = %s AND room_id = %s AND (shared = TRUE OR created_by = %s) "
            "ORDER BY is_default DESC, shared DESC, name ASC",
            (actor.tenant_id, room.id, actor.user_id),
        )
        return [_row_to_view(r) for r in cur.fetchall()]


def create_view(
    actor: Actor,
    room_id: str,
    *,
    name: str,
    filters: list[dict[str, Any]] | None = None,
    sort: list[dict[str, Any]] | None = None,
    columns: list[str] | None = None,
    shared: bool = False,
    is_default: bool = False,
) -> ReviewView:
    room = access.require(actor, room_id, "manage_views")
    if room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    if shared or is_default:
        access.require(actor, room_id, "edit_definition")
    clean_name = (name or "").strip()
    if not clean_name or len(clean_name) > 120:
        raise ValueError("view name must be 1..120 characters")
    schema = dict(room.settings.get("review_schema") or {})
    clean_filters = validate_filters(filters, schema)
    clean_sort = validate_sort(sort, schema)
    valid_cols = {c["key"] for c in schema.get("columns", ())}
    clean_cols = [c for c in (columns or []) if c in valid_cols]
    vid = str(uuid.uuid4())
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        if is_default:
            cur.execute(
                "UPDATE room_review_views SET is_default = FALSE "
                "WHERE tenant_id = %s AND room_id = %s AND shared = %s",
                (actor.tenant_id, room.id, shared),
            )
        cur.execute(
            """INSERT INTO room_review_views
               (tenant_id, id, room_id, name, filters, sort, columns, shared, is_default, created_by)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING *""",
            (
                actor.tenant_id,
                vid,
                room.id,
                clean_name,
                Json(clean_filters),
                Json(clean_sort),
                Json(clean_cols),
                shared,
                is_default,
                actor.user_id,
            ),
        )
        saved = _row_to_view(cur.fetchone())
        conn.commit()
    return saved


def update_view(
    actor: Actor,
    room_id: str,
    view_id: str,
    *,
    name: str | None = None,
    filters: list[dict[str, Any]] | None = None,
    sort: list[dict[str, Any]] | None = None,
    columns: list[str] | None = None,
    shared: bool | None = None,
    is_default: bool | None = None,
) -> ReviewView:
    room = access.require(actor, room_id, "manage_views")
    if room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    vid = canonical_uuid(view_id)
    if vid is None:
        raise RoomNotFound("view not found")
    schema = dict(room.settings.get("review_schema") or {})
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT * FROM room_review_views WHERE tenant_id = %s AND room_id = %s AND id = %s",
            (actor.tenant_id, room.id, vid),
        )
        row = cur.fetchone()
        if row is None:
            raise RoomNotFound("view not found")
        if str(row["created_by"]) != actor.user_id or row["shared"] or shared or is_default:
            access.require(actor, room_id, "edit_definition")
        new_name = (name if name is not None else row["name"]).strip()
        if not new_name or len(new_name) > 120:
            raise ValueError("view name must be 1..120 characters")
        new_filters = (
            validate_filters(filters, schema) if filters is not None else list(row["filters"] or [])
        )
        new_sort = validate_sort(sort, schema) if sort is not None else list(row["sort"] or [])
        valid_cols = {c["key"] for c in schema.get("columns", ())}
        new_cols = (
            [c for c in columns if c in valid_cols]
            if columns is not None
            else list(row["columns"] or [])
        )
        new_shared = bool(row["shared"]) if shared is None else bool(shared)
        new_default = bool(row["is_default"]) if is_default is None else bool(is_default)
        cur.execute(
            """UPDATE room_review_views
               SET name = %s, filters = %s, sort = %s, columns = %s,
                   shared = %s, is_default = %s, updated_at = now()
               WHERE tenant_id = %s AND room_id = %s AND id = %s
               RETURNING *""",
            (
                new_name,
                Json(new_filters),
                Json(new_sort),
                Json(new_cols),
                new_shared,
                new_default,
                actor.tenant_id,
                room.id,
                vid,
            ),
        )
        saved = _row_to_view(cur.fetchone())
        conn.commit()
    return saved


def delete_view(actor: Actor, room_id: str, view_id: str) -> None:
    room = access.require(actor, room_id, "manage_views")
    if room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    vid = canonical_uuid(view_id)
    if vid is None:
        raise RoomNotFound("view not found")
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT created_by, shared FROM room_review_views "
            "WHERE tenant_id = %s AND room_id = %s AND id = %s",
            (actor.tenant_id, room.id, vid),
        )
        row = cur.fetchone()
        if row is None:
            raise RoomNotFound("view not found")
        if str(row["created_by"]) != actor.user_id or row["shared"]:
            access.require(actor, room_id, "edit_definition")
        cur.execute(
            "DELETE FROM room_review_views WHERE tenant_id = %s AND room_id = %s AND id = %s",
            (actor.tenant_id, room.id, vid),
        )
        conn.commit()


# ─── Inbox single-line rollup ────────────────────────────────────────────


def inbox_summaries(actor: Actor) -> list[dict[str, Any]]:
    """One rollup entry per readable non-archived review workspace with items
    needing a decision — prevents flooding Inbox with per-item cards."""
    if actor.is_service:
        return []
    is_admin = actor.role in _OPERATOR_ROLES
    with get_connection(read_only=True) as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        if is_admin:
            cur.execute(
                """SELECT r.id AS room_id, r.title,
                          COUNT(i.id)::int AS pending_count,
                          MAX(i.updated_at) AS latest_at
                   FROM rooms r
                   JOIN room_review_items i
                     ON i.tenant_id = r.tenant_id AND i.room_id = r.id
                   WHERE r.tenant_id = %s
                     AND r.kind = 'review'
                     AND r.archived_at IS NULL
                     AND i.needs_decision = TRUE
                   GROUP BY r.id, r.title
                   HAVING COUNT(i.id) > 0
                   ORDER BY MAX(i.updated_at) DESC""",
                (actor.tenant_id,),
            )
        else:
            cur.execute(
                """SELECT r.id AS room_id, r.title,
                          COUNT(i.id)::int AS pending_count,
                          MAX(i.updated_at) AS latest_at
                   FROM rooms r
                   JOIN room_members m
                     ON m.tenant_id = r.tenant_id AND m.room_id = r.id AND m.user_id = %s
                   JOIN room_review_items i
                     ON i.tenant_id = r.tenant_id AND i.room_id = r.id
                   WHERE r.tenant_id = %s
                     AND r.kind = 'review'
                     AND r.archived_at IS NULL
                     AND i.needs_decision = TRUE
                   GROUP BY r.id, r.title
                   HAVING COUNT(i.id) > 0
                   ORDER BY MAX(i.updated_at) DESC""",
                (actor.user_id, actor.tenant_id),
            )
        rows = cur.fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        rid = str(row["room_id"])
        count = int(row["pending_count"])
        noun = "item needs" if count == 1 else "items need"
        out.append(
            {
                "kind": "review_summary",
                "id": rid,
                "room_id": rid,
                "run_id": "",
                "agent_id": "",
                "question": f"{row['title']}: {count} {noun} a decision",
                "detail": room_link(rid),
                "pending_count": count,
                "link": room_link(rid),
                "options": [],
                "expires_at": None,
                "created_at": _iso(row.get("latest_at")),
                "mine": True,
            }
        )
    return out


def review_room_ids(tenant_id: str) -> set[str]:
    """Ids of all non-archived ``kind = 'review'`` workspaces in ``tenant_id``."""
    with get_connection(read_only=True) as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT id FROM rooms WHERE tenant_id = %s AND kind = 'review' AND archived_at IS NULL",
            (tenant_id,),
        )
        return {str(r["id"]) for r in cur.fetchall()}


def get_linked_action(tenant_id: str, room_id: str, action_id: str | None) -> dict[str, Any] | None:
    """Return the exact, non-truncated ``operation_actions`` payload bound to this
    review workspace so reviewers see the real payload before authorizing it."""
    if not action_id:
        return None
    row = Operations(tenant_id).get_action(action_id)
    if row is None or str(row.get("room_id") or "") != room_id:
        return None
    return {
        "id": str(row["id"]),
        "kind": str(row.get("kind") or ""),
        "status": str(row.get("status") or ""),
        "payload": dict(row["payload"]) if isinstance(row.get("payload"), Mapping) else {},
        "expiresAt": _iso(row.get("expires_at")),
        "decidedBy": str(row["decided_by"]) if row.get("decided_by") else None,
        "decidedAt": _iso(row.get("decided_at")),
    }


def save_suggested_view(
    actor: Actor,
    room_id: str,
    *,
    filters: list[dict[str, Any]] | None = None,
    sort: list[dict[str, Any]] | None = None,
    search: str = "",
    select_item_id: str | None = None,
    label: str = "",
) -> dict[str, Any]:
    """Persist an agent-suggested filter/sort view scoped to one user in one room."""
    room = access.require(actor, room_id, "read")
    if room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    schema = dict(room.settings.get("review_schema") or {})
    clean_filters = validate_filters(filters, schema)
    clean_sort = validate_sort(sort, schema)
    clean_search = str(search or "")[:200]
    clean_select = canonical_uuid(select_item_id) if select_item_id else None
    clean_label = str(label or "").strip()[:120]
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """INSERT INTO room_review_suggested_views
               (tenant_id, room_id, user_id, filters, sort, search, select_item_id, label, updated_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
               ON CONFLICT (tenant_id, room_id, user_id) DO UPDATE SET
                 filters = EXCLUDED.filters,
                 sort = EXCLUDED.sort,
                 search = EXCLUDED.search,
                 select_item_id = EXCLUDED.select_item_id,
                 label = EXCLUDED.label,
                 updated_at = now()
               RETURNING *""",
            (
                actor.tenant_id,
                room.id,
                actor.user_id,
                Json(clean_filters),
                Json(clean_sort),
                clean_search,
                clean_select,
                clean_label,
            ),
        )
        row = dict(cur.fetchone())
        conn.commit()
    return {
        "filters": list(row["filters"] or []),
        "sort": list(row["sort"] or []),
        "search": str(row.get("search") or ""),
        "selectItemId": str(row["select_item_id"]) if row.get("select_item_id") else None,
        "label": str(row.get("label") or ""),
        "updatedAt": _iso(row.get("updated_at")),
    }


def get_suggested_view(actor: Actor, room_id: str) -> dict[str, Any] | None:
    """Return the signed-in user's current chat-suggested view, if any."""
    room = access.require(actor, room_id, "read")
    if room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    with get_connection(read_only=True) as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT * FROM room_review_suggested_views "
            "WHERE tenant_id = %s AND room_id = %s AND user_id = %s",
            (actor.tenant_id, room.id, actor.user_id),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return {
        "filters": list(row["filters"] or []),
        "sort": list(row["sort"] or []),
        "search": str(row.get("search") or ""),
        "selectItemId": str(row["select_item_id"]) if row.get("select_item_id") else None,
        "label": str(row.get("label") or ""),
        "updatedAt": _iso(row.get("updated_at")),
    }


def clear_suggested_view(actor: Actor, room_id: str) -> None:
    room = access.require(actor, room_id, "read")
    if room.kind != "review":
        raise RoomNotFound(f"review workspace {room_id!r} not found")
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "DELETE FROM room_review_suggested_views "
            "WHERE tenant_id = %s AND room_id = %s AND user_id = %s",
            (actor.tenant_id, room.id, actor.user_id),
        )
        conn.commit()


def review_linked_action_ids(tenant_id: str) -> set[str]:
    """Ids of pending ``operation_actions`` linked to an active review item that needs a decision."""
    with get_connection(read_only=True) as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """SELECT DISTINCT i.operation_action_id
               FROM room_review_items i
               JOIN rooms r ON r.tenant_id = i.tenant_id AND r.id = i.room_id
               WHERE i.tenant_id = %s
                 AND r.kind = 'review'
                 AND r.archived_at IS NULL
                 AND i.needs_decision = TRUE
                 AND i.operation_action_id IS NOT NULL""",
            (tenant_id,),
        )
        return {str(r["operation_action_id"]) for r in cur.fetchall()}
