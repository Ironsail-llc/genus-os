"""Safe paths, one read of the active file and its revision for instruction edits."""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from robothor.engine import manifest_store as store
from robothor.engine.manifest_store import ManifestError
from robothor.engine.published_text import HistoryRecoveryError, PublishedTextHistory
from robothor.engine.text_history import as_read_back, file_time, read_stamp

if TYPE_CHECKING:
    from pathlib import Path

# Only the engine control API supports replacing an invalidly encoded file.
REPAIR_PREFIX = "repair-"


def operator_relpath(agent_id: str) -> str:
    return f"brain/agents/{agent_id}.d/operator.md"


#: Why a fragment cannot be read or saved where its path goes through a link.
#: ``safety.workspace_path`` refuses any symbolic link on the way, as the
#: instruction-file writes and plugin installs do; the sentence names no path.
LINKED = (
    "the path to this agent's standing instructions (brain/agents/<id>.d) goes "
    "through a symbolic link, which the engine does not read or write through; "
    "make it a real directory inside the workspace to use them"
)


def _contained(relative: str) -> Path:
    """*relative* inside the workspace's ``brain/``, refused through any link."""
    try:
        return store.instruction_path(relative)
    except ManifestError as error:
        raise ManifestError(422, LINKED) from error


def operator_path(agent_id: object) -> Path:
    """The fragment, inside the workspace's ``brain/``, for a validated id."""
    return _contained(operator_relpath(store.safe_id(agent_id)))


def _history_path(agent_id: str, name: str) -> Path:
    """The history directory, or one file in it, checked like the fragment."""
    directory = f"brain/agents/{agent_id}.d/.history"
    return _contained(f"{directory}/{name}" if name else directory)


class InstructionHistory(PublishedTextHistory):
    """A saved copy of invalid bytes cannot be restored as an empty text."""

    def read(self, owner: str, stamp: object) -> dict[str, Any]:
        row = super().read(owner, stamp)
        if row.get("unreadable"):
            raise ManifestError(
                422, "This backup cannot be read as text. Choose a different version."
            )
        return row


#: ``nothing_yet`` marks the empty text that stands for before the first save.
HISTORY = InstructionHistory(
    "standing instructions",
    _history_path,
    lambda said: {
        "nothing_yet": said.get("nothing_yet") is True,
        **({"unreadable": True} if "original_bytes" in said else {}),
    },
)


def instruction_receipt(agent_id: str, revision: str, text: str) -> str:
    """Distinguish edits even when the operator restores identical text."""
    return read_stamp(f"{agent_id}\n{revision}\n{text}")


@dataclass(frozen=True)
class InstructionFile:
    """The bytes used for the compare, the undo copy and the read receipt."""

    text: str
    at: str
    invalid: bytes | None = None

    @classmethod
    def load(cls, agent_id: object) -> InstructionFile:
        path = operator_path(agent_id)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return cls("", "")
        at = file_time(path)
        try:
            return cls(as_read_back(raw.decode("utf-8")), at)
        except UnicodeDecodeError:
            return cls("", at, raw)

    def receipt(self, agent_id: str, current: dict[str, Any]) -> str:
        revision = current["stamp"]
        if not revision and not current["nothing_yet"]:
            # An external restore may preserve the old timestamp or remove
            # the file altogether. Include the last publication as well.
            latest = HISTORY.newest(agent_id)
            revision = f"{latest['stamp'] if latest else ''}/{self.at}"
        if self.invalid is None:
            return instruction_receipt(agent_id, revision, self.text)
        context = f"{agent_id}\n{revision}\n".encode()
        return REPAIR_PREFIX + hashlib.sha256(context + self.invalid).hexdigest()

    def verify(self, agent_id: str, current: dict[str, Any], written_from: str | None) -> None:
        if written_from is None:
            return
        changed = (
            "these standing instructions changed since they were read, so nothing was "
            "saved: read them again (read_agent_instructions) before you change them"
        )
        if self.invalid is not None and not written_from.startswith(REPAIR_PREFIX):
            raise ManifestError(422, "Cannot save instructions that could not be read.")
        if written_from != self.receipt(agent_id, current):
            raise ManifestError(409, changed)

    def current(self, agent_id: str, *, locked: bool, backup: bool = False) -> dict[str, Any]:
        """Include outside changes. Never credit broken bytes to a pending writer."""
        if locked:
            try:
                HISTORY.reconcile(agent_id, self.text if self.invalid is None else None)
            except HistoryRecoveryError:
                # A damaged pending record blocks writes but does not invalidate
                # the active file or the previous, already published versions.
                if backup:
                    raise
        newest = HISTORY.newest(agent_id)
        if (
            self.invalid is None
            and newest
            and not newest.get("unreadable")
            and newest["text"] == self.text
        ):
            return newest
        version = HISTORY.version(
            self.text, {"at": self.at, "nothing_yet": not (self.at or newest)}
        )
        if self.invalid is not None and backup:
            # Only the on-disk undo record carries the raw bytes. The history
            # reader exposes the standard text fields exclusively.
            version["original_bytes"] = base64.b64encode(self.invalid).decode("ascii")
        return version


@dataclass(frozen=True)
class InstructionView:
    """One locked read supplies the text, edit receipt and author shown together."""

    text: str
    readable: bool
    reason: str
    receipt: str = ""
    updated_at: str | None = None
    history: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def load(cls, agent_id: str) -> InstructionView:
        with HISTORY.editing(agent_id) as locked:
            active = InstructionFile.load(agent_id)
            now = active.current(agent_id, locked=locked)
            receipt = active.receipt(agent_id, now)
            versions = list(HISTORY.versions(agent_id))
        if not (now["stamp"] or now["nothing_yet"]):
            versions.insert(0, now)
        # Do not return any earlier text in a history listing.
        history = [{"chars": len(row.pop("text")), **row} for row in versions]
        readable = active.invalid is None
        return cls(
            active.text,
            readable,
            "" if readable else "the file could not be read",
            receipt,
            active.at or None,
            history,
        )
