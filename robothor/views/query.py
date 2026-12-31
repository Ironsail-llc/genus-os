"""One list request: checked, turned into SQL, read, shaped.

``validate_params`` accepts exactly the contract's keys. ``build`` writes the
SQL from ``sources`` and passes every value as a parameter. Nothing a caller
sends is ever part of the text of a statement.
"""

from __future__ import annotations

import math
import re
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

from psycopg2.extras import RealDictCursor

from robothor.crm.records import search_patterns
from robothor.db.connection import get_connection
from robothor.rooms.keys import canonical_uuid
from robothor.views.actions import available
from robothor.views.errors import Faults, InvalidView
from robothor.views.refs import parse_id
from robothor.views.sources import (
    NO_EXTRA,
    Extra,
    Field,
    Linked,
    Source,
    Statement,
    get_source,
    source_for,
    visible_columns,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from robothor.rooms.access import Actor

MAX_FILTERS = 20
MAX_SORT = 3
MAX_IN = 200
MAX_LIMIT = 200
MAX_OFFSET = 100_000
MAX_SEARCH_CHARS = 200
MAX_VALUE_CHARS = 500
DEFAULT_LIMIT = 50
GROUP_LIMIT = 50

_COMPARE = {"eq": "=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
_ORDERED = frozenset({"eq", "neq", "gt", "gte", "lt", "lte", "in", "is_null"})
#: Which operators each field type takes.
OPS: dict[str, frozenset[str]] = {
    "text": frozenset({"eq", "neq", "in", "contains", "is_null"}),
    "badge": frozenset({"eq", "neq", "in", "contains", "is_null"}),
    "number": _ORDERED,
    "date": _ORDERED,
    "boolean": frozenset({"eq", "neq", "is_null"}),
}
ALL_OPS = ("eq", "neq", "gt", "gte", "lt", "lte", "in", "contains", "is_null")
MEASURES = {
    "count": "count(*)",
    "sum": "sum({})",
    "avg": "avg({})",
    "min": "min({})",
    "max": "max({})",
}
BUCKETS = ("day", "week", "month")
#: ``today``, ``now``, ``today-7d``, ``now+1d``: a saved view keeps meaning.
_RELATIVE = re.compile(r"\A(today|now)(?:([+-])(\d{1,4})d)?\Z")


# ─── what a request may say ──────────────────────────────────────────────


def _only(value: Any, allowed: set[str], what: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise InvalidView(f"{what} must be an object of {', '.join(sorted(allowed))}")
    unknown = sorted(str(k) for k in set(value) - allowed)
    if unknown:
        raise InvalidView(f"{what}: unknown {', '.join(unknown)}; use {', '.join(sorted(allowed))}")
    return value


def _text(value: Any, what: str, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise InvalidView(f"{what} must be text of at most {limit} characters")
    if "\x00" in value or any("\ud800" <= ch <= "\udfff" for ch in value):
        raise InvalidView(f"{what} holds a character that cannot be stored")
    return value


def _whole(value: Any, what: str, low: int, high: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise InvalidView(f"{what} must be a whole number from {low} to {high}")
    return value


def _field(source: Source, key: Any, use: str) -> Field:
    field = source.fields.get(key) if isinstance(key, str) else None
    if field is None or (use == "sort" and not field.sortable):
        names = [k for k, f in source.fields.items() if use != "sort" or f.sortable]
        raise InvalidView(f"{source.name} has no field {key!r} to {use} by; use {', '.join(names)}")
    return field


def _moment(value: Any, what: str) -> str:
    text = _text(value, what, 40)
    if _RELATIVE.match(text):
        return text
    try:
        if not 1900 <= datetime.fromisoformat(text).year <= 2200:
            raise ValueError("outside the calendar this compares")
    except ValueError as exc:
        raise InvalidView(
            f"{what} must be a date such as 2030-01-31, or today, today-7d, now"
        ) from exc
    return text


def _value(source: Source, field: Field, value: Any) -> Any:
    what = f"the value for {field.key}"
    if field.type == "date":
        return _moment(value, what)
    if field.type == "boolean":
        if not isinstance(value, bool):
            raise InvalidView(f"{what} must be true or false")
        return value
    if field.type == "number":
        if (
            not isinstance(value, int | float)
            or isinstance(value, bool)
            or not math.isfinite(value)
        ):
            raise InvalidView(f"{what} must be a number")
        if abs(value) > 1e15:
            raise InvalidView(f"{what} is too large")
        return value
    text = _text(value, what, MAX_VALUE_CHARS)
    if field.hidden:  # an id: compared as one
        found = parse_id(source.ref_type, text) if field.key == "id" else canonical_uuid(text)
        if found is None:
            beside = field.key.removesuffix("_id")
            by_name = f"; to match by name use {beside}" if beside in source.fields else ""
            raise InvalidView(f"{what} is not an id{by_name}")
        return found
    if field.options and text not in {known for known, _ in field.options}:
        known = ", ".join(known for known, _ in field.options)
        raise InvalidView(f"{field.key} is never {text!r}; use {known}")
    return text


def _filter(source: Source, item: Any) -> dict[str, Any]:
    given = _only(item, {"field", "op", "value"}, "a filter")
    field = _field(source, given.get("field"), "filter")
    if not field.filterable:
        raise InvalidView(f"{field.key} cannot be filtered")
    op = given.get("op")
    allowed = OPS[field.type] - ({"contains"} if field.hidden else set())
    if not isinstance(op, str) or op not in allowed:
        raise InvalidView(f"{field.key} takes {', '.join(o for o in ALL_OPS if o in allowed)}")
    if op == "is_null":
        value = given.get("value", True)
        if value is None:
            value = True
        if not isinstance(value, bool):
            raise InvalidView("is_null takes true or false")
    elif op == "in":
        raw = given.get("value")
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_IN:
            raise InvalidView(f"in takes a list of 1 to {MAX_IN} values")
        value = [_value(source, field, v) for v in raw]
    elif op == "contains":
        value = _text(given.get("value"), f"the value for {field.key}", MAX_VALUE_CHARS)
    else:
        value = _value(source, field, given.get("value"))
    return {"field": field.key, "op": op, "value": value}


def _group(source: Source, raw: Any) -> dict[str, Any]:
    given = _only(raw, {"field", "measure", "of", "bucket"}, "group")
    measure = given.get("measure", "count")
    if not isinstance(measure, str) or measure not in MEASURES:
        raise InvalidView(f"measure must be one of {', '.join(MEASURES)}")
    out: dict[str, Any] = {"measure": measure}
    if measure != "count":
        of = _field(source, given.get("of"), "measure")
        if of.type != "number":
            raise InvalidView(f"{of.key} is not a number, so it has no {measure}")
        out["of"] = of.key
    elif given.get("of") is not None:
        raise InvalidView("count takes no of")
    if given.get("field") is not None:
        field = _field(source, given["field"], "group")
        if field.hidden or field.sql.startswith("left("):
            raise InvalidView(f"{field.key} cannot be grouped")
        out["field"] = field.key
        if field.type == "date":
            bucket = given.get("bucket", "day")
            if bucket not in BUCKETS:
                raise InvalidView(f"bucket must be one of {', '.join(BUCKETS)}")
            out["bucket"] = bucket
        elif given.get("bucket") is not None:
            raise InvalidView("bucket is for dates")
    elif given.get("bucket") is not None:
        raise InvalidView("bucket needs a date field")
    return out


def _sort(source: Source, item: Any, group: Mapping[str, Any] | None) -> dict[str, Any]:
    by = _only(item, {"field", "dir"}, "a sort")
    direction = by.get("dir", "asc")
    if direction not in ("asc", "desc"):
        raise InvalidView("dir must be asc or desc")
    key = by.get("field")
    if group is None:
        key = _field(source, key, "sort").key
    elif not isinstance(key, str) or key not in {"value", group.get("field")}:
        raise InvalidView("a grouped list sorts by its field or by value")
    return {"field": key, "dir": direction}


def validate_params(source_name: Any, params: Any) -> dict[str, Any]:
    """The request in its full form, or ``InvalidView`` naming what is wrong."""
    source = get_source(source_name)
    faults = Faults()
    allowed = {"filters", "sort", "search", "limit", "offset", "group"}
    given = {} if params is None else params
    with faults.noted():
        _only(given, allowed, "params")
    if not isinstance(given, dict):
        faults.refuse()
    filters = given.get("filters") or []
    if not isinstance(filters, list) or len(filters) > MAX_FILTERS:
        faults.add(f"filters must be a list of at most {MAX_FILTERS} of {{field, op, value}}")
        filters = []
    group = None
    if given.get("group") is not None:
        with faults.noted():
            group = _group(source, given["group"])
    sort = given.get("sort") or []
    if not isinstance(sort, list) or len(sort) > MAX_SORT:
        faults.add(f"sort must be a list of at most {MAX_SORT} of {{field, dir}}")
        sort = []
    out: dict[str, Any] = {"filters": [], "sort": [], "search": ""}
    for item in filters:
        with faults.noted():
            out["filters"].append(_filter(source, item))
    if group is not None or given.get("group") is None:  # else its fields are not known
        for item in sort:
            with faults.noted():
                out["sort"].append(_sort(source, item, group))
    with faults.noted():
        out["search"] = _text(given.get("search") or "", "search", MAX_SEARCH_CHARS)
    with faults.noted():
        default = GROUP_LIMIT if group else DEFAULT_LIMIT
        if group and "bucket" in group:
            default = MAX_LIMIT  # in date order: a short page would hold the oldest
        out["limit"] = _whole(given.get("limit", default), "limit", 1, MAX_LIMIT)
    with faults.noted():
        out["offset"] = _whole(given.get("offset", 0), "offset", 0, MAX_OFFSET)
    faults.refuse()
    if group is not None:
        out["group"] = group
    return out


# ─── SQL ─────────────────────────────────────────────────────────────────


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _resolve_moment(text: str) -> datetime:
    relative = _RELATIVE.match(text)
    if relative:
        now = datetime.now(UTC)
        base = now if relative[1] == "now" else datetime.combine(now.date(), time(), UTC)
        days = int(relative[3] or 0)
        return base + timedelta(days=-days if relative[2] == "-" else days)
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


_DAY = re.compile(r"\A(\d{4}-\d{2}-\d{2}|today(?:[+-]\d{1,4}d)?)\Z")


def _whole_day(column: str, op: str, text: str) -> Statement:
    """A comparison with a day covers all of it: "at most the 31st" includes
    what happened on the 31st."""
    start = _resolve_moment(text)
    end = start + timedelta(days=1)
    inside = f"({column} >= %s AND {column} < %s)"
    return {
        "eq": Statement(inside, (start, end)),
        "neq": Statement(f"({inside} IS NOT TRUE)", (start, end)),
        "gt": Statement(f"{column} >= %s", (end,)),
        "gte": Statement(f"{column} >= %s", (start,)),
        "lt": Statement(f"{column} < %s", (start,)),
        "lte": Statement(f"{column} < %s", (end,)),
    }[op]


#: One of a list of words, in any case, as search and order compare them.
_ANY_CASE = "= ANY(SELECT lower(word) FROM unnest(%s::text[]) word)"


def _on_link(op: str, value: Any) -> Statement:
    """The value on one link. ``neq`` is asked of all links, by its caller."""
    if op == "contains":
        return Statement("{} ILIKE %s", (_like(value),))
    if op == "in":
        return Statement(f"lower({{}}) {_ANY_CASE}", (value,))
    return Statement("lower({}) = lower(%s)", (value,))


def _linked_condition(
    source: Source, linked: Linked, item: Mapping[str, Any], filters: Sequence[Mapping[str, Any]]
) -> Statement:
    op, value = item["op"], item["value"]
    if op == "is_null":
        return Statement(linked.blank if value else f"NOT {linked.blank}")
    test = _on_link(op, value)
    parts, values = [test.sql.format(linked.column)], list(test.values)
    for other in filters:
        beside = source.fields[other["field"]].linked
        if (
            other["field"] in linked.same_link
            and beside is not None
            and op != "neq"
            and other["op"] in ("eq", "in", "contains")
        ):
            also = _on_link(other["op"], other["value"])
            parts.append(also.sql.format(beside.column))
            values.extend(also.values)
    found = f"EXISTS (SELECT 1 {linked.links} AND {' AND '.join(parts)})"  # noqa: S608
    if linked.own:
        # COALESCE: a row with no value of its own does not have this one.
        found = f"({found} OR COALESCE({test.sql.format(linked.own)}, FALSE))"
        values.extend(test.values)
    return Statement(f"NOT {found}" if op == "neq" else found, tuple(values))


def _condition(field: Field, op: str, value: Any) -> Statement:
    column = f"({field.sql})"
    if field.hidden:
        column = f"{column}::text"
    if op == "is_null":
        blank = f"({column} IS NULL OR {column}::text = '')"
        return Statement(blank if value else f"NOT {blank}")
    if op == "contains":
        return Statement(f"{column} ILIKE %s", (_like(value),))
    if field.type == "date" and op == "in":
        days = [_condition(field, "eq", v) for v in value]
        return Statement(
            "(" + " OR ".join(d.sql for d in days) + ")", tuple(v for d in days for v in d.values)
        )
    if field.type == "date":
        if _DAY.match(value):
            return _whole_day(column, op, value)
        value = _resolve_moment(value)
    if field.type == "text" and not field.hidden:
        if op == "in":
            return Statement(f"lower({column}) {_ANY_CASE}", (value,))
        compare = "=" if op == "eq" else "IS DISTINCT FROM"
        return Statement(f"lower({column}) {compare} lower(%s)", (value,))
    if op == "in":
        return Statement(f"{column} = ANY(%s)", (value,))
    if op == "neq":
        return Statement(f"{column} IS DISTINCT FROM %s", (value,))
    return Statement(f"{column} {_COMPARE[op]} %s", (value,))


def _order(field: Field) -> str:
    """Text sorts without regard to case, and a blank counts as missing."""
    if field.order_sql:
        return f"({field.order_sql})"
    if field.type in ("text", "badge"):
        return f"lower(NULLIF(({field.sql})::text, ''))"
    return f"({field.sql})"


def _where(source: Source, scope: Statement, params: Mapping[str, Any]) -> Statement:
    parts, values = [f"({scope.sql})"], list(scope.values)
    for item in params["filters"]:
        field = source.fields[item["field"]]
        condition = (
            _linked_condition(source, field.linked, item, params["filters"])
            if field.linked
            else _condition(field, item["op"], item["value"])
        )
        parts.append(condition.sql)
        values.extend(condition.values)
    if source.search_sql:
        for pattern in search_patterns(params["search"]):
            parts.append(source.search_sql.format(word="%s"))
            values.extend([pattern] * source.search_sql.count("{word}"))
    elif params["search"].strip():
        searched = [f.sql for f in source.fields.values() if f.searched]
        parts.append("(" + " OR ".join(f"({sql}) ILIKE %s" for sql in searched) + ")")
        values.extend([_like(params["search"].strip())] * len(searched))
    return Statement(" AND ".join(parts), tuple(values))


def build(
    actor: Actor, source_name: str, params: Mapping[str, Any], extra: Extra = NO_EXTRA
) -> tuple[Statement, Statement]:
    """``(rows, count)`` for validated ``params``, as ``actor``."""
    source = source_for(actor, source_name)
    base, scope = source.scope(actor, extra)
    where = _where(source, scope, params)
    values = base.values + where.values
    page = (params["limit"], params["offset"])
    group = params.get("group")
    if group is not None:
        measured = MEASURES[group["measure"]].format(
            f"({source.fields[group['of']].sql})" if "of" in group else ""
        )
        if "field" not in group:
            one = f'SELECT {measured} AS "value" FROM {base.sql} WHERE {where.sql}'
            return Statement(one, values), Statement("SELECT 1 AS total")
        field = source.fields[group["field"]]
        expr = f"({field.sql})"
        if "bucket" in group:
            expr = f"date_trunc('{group['bucket']}', {expr} AT TIME ZONE 'UTC')"
        grouped = (
            f'SELECT {expr} AS "key", {measured} AS "value" '
            f"FROM {base.sql} WHERE {where.sql} GROUP BY 1"
        )
        default = [{"field": "value", "dir": "desc"}]
        if "bucket" in group:
            default = [{"field": group["field"], "dir": "asc"}]
        order = [
            f'"{"value" if s["field"] == "value" else "key"}" {s["dir"].upper()} NULLS LAST'
            for s in (params["sort"] or default)
        ]
        return (
            Statement(
                f"{grouped} ORDER BY {', '.join([*order, '1'])} LIMIT %s OFFSET %s", values + page
            ),
            Statement(f"SELECT count(*) AS total FROM ({grouped}) g", values),
        )
    columns = ", ".join(
        f'({f.sql}){"::text" if f.hidden else ""} AS "{f.key}"' for f in source.fields.values()
    )
    chosen = params["sort"] or [{"field": k, "dir": d} for k, d in source.default_sort]
    order = [f"{_order(source.fields[s['field']])} {s['dir'].upper()} NULLS LAST" for s in chosen]
    return (
        Statement(
            f'SELECT {columns}, {source.rev_sql} AS "__rev" FROM {base.sql} WHERE {where.sql} '
            f'ORDER BY {", ".join(order)}, "id" LIMIT %s OFFSET %s',
            values + page,
        ),
        Statement(f"SELECT count(*) AS total FROM {base.sql} WHERE {where.sql}", values),
    )


# ─── the answer ──────────────────────────────────────────────────────────


def _cell(value: Any) -> Any:
    if isinstance(value, datetime) and value.tzinfo:
        value = value.astimezone(UTC)  # not in whatever zone the database is set to
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, UUID):
        return str(value)
    return value


def column_json(field: Field, actions: set[str]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "key": field.key,
        "label": field.label,
        "type": field.type,
        "sortable": field.sortable,
        "filterable": field.filterable,
    }
    if field.options:
        out["options"] = [{"value": v, "label": label} for v, label in field.options]
    if field.edit and field.edit[0] in actions:
        out["edit"] = {"action": field.edit[0], "input": field.edit[1]}
    return out


def run_query(
    actor: Actor, source_name: Any, params: Any, extra: Extra = NO_EXTRA
) -> dict[str, Any]:
    """The rows ``actor`` may see, with the columns and actions they get."""
    source = source_for(actor, source_name)
    checked = validate_params(source.name, params)
    rows_sql, count_sql = build(actor, source.name, checked, extra)
    with get_connection(read_only=True) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(rows_sql.sql, rows_sql.values)
        rows = [dict(r) for r in cur.fetchall()]
        cur.execute(count_sql.sql, count_sql.values or None)
        total = int(cur.fetchone()["total"])
    group = checked.get("group")
    if group is not None:
        return _grouped(source, group, rows, total)
    actions = available(actor, source.ref_type)
    columns = [column_json(f, {a["id"] for a in actions}) for f in visible_columns(source)]
    return {
        "source": source.name,
        "columns": columns,
        "defaultColumns": list(source.default_columns),
        "titleField": source.title_field,
        "dateField": source.date_field,
        "rows": [
            {
                "ref": {"type": source.ref_type, "id": row["id"]},
                "rev": row["__rev"],
                "cells": {c["key"]: _cell(row[c["key"]]) for c in columns},
            }
            for row in rows
        ],
        "total": total,
        "actions": actions,
    }


def _grouped(
    source: Source, group: Mapping[str, Any], rows: list[dict[str, Any]], total: int
) -> dict[str, Any]:
    of = source.fields[group["of"]].label if "of" in group else source.label
    value = {
        "key": "value", "label": of, "type": "number", "sortable": True, "filterable": False,
    }  # fmt: skip
    columns = [value]
    if "field" in group:
        columns.insert(0, column_json(source.fields[group["field"]], set()))
    return {
        "source": source.name,
        "columns": columns,
        "defaultColumns": [c["key"] for c in columns],
        "titleField": group.get("field", "value"),
        "dateField": source.date_field,
        "rows": [
            {
                "ref": None,
                "rev": None,
                "cells": {
                    **({group["field"]: _cell(row["key"])} if "field" in group else {}),
                    "value": _cell(row["value"]),
                },
            }
            for row in rows
        ],
        "total": total,
        "actions": [],
    }
