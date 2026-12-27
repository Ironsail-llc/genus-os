"""The history of a text that an owner or admin rewrites here: fifty versions.

An agent's standing instructions (``operator_instructions``) and a workflow's text
(``workflow_texts``) are kept this way. Each version is one ``<stamp>.json`` in a
directory of its owner, with the text, who saved it, when and why. A restore is a
normal save of an earlier version's text.

A text in force that is not the newest version's was changed outside Genus. It is
shown with the time it was changed and nobody's name, and it is kept before a save
replaces it. So is a version that does not fit the ``read_stamp`` kept with it.

The file work is synchronous; a caller on the event loop hands it to
``asyncio.to_thread`` (rule 10).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from datetime import UTC, datetime, timedelta
from itertools import islice
from typing import TYPE_CHECKING, Any

from robothor.engine import manifest_store as store
from robothor.engine.manifest_store import ManifestError
from robothor.engine.sanitize import sanitize_log

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

logger = logging.getLogger(__name__)

#: How many versions are kept of one text.
DEPTH = 50

#: ``YYYYMMDDTHHMMSS.ffffffZ``: sorts chronologically as a string, and is the
#: only shape a stamp from a request may take before it becomes part of a path.
_STAMP = re.compile(r"^\d{8}T\d{6}\.\d{6}Z$")

#: A version, or a text in force: ``stamp`` ("" for one that is not kept yet),
#: ``actor``, ``at``, ``reason``, ``text``, and what its owner adds.
Version = dict[str, Any]


def safe_stamp(stamp: object) -> str:
    if not isinstance(stamp, str) or not _STAMP.match(stamp):
        raise ManifestError(422, "not a version stamp")
    return stamp


def now() -> datetime:
    return datetime.now(UTC)


def stamp_of(moment: datetime) -> str:
    return moment.strftime("%Y%m%dT%H%M%S.%fZ")


def read_stamp(text: str) -> str:
    """What a reader gives back to say which text their save was written from."""
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]


def as_read_back(text: str) -> str:
    """The text with the line endings that reading its file gives back."""
    return re.sub(r"\r\n?", "\n", text)


def file_time(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()


def refuse_if_changed(text: str, written_from: str | None, why: str) -> None:
    """Refuse a save that says which text it was ``written_from`` (:func:`read_stamp`)
    when *text*, the one in force, is another."""
    if written_from is not None and written_from != read_stamp(text):
        raise ManifestError(409, why)


class TextHistory:
    """The versions of one kind of text, by the id of the agent or workflow it is for."""

    def __init__(
        self,
        label: str,
        path: Callable[[str, str], Path],
        extra: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> None:
        """``path`` is one file of an id's directory, or with ``""`` the directory;
        it refuses a link. ``extra`` picks what a version has besides the usual."""
        self._label, self._path, self._extra = label, path, extra
        #: Held from reading the text in force until it is replaced, so that of two
        #: saves at once the second one sees the first.
        self.saving = threading.Lock()

    def version(self, text: str, said: dict[str, Any], stamp: str = "") -> Version:
        """A version of *text*; with no ``stamp``, one that is not kept yet."""
        return {
            "stamp": stamp,
            **{key: str(said.get(key) or "") for key in ("actor", "at", "reason")},
            **self._extra(said),
            "text": text,
        }

    # ─── Reading ─────────────────────────────────────────────────────

    def _kept(self, owner: str, stamp: str) -> Version | None:
        """One version, or None where there is none that can be read."""
        try:
            path = self._path(owner, f"{stamp}.json")
            said = dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, ManifestError):
            said = {}
        text = said.get("text")
        if not isinstance(text, str):
            try:  # kept by an earlier release, with the text in a file of its own
                text = self._path(owner, f"{stamp}.md").read_text(encoding="utf-8")
            except (OSError, ValueError, ManifestError):
                return None
        elif said.get("read_stamp") != read_stamp(text):
            said = {"at": file_time(path)}  # rewritten since: nobody saved these words
        return self.version(text, said, stamp)

    def _stamps(self, owner: str) -> list[str]:
        """The stamps of the kept versions, newest first."""
        directory = self._path(owner, "")
        names = {path.stem for path in directory.iterdir()} if directory.is_dir() else set()
        return sorted(filter(_STAMP.match, names), reverse=True)

    def versions(self, owner: str) -> Iterator[Version]:
        """The kept versions, newest first, without any that cannot be read."""
        return filter(None, (self._kept(owner, stamp) for stamp in self._stamps(owner)))

    def newest(self, owner: str) -> Version | None:
        return next(self.versions(owner), None)

    def read(self, owner: str, stamp: object) -> Version:
        version = self._kept(owner, safe_stamp(stamp))
        if version is None:
            raise ManifestError(404, "no such version")
        return version

    # ─── Writing ─────────────────────────────────────────────────────

    def replace(
        self,
        owner: str,
        current: Version,
        new: Version,
        write: Callable[[], None],
    ) -> Version:
        """Put *new* in force with ``write``, and keep it and what it replaces.

        Call it with :attr:`saving` held since *current* was read.
        """
        if not current["stamp"]:
            # Nobody saved it here: kept, so that this save can be undone.
            before = now() - timedelta(microseconds=1)
            self._keep(owner, {**current, "at": current["at"] or before.isoformat()}, before)
        try:
            write()
        except OSError as error:
            raise store._unwritable(error) from error
        moment = now()
        return self._keep(owner, {**new, "at": moment.isoformat()}, moment)

    def replace_with_undo(
        self, owner: str, current: Version, new: Version, write: Callable[[], None]
    ) -> None:
        """Require durable snapshots before a shared skill can change.

        The caller holds ``saving`` for both reads and writes. If publication
        fails, leave the old snapshot and discard the attempted revision.
        """

        def snapshot(version: Version, moment: datetime) -> Path:
            stamp = stamp_of(moment)
            record = {
                **version,
                "stamp": stamp,
                "at": version["at"] or moment.isoformat(),
                "read_stamp": read_stamp(version["text"]),
            }
            path = self._path(owner, f"{stamp}.json")
            store.write_atomically(path, json.dumps(record), exclusive=True)
            return path

        moment = now()
        if not current["stamp"]:
            snapshot(current, moment - timedelta(microseconds=1))
        pending = snapshot(new, moment)
        try:
            write()
        except Exception:
            pending.unlink(missing_ok=True)
            raise
        try:
            self._prune(owner, pending.parent)
        except (OSError, ManifestError) as error:
            logger.warning(
                "Could not prune old %s versions (%s)", self._label, type(error).__name__
            )

    def _prune(self, owner: str, directory: Path) -> None:
        for stale in islice(self._stamps(owner), DEPTH, None):
            for suffix in (".json", ".md"):
                (directory / f"{stale}{suffix}").unlink(missing_ok=True)

    def _keep(self, owner: str, version: Version, moment: datetime) -> Version:
        """Best-effort: losing a version is a smaller harm than refusing the save
        somebody asked for."""
        version = {**version, "stamp": stamp_of(moment)}
        try:
            path = self._path(owner, f"{version['stamp']}.json")
            kept = {**version, "read_stamp": read_stamp(version["text"])}
            store.write_atomically(path, json.dumps(kept))
            self._prune(owner, path.parent)
        except (OSError, ManifestError) as error:
            # The TYPE only: an OSError's text carries the workspace path (rule 2).
            logger.warning(
                "Could not keep a version of the %s of %s: %s",
                self._label,
                sanitize_log(owner),
                type(error).__name__,
            )
        return version
