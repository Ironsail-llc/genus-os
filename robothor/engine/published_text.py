"""Recoverable history for staff edits to text that agents read directly."""

from __future__ import annotations

import fcntl
import json
import logging
import os
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from robothor.engine import manifest_store as store
from robothor.engine import text_history as history
from robothor.engine.manifest_store import ManifestError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from robothor.engine.text_history import Version

logger = logging.getLogger(__name__)
_PENDING = ".publishing.json"


class HistoryRecoveryError(ManifestError):
    """An unsafe history state cannot be resolved by refreshing an editor."""

    def __init__(self, label: str) -> None:
        logger.warning("A %s revision needs review before another edit", label)
        super().__init__(
            423, "This edit needs review. Ask a workspace administrator to check the saved history."
        )


@contextmanager
def locked_directory(directory: Path) -> Iterator[None]:
    """Hold one filesystem lock through a complete read, modify and write."""
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


class PublishedTextHistory(history.TextHistory):
    """Reserve the undo and the new revision before publishing a file.

    The pending document has no addressable version stamp in its filename.
    After interruption only text found in the active file can become history.
    """

    @contextmanager
    def editing(self, owner: str, *, create: bool = False) -> Iterator[bool]:
        """Serialize recovery and publication across threads and engine processes."""
        with self.saving:
            directory = self._path(owner, "")
            if create:
                directory.mkdir(parents=True, exist_ok=True)
            elif not directory.exists():
                yield False
                return
            with locked_directory(directory):
                yield True

    def reconcile(
        self,
        owner: str,
        active: str | None,
        *,
        recover: Callable[[str, Version], None] | None = None,
    ) -> None:
        """Call under editing after reading the current file and before choosing a version."""
        pending = self._path(owner, _PENDING)
        try:
            row = json.loads(pending.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except ValueError as exc:
            raise HistoryRecoveryError(self._label) from exc
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("text"), str)
            or row.get("read_stamp") != history.read_stamp(row["text"])
        ):
            raise HistoryRecoveryError(self._label)
        try:
            stamp = history.safe_stamp(row.get("stamp"))
        except ManifestError as error:
            raise HistoryRecoveryError(self._label) from error
        saved = self._path(owner, f"{stamp}.json")
        if saved.exists():
            raise HistoryRecoveryError(self._label)
        if active != row["text"]:
            pending.unlink()
            return
        if recover is not None:
            recover(owner, row)
        pending.replace(saved)
        try:
            for stale in self._stamps(owner)[history.DEPTH :]:
                for suffix in (".json", ".md"):
                    (saved.parent / f"{stale}{suffix}").unlink(missing_ok=True)
        except (ManifestError, OSError) as error:
            logger.warning(
                "Could not prune old %s versions (%s)", self._label, type(error).__name__
            )

    def publish(
        self,
        owner: str,
        current: Version,
        new: Version,
        write: Callable[[], None],
        read: Callable[[], str],
    ) -> str:
        """Return the confirmed history stamp. Failed writes leave recovery to the next read."""

        def snapshot(version: Version, moment: datetime, *, pending: bool) -> None:
            stamp = history.stamp_of(moment)
            row = {
                **version,
                "stamp": stamp,
                "at": version["at"] or moment.isoformat(),
                "read_stamp": history.read_stamp(version["text"]),
            }
            path = self._path(owner, _PENDING if pending else f"{stamp}.json")
            store.write_atomically(path, json.dumps(row), exclusive=True)

        moment = history.now()
        # A restored backup or a clock adjustment can put the newest revision in the future.
        stamps = self._stamps(owner)
        if stamps and stamps[0] >= history.stamp_of(moment - timedelta(microseconds=1)):
            try:
                last = datetime.strptime(stamps[0], "%Y%m%dT%H%M%S.%fZ").replace(tzinfo=UTC)
                moment = last + timedelta(microseconds=2)
            except (ValueError, OverflowError) as exc:
                raise HistoryRecoveryError(self._label) from exc
        if not current["stamp"]:
            snapshot(current, moment - timedelta(microseconds=1), pending=False)
        snapshot(new, moment, pending=True)
        write()
        active = read()
        self.reconcile(owner, active)
        if active != new["text"]:
            raise ManifestError(
                409, "The saved text could not be confirmed. Reload before editing."
            )
        return history.stamp_of(moment)
