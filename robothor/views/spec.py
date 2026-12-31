"""What a view may contain.

``{"version": 1, "title", "blocks": [{id, component, source | props, actions}]}``.
A block holds its data in ``props`` (the same ``{component, props}`` a
workspace edition publishes, checked by the same functions) or names a live
``source``, never both. A live block's ``props`` say how to draw, not what.

``validate_spec`` returns the full form that is stored. A refusal names the
block and the field, because an assistant has nothing else to correct it from.
"""

from __future__ import annotations

import copy
import json
import re
from typing import TYPE_CHECKING, Any

from robothor.rooms.editions import COMPONENT_CHECKS, clean_text
from robothor.views.actions import ACTIONS, get_action
from robothor.views.errors import Faults, InvalidView
from robothor.views.query import validate_params
from robothor.views.refs import parse_ref
from robothor.views.sources import Source, source_for

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from robothor.rooms.access import Actor

VERSION = 1
MAX_BLOCKS = 20
MAX_SPEC_BYTES = 256 * 1024
MAX_TITLE_CHARS = 200
MAX_COLUMNS = 30

_BLOCK_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,31}\Z")


# ─── live blocks: how to draw a source ───────────────────────────────────


def _column(source: Source, *keys: Any) -> str:
    """The last of ``keys``. All that are no column are refused together."""
    shown = [k for k, f in source.fields.items() if not f.hidden]
    wrong = [key for key in keys if not isinstance(key, str) or key not in shown]
    if wrong:
        named = ", ".join(repr(key) for key in wrong)
        raise InvalidView(f"{source.name} has no column {named}; use {', '.join(shown)}")
    return str(keys[-1])


def _columns(source: Source, value: Any) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_COLUMNS:
        raise InvalidView(f"columns must be a list of 1 to {MAX_COLUMNS} field names")
    _column(source, *value)
    return list(dict.fromkeys(value))


def _label(_: Source, value: Any) -> str:
    if not isinstance(value, str):
        raise InvalidView("title and description must be text")
    return clean_text(value, MAX_TITLE_CHARS, one_line=True)


def _board_field(source: Source, value: Any) -> str:
    key = _column(source, value)
    if not source.fields[key].options:
        choices = [k for k, f in source.fields.items() if f.options]
        raise InvalidView(f"a board is split by one of {', '.join(choices)}")
    return key


#: component -> the props a live block of it takes.
LIVE_PROPS: dict[str, dict[str, Callable[[Source, Any], Any]]] = {
    "render_data_table": {"title": _label, "columns": _columns},
    "render_task_board": {"title": _label, "columns": _columns, "split": _board_field},
    "render_record": {"title": _label, "columns": _columns},
    "render_timeline": {"title": _label, "date": _column, "heading": _column, "detail": _column},
    "render_metric_card": {"title": _label, "description": _label},
    "render_metric_grid": {"title": _label},
    "render_bar_chart": {"title": _label},
    "render_line_chart": {"title": _label},
    "render_pie_chart": {"title": _label},
}
_GROUPED = frozenset(
    {"render_metric_grid", "render_bar_chart", "render_line_chart", "render_pie_chart"}
)
#: Drawn from rows, so a grouped answer means nothing to them.
_ROWS = frozenset({"render_data_table", "render_task_board", "render_record", "render_timeline"})
COMPONENTS = frozenset(COMPONENT_CHECKS) | frozenset(LIVE_PROPS) | {"render_form"}


def _live(actor: Actor, component: str, block: Mapping[str, Any]) -> dict[str, Any]:
    takes = LIVE_PROPS.get(component)
    if takes is None:
        raise InvalidView(f"it draws what is in props, so it takes no source; {component}")
    raw = block["source"]
    if not isinstance(raw, dict) or not {"name"} <= set(raw) <= {"name", "params"}:
        raise InvalidView("source must be exactly {name, params}; nothing like sql or where")
    source = source_for(actor, raw["name"])
    faults, params, drawn = Faults(), {}, {}
    given = raw.get("params")
    with faults.noted():
        params = validate_params(source.name, given)
    grouped = isinstance(given, dict) and given.get("group")
    if component in _GROUPED and not (params.get("group", {}).get("field") if params else grouped):
        faults.add(
            f"{component} needs params.group, such as {{field: {source.default_columns[1]}}}"
        )
    if component == "render_metric_card" and params.get("group", {}).get("field"):
        faults.add(
            f"{component} shows one number, so its group takes no field; "
            "for one number per value use render_metric_grid"
        )
    if component in _ROWS and grouped:
        faults.add(f"{component} lists records, so it takes no group")
    if component == "render_task_board" and not any(f.options for f in source.fields.values()):
        faults.add(f"{source.name} cannot be shown as a board")
    props = block.get("props") or {}
    unknown = sorted(str(k) for k in set(props) - set(takes))
    if unknown:
        faults.add(
            f"with a live source, props take only {', '.join(takes)}; not {', '.join(unknown)}"
        )
    for key, value in props.items():
        if key in takes:
            with faults.noted():
                drawn[key] = takes[key](source, value)
    out: dict[str, Any] = {"source": {"name": source.name, "params": params}, "props": drawn}
    if block.get("actions") is not None:
        with faults.noted():
            out["actions"] = _actions(source, block["actions"])
    faults.refuse()
    return out


