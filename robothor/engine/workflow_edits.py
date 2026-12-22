"""What an admin set for a workflow: whether it is paused, and its schedule.

A workflow's file belongs to the instance or to a plugin, and a plugin update
replaces it. So what an admin set is kept beside it, in the instance's
``brain/workflows/<id>.pause.json`` and ``<id>.schedule.json``. They are read
when the workflows load and hold from the moment they are saved; neither a
restart nor an update undoes them. ``robothor.engine.workflow_schedule`` puts a
schedule in force.

Under HA the change may have been made through another replica, so each one reads
the files again before it relies on them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from robothor.engine import manifest_store as store
from robothor.engine.crontab import cron_trigger
from robothor.engine.manifest_store import ManifestError
from robothor.engine.workflow_backlog import HA_RECHECK_SECONDS, _ha, _wake_or_sleep
from robothor.templates.safety import TemplateSecurityError, workspace_path

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

DIRECTORY = "brain/workflows"
_PAUSE = ".pause.json"
_SCHEDULE = ".schedule.json"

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
class Schedule:
    """The schedule an admin set in place of the one in the workflow's file."""

    cron: str
    timezone: str
    by: str
    at: str


@dataclass(frozen=True)
class WorkflowState:
    """What is set for one workflow. ``resumed`` is the end of its last pause."""

    paused: Mark | None = None
    resumed: Mark | None = None
    schedule: Schedule | None = None


def safe_id(workflow_id: object) -> str:
    if not isinstance(workflow_id, str) or not _ID.fullmatch(workflow_id):
        raise ManifestError(
            422, "a workflow id has only letters, digits, dots, hyphens and underscores"
        )
    return workflow_id


def check_schedule(cron: object, timezone: object) -> None:
    """Refuse, with the reason, a schedule on which nothing would ever run."""
    try:
        zone = ZoneInfo(timezone)  # type: ignore[arg-type]
    except Exception as error:  # noqa: BLE001 - what it raises depends on the name
        raise ManifestError(
            422, f"{timezone!r} is not a time zone; name one like Europe/London"
        ) from error
    try:
        trigger = cron_trigger(str(cron or ""), timezone=zone)
    except ValueError as error:
        raise ManifestError(422, f"the scheduler refuses this schedule: {error}") from error
    if trigger.get_next_fire_time(None, datetime.now(UTC)) is None:
        raise ManifestError(422, "this schedule never comes round")


def _now() -> str:
    return datetime.now(UTC).isoformat()


