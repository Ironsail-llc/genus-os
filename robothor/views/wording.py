"""A view as an assistant writes it, put in the contract's words.

Models know what they want and miss the exact shape: ``columns`` beside the
filters, ``jobTitle`` for ``job_title``, a sort with no direction. ``tidy``
rewrites what has one meaning and leaves the rest as it was written, so
``validate_spec`` still refuses it. Nothing is ever dropped: a filter lost here
would show a person more rows than they asked for.

Only the view tools read a view this way. The app sends the contract itself.
"""

from __future__ import annotations

import copy
import re
from typing import TYPE_CHECKING, Any

from robothor.views.query import ALL_OPS
from robothor.views.sources import SOURCES, Field, Source
from robothor.views.spec import COMPONENTS, LIVE_PROPS

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_PARAMS = ("filters", "sort", "search", "limit", "offset", "group")
_PROPS = tuple(dict.fromkeys(key for takes in LIVE_PROPS.values() for key in takes))


def _plain(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", word.lower())


#: Other names a field goes by, per source, as ``_plain`` spells them. The keys
#: and labels of the fields themselves need no entry.
_ALSO: dict[str, dict[str, str]] = {
    "people": {
        "fullname": "name", "surname": "last_name", "title": "job_title", "position": "job_title",
        "companyname": "company", "employer": "company", "organization": "company",
        "emailaddress": "email", "phonenumber": "phone", "mobile": "phone",
        "lastactivity": "last_activity_at", "donotcall": "do_not_contact",
    },
    "companies": {
        "companyname": "name", "url": "domain", "domainname": "domain", "headcount": "employees",
        "employeecount": "employees", "numberofemployees": "employees", "peoplecount": "people",
    },
    "tasks": {
        "name": "title", "task": "title", "description": "body", "assignee": "owner",
        "assignedto": "owner", "duedate": "due_at", "deadline": "due_at",
        "personname": "person", "contact": "person", "companyname": "company",
        "requireshuman": "needs_person", "completedat": "finished_at", "resolvedat": "finished_at",
    },
    "workspaces": {"name": "title", "workspace": "title"},
    "agents": {
        "agent": "name", "status": "last_status", "runs": "runs_7d", "failures": "failures_7d",
    },
    "runs": {
        "duration": "duration_ms", "cost": "cost_usd", "agentname": "agent",
        "createdat": "started_at", "finishedat": "completed_at",
    },
}  # fmt: skip
#: An age counts back from a day, so it sorts the other way round.
_AGES = frozenset({"age", "agedays", "ageindays", "daysold"})
_OPS = {
    "": "eq", "=": "eq", "==": "eq", "equals": "eq", "equal": "eq", "is": "eq",
    "!=": "neq", "<>": "neq", "ne": "neq", "notequals": "neq", "isnot": "neq",
    ">": "gt", ">=": "gte", "ge": "gte", "<": "lt", "<=": "lte", "le": "lte",
    "like": "contains", "ilike": "contains", "includes": "contains",
    "oneof": "in", "anyof": "in", "isnull": "is_null", "isempty": "is_null",
}  # fmt: skip
_NOT_IN = frozenset({"notin", "nin", "noneof"})
_NOT_NULL = frozenset({"isnotnull", "notnull", "isnotempty"})
_DIRECTIONS = {"ascending": "asc", "descending": "desc"}


def _key(source: Source, given: Any) -> Any:
    """The field ``given`` means, or ``given`` when it is none or several."""
    if not isinstance(given, str) or given in source.fields:
        return given
    word = _plain(given)
    found = {
        key
        for key, field in source.fields.items()
        if word and word in (_plain(key), _plain(field.label), _plain(key.removesuffix("_at")))
    }
    also = _ALSO.get(source.name, {}).get(word)
    if not found and also:
        found = {also}
    return found.pop() if len(found) == 1 else given


def _shown_key(source: Source, given: Any) -> Any:
    """``given`` as a column. An id is not shown, so the name beside it is."""
    if isinstance(given, dict):  # {"field": "title", "label": "Task"}: ours has its own label
        given = next((given[k] for k in ("field", "key", "name") if k in given), given)
    if isinstance(given, str) and _plain(given) in _AGES and "created_at" in source.fields:
        return "created_at"
    key = _key(source, given)
    field = source.fields.get(key) if isinstance(key, str) else None
    if field is not None and field.hidden and key.removesuffix("_id") in source.fields:
        return key.removesuffix("_id")
    return key


# ─── what to draw ────────────────────────────────────────────────────────


def _choice(field: Field, value: Any) -> Any:
    """A choice by its value or label, a truth or a number out of its text."""
    if isinstance(value, list):
        return [_choice(field, v) for v in value]
    if not isinstance(value, str):
        return value
    for known, label in field.options:
        if _plain(value) in (_plain(known), _plain(label)):
            return known
    if field.type == "boolean":
        return {"true": True, "false": False}.get(value.strip().lower(), value)
    if field.type == "number" and re.fullmatch(r"-?\d{1,15}(\.\d+)?", value.strip()):
        return float(value) if "." in value else int(value)
    return value


def _filter(source: Source, item: Any) -> list[Any]:
    if not isinstance(item, dict) or "field" not in item:
        return [item]
    out = {**item, "field": _key(source, item["field"])}
    if out.get("remove") is True:  # a change taking one away
        return [out]
    if "op" not in out and "operator" in out:
        out["op"] = out.pop("operator")
    if out.get("op") is None and "value" not in out:
        return [item]
    value = out.get("value")
    op = str(out.get("op") or "").strip().lower()
    word = _plain(op)
    if op not in ALL_OPS:
        op = _OPS.get(op) or _OPS.get(word or op) or op
    field = source.fields.get(out["field"]) if isinstance(out["field"], str) else None
    if field is not None:
        value = _choice(field, value)
    if word in _NOT_NULL and value in (None, True):
        return [{**out, "op": "is_null", "value": False}]
    if word in _NOT_IN or op == "neq":
        each = value if isinstance(value, list) and value else [value]
        return [{**out, "op": "neq", "value": v} for v in each]
    if isinstance(value, list) and op == "eq":
        op = "in"
    elif op == "in" and isinstance(value, str | int | float):
        value = [value]
    out["op"] = op
    if "value" in out:
        out["value"] = value
    return [out]


def _filters(source: Source, given: Any) -> Any:
    if isinstance(given, dict):
        if not given or set(given) & {"field", "op", "operator", "value"}:
            given = [given] if given else []
        elif any(isinstance(v, dict) for v in given.values()):
            return given
        else:  # {"status": "TODO"}
            given = [{"field": k, "op": "eq", "value": v} for k, v in given.items()]
    if not isinstance(given, list):
        return given
    return [one for item in given for one in _filter(source, item)]


def _sort(source: Source, given: Any, group: Any) -> Any:
    if isinstance(given, str | dict):
        given = [given] if given else []
    if not isinstance(given, list):
        return given
    out = []
    for item in given:
        if isinstance(item, str):  # "due_at desc", "-due_at"
            name, _, last = item.strip().rpartition(" ")
            way = _DIRECTIONS.get(last.lower(), last.lower())
            if name and way in ("asc", "desc"):
                item = {"field": name, "dir": way}
            elif item.startswith("-"):
                item = {"field": item[1:], "dir": "desc"}
            else:
                item = {"field": item}
        if not isinstance(item, dict):
            out.append(item)
            continue
        by = dict(item)
        for other in ("direction", "order"):
            if other in by and "dir" not in by:
                by["dir"] = by.pop(other)
        way = by.get("dir") or "asc"
        if isinstance(way, str):
            way = _DIRECTIONS.get(way.lower(), way.lower())
        named = by.get("field")
        if isinstance(named, str) and _plain(named) in _AGES and "created_at" in source.fields:
            by["field"], way = "created_at", {"asc": "desc", "desc": "asc"}.get(way, way)
        elif isinstance(group, dict) and named in ("count", "sum", "avg", "min", "max"):
            by["field"] = "value"
        else:
            by["field"] = _key(source, named)
        by["dir"] = way
        out.append(by)
    return out


def _group(source: Source, given: Any) -> Any:
    if isinstance(given, list) and len(given) == 1:
        given = given[0]
    if isinstance(given, str):
        given = {"field": given}
    if not isinstance(given, dict):
        return given
    out = {k: v for k, v in given.items() if v not in (None, "")}
    for key in ("field", "of"):
        if key in out:
            out[key] = _key(source, out[key])
    if out.get("measure", "count") == "count" and out.get("of") == "id":
        del out["of"]  # a count of the rows is what count is
    return out


# ─── a block ─────────────────────────────────────────────────────────────


def _lift(block: dict[str, Any], keys: Sequence[str], places: Sequence[Any], into: Any) -> None:
    """Move ``keys`` from ``places`` into ``into``, unless it says otherwise."""
    for place in places:
        for key in keys:
            if key in place and (key not in into or into[key] == place[key]):
                into[key] = place.pop(key)


def _component(given: Any) -> Any:
    if not isinstance(given, str) or given in COMPONENTS:
        return given
    named = f"render_{given}"
    return named if named in COMPONENTS else given


def _block(raw: Any, old: Mapping[str, Any] | None) -> Any:
    if not isinstance(raw, dict):
        return raw
    block = copy.deepcopy(raw)
    if "component" in block:
        block["component"] = _component(block["component"])
    component = block.get("component") or (old or {}).get("component")
    source = block.get("source")
    within = block.get("props")
    if source is None and component in LIVE_PROPS and isinstance(within, dict):
        source = within.pop("source", None)
        if source:
            block["source"] = source
    if isinstance(source, str):
        source = block["source"] = {"name": source}
    before = (old or {}).get("source")
    if source is None and before:
        source = {}  # read with the block's own source; kept only if it says something
    if not isinstance(source, dict) or component not in LIVE_PROPS:
        return block
    listed = SOURCES.get(str(source.get("name") or (before or {}).get("name")))
    props = block.get("props", {})
    params = source.get("params", {})
    props = {} if props is None else props
    params = {} if params is None else params
    if listed is None or not isinstance(props, dict) or not isinstance(params, dict):
        return block
    _lift(block, _PARAMS, (source, block), params)
    if "columns" in LIVE_PROPS[component]:
        for place in (params, source, block, props):
            if "fields" in place and "columns" not in place:
                place["columns"] = place.pop("fields")
    takes = [key for key in _PROPS if key in LIVE_PROPS[component]]
    _lift(block, takes, (params, source, block), props)
    if "group" in params:
        params["group"] = _group(listed, params["group"])
    if "filters" in params and params["filters"] is not None:
        params["filters"] = _filters(listed, params["filters"])
    if "sort" in params and params["sort"] is not None:
        params["sort"] = _sort(listed, params["sort"], params.get("group"))
    if isinstance(props.get("columns"), str):
        props["columns"] = [part.strip() for part in props["columns"].split(",")]
    if isinstance(props.get("columns"), list):
        props["columns"] = [_shown_key(listed, key) for key in props["columns"]]
    for key in ("split", "date", "heading", "detail"):
        if key in props:
            props[key] = _shown_key(listed, props[key])
    if component == "render_task_board":
        _split_by_group(listed, params, props)
    if props or "props" in block:
        block["props"] = props
    if params or "params" in source:
        source["params"] = params
    if source:
        block["source"] = source
    return block


def _split_by_group(source: Source, params: dict[str, Any], props: dict[str, Any]) -> None:
    """A board counted by one of its choices is a board split by it."""
    group = params.get("group")
    if not isinstance(group, dict) or not set(group) <= {"field", "measure"}:
        return
    field = source.fields.get(str(group.get("field")))
    if field is None or not field.options or group.get("measure", "count") != "count":
        return
    if props.setdefault("split", field.key) == field.key:
        del params["group"]


def tidy(blocks: Any) -> Any:
    """The blocks of a new view, in the contract's words where they are clear."""
    return [_block(raw, None) for raw in blocks] if isinstance(blocks, list) else blocks


def tidy_changes(spec: Mapping[str, Any], blocks: Any) -> tuple[Any, list[str]]:
    """The same for changes, and the fields whose filters were kept unasked.

    A block is read with the one it changes. Its filters are added to the ones
    there, field by field: "only the urgent ones", said of the open tasks, is
    not every urgent task. ``{field, remove: true}`` takes one away, an empty
    list all of them.
    """
    kept: list[str] = []
    if not isinstance(blocks, list):
        return blocks, kept
    known = {b["id"]: b for b in spec["blocks"]}
    out = []
    for raw in blocks:
        old = (
            known.get(raw["id"])
            if isinstance(raw, dict) and isinstance(raw.get("id"), str)
            else None
        )
        block = _block(raw, old)
        if old is not None and "source" in old:
            kept += _narrow(block, old["source"], block.get("component") != old["component"])
        out.append(block)
    return out, list(dict.fromkeys(kept))


def _narrow(block: dict[str, Any], old: Mapping[str, Any], redrawn: bool) -> list[str]:
    source = block.get("source")
    if not isinstance(source, dict) or source.get("name") not in (None, old["name"]):
        return []
    params = source.setdefault("params", {})
    if not isinstance(params, dict):
        return []
    before = old["params"]
    if redrawn and block.get("component") is not None:  # it takes the block's place whole
        for key in ("filters", "search"):
            if key not in params and before.get(key):
                params[key] = copy.deepcopy(before[key])
        if params.get("filters") == before.get("filters"):
            return [f["field"] for f in before["filters"]]
    given = params.get("filters")
    if not isinstance(given, list) or not given:
        return []
    named = [f.get("field") for f in given if isinstance(f, dict)]
    stay = [f for f in before.get("filters", ()) if f["field"] not in named]
    params["filters"] = stay + [
        f for f in given if not (isinstance(f, dict) and f.get("remove") is True)
    ]
    return [f["field"] for f in stay]


# ─── right examples ──────────────────────────────────────────────────────

#: Told with the tool. A test holds them to the contract.
EXAMPLES = (
    {
        "component": "render_data_table",
        "source": {
            "name": "people",
            "params": {"filters": [{"field": "company", "op": "eq", "value": "Acme Clinic"}]},
        },
        "props": {"columns": ["name", "job_title", "email"]},
    },
    {
        "component": "render_task_board",
        "source": {
            "name": "tasks",
            "params": {"filters": [{"field": "priority", "op": "in", "value": ["high", "urgent"]}]},
        },
        "props": {"split": "status", "columns": ["title", "owner"]},
    },
    {
        "component": "render_bar_chart",
        "source": {
            "name": "companies",
            "params": {"group": {"field": "city", "measure": "count"}},
        },
    },
)


def example(component: str, source_name: str = "") -> dict[str, Any]:
    """A short, valid block of ``component`` over the source that was asked for."""
    if component == "render_form":
        return {
            "component": component,
            "props": {"action": "task.update", "target": {"type": "task", "id": "<id>"}},
        }
    if component not in LIVE_PROPS:
        return {"component": "render_markdown", "props": {"content": "Text"}}
    source = SOURCES.get(source_name, SOURCES["tasks"])
    props: dict[str, Any] = {}
    params: dict[str, Any] = {}
    if component == "render_task_board":
        if not any(f.options for f in source.fields.values()):
            source = SOURCES["tasks"]
        choices = [k for k, f in source.fields.items() if f.options]
        by = "status" if "status" in choices else choices[0]
        props = {"split": by, "columns": list(source.default_columns[:2])}
    elif component == "render_timeline":
        props = {"date": source.date_field, "heading": source.title_field}
    elif "columns" in LIVE_PROPS[component]:
        props = {"columns": list(source.default_columns[:3])}
        params["sort"] = [{"field": source.date_field, "dir": "desc"}]
    elif component != "render_metric_card":
        by = source.default_columns[1]
        params["group"] = {"field": by, "measure": "count"}
    first = source.title_field
    params["filters"] = [{"field": first, "op": "contains", "value": "Example"}]
    return {
        "component": component,
        "source": {"name": source.name, "params": params},
        "props": props,
    }