def _actions(source: Source, value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > len(ACTIONS):
        raise InvalidView("actions must be a list of action names")
    for name in value:
        if source.ref_type not in get_action(name).targets:
            fits = [a.id for a in ACTIONS.values() if source.ref_type in a.targets]
            raise InvalidView(f"{name} does not apply to {source.name}; use {', '.join(fits)}")
    return list(dict.fromkeys(value))


# ─── blocks that carry their own data ────────────────────────────────────


def _form(props: Mapping[str, Any]) -> dict[str, Any]:
    """A form is an action on one record. Its fields come from the registry."""
    unknown = sorted(set(props) - {"title", "action", "target"})
    if unknown or "action" not in props or "target" not in props:
        raise InvalidView("a form takes title, action and target; its fields come from the action")
    action = get_action(props["action"])
    target = parse_ref(props["target"])
    if action.run is None or target.type not in action.targets:
        raise InvalidView(f"{action.id} cannot be a form for a {target.type.replace('_', ' ')}")
    out: dict[str, Any] = {"action": action.id, "target": target.json()}
    if "title" in props:
        if not isinstance(props["title"], str):
            raise InvalidView("title must be text")
        out["title"] = clean_text(props["title"], MAX_TITLE_CHARS, one_line=True)
    return out


def _static(component: str, block: Mapping[str, Any]) -> dict[str, Any]:
    props = block.get("props")
    if not isinstance(props, dict):
        raise InvalidView("it needs a source, or its data in props")
    if block.get("actions"):
        raise InvalidView("actions need a live source")
    if component == "render_form":
        return {"props": _form(props)}
    check = COMPONENT_CHECKS.get(component)
    if check is None:
        raise InvalidView(f"{component} needs a source")
    try:
        check(props)
    except InvalidView:
        raise
    except ValueError as exc:
        raise InvalidView(str(exc)) from exc
    return {"props": copy.deepcopy(props)}


def _block(actor: Actor, raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise InvalidView("must be an object")
    unknown = sorted(str(k) for k in set(raw) - {"id", "component", "source", "props", "actions"})
    if unknown:
        raise InvalidView(f"unknown {', '.join(unknown)}")
    component = raw.get("component")
    if not isinstance(component, str) or component not in COMPONENTS:
        raise InvalidView(f"component {component!r} is not one of {', '.join(sorted(COMPONENTS))}")
    if raw.get("props") is not None and not isinstance(raw["props"], dict):
        raise InvalidView("props must be an object")
    body = (
        _live(actor, component, raw) if raw.get("source") is not None else _static(component, raw)
    )
    return {"id": raw.get("id"), "component": component, **body}


# ─── the whole view ──────────────────────────────────────────────────────


def _identify(blocks: Sequence[Any]) -> list[Any]:
    """Blocks with an id each: the one given, or the next free ``b<n>``."""
    taken = {b.get("id") for b in blocks if isinstance(b, dict)}
    out, n = [], 0
    for block in blocks:
        if isinstance(block, dict) and block.get("id") is None:
            n += 1
            while f"b{n}" in taken:
                n += 1
            taken.add(f"b{n}")
            block = {**block, "id": f"b{n}"}
        out.append(block)
    return out


def validate_spec(actor: Actor, spec: Any) -> dict[str, Any]:
    """``spec`` in its full form, as ``actor`` may see it."""
    if not isinstance(spec, dict):
        raise InvalidView("a view must be an object")
    unknown = sorted(str(k) for k in set(spec) - {"version", "title", "blocks"})
    if unknown:
        raise InvalidView(f"a view has no {', '.join(unknown)}")
    if spec.get("version", VERSION) != VERSION or isinstance(spec.get("version"), bool):
        raise InvalidView(f"version must be {VERSION}")
    title = spec.get("title")
    if not isinstance(title, str):
        raise InvalidView("title must be text")
    title = clean_text(title, MAX_TITLE_CHARS, one_line=True)
    if not title:
        raise InvalidView("title cannot be empty")
    blocks = spec.get("blocks")
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= MAX_BLOCKS:
        raise InvalidView(f"blocks must be a list of 1 to {MAX_BLOCKS}")
    out, seen, faults = [], set(), Faults()
    refused: dict[str, str] = {}
    for i, raw in enumerate(_identify(blocks)):
        block_id = raw.get("id") if isinstance(raw, dict) else None
        where = f"block {block_id if isinstance(block_id, str) else i + 1}"
        try:
            if isinstance(raw, dict) and not (
                isinstance(block_id, str) and _BLOCK_ID.match(block_id)
            ):
                raise InvalidView("id must be 1 to 32 letters, digits, '-' or '_'")
            if block_id in seen:
                raise InvalidView("that id is used twice")
            seen.add(block_id)
            out.append(_block(actor, raw))
        except InvalidView as exc:
            faults.add(f"{where}: {exc}")
            if isinstance(raw, dict) and str(raw.get("component")) in COMPONENTS:
                source = raw.get("source")
                name = str(source.get("name")) if isinstance(source, dict) else ""
                refused.setdefault(raw["component"], name)
    if faults.found:
        raise InvalidView("; ".join(faults.found), tuple(refused.items()))
    result = {"version": VERSION, "title": title, "blocks": out}
    try:
        size = len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode())
    except (TypeError, ValueError) as exc:
        raise InvalidView("a view holds only plain JSON") from exc
    if "\\u0000" in json.dumps(result):
        raise InvalidView("a view holds a character that cannot be stored")
    if size > MAX_SPEC_BYTES:
        raise InvalidView(f"the view is {size} bytes; at most {MAX_SPEC_BYTES}")
    return result


def _merge(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    """``new`` over ``old``; a key set to None goes."""
    return {k: v for k, v in {**old, **new}.items() if v is not None}


def _patched(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    if new.get("component") not in (None, old["component"]) or (
        "source" not in old and new.get("source")
    ):
        return dict(new)  # another kind of block takes its place whole
    out = {**old, **{k: v for k, v in new.items() if k in ("id", "component")}}
    if isinstance(new.get("props"), dict):
        out["props"] = _merge(old.get("props") or {}, new["props"])
    if "actions" in new:
        out["actions"] = new["actions"]
    source = new.get("source")
    if isinstance(source, dict):
        if source.get("name") not in (None, old["source"]["name"]):
            out["source"] = source
        else:
            given = source.get("params")
            params = given if isinstance(given, dict) else {}
            out["source"] = {
                **old["source"],
                **source,
                "params": _merge(old["source"]["params"], params),
            }
    return out


def apply_changes(
    actor: Actor,
    spec: Mapping[str, Any],
    *,
    title: Any = None,
    blocks: Any = None,
    remove: Any = None,
) -> dict[str, Any]:
    """``spec`` changed by block id. A known id is changed where it stands
    (``props`` and ``source.params`` key by key, null removes one); a new id is
    a whole block, added at the end."""
    current = [dict(b) for b in spec["blocks"]]
    index = {b["id"]: i for i, b in enumerate(current)}
    if remove is not None:
        if not isinstance(remove, list):
            raise InvalidView("remove must be a list of block ids")
        for block_id in remove:
            if not isinstance(block_id, str) or block_id not in index:
                raise InvalidView(f"there is no block {block_id!r}; there are {', '.join(index)}")
        current = [b for b in current if b["id"] not in remove]
        index = {b["id"]: i for i, b in enumerate(current)}
    if blocks is not None:
        if not isinstance(blocks, list) or not all(isinstance(b, dict) for b in blocks):
            raise InvalidView("blocks must be a list of blocks")
        for block in blocks:
            block_id = block.get("id")
            if isinstance(block_id, str) and block_id in index:
                current[index[block_id]] = _patched(current[index[block_id]], block)
            elif block.get("component") is None:
                raise InvalidView(
                    f"there is no block {block_id!r} to change; there are {', '.join(index)}"
                )
            else:
                current.append(block)
    return validate_spec(
        actor,
        {
            "version": spec["version"],
            "title": spec["title"] if title is None else title,
            "blocks": current,
        },
    )