class WorkflowEdits:
    """One instance's workflow settings: in memory, and in its files."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self._states: dict[str, WorkflowState] = {}
        self._changed: dict[str, asyncio.Event] = {}
        self._lock = asyncio.Lock()
        #: Held by whoever changes a schedule, from looking at the one in force
        #: until the new one is (``workflow_schedule``).
        self.scheduling = asyncio.Lock()

    # ─── Reading ─────────────────────────────────────────────────────

    def load(self) -> None:
        """Read every workflow's settings. Synchronous: the engine's start."""
        try:
            directory = self._path("x", _PAUSE).parent
        except ManifestError as error:
            logger.warning("Workflow settings not read: %s", error.detail)
            return
        ids = {
            path.name.removesuffix(suffix)
            for suffix in (_PAUSE, _SCHEDULE)
            for path in directory.glob(f"*{suffix}")
        }
        self._states = {i: self._read(i) for i in sorted(ids) if _ID.fullmatch(i)}

    async def reload(self) -> None:
        """:meth:`load` again, for what was changed through another replica."""
        async with self._lock:
            await asyncio.to_thread(self.load)

    def state(self, workflow_id: str) -> WorkflowState:
        return self._states.get(workflow_id) or WorkflowState()

    def paused(self, workflow_id: str) -> Mark | None:
        """Who paused the workflow and when, or None. As this process last saw it."""
        return self.state(workflow_id).paused

    def ever_paused(self, workflow_id: str) -> bool:
        state = self.state(workflow_id)
        return state.paused is not None or state.resumed is not None

    def once_paused(self) -> list[str]:
        """Every workflow that was ever paused, also one that is not loaded any more."""
        return [workflow_id for workflow_id in self._states if self.ever_paused(workflow_id)]

    def schedule(self, workflow_id: str) -> Schedule | None:
        """The schedule an admin set, or None: the workflow's own is in force."""
        return self.state(workflow_id).schedule

    async def refresh(self, workflow_id: str) -> WorkflowState:
        """:meth:`state`, with a change made through another replica."""
        if _ha() and _ID.fullmatch(workflow_id):
            async with self._lock:
                self._states[workflow_id] = await asyncio.to_thread(self._read, workflow_id)
        return self.state(workflow_id)

    async def pause_of(self, workflow_id: str) -> Mark | None:
        """:meth:`paused`, with a change made through another replica."""
        return (await self.refresh(workflow_id)).paused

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
        await self._save_pause(workflow_id, paused=mark, resumed=None)
        return mark

    async def resume(self, workflow_id: str, by: str) -> Mark | None:
        """Let the workflow run again. None: it was not paused."""
        return await asyncio.shield(self._resume(safe_id(workflow_id), by))

    async def _resume(self, workflow_id: str, by: str) -> Mark | None:
        if await self.pause_of(workflow_id) is None:
            return None
        mark = Mark(by, _now())
        await self._save_pause(workflow_id, paused=None, resumed=mark)
        return mark

    async def _save_pause(
        self, workflow_id: str, *, paused: Mark | None, resumed: Mark | None
    ) -> None:
        mark = paused or resumed
        assert mark is not None
        data = {"paused": paused is not None, "by": mark.by, "at": mark.at}
        await self._save(workflow_id, _PAUSE, data, paused=paused, resumed=resumed)
        changed = self._changed.get(workflow_id)
        if changed is not None:
            changed.set()

    async def set_schedule(self, workflow_id: str, cron: str, timezone: str, by: str) -> Schedule:
        """Give the workflow another schedule than its file does."""
        safe_id(workflow_id)
        await asyncio.to_thread(check_schedule, cron, timezone)
        schedule = Schedule(cron.strip(), timezone, by, _now())
        saving = self._save(workflow_id, _SCHEDULE, asdict(schedule), schedule=schedule)
        await asyncio.shield(saving)
        return schedule

    async def drop_schedule(self, workflow_id: str) -> Schedule | None:
        """Go back to the schedule in the workflow's file. Returns the one dropped."""
        dropped = (await self.refresh(safe_id(workflow_id))).schedule
        if dropped is not None:
            await asyncio.shield(self._save(workflow_id, _SCHEDULE, None, schedule=None))
        return dropped

    async def _save(
        self, workflow_id: str, suffix: str, data: dict[str, Any] | None, **state: Any
    ) -> None:
        """The file first (``None``: no file), then ``state`` in memory: what is in
        force is also what a restart reads."""
        async with self._lock:
            await asyncio.to_thread(self._write, workflow_id, suffix, data)
            self._states[workflow_id] = replace(self.state(workflow_id), **state)

    # ─── Files ───────────────────────────────────────────────────────

    def _path(self, workflow_id: str, suffix: str) -> Path:
        relative = f"{DIRECTORY}/{workflow_id}{suffix}"
        try:
            return workspace_path(
                self.workspace, relative, allowed_prefix="brain", label="workflow settings"
            )
        except TemplateSecurityError as error:
            raise ManifestError(422, _LINKED) from error

    def _load_json(self, workflow_id: str, suffix: str) -> dict[str, Any] | None:
        try:
            path = self._path(workflow_id, suffix)
        except ManifestError:
            return None  # never written through the link
        if not path.is_file():
            return None
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def _read(self, workflow_id: str) -> WorkflowState:
        return replace(self._read_pause(workflow_id), schedule=self._read_schedule(workflow_id))

    def _read_pause(self, workflow_id: str) -> WorkflowState:
        try:
            data = self._load_json(workflow_id, _PAUSE)
            if data is None:
                return WorkflowState()
            mark = Mark(str(data["by"]), str(data["at"]))
            return WorkflowState(paused=mark) if data["paused"] else WorkflowState(resumed=mark)
        except (OSError, ValueError, KeyError, TypeError) as error:
            logger.error("Workflow %s: %s (%s)", workflow_id, _UNREADABLE, type(error).__name__)
            return WorkflowState(paused=Mark("", "", _UNREADABLE))

    def _read_schedule(self, workflow_id: str) -> Schedule | None:
        try:
            data = self._load_json(workflow_id, _SCHEDULE)
            if data is None:
                return None
            check_schedule(data["cron"], data["timezone"])
            return Schedule(data["cron"], data["timezone"], str(data["by"]), str(data["at"]))
        except (OSError, ValueError, KeyError, TypeError, ManifestError) as error:
            logger.error(
                "Workflow %s: the schedule set for it could not be read, so it runs on the one "
                "in its file (%s)",
                workflow_id,
                type(error).__name__,
            )
            return None

    def _write(self, workflow_id: str, suffix: str, data: dict[str, Any] | None) -> None:
        path = self._path(workflow_id, suffix)
        try:
            if data is None:
                path.unlink(missing_ok=True)
            else:
                store.write_atomically(path, json.dumps(data))
        except OSError as error:
            raise store._unwritable(error) from error
