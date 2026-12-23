"""An admin's edit of a workflow: in force from the next run, and undone just as easily.

A workflow's file belongs to the instance or to a plugin, and a plugin update
replaces it. An edit never touches it. It is a copy, the instance's
``brain/workflows/<id>.yaml``, that is used in place of the shipped file, also
when an update brings a newer one. Every version, the shipped one first, is kept in
``brain/workflows/.history/<id>/`` (``text_history``).

A save is refused, with the reason and where there is one the line, unless the
engine could start with the text and reads the streams it listens to: those are set
when the engine starts. A run goes on with the text it started with
(``WorkflowRun.definition``).

A saved text that does not load when the engine starts, because somebody changed the
file or a newer release refuses it, is not replaced by the shipped one, which an
admin replaced for a reason. The workflow is held (``WorkflowEdits.hold``): its
events wait until a text is saved that loads, or the shipped one is used again.

Under HA the change may have been made through another replica, so each one reads
the file again before it relies on it.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import yaml
from yaml.reader import ReaderError

from robothor.engine import manifest_store as store
from robothor.engine import workflow_schedule as schedules
from robothor.engine.admin_scheduler import resolve_scheduler
from robothor.engine.manifest_store import ManifestError
from robothor.engine.models import WorkflowDef, WorkflowStepType
from robothor.engine.text_history import (
    DEPTH,
    TextHistory,
    Version,
    as_read_back,
    file_time,
    read_stamp,
    refuse_if_changed,
)
from robothor.engine.workflow import (
    _SAFE_BINOPS,
    _SAFE_CMP,
    _SAFE_FUNCS,
    _trigger_match,
    parse_workflow,
)
from robothor.engine.workflow_backlog import _ha
from robothor.engine.workflow_edits import Mark, check_schedule, safe_id, settings_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from robothor.engine.models import WorkflowStepDef
    from robothor.engine.workflow import WorkflowEngine

#: The longest text a save accepts.
MAX_CHARS = 200_000

_CHANGED = "this workflow changed since it was read, so nothing was saved: read it again"
_MANAGED = "the deployment sets this workflow, so it cannot be changed here"


# ─── What a text has to be ───────────────────────────────────────────


def _refused(msg: str, line: int | None = None) -> ManifestError:
    """A text that cannot be used, and why. Its detail is a list, unlike others'."""
    return ManifestError(422, [{"msg": msg, "line": line}])


#: What the YAML reader says, for somebody who edits a workflow.
_IN_WORDS = {
    "could not find expected ':'": "a colon is missing here",
    "mapping values are not allowed here": "this colon is not allowed; put the value in quotes",
    "found unexpected end of stream": "a quote opens here and does not close",
    "found unhashable key": "a value that starts with {{ has to be in quotes",
}


def _no_yaml(error: yaml.YAMLError, text: str) -> ManifestError:
    """The line to look at, which is often not the one the reader stopped at."""
    if isinstance(error, ReaderError):
        line = text.count("\n", 0, error.position) + 1
        return _refused(f"line {line}: it has a character that no text has", line)
    assert isinstance(error, yaml.MarkedYAMLError)
    said, context = str(error.problem), str(error.context or "")
    line = error.problem_mark.line + 1 if error.problem_mark else 1
    if error.context_mark and ("simple key" in context or "flow" in context or "end of" in said):
        line = error.context_mark.line + 1  # where that which has no end began
    elif said == "mapping values are not allowed here":
        lines = text.split("\n")
        above = next((n for n in range(line - 1, 0, -1) if lines[n - 1].strip()), 0)
        if above and ":" not in lines[above - 1]:
            return _refused(
                f"line {above}: a colon is missing here, or line {line} is not where it belongs",
                above,
            )
    return _refused(f"line {line}: {_IN_WORDS.get(said, said)}", line)


