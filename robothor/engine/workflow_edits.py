"""What an admin set for a workflow: whether it is paused.

A workflow's file belongs to the instance or to a plugin, and a plugin update
replaces it. So what an admin set is kept beside it, in the instance's
``brain/workflows/<id>.pause.json``, which no plugin and no file tool of an
agent may write. It is read when the workflows load and holds from the moment it
is saved; neither a restart nor an update undoes it.

Under HA the change may have been made through another replica, so each one reads
the file again before it relies on it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from robothor.engine import manifest_store as store
from robothor.engine.manifest_store import ManifestError
from robothor.engine.workflow_backlog import HA_RECHECK_SECONDS, _ha, _wake_or_sleep
from robothor.templates.safety import TemplateSecurityError, workspace_path

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

DIRECTORY = "brain/workflows"
_PAUSE = ".pause.json"

#: A workflow id as a file name: no path, no hidden file.
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

_UNREADABLE = "whether it is paused could not be read, so it is held; resume it to let it run"
_LINKED = (
    "brain/workflows goes through a symbolic link, which the engine does not read or write "
    "through; make it a real directory inside the workspace"
)


@dataclass(frozen=True)
class Mark:
    """Who did something and when; ``reason`` when the engine did it itself."""

    by: str
    at: str
    reason: str = ""

    def why(self) -> str:
        """Why a paused workflow does not start, as one sentence for a person."""
        if self.reason:
            return f"This workflow does not start: {self.reason}."
        return f"This workflow is paused (since {self.at}). Resume it to run it."


@dataclass(frozen=True)
class WorkflowState:
    """What is set for one workflow. ``resumed`` is the end of its last pause."""

    paused: Mark | None = None
    resumed: Mark | None = None


def safe_id(workflow_id: object) -> str:
    if not isinstance(workflow_id, str) or not _ID.fullmatch(workflow_id):
        raise ManifestError(
            422, "a workflow id has only letters, digits, dots, hyphens and underscores"
        )
    return workflow_id


def _now() -> str:
    return datetime.now(UTC).isoformat()


class WorkflowEdits:
    """One instance's workflow settings: in memory, and in its files."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self._states: dict[str, WorkflowState] = {}
        self._changed: dict[str, asyncio.Event] = {}
        self._lock = asyncio.Lock()

    # ─── Reading ─────────────────────────────────────────────────────

    def load(self) -> None:
        """Read every workflow's settings. Synchronous: the engine's start."""
        try:
            files = sorted(self._path("x").parent.glob(f"*{_PAUSE}"))
        except ManifestError as error:
            logger.warning("Workflow settings not read: %s", error.detail)
            return
        ids = [path.name.removesuffix(_PAUSE) for path in files]
        self._states = {i: self._read(i) for i in ids if _ID.fullmatch(i)}

    def state(self, workflow_id: str) -> WorkflowState:
        return self._states.get(workflow_id) or WorkflowState()

    def paused(self, workflow_id: str) -> Mark | None:
        """Who paused the workflow and when, or None. As this process last saw it."""
        return self.state(workflow_id).paused

    def ever_paused(self, workflow_id: str) -> bool:
        state = self.state(workflow_id)
        return state.paused is not None or state.resumed is not None

    async def pause_of(self, workflow_id: str) -> Mark | None:
        """:meth:`paused`, with a change made through another replica."""
        if _ha() and _ID.fullmatch(workflow_id):
            async with self._lock:
                self._states[workflow_id] = await asyncio.to_thread(self._read, workflow_id)
        return self.paused(workflow_id)

    async def wait_while_paused(self, workflow_id: str) -> None:
        while await self.pause_of(workflow_id) is not None:
            changed = self._changed.setdefault(workflow_id, asyncio.Event())
            changed.clear()
            if _ha():
                await _wake_or_sleep(changed, HA_RECHECK_SECONDS)
            else:
                await changed.wait()

    # ─── Changing ────────────────────────────────────────────────────

    async def pause(self, workflow_id: str, by: str) -> Mark:
        """Pause the workflow. One already paused keeps who paused it first."""
        # Shielded: a request that ends early must not leave the file and the
        # engine saying different things.
        return await asyncio.shield(self._pause(safe_id(workflow_id), by))

    async def _pause(self, workflow_id: str, by: str) -> Mark:
        paused = await self.pause_of(workflow_id)
        if paused is not None:
            return paused
        mark = Mark(by, _now())
        await self._save(workflow_id, WorkflowState(paused=mark))
        return mark

    async def resume(self, workflow_id: str, by: str) -> Mark | None:
        """Let the workflow run again. None: it was not paused."""
        return await asyncio.shield(self._resume(safe_id(workflow_id), by))

    async def _resume(self, workflow_id: str, by: str) -> Mark | None:
        if await self.pause_of(workflow_id) is None:
            return None
        mark = Mark(by, _now())
        await self._save(workflow_id, WorkflowState(resumed=mark))
        return mark

    async def _save(self, workflow_id: str, state: WorkflowState) -> None:
        """The file first: what is in force is also what a restart reads."""
        mark = state.paused or state.resumed
        assert mark is not None
        text = json.dumps({"paused": state.paused is not None, "by": mark.by, "at": mark.at})
        async with self._lock:
            await asyncio.to_thread(self._write, workflow_id, text)
            self._states[workflow_id] = state
        changed = self._changed.get(workflow_id)
        if changed is not None:
            changed.set()

    # ─── Files ───────────────────────────────────────────────────────

    def _path(self, workflow_id: str) -> Path:
        relative = f"{DIRECTORY}/{workflow_id}{_PAUSE}"
        try:
            return workspace_path(
                self.workspace, relative, allowed_prefix="brain", label="workflow settings"
            )
        except TemplateSecurityError as error:
            raise ManifestError(422, _LINKED) from error

    def _read(self, workflow_id: str) -> WorkflowState:
        try:
            path = self._path(workflow_id)
            if not path.is_file():
                return WorkflowState()
            data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            mark = Mark(str(data["by"]), str(data["at"]))
            return WorkflowState(paused=mark) if data["paused"] else WorkflowState(resumed=mark)
        except ManifestError:
            return WorkflowState()  # never written through the link
        except (OSError, ValueError, KeyError, TypeError) as error:
            logger.error("Workflow %s: %s (%s)", workflow_id, _UNREADABLE, type(error).__name__)
            return WorkflowState(paused=Mark("", "", _UNREADABLE))

    def _write(self, workflow_id: str, text: str) -> None:
        try:
            store.write_atomically(self._path(workflow_id), text)
        except OSError as error:
            raise store._unwritable(error) from error
