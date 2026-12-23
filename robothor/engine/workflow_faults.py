"""What a workflow's text says and no run would do.

``parse_workflow`` reads each of these without a word: a setting that nobody reads, a
``goto`` to a step that is not there, a ``{{ … }}`` that never gets a value. A shipped
file goes on loading as it always did. A save is refused for them (``workflow_texts``),
and the page names them beside a text in force that has one.

``TAKES`` is what the engine reads, and how each setting is looked at.
``test_workflow_faults`` holds it against the parser and against what a run looks at.
"""

from __future__ import annotations

import ast
import keyword
import re
from textwrap import shorten
from typing import TYPE_CHECKING, Any

import yaml

from robothor.engine.workflow import (
    _SAFE_BINOPS,
    _SAFE_CMP,
    _SAFE_FUNCS,
    _TEMPLATE_RE,
    _trigger_match,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    #: The line, and why.
    Fault = tuple[int, str]
    _Found = Iterator[Fault]
    _Check = Callable[["_Entry", str, "_Steps"], _Found]


# ─── The text, with its lines ────────────────────────────────────────


class _Entry(dict[Any, Any]):
    """A mapping in the text. It knows its line and those of its settings."""

    def __init__(self, line: int) -> None:
        super().__init__()
        self.line = line
        #: The settings written in it, not those an anchor brings: the line, and the
        #: name as it stands there.
        self.own: dict[Any, tuple[int, str]] = {}

    def at(self, name: object) -> int:
        """The line of a setting, or of the entry that should have it."""
        return self.own.get(name, (self.line, ""))[0]


class _Reader(yaml.SafeLoader):
    """Reads what ``yaml.safe_load`` reads, and keeps the lines."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.names: dict[yaml.Node, list[yaml.Node]] = {}
        self.twice: list[Fault] = []

    def compose_mapping_node(self, anchor: Any) -> yaml.MappingNode:
        node = super().compose_mapping_node(anchor)
        # Before ``<<`` puts the settings of an anchor among them.
        self.names[node] = [n for n, _ in node.value if n.tag != "tag:yaml.org,2002:merge"]
        return node

    def entry(self, node: yaml.MappingNode) -> Iterator[_Entry]:
        entry = _Entry(node.start_mark.line + 1)
        yield entry
        entry.update(self.construct_mapping(node))
        for name in self.names[node]:
            key, line = self.construct_object(name, deep=True), name.start_mark.line + 1
            if key in entry.own:
                why = f"{name.value!r} is there twice, and only this one counts"
                self.twice.append((line, why))
            entry.own[key] = (line, str(name.value))


_Reader.add_constructor("tag:yaml.org,2002:map", _Reader.entry)


class _Steps:
    """The steps of a text, and where a run goes on after each."""

    def __init__(self, text: _Entry) -> None:
        #: Those a run can go to, in their order.
        self.top = {step["id"]: step for step in text.get("steps") or ()}
        self.order = list(self.top)
        self.all = {*self.order}
        for step in self.top.values():
            self.all.update(inner["id"] for inner in step.get("parallel_steps") or ())
        odd = [id_ for id_ in self.all if isinstance(id_, str) and not id_.isidentifier()]
        ids = "|".join(map(re.escape, sorted(odd, key=len, reverse=True))) or "(?!)"
        #: ``steps.gather.mail.status``, which is not the field mail of a step gather.
        self.dotted = re.compile(rf"(?<![\w.])steps\.({ids})(?=[.\[])")

    def has(self, name: object) -> bool:
        return name is not None and name in self.order

    def after(self, step: _Entry) -> Any:
        """The step that follows when nothing else is said; None at the end."""
        if self.has(step.get("next")):
            return step["next"]
        return next(iter(self.order[self.order.index(step["id"]) + 1 :]), None)

    def ways(self, step: _Entry) -> dict[Any, int]:
        """The steps a run may go to from *step*, each with the line that says so."""
        after, kind, ways = self.after(step), step.get("type"), {}
        if kind == "approval" and self.has(step.get("on_reject")):
            ways[step["on_reject"]] = step.at("on_reject")
        for branch in step["branches"] if kind == "condition" and "branches" in step else ():
            to = branch.get("goto")
            ways[to if self.has(to) else after] = branch.at("goto")
            if branch.get("otherwise"):
                break
        else:
            ways[after] = step.at("next")
        ways.pop(None, None)
        return ways


# ─── An expression ───────────────────────────────────────────────────

#: What the engine reads in one (``workflow._eval_node``).
_READ = (
    *(ast.Expression, ast.Constant, ast.Name, ast.Load, ast.Call, ast.Attribute, ast.Subscript),
    *(ast.List, ast.Tuple, ast.BinOp, ast.Compare, *_SAFE_BINOPS, *_SAFE_CMP),
    *(ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub, ast.UAdd),
)


def _parts(expression: str) -> list[ast.AST]:
    """The parts of an expression; none when it is none."""
    try:
        return list(ast.walk(ast.parse(expression, mode="eval")))
    except Exception:  # noqa: BLE001 - too deep a nesting too, as where it is worked out
        return []


def _works_out(parts: list[ast.AST], *names: str) -> bool:
    """Whether the engine can work it out with these *names*."""
    called = {part.func for part in parts if isinstance(part, ast.Call)}
    return (
        bool(parts)
        and all(isinstance(part, _READ) for part in parts)
        and all(isinstance(func, ast.Name) and func.id in _SAFE_FUNCS for func in called)
        and all(p.id in names or p in called for p in parts if isinstance(p, ast.Name))
        and not any(isinstance(p, ast.Attribute) and p.attr.startswith("_") for p in parts)
    )


def _never_true(part: ast.AST) -> bool:
    """``value.kind``, ``value['kind']``, ``value > 3`` or ``value is True``: in a branch
    ``value`` is a text."""
    match part:
        case ast.Attribute():
            return True
        case ast.Subscript(slice=ast.Constant(value=key)):
            return not isinstance(key, int)
        case ast.Compare(left=left, comparators=others):
            sides = [left, *others]
            return any(isinstance(side, ast.Name) for side in sides) and any(
                isinstance(s, ast.Constant) and not isinstance(s.value, str) for s in sides
            )
    return False


def _at_none(part: ast.AST, ways: tuple[type, ...]) -> bool:
    match part:
        case ast.Compare(left=ast.Name(), ops=[way], comparators=[ast.Constant(value=None)]):
            return isinstance(way, ways)
    return False


def _deciding(parts: list[ast.AST]) -> list[ast.AST]:
    """Without a look at None that changes nothing, because a text is never None:
    ``value is not None and …``, ``value is None or …``."""
    idle: set[ast.AST] = set()
    for part in parts:
        if isinstance(part, ast.BoolOp):
            same = (ast.IsNot, ast.NotEq) if isinstance(part.op, ast.And) else (ast.Is, ast.Eq)
            looks = [value for value in part.values if _at_none(value, same)]
            if len(looks) < len(part.values):
                idle.update(looks)
    return [part for part in parts if part not in idle]


# ─── A text with {{ … }} ─────────────────────────────────────────────

#: A name after a dot, also one that the engine cannot read there: ``from``, ``sent-by``.
_NAME = re.compile(r"\.([A-Za-z_][\w-]*)")


#: A field with nothing before its dot, as other programs write it: ``{{range .items}}``.
_THEIRS = re.compile(r"(?<![\w)\]])\.")
_OURS = re.compile(r"\b(event|steps|payload)[.\[]")


def _is_place(expression: str) -> bool:
    """A word alone in braces, or what another program works out, such as ``{{.Names}}``:
    for somebody else to fill in, so it goes out as it is."""
    if _THEIRS.search(expression):
        return not _OURS.search(expression)
    word = expression.strip("- $")
    return word.isidentifier() and word not in ("event", "steps", *_SAFE_FUNCS)


def _in_brackets(expression: str, steps: _Steps) -> str:
    """The same with ``['name']`` for each name that cannot stand after a dot."""
    form = steps.dotted.sub(lambda m: f"steps[{m[1]!r}]", expression)
    if _works_out(_parts(form), "event", "steps"):
        return form
    return _NAME.sub(
        lambda m: f"[{m[1]!r}]" if "-" in m[1] or keyword.iskeyword(m[1]) else m[0], form
    )


#: What a run keeps of a step (``WorkflowEngine._execute_steps``).
_KEPT = ("status", "output_text", "tool_output", "condition_branch", "agent_run_id", "mode")


def _asked(expression: str) -> Iterator[tuple[ast.expr, Any]]:
    """Each ``.name`` and ``['name']`` in it, and of what."""
    for part in _parts(expression):
        match part:
            case ast.Attribute(value=of, attr=name):
                yield of, name
            case ast.Subscript(value=of, slice=ast.Constant(value=key)):
                yield of, key


def _no_step(expression: str, steps: _Steps) -> list[Any]:
    """The steps it asks for that are not there."""
    return [name for of, name in _asked(expression) if _is_steps(of) and name not in steps.all]


def _not_kept(expression: str) -> bool:
    """Whether it asks a step for something that no run keeps."""
    return any(
        name not in _KEPT
        for of, name in _asked(expression)
        if isinstance(of, ast.Attribute | ast.Subscript) and _is_steps(of.value)
    )


def _is_steps(part: ast.expr) -> bool:
    return isinstance(part, ast.Name) and part.id == "steps"


#: ``event.payload.vip`` where ``{{ event.payload.vip }}`` was meant.
_BARE = re.compile(r"\s*(event|steps)(\.\w|\[)")


def _filled(names: tuple[str, ...], why: str, places: bool = False, alone: bool = False) -> _Check:
    """A text whose ``{{ … }}`` a run fills in from *names*; *why* says what becomes of
    one it cannot work out. ``places``: a word alone in braces may stay as it is.
    ``alone``: the text is one value, so a field without braces is a slip."""

    def check(entry: _Entry, name: str, steps: _Steps) -> _Found:
        said, line = entry[name], entry.at(name)
        if not isinstance(said, str):
            yield line, f"{name} has to be a text"
            return
        for found in _TEMPLATE_RE.finditer(said):
            expression, shown = found[1], shorten(found[0], 200, placeholder=" …")
            if places and _is_place(expression):
                continue
            form = _in_brackets(expression, steps)
            if not _works_out(_parts(form), *names):
                yield line, f"the engine cannot work out {shown} {why}"
            elif missing := _no_step(form, steps):
                yield line, f"there is no step {missing[0]!r}, so {shown} never has a value"
            elif _not_kept(form):
                kept = f"{', '.join(_KEPT)}; a field of its answer is tool_output.<name>"
                yield line, f"{shown} never has a value: a run keeps of a step only {kept}"
            elif form != expression:
                yield line, f"the engine cannot work out {shown}: write {{{{ {form} }}}}"
        rest = _TEMPLATE_RE.sub(" ", said)
        if "{{" in rest:
            yield line, "a {{ has to close with }} on one line, or it stays in the text as it is"
        if "%}" in rest.partition("{%")[2]:
            yield line, _NO_BLOCK
        if alone and "{{" not in said and _BARE.match(said):
            form = _in_brackets(shorten(said, 200, placeholder=" …"), steps)
            why_not = f"{name} has no braces, so the engine takes it as words"
            yield line, f"{why_not}: write {{{{ {form} }}}}"

    return check


_STAYS = (
    "and leaves it in the text as it is: it knows event and steps, such as "
    "{{ event.payload.kind or 'none' }}, and no filters or methods"
)
_FAILS = (
    "before the first step, so each run would fail: it knows only event there, such as "
    "{{ event.payload.kind }}"
)
_NO_BLOCK = (
    "the engine cannot work out {% … %} and leaves it in the text as it is: to choose "
    "between two texts write {{ event.payload.total > 10 and 'many' or 'few' }}"
)
#: What a step sends, asks or hands on; what only its branches look at; and the key.
_sent = _filled(("event", "steps"), _STAYS, places=True)
_made = _filled(("event", "steps"), _STAYS, places=True, alone=True)
_looked_at = _filled(("event", "steps"), _STAYS, alone=True)
_key = _filled(("event",), _FAILS)


def _sent_if_any(entry: _Entry, name: str, steps: _Steps) -> _Found:
    if entry[name]:
        yield from _sent(entry, name, steps)


def _args(step: _Entry, name: str, steps: _Steps) -> _Found:
    args = step[name] or _Entry(0)
    for arg, value in args.items():
        if isinstance(value, str):
            yield from _sent(args, arg, steps)
        elif not all(map(_is_place, _TEMPLATE_RE.findall(repr(value)))):
            why = "stays as it is: only a text directly under tool_args is filled in"
            yield args.at(arg), f"a {{{{ … }}}} inside a list or a mapping {why}"


# ─── Any other setting ───────────────────────────────────────────────


def _any(entry: _Entry, name: str, steps: _Steps) -> _Found:
    """The parser refuses what cannot be."""
    return iter(())


def _not_offered(entry: _Entry, name: str, steps: _Steps) -> _Found:
    """Taken, and not named among the settings there are: ``delivery`` (``_told``), and
    ``include_payload`` of an agent's hook, because a workflow always gets the payload."""
    return iter(())


def _text(entry: _Entry, name: str, steps: _Steps) -> _Found:
    if not isinstance(entry[name], str):
        yield entry.at(name), f"{name} has to be a text"


def _number(least: int, *types: type) -> _Check:
    """A number that a run uses as the text has it."""
    kind = "number" if float in types else "whole number"

    def check(entry: _Entry, name: str, steps: _Steps) -> _Found:
        value = entry[name]
        if not (type(value) in types and value >= least):
            why = f"has to be a {kind} from {least} up, without quotes or a unit"
            yield entry.at(name), f"{name} {why}"

    return check


def _event_type(trigger: _Entry, name: str, steps: _Steps) -> _Found:
    """One type. It may have a blank in it, as its sender writes it: ``Order Paid``."""
    yield from _text(trigger, name, steps)
    said = trigger[name] if isinstance(trigger[name], str) else ""
    several = len([word for word in said.split() if "." in word]) > 1
    if several or said != said.strip() or not {*said}.isdisjoint("*,|"):
        why = "is compared as it stands, so no event fits it: write one trigger for each type"
        yield trigger.at(name), f"{name} {said[:200]!r} {why}"


def _match(trigger: _Entry, name: str, steps: _Steps) -> _Found:
    fields = _trigger_match(trigger)
    if fields is None:
        yield trigger.at(name), "match has to name fields, such as {kind: new}"
    for field in fields or ():
        path = field.strip("{} ")
        if path.startswith("event.payload."):
            why = f"no event has {field[:200]!r}: write {path.removeprefix('event.payload.')[:200]}"
            yield trigger[name].at(field), f"match looks in the payload itself, so {why}"


def _on_failure(step: _Entry, name: str, steps: _Steps) -> _Found:
    if step[name] not in ("abort", "skip"):
        yield step.at(name), "on_failure has to be abort or skip"


def _way(entry: _Entry, name: str, steps: _Steps) -> _Found:
    to = entry[name]
    if to and not steps.has(to):
        yield entry.at(name), f"{name} names the step {to!r}, and there is no such step to go to"


def _next(step: _Entry, name: str, steps: _Steps) -> _Found:
    if step["id"] in steps.top:
        yield from _way(step, name, steps)
    else:
        why = "they all run at once"
        yield step.at(name), f"a step inside a parallel step has no setting 'next': {why}"


def _condition(step: _Entry, name: str, steps: _Steps) -> _Found:
    """``when`` on a step, which is how other systems write it."""
    why = f"a step has no condition of its own, so {step['id']!r} would run every time"
    if step["id"] not in steps.top:
        how = "Take it out of parallel_steps and put one of type: condition before it"
    else:
        after = steps.after(step)
        how = (
            f"Put {{id: check, type: condition, input: '{{{{ event.payload.urgent }}}}', "
            f"branches: [{{when: \"value == 'True'\", goto: {step['id']}}}, "
            f"{{otherwise: true, goto: {after or 'done'}}}]}} as a step before it"
        )
        if after is None:
            how = f"{how}, and {{id: done, type: noop}} as the last one"
    yield step.at(name), f"{why}. {how}"


def _branches(step: _Entry, name: str, steps: _Steps) -> _Found:
    branches, after = step[name], steps.after(step)
    found: list[Fault] = []
    for n, branch in enumerate(branches, 1):
        found += _settings("a branch", "branch", branch, steps)
        rest, when, to = (branch.get(key) for key in ("otherwise", "when", "goto"))
        if "otherwise" in branch and (rest or "when" not in branch):
            if rest is not True or "when" in branch or not to or n < len(branches):
                way = next((s for s in (rest, to, after) if steps.has(s)), "<a step>")
                why = "the case for all the rest has to be the last branch and say only this"
                form = f"{{otherwise: true, goto: {way}}}"
                found.append((branch.at("otherwise"), f"{why}: {form}"))
            continue
        parts = _parts(when) if isinstance(when, str) else []
        if not _works_out(parts, "value") or any(map(_never_true, _deciding(parts))):
            why = (
                "when has to be a condition on value, which is a text, that the engine can "
                "work out, such as value == 'yes' or int(value) > 3"
            )
            found.append((branch.at("when"), why))
    yield from found
    if step.get("input", "") == "" and any("when" in branch for branch in branches):
        why = "a condition looks at its input, and this one has none"
        yield step.at("input"), f"{why}: add one, such as input: '{{{{ event.payload.kind }}}}'"
    # With an ``otherwise`` it says that both cases go there.
    rest = any(branch.get("otherwise") for branch in branches)
    if not rest and not found and all((b.get("goto") or after) == after for b in branches):
        goes = "ends" if after is None else f"goes on with {after!r}"
        yield step.at(name), f"whatever value is, the run {goes}: a branch has to lead elsewhere"


def _triggers(entry: _Entry, name: str, steps: _Steps) -> _Found:
    for trigger in entry[name]:
        kind = trigger.get("type")
        if kind in ("cron", "hook", "manual"):
            yield from _settings(f"a trigger of type {kind}", kind, trigger, steps)
        else:
            yield trigger.at("type"), "the type of a trigger has to be cron, hook or manual"


def _all_steps(entry: _Entry, name: str, steps: _Steps) -> _Found:
    """The steps of a text, or those of a parallel step."""
    for step in entry[name]:
        if "type" in step:
            kind = step["type"]
            yield from _settings(f"a step of type {kind}", kind, step, steps)
        else:
            yield step.line, f"the step {step['id']!r} has no type, so it would do nothing"


# ─── What the engine reads ───────────────────────────────────────────

_STEP: dict[str, _Check] = {
    "id": _text,
    "type": _any,
    "next": _next,
    "on_failure": _on_failure,
    "retry_count": _number(0, int),
    **dict.fromkeys(("when", "if", "condition"), _condition),
}
_MODEL: dict[str, _Check] = {
    "prompt": _sent,
    "system_prompt": _sent_if_any,
    "model": _any,
    "temperature": _any,
    "max_tokens": _any,
}

#: The settings of each part of a text, and how each is looked at.
TAKES: dict[str, dict[str, _Check]] = {
    "workflow": {
        "id": _any,
        "name": _text,
        "description": _any,
        "version": _any,
        "triggers": _triggers,
        "steps": _all_steps,
        "timeout_seconds": _number(1, int, float),
        "rate_limit_per_minute": _any,
        "concurrency_key": _key,
        "delivery": _not_offered,
    },
    "cron": {"type": _any, "cron": _any, "timezone": _any, "concurrent": _any},
    "hook": {
        "type": _any,
        "stream": _text,
        "event_type": _event_type,
        "match": _match,
        "requeue_if_busy": _any,
        "concurrent": _any,
        "include_payload": _not_offered,
    },
    "manual": {"type": _any, "concurrent": _any},
    "agent": {**_STEP, "agent_id": _text, "message": _sent},
    "tool": {**_STEP, "tool_name": _text, "tool_args": _args, "tool_timeout_seconds": _any},
    "condition": {**_STEP, "input": _looked_at, "branches": _branches},
    "branch": {"when": _any, "otherwise": _any, "goto": _way},
    "transform": {**_STEP, "expression": _made},
    "parallel": {**_STEP, "parallel_steps": _all_steps, "max_concurrent": _number(0, int)},
    "approval": {
        **_STEP,
        "prompt": _sent,
        "approval_timeout_hours": _number(1, int, float),
        "on_timeout": _any,
        "on_reject": _way,
    },
    "llm": {**_STEP, **_MODEL, "output_schema": _any},
    "classify": {**_STEP, **_MODEL, "categories": _any},
    "noop": _STEP,
}

#: Without these a part of a text does nothing.
_NEEDS = {
    "cron": ("cron",),
    "hook": ("stream", "event_type"),
    "agent": ("agent_id",),
    "tool": ("tool_name",),
    "condition": ("branches",),
    "transform": ("expression",),
    "parallel": ("parallel_steps",),
}


def _settings(what: str, kind: str, entry: _Entry, steps: _Steps) -> _Found:
    """What is wrong with the settings of one part of a text."""
    takes = TAKES[kind]
    missing = {name for name in _NEEDS.get(kind, ()) if not entry.get(name)}
    for name in missing:
        yield entry.line, f"{what} needs the setting {name}"
    for name in entry.keys() - missing:
        if name in takes:
            yield from takes[name](entry, name, steps)
            continue
        known = [n for n, look in takes.items() if look not in (_condition, _not_offered)]
        said = entry.own.get(name, (0, str(name)))[1]
        yield entry.at(name), f"{what} has no setting {said!r}, only {', '.join(known)}"


# ─── A whole text ────────────────────────────────────────────────────


def _circles(steps: _Steps) -> _Found:
    """The ways back to a step from which the run comes here again."""
    ways = {id_: steps.ways(step) for id_, step in steps.top.items()}
    place = {id_: n for n, id_ in enumerate(steps.order)}
    for step, nexts in ways.items():
        for back in (to for to in nexts if place[to] <= place[step]):
            seen, left = {back}, [back]
            while left:
                new = ways[left.pop()].keys() - seen
                seen |= new
                left += new
            if step in seen:
                why = (
                    "A workflow cannot wait, so this repeats at once until a condition changes "
                    "or the run's time is up. For 'again tomorrow', use a schedule"
                )
                yield nexts[back], f"the step {step!r} goes back to {back!r}. {why}"


def _told(data: _Entry) -> _Found:
    """What is named and not refused: ``match: {tags: [a, b]}`` is right for a field that is
    a list, and a shipped file has a ``delivery``."""
    if "delivery" in data:
        why = "no run reads delivery: a workflow sends only what one of its steps sends"
        yield data.at("delivery"), why
    for trigger in data.get("triggers") or ():
        match = trigger.get("match")
        for name, value in match.items() if isinstance(match, dict) else ():
            if isinstance(value, list) and len(value) > 1:
                why = "is a list with all of these. For one of these, write one trigger for each"
                yield match.at(name), f"an event fits only when its {name!r} {why}"


def check(text: str) -> tuple[list[Fault], list[Fault]]:
    """What a save of *text* is refused for, and what it only says, because it may be meant
    or a shipped file has it. For a text that ``parse_workflow`` has read."""
    reader = _Reader(text)
    data = reader.get_single_data()
    steps = _Steps(data)
    refused = {*reader.twice, *_settings("a workflow", "workflow", data, steps)}
    if not steps.top:
        why = "this workflow has no steps, so nothing would be done with its events"
        refused.add((data.at("steps"), why))
    return sorted(refused), sorted([*_told(data), *_circles(steps)])