def parse(workflow_id: str, text: str) -> WorkflowDef:
    """The workflow in *text*. Refused, with the reason, when the engine could not
    start with it, or would do something else than it says."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise _no_yaml(error, text) from error
    except Exception as error:  # noqa: BLE001 - a date that is none, too deep a nesting
        raise _refused(f"it cannot be read: {error}") from error
    if not isinstance(data, dict):
        raise _refused("it has no settings, such as id: and steps:")
    if data.get("id") != workflow_id:
        raise _refused(f"the id has to stay {workflow_id!r}")
    for key in ("triggers", "steps"):
        entries = data.get(key, [])
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise _refused(f"{key}: has to be a list, and each entry has settings of its own")
    try:
        wf = replace(parse_workflow(data), source=text)
    except KeyError as error:
        raise _refused(f"a step has no {error}") from error
    except ValueError as error:
        raise _refused(str(error)) from error
    except Exception as error:  # noqa: BLE001 - what it raises depends on the text
        raise _refused(f"a setting does not have the shape it needs: {error}") from error
    crons = [t for t in wf.triggers if t.type == "cron" and t.cron]
    if len(crons) > 1:
        raise _refused("a workflow has only one schedule, so only one trigger of type cron")
    for trigger in crons:
        try:
            check_schedule(trigger.cron, trigger.timezone)
        except ManifestError as error:
            raise _refused(str(error.detail)) from error
    if faults := _faults(text):
        raise ManifestError(
            422, [{"msg": f"line {line}: {why}", "line": line} for line, why in faults]
        )
    return wf


_TRIGGERS = ("cron", "hook", "manual")

#: What a trigger or a step of each type needs to do anything.
_NEEDS = {
    "cron": ("cron",),
    "hook": ("stream", "event_type"),
    "agent": ("agent_id",),
    "tool": ("tool_name",),
    "condition": ("branches",),
    "transform": ("expression",),
    "parallel": ("parallel_steps",),
}

#: What the engine reads in a branch's condition (``workflow._eval_node``), without
#: ``value.name``: ``value`` is a text there.
_READ = (
    *(ast.Expression, ast.Constant, ast.Name, ast.Load, ast.Call, ast.Subscript),
    *(ast.List, ast.Tuple, ast.BinOp, ast.Compare, *_SAFE_BINOPS, *_SAFE_CMP),
    *(ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub, ast.UAdd),
)

#: The settings of a step that name the one to go to; a branch has ``goto``.
_WAYS = ("next", "on_reject")

#: Where in a text: names of settings, and numbers of entries.
_Place = tuple[str | int, ...]


def _line(node: yaml.Node, place: _Place) -> int:
    """The line of a setting, or of the entry that should have it."""
    line = node.start_mark.line + 1
    for part in place:
        if isinstance(part, int):
            node = node.value[part]
            line = node.start_mark.line + 1
            continue
        found = [pair for pair in node.value if pair[0].value == part]
        if not found:
            break
        name, node = found[-1]
        line = name.start_mark.line + 1
    return line


def _works_out(when: object) -> bool:
    """Whether the engine can work out a branch's condition. One that it cannot is
    false for it (``workflow._eval_condition``)."""
    if not isinstance(when, str):
        return False
    try:
        nodes = list(ast.walk(ast.parse(when, mode="eval")))
    except (SyntaxError, ValueError):
        return False
    names = {n.id for n in nodes if isinstance(n, ast.Name)}
    calls = [n.func for n in nodes if isinstance(n, ast.Call)]
    return (
        all(isinstance(n, _READ) for n in nodes)
        and names <= {"value", *_SAFE_FUNCS}
        and all(isinstance(f, ast.Name) and f.id in _SAFE_FUNCS for f in calls)
        and not any(_text_and_number(n) for n in nodes)
    )


def _text_and_number(node: ast.AST) -> bool:
    """``value > 3`` or ``value is True``, which no text is."""
    sides = [node.left, *node.comparators] if isinstance(node, ast.Compare) else []
    return any(isinstance(s, ast.Name) and s.id == "value" for s in sides) and any(
        isinstance(s, ast.Constant) and not isinstance(s.value, str) for s in sides
    )


def _lacks(place: _Place, entry: dict[str, Any], what: str) -> Iterator[tuple[_Place, str]]:
    kind = str(entry.get("type"))
    for name in _NEEDS.get(kind, ()):
        if not entry.get(name):
            yield place, f"a {what} of type {kind} needs the setting {name}"


def _number(
    place: _Place, entry: dict[str, Any], name: str, least: int, *types: type
) -> Iterator[tuple[_Place, str]]:
    """A number that a run uses as the text has it."""
    value = entry.get(name, least)
    if not (type(value) in types and value >= least):
        kind = "number" if float in types else "whole number"
        yield (*place, name), f"{name} has to be a {kind} from {least} up, without quotes or a unit"


def _faults_in(data: dict[str, Any]) -> Iterator[tuple[_Place, str]]:
    yield from _number((), data, "timeout_seconds", 1, int, float)
    for n, trigger in enumerate(data.get("triggers", [])):
        if trigger.get("type") in _TRIGGERS:
            yield from _lacks(("triggers", n), trigger, "trigger")
        else:
            yield ("triggers", n, "type"), "the type of a trigger has to be cron, hook or manual"
        if _trigger_match(trigger) is None:
            yield ("triggers", n, "match"), "match has to name fields, such as {kind: new}"

    there = [step["id"] for step in data.get("steps", [])]
    steps: list[tuple[_Place, dict[str, Any]]] = []
    for n, step in enumerate(data.get("steps", [])):
        steps.append((("steps", n), step))
        for m, inner in enumerate(step.get("parallel_steps", [])):
            steps.append((("steps", n, "parallel_steps", m), inner))
    for place, step in steps:
        if not step.get("type"):
            yield place, f"the step {step['id']!r} has no type, so it would do nothing"
        yield from _lacks(place, step, "step")
        if step.get("on_failure", "abort") not in ("abort", "skip"):
            yield (*place, "on_failure"), "on_failure has to be abort or skip"
        yield from _number(place, step, "retry_count", 0, int)
        yield from _number(place, step, "max_concurrent", 0, int)
        yield from _number(place, step, "approval_timeout_hours", 1, int, float)
        ways: list[tuple[_Place, Any]] = [((*place, name), step.get(name)) for name in _WAYS]
        for n, branch in enumerate(step.get("branches", [])):
            ways.append(((*place, "branches", n, "goto"), branch.get("goto")))
            if not branch.get("otherwise") and not _works_out(branch.get("when")):
                yield (
                    (*place, "branches", n, "when"),
                    "when has to be a condition on value, which is a text, that the engine "
                    "can work out, such as value == 'yes' or int(value) > 3",
                )
        for way, to in ways:
            if to and to not in there:
                yield way, f"{way[-1]} names the step {to!r}, and there is no such step to go to"


def _faults(text: str) -> list[tuple[int, str]]:
    """What a text says and no run would do, by line.

    ``parse_workflow`` reads each of these without a word, and a shipped file goes on
    loading as it always did. An edit is refused for them.
    """
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    assert isinstance(root, yaml.MappingNode)  # a text that loads has settings
    return sorted((_line(root, place), why) for place, why in _faults_in(yaml.safe_load(text)))


def _streams(wf: WorkflowDef) -> set[str]:
    return {str(t.stream) for t in wf.triggers if t.type == "hook"}


def _all_steps(wf: WorkflowDef) -> Iterator[WorkflowStepDef]:
    for step in wf.steps:
        yield step
        yield from step.parallel_steps


# ─── One engine's texts ──────────────────────────────────────────────


@dataclass(frozen=True)
class Edit:
    """The text an admin saved in place of the shipped one."""

    text: str
    #: Who saved it, when and why; nobody when the file was changed outside.
    mark: Mark
    #: The ``read_stamp`` of the shipped text it was saved over, "" when not known.
    over: str = ""
    #: Why it does not load: ``msg`` and ``line``.
    error: dict[str, Any] | None = None


class WorkflowTexts:
    """The texts of one engine's workflows: the shipped ones, and an admin's edits.

    What is in force is in memory, for every reader; ``brain/workflows`` has it for
    the next start.
    """

    def __init__(self, engine: WorkflowEngine) -> None:
        self.engine = engine
        self.shipped: dict[str, WorkflowDef] = {}
        self.edits: dict[str, Edit] = {}
        #: The event streams the engine reads (``EventHooks.start``).
        self.streams: frozenset[str] = frozenset()
        self._shipped_at: dict[str, str] = {}
        self._history = TextHistory(
            "text",
            lambda workflow_id, name: self._path(f".history/{safe_id(workflow_id)}/{name}"),
            lambda said: {"shipped": said.get("shipped") is True, "over": said.get("over") or ""},
        )

    def _path(self, name: str) -> Path:
        return settings_path(self.engine.config.workspace, name)

    # ─── Loading ─────────────────────────────────────────────────────

    def load(self, shipped: WorkflowDef, file: Path) -> None:
        """Put a shipped workflow in force, or the edit there is of it.
        Synchronous: the engine's start."""
        self.shipped[shipped.id] = shipped
        self._shipped_at[shipped.id] = file_time(file)
        self._use(shipped.id, *self._loaded(shipped.id, self._saved(shipped.id)))

    def _saved(self, workflow_id: str) -> Edit | None:
        """The edit as its file has it now."""
        try:
            path = self._path(f"{safe_id(workflow_id)}.yaml")
            raw, at = path.read_bytes(), file_time(path)
        except (ManifestError, FileNotFoundError, NotADirectoryError):
            return None  # nothing is ever saved through a link, or under such an id
        except OSError as error:
            why = f"its file could not be read ({type(error).__name__})"
            return Edit("", Mark("", ""), error={"msg": why, "line": None})
        newest = next(self._versions(workflow_id), None)
        over = newest["over"] if newest else ""
        try:
            text = as_read_back(raw.decode("utf-8"))
        except UnicodeDecodeError:
            why = "its file is not text"
            text = as_read_back(raw.decode("utf-8", "replace"))
            return Edit(text, Mark("", at), over, {"msg": why, "line": None})
        if newest and newest["text"] == text and not newest["shipped"]:
            return Edit(text, Mark(newest["actor"], newest["at"], newest["reason"]), over)
        return Edit(text, Mark("", at), over)

    def _loaded(self, workflow_id: str, edit: Edit | None) -> tuple[WorkflowDef, Edit | None]:
        """What the engine uses for *edit*, and the edit with why it does not load."""
        if edit is None:
            return self.shipped[workflow_id], None
        if edit.error is None:
            try:
                return parse(workflow_id, edit.text), edit
            except ManifestError as error:
                edit = replace(edit, error=error.detail[0])
        # Held: it still says which events to keep. The last text that loaded knows.
        for version in self._versions(workflow_id):
            with contextlib.suppress(ManifestError):
                return parse(workflow_id, version["text"]), edit
        return self.shipped[workflow_id], edit

    def _use(
        self, workflow_id: str, wf: WorkflowDef, edit: Edit | None, scheduler: Any = None
    ) -> None:
        """From here on the next run uses *wf*, on the schedule it has."""
        if edit is None:
            self.edits.pop(workflow_id, None)
        else:
            self.edits[workflow_id] = edit
        self.engine._workflows[workflow_id] = wf
        why = edit and edit.error and f"the text saved for it does not load: {edit.error['msg']}"
        self.engine.edits.hold(workflow_id, why or "")
        live = resolve_scheduler(scheduler)
        if live is not None and live.workflow_engine is self.engine:
            schedules.apply(live, workflow_id)

    async def refresh(self, workflow_id: str) -> None:
        """Put in force what was saved through another replica."""
        if _ha() and workflow_id in self.shipped:
            async with self.engine.edits.changing:
                await self._refresh(workflow_id)

    async def _refresh(self, workflow_id: str) -> None:
        if not _ha():
            return
        saved = await asyncio.to_thread(self._saved, workflow_id)
        known = self.edits.get(workflow_id)
        if (saved and saved.text) != (known and known.text):
            found = await asyncio.to_thread(self._loaded, workflow_id, saved)
            self._use(workflow_id, *found)

    # ─── Changing ────────────────────────────────────────────────────

    async def save(
        self,
        workflow_id: str,
        text: str,
        by: str,
        *,
        reason: str = "",
        written_from: str | None = None,
        scheduler: Any = None,
    ) -> None:
        """Put *text* in force. Refused when the engine cannot use it, and when the
        text it was ``written_from`` (``read_stamp``) is not in force any more."""
        text = as_read_back(text)
        if len(text) > MAX_CHARS:
            raise _refused(f"it is {len(text):,} characters; the limit is {MAX_CHARS:,}")
        mark = Mark(by, "", reason)
        await self._change(workflow_id, lambda: (text, ""), mark, written_from, scheduler)

    async def use_shipped(
        self, workflow_id: str, by: str, *, written_from: str | None = None, scheduler: Any = None
    ) -> None:
        """Take the edit away, so that the shipped text is in force, now and after an update."""
        await self._change(
            workflow_id,
            lambda: (self.shipped[workflow_id].source, ""),
            Mark(by, ""),
            written_from,
            scheduler,
        )

    async def restore(
        self,
        workflow_id: str,
        stamp: object,
        by: str,
        *,
        written_from: str | None = None,
        scheduler: Any = None,
    ) -> None:
        """Put an earlier version in force again, as a new version. An update that came
        after that one is still named beside it."""

        def version() -> tuple[str, str]:
            kept = self._history.read(workflow_id, stamp)
            return str(kept["text"]), str(kept["over"])

        mark = Mark(by, "", "Restored an earlier version")
        await self._change(workflow_id, version, mark, written_from, scheduler)

    async def _change(
        self,
        workflow_id: str,
        asked: Callable[[], tuple[str, str]],
        mark: Mark,
        written_from: str | None,
        scheduler: Any,
    ) -> None:
        self._known(workflow_id)
        locked = self.locked(workflow_id, scheduler)
        if locked:
            raise ManifestError(422, locked)

        async def change() -> None:
            async with self.engine.edits.changing:
                await self._refresh(workflow_id)
                saved = await asyncio.to_thread(self._put, workflow_id, asked, mark, written_from)
                self._use(workflow_id, *saved, scheduler)

        # Shielded: a request that ends early must not leave the file and the
        # engine saying different things.
        await asyncio.shield(change())

    def _put(
        self,
        workflow_id: str,
        asked: Callable[[], tuple[str, str]],
        mark: Mark,
        written_from: str | None,
    ) -> tuple[WorkflowDef, Edit | None]:
        """Write the text down and keep the one it replaces. The shipped text needs no
        copy: without one, updates reach the workflow again. ``asked`` answers the text
        and, for a version, what it was saved ``over``."""
        (text, over), shipped = asked(), self.shipped[workflow_id]
        refuse_if_changed(self._text(workflow_id), written_from, _CHANGED)
        wf = shipped if text == shipped.source else self._checked(workflow_id, text)
        over, path = over or read_stamp(shipped.source), self._path(f"{workflow_id}.yaml")
        with self._history.saving:
            saved = self._saved(workflow_id)  # somebody may have changed the file
            before = self._as_version(workflow_id, saved, self._history.newest(workflow_id))
            said = {"actor": mark.by, "reason": mark.reason, "shipped": wf is shipped, "over": over}
            new = self._history.version(text, said)
            if (before["text"], before["shipped"]) == (new["text"], new["shipped"]):
                return wf, saved
            if wf is shipped:
                self._history.replace(workflow_id, before, new, path.unlink)
                return wf, None
            kept = self._history.replace(
                workflow_id, before, new, lambda: store.write_atomically(path, text)
            )
        return wf, Edit(text, replace(mark, at=kept["at"]), over)

    def _checked(self, workflow_id: str, text: str) -> WorkflowDef:
        """:func:`parse`, for a text that is about to be saved."""
        wf = parse(workflow_id, text)
        in_force = self.engine._workflows[workflow_id]
        read = self.streams | _streams(self.shipped[workflow_id]) | _streams(in_force)
        for stream in sorted(_streams(wf) - read):
            raise _refused(
                f"the engine does not listen to {stream!r}: when it starts, the agents and the "
                "shipped workflows say which streams it reads, and an edit cannot add one"
            )
        return wf

    # ─── Reading ─────────────────────────────────────────────────────

    def _known(self, workflow_id: object) -> None:
        if self.engine.get_workflow(safe_id(workflow_id)) is None:
            raise ManifestError(404, "no such workflow")

    def locked(self, workflow_id: str, scheduler: Any = None) -> str:
        """Why nobody can change the workflow's text here, or ""."""
        live = resolve_scheduler(scheduler)
        if workflow_id not in self.shipped or (live and schedules.managed(live, workflow_id)):
            return _MANAGED
        return self.engine.edits.linked

    def newer_shipped(self, workflow_id: str) -> bool:
        """Whether an update brought another shipped text since the edit was saved."""
        edit = self.edits.get(workflow_id)
        over = edit.over if edit else ""
        return over not in ("", read_stamp(self._shipped(workflow_id)))

    def _shipped(self, workflow_id: str) -> str:
        """The shipped text; the deployment's own workflows have none here."""
        shipped = self.shipped.get(workflow_id)
        return shipped.source if shipped else ""

    def _text(self, workflow_id: str) -> str:
        edit = self.edits.get(workflow_id)
        return edit.text if edit else self._shipped(workflow_id)

    async def document(self, workflow_id: str, scheduler: Any = None) -> dict[str, Any]:
        """The text in force, and what there is to know beside it."""
        self._known(workflow_id)
        async with self.engine.edits.changing:
            await self._refresh(workflow_id)
            tools = self.engine.runner.registry.registered_tool_names()
            text, edit = self._text(workflow_id), self.edits.get(workflow_id)
            history = await asyncio.to_thread(self._rows, workflow_id)
            return {
                "workflow_id": workflow_id,
                "text": text,
                "read_stamp": read_stamp(text),
                "edited": edit is not None,
                "last_change": history[0] if history else None,
                "shipped_text": self._shipped(workflow_id),
                "newer_shipped": self.newer_shipped(workflow_id),
                "problems": await asyncio.to_thread(self._problems, workflow_id, tools),
                "error": edit.error if edit else None,
                "locked": self.locked(workflow_id, scheduler),
            }

    async def history(self, workflow_id: str) -> list[dict[str, Any]]:
        """The versions, newest first; the first one is in force. None for a workflow
        nobody ever changed."""
        self._known(workflow_id)
        async with self.engine.edits.changing:
            await self._refresh(workflow_id)
            return await asyncio.to_thread(self._rows, workflow_id)

    async def version(self, workflow_id: str, stamp: object) -> dict[str, Any]:
        """One version, with its text."""
        self._known(workflow_id)
        version = await asyncio.to_thread(self._history.read, workflow_id, stamp)
        return {key: value for key, value in version.items() if key != "over"}

    def _versions(self, workflow_id: str) -> Iterator[Version]:
        """The kept versions, newest first; none are read through a link."""
        with contextlib.suppress(ManifestError):
            yield from self._history.versions(workflow_id)

    def _as_version(self, workflow_id: str, edit: Edit | None, newest: Version | None) -> Version:
        """What is in force as a version: the ``newest`` one kept, or, where that says
        something else, one that is not kept yet and has nobody's name."""
        text = edit.text if edit else self._shipped(workflow_id)
        if newest and (newest["text"], newest["shipped"]) == (text, edit is None):
            return newest
        at = edit.mark.at if edit else self._shipped_at.get(workflow_id)
        over = edit.over if edit else read_stamp(text)
        return self._history.version(text, {"at": at, "shipped": edit is None, "over": over})

    def _rows(self, workflow_id: str) -> list[dict[str, Any]]:
        edit = self.edits.get(workflow_id)
        with self._history.saving:
            versions = list(self._versions(workflow_id))
        if not versions and edit is None:
            return []
        now = self._as_version(workflow_id, edit, versions[0] if versions else None)
        if not now["stamp"]:
            versions.insert(0, now)
        return [
            {
                **{key: v[key] for key in ("stamp", "actor", "at", "reason", "shipped")},
                "chars": len(v["text"]),
                "in_force": n == 0,
            }
            for n, v in enumerate(versions[:DEPTH])
        ]

    def _problems(self, workflow_id: str, tools: set[str]) -> list[str]:
        """What will fail or be passed over when the text in force runs, although it loads."""
        from robothor.engine.config import load_agent_config

        edit, wf = self.edits.get(workflow_id), self.engine._workflows[workflow_id]
        if edit and edit.error:
            return []
        faults = _faults(wf.source) if wf.source else []
        found = [f"Line {line}: {why}." for line, why in faults]
        for step in _all_steps(wf):
            if step.type == WorkflowStepType.TOOL and step.tool_name not in tools:
                found.append(
                    f"The step {step.id!r} calls the tool {step.tool_name!r}, "
                    "which is not installed."
                )
            if step.type == WorkflowStepType.AGENT and not load_agent_config(
                step.agent_id, self.engine.config.manifest_dir
            ):
                found.append(
                    f"The step {step.id!r} needs the agent {step.agent_id!r}, which does not exist."
                )
        own, in_text = self.engine.edits.schedule(workflow_id), schedules.shipped(wf)
        if own and in_text and schedules.stamp(own) != schedules.stamp(in_text):
            found.append(
                f"The schedule an admin set ({own.cron}, {own.timezone}) is in force, "
                "not the one in this text."
            )
        return found
