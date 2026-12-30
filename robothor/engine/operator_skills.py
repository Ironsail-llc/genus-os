"""Operator edits to the body of a skill in the live registry.

The agent selects a view of the registry, not a private copy. A shared skill
keeps the same history no matter which agent's page the operator opened.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from robothor.engine import manifest_store as store
from robothor.engine import operator_access, skills
from robothor.engine.config import load_agent_config
from robothor.engine.manifest_store import ManifestError
from robothor.engine.published_text import PublishedTextHistory, locked_directory
from robothor.engine.text_history import (
    as_read_back,
    file_time,
    read_stamp,
    safe_stamp,
)
from robothor.engine.tools.registry import get_registry
from robothor.plugins.overview import workspace_assets
from robothor.templates.safety import TemplateSecurityError, contained_path

if TYPE_CHECKING:
    from collections.abc import Iterator


class SkillEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    read_stamp: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=200)
    text: str | None = Field(default=None, min_length=1, max_length=skills._MAX_CONTENT_LEN)
    restored_from: str | None = None

    @model_validator(mode="after")
    def one_change(self) -> Self:
        if (self.text is None) == (self.restored_from is None):
            raise ValueError("Provide either new text or one saved version.")
        if self.restored_from is not None:
            try:
                safe_stamp(self.restored_from)
            except ManifestError as exc:
                raise ValueError("Invalid version stamp.") from exc
        return self


class SkillWrite(SkillEdit):
    actor: str = Field(min_length=1)


def safe_name(name: str) -> str:
    if skills.validate_skill_name(name) or name.strip() != name:
        raise ManifestError(422, "Invalid skill name.")
    return name


def _local(name: str, suffix: str) -> Path:
    # The configured tree may be mounted through a link. No child may redirect a write.
    try:
        return contained_path(
            skills.instance_skills_dir().resolve(), f"{safe_name(name)}/{suffix}", label="skill"
        )
    except TemplateSecurityError as exc:
        raise ManifestError(422, "Cannot access a linked skill file.") from exc


def _history_path(name: str, filename: str) -> Path:
    return _local(name, ".history/" + filename if filename else ".history")


HISTORY = PublishedTextHistory("skill", _history_path, lambda said: {})


@contextmanager
def editing(name: str, *, create: bool = False) -> Iterator[bool]:
    """Share the same lock with authoring tools even before a first staff edit.

    The root is stable when a whole skill is archived. A lock on a revision
    file or the skill directory would move out of the way during the rename.
    """
    root = skills.instance_skills_dir()
    root.mkdir(parents=True, exist_ok=True)
    with locked_directory(root.resolve()), HISTORY.editing(name, create=create) as stored:
        yield stored


@contextmanager
def authoring(name: str) -> Iterator[None]:
    """Finish a prior staff edit before another writer can replace its body."""
    with editing(name) as stored:
        if stored:
            definition = skills._parse_skill_file(_local(name, "SKILL.md"))
            if not definition or definition.name != name:
                raise ManifestError(422, "The saved skill could not be read.")
            HISTORY.reconcile(name, definition.content, recover=skills.confirm_instance_revision)
        yield


@dataclass(frozen=True)
class Entry:
    definition: skills.SkillDefinition
    source: str
    original: str

    @property
    def name(self) -> str:
        return self.definition.name

    @property
    def path(self) -> Path:
        return Path(self.definition.path)

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.definition.description,
            "source": self.source,
            "editable": self.source == "instance",
            "shadows_bundled": skills.shadows_bundled(self.name),
        }

    def stamp(self) -> str:
        # The text alone repeats after an undo. A draft from that earlier
        # revision must still be reviewed against the current version.
        meta = (
            skills.read_skill_meta(self.name, base=skills.instance_skills_dir())
            if self.source == "instance"
            else None
        )
        revision = (meta or {}).get("revision", 0)
        return read_stamp(f"{revision}\n{self.original}")

    def detail(self) -> dict[str, Any]:
        return {
            **self.summary(),
            "text": self.definition.content,
            "read_stamp": self.stamp(),
            "updated_at": file_time(self.path),
        }


def _source(definition: skills.SkillDefinition, files: set[Path], uncertain: bool) -> str:
    path = Path(definition.path)
    name = definition.name
    if path != skills.instance_skills_dir() / name / "SKILL.md":
        return "bundled"
    if path.resolve() in files:
        return "plugin"
    if (
        not uncertain
        and _local(name, "meta.json").is_file()
        and skills.is_instance_skill_meta(
            skills.read_skill_meta(name, base=skills.instance_skills_dir())
        )
    ):
        return "instance"
    return "managed"


def _available(agent_id: str, selected: str | None = None) -> dict[str, Entry]:
    """Apply the same manifest defaults, tool grants and skill list as prompt assembly."""
    agent_id, path = store.require_manifest(agent_id)
    workspace = store.workspace()
    config = load_agent_config(agent_id, path.parent, workspace=workspace)
    if config is None:
        raise ManifestError(422, "This agent's configuration is unreadable.")
    grants = frozenset(get_registry().get_tool_names(config))
    if not grants.intersection(skills._SKILL_INVOCATION_TOOLS):
        return {}
    warnings: list[str] = []
    assets = workspace_assets(workspace, warnings)
    # The ledger names a workspace destination. The registry can reach it
    # through a configured alias. Both spellings denote the same managed file.
    files = {
        (workspace / p).resolve()
        for record in assets.values()
        for p in record["files"]
        if Path(p).name == "SKILL.md"
    }
    every_skill = skills.load_skills()
    allowed = skills.visible_skills(
        skills._skills_with_required_tools(every_skill, grants), config.skills
    )
    result = {}
    for name, definition in sorted(allowed.items()):
        if (selected is not None and name != selected) or skills.validate_skill_name(name):
            continue
        try:
            file = Path(definition.path)
            if not any(
                file == root / name / "SKILL.md"
                and file.resolve()
                == contained_path(root.resolve(), f"{name}/SKILL.md", label="skill")
                for root in skills.skill_search_paths()
            ):
                continue
            original = ""
            if selected is not None:
                original = file.read_text(encoding="utf-8")
                fresh = skills.parse_skill_document(file, original)
                if not fresh or fresh.name != name:
                    continue
                definition = fresh
                if name not in skills._skills_with_required_tools(
                    {**every_skill, name: definition}, grants
                ):
                    continue
            source = _source(definition, files, bool(warnings))
            if not skills._skill_is_archived(name, datetime.now(UTC)):
                result[name] = Entry(definition, source, original)
        except (ManifestError, TemplateSecurityError, ValueError):
            # A linked file must never lend its contents to another name.
            continue
    return result


def _entry(agent_id: str, name: str) -> Entry:
    safe_name(name)
    entry = _available(agent_id, name).get(name)
    if not entry:
        raise ManifestError(404, "No such skill for this agent.")
    return entry


def catalog(agent_id: str) -> dict[str, Any]:
    return {"id": agent_id, "skills": [entry.summary() for entry in _available(agent_id).values()]}


def _recover(entry: Entry, *, readable: bool = False) -> None:
    from robothor.engine.published_text import HistoryRecoveryError

    try:
        HISTORY.reconcile(
            entry.name, entry.definition.content, recover=skills.confirm_instance_revision
        )
    except HistoryRecoveryError:
        # An unsafe pending revision blocks writes, not the active skill or
        # versions published before the damaged record appeared.
        if not readable:
            raise


def read(agent_id: str, name: str) -> dict[str, Any]:
    entry = _entry(agent_id, name)
    if entry.source != "instance":
        return entry.detail()
    with editing(name) as locked:
        entry = _editable(agent_id, name)
        if locked:
            _recover(entry, readable=True)
        return entry.detail()


def _editable(agent_id: str, name: str) -> Entry:
    entry = _entry(agent_id, name)
    if entry.source != "instance":
        raise ManifestError(403, "This skill is managed outside the editor.")
    return entry


def history(agent_id: str, name: str) -> dict[str, Any]:
    _editable(agent_id, name)
    with editing(name) as locked:
        if locked:
            _recover(_editable(agent_id, name), readable=True)
        rows = list(HISTORY.versions(name))
    return {"history": operator_access.named(rows)}


def save(agent_id: str, name: str, change: SkillWrite) -> dict[str, Any]:
    # Never create directories for an unassigned or managed skill.
    _editable(agent_id, name)
    with editing(name, create=True):
        entry = _editable(agent_id, name)
        _recover(entry)
        original = entry.original
        if change.read_stamp != entry.stamp():
            raise ManifestError(409, "This skill has changed. Read it again before saving.")
        text = (
            change.text
            if change.text is not None
            else HISTORY.read(name, change.restored_from)["text"]
        )
        text = as_read_back(text).strip()
        if not text or len(text) > skills._MAX_CONTENT_LEN:
            raise ManifestError(422, "Invalid skill text.")
        current = HISTORY.newest(name)
        if not current or current["text"] != entry.definition.content:
            current = HISTORY.version(entry.definition.content, {"at": file_time(entry.path)})
        new = HISTORY.version(text, change.model_dump())
        meta = skills.read_skill_meta(name, base=skills.instance_skills_dir()) or {}
        new["prior_revision"] = int(meta.get("revision", 1))
        new["prior_hash"] = skills._content_hash(entry.definition.content)
        HISTORY.publish(
            name,
            current,
            new,
            lambda: skills.replace_instance_body(name, original, text, change.actor, change.reason),
            lambda: _editable(agent_id, name).definition.content,
        )
        return _entry(agent_id, name).detail()
