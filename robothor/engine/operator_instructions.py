"""The operator's standing instructions for an agent, and their history.

An agent's instruction file is often a plugin's (``brain/agents/<id>.md``), and
editing it in place stops it receiving the plugin's updates. So the operator's
own words live beside it, in ``brain/agents/<id>.d/operator.md``: a file no
plugin may write (``robothor/plugins/assets.py``), which ``build_system_prompt``
appends after every file the manifest names, under a fixed heading. An edit
reaches the agent's next run through the prompt cache's mtime check.

Every save is kept in ``brain/agents/<id>.d/.history/``, fifty deep, as one
``<stamp>.json`` with the text, who saved it, when and why. A restore is a normal
save of an earlier version's text. The main agent saves here as well, for an
owner or admin in the chat (``tools/handlers/operator_instructions.py``).

The tools that write files are refused these ones (``operator_paths.py``). A
change that gets through all the same is nobody's: a text in force that is not
the newest version's, or a version that does not fit the stamp kept with it, is
shown with the file's time and no name, and the text is kept before a save
replaces it.

The file work is synchronous; the routes hand it to ``asyncio.to_thread``
(rule 10). Refusals are :class:`ManifestError` so they answer the way the rest
of the agent builder's routes do.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
from datetime import UTC, datetime, timedelta
from itertools import islice
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from robothor.engine import manifest_store as store
from robothor.engine import operator_access
from robothor.engine.manifest_store import ManifestError
from robothor.engine.sanitize import sanitize_log

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from fastapi import APIRouter

logger = logging.getLogger(__name__)

#: The longest standing instructions a save accepts.
OPERATOR_MAX_CHARS = 20_000

#: How many saved versions are kept per agent.
OPERATOR_HISTORY_DEPTH = 50

#: ``YYYYMMDDTHHMMSS.ffffffZ``: sorts chronologically as a string, and is the
#: only shape a stamp from a request may take before it becomes part of a path.
_STAMP = re.compile(r"^\d{8}T\d{6}\.\d{6}Z$")
_HISTORY = ".history"

#: Held from comparing a text with the one a save was written from until it is
#: replaced, so two saves at once cannot both pass the comparison.
_SAVING = threading.Lock()


class OperatorTextRequest(BaseModel):
    """What the browser sends: the text, the ``read_stamp`` of the one it was
    written from, and the version it restores, if any."""

    text: str
    read_stamp: str = ""
    restored_from: str | None = None


class OperatorWriteRequest(BaseModel):
    """What the engine is sent: the same, and the operator the bridge names."""

    text: str
    read_stamp: str = ""
    actor: str = ""


# ─── Paths ───────────────────────────────────────────────────────────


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


def _history_path(agent_id: str, name: str = "") -> Path:
    """The history directory, or one file in it, checked like the fragment."""
    directory = f"brain/agents/{agent_id}.d/{_HISTORY}"
    return _contained(f"{directory}/{name}" if name else directory)


def safe_stamp(stamp: object) -> str:
    if not isinstance(stamp, str) or not _STAMP.match(stamp):
        raise ManifestError(422, "not a version stamp")
    return stamp


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y%m%dT%H%M%S.%fZ")


# ─── Reading ─────────────────────────────────────────────────────────


def read_operator(agent_id: object) -> str:
    path = operator_path(agent_id)
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def read_operator_state(agent_id: object) -> tuple[str, bool, str]:
    """``(text, readable, reason)``. A read never refuses, as
    ``manifest_store.read_instructions`` never does: an unreadable fragment is
    an empty one, with the reason for the panel to show."""
    try:
        return read_operator(agent_id), True, ""
    except ManifestError as error:
        return "", False, str(error.detail)
    except (OSError, UnicodeDecodeError) as error:
        logger.warning("Standing instructions unreadable: %s", type(error).__name__)
        return "", False, "the file could not be read"


def read_stamp(text: str) -> str:
    """What a reader gives back to say which text their save was written from."""
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]


def _file_time(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()


def updated_at(agent_id: object) -> str | None:
    try:
        path = operator_path(agent_id)
        return _file_time(path) if path.is_file() else None
    except (ManifestError, OSError):
        return None


def _kept(agent_id: str, stamp: str) -> dict[str, Any] | None:
    """One version with its text, or None where there is none that can be read."""
    try:
        path = _history_path(agent_id, f"{stamp}.json")
        said = dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError, ManifestError):
        said = {}
    text = said.get("text")
    if not isinstance(text, str):
        try:  # kept by an earlier release, with the text in a file of its own
            text = _history_path(agent_id, f"{stamp}.md").read_text(encoding="utf-8")
        except (OSError, ValueError, ManifestError):
            return None
    elif said.get("read_stamp") != read_stamp(text):
        said = {"at": _file_time(path)}  # rewritten since: nobody saved these words
    return _version_of(text, said, stamp)


def _version_of(text: str, said: dict[str, Any], stamp: str = "") -> dict[str, Any]:
    return {
        "stamp": stamp,
        **{key: str(said.get(key) or "") for key in ("actor", "at", "reason")},
        "nothing_yet": said.get("nothing_yet") is True,
        "text": text,
    }


def _stamps(agent_id: str) -> list[str]:
    """The stamps of the kept versions, newest first."""
    directory = _history_path(agent_id)
    names = {path.stem for path in directory.iterdir()} if directory.is_dir() else set()
    return sorted(filter(_STAMP.match, names), reverse=True)


def _versions(agent_id: str) -> Iterator[dict[str, Any]]:
    """The kept versions, newest first, without any that cannot be read."""
    return filter(None, (_kept(agent_id, stamp) for stamp in _stamps(agent_id)))


def _in_force(agent_id: str) -> dict[str, Any]:
    """The text in force as a version: the newest kept one, or, where the file
    says something else, one with no stamp yet, the file's time and nobody's name."""
    path = operator_path(agent_id)
    exists = path.is_file()
    # Bytes that are not text become replacement characters, not an error.
    text = path.read_text(encoding="utf-8", errors="replace") if exists else ""
    newest = next(_versions(agent_id), None)
    if newest and newest["text"] == text:
        return newest
    at = _file_time(path) if exists else ""
    return _version_of(text, {"at": at, "nothing_yet": not (exists or newest)})


def operator_history(agent_id: object) -> list[dict[str, Any]]:
    """Every kept version, newest first: stamp, who saved it, when, why, its size.

    A text in force that nobody saved here comes first, without a stamp.
    ``nothing_yet`` marks the empty one that stands for before the first save.
    """
    agent_id = store.safe_id(agent_id)
    try:
        with _SAVING:
            now, versions = _in_force(agent_id), list(_versions(agent_id))
    except (ManifestError, OSError):
        return []
    if not (now["stamp"] or now["nothing_yet"]):
        versions.insert(0, now)
    return [{"chars": len(version.pop("text")), **version} for version in versions]


def read_operator_version(agent_id: object, stamp: object) -> dict[str, Any]:
    version = _kept(store.safe_id(agent_id), safe_stamp(stamp))
    if version is None:
        raise ManifestError(404, "no such version")
    return version


# ─── Writing ─────────────────────────────────────────────────────────


def _record(agent_id: str, version: dict[str, Any], moment: datetime) -> None:
    """Keep one version in the ring. Best-effort: losing a history entry is a
    smaller harm than refusing the save the operator asked for."""
    try:
        path = _history_path(agent_id, f"{_stamp(moment)}.json")
        kept = {**version, "stamp": path.stem, "read_stamp": read_stamp(version["text"])}
        store.write_atomically(path, json.dumps(kept))
        for stale in islice(_stamps(agent_id), OPERATOR_HISTORY_DEPTH, None):
            for suffix in (".json", ".md"):
                (path.parent / f"{stale}{suffix}").unlink(missing_ok=True)
    except (OSError, ManifestError) as error:
        # The TYPE only: an OSError's text carries the workspace path (rule 2).
        logger.warning(
            "Could not keep a standing-instructions version for %s: %s",
            sanitize_log(agent_id),
            type(error).__name__,
        )


def write_operator(
    agent_id: object, text: str, actor: str, *, reason: str = "", written_from: str | None = None
) -> dict[str, Any]:
    """Save the standing instructions, keeping what they replace.

    Clearing writes an empty file rather than deleting it, so the mtime the
    prompt cache reads moves and the next run drops the section. A save that says
    which text it was ``written_from`` (:func:`read_stamp`) is refused when a
    reader is given another one now, the empty one for a file that is not text.
    """
    agent_id = store.safe_id(agent_id)
    if len(text) > OPERATOR_MAX_CHARS:
        raise ManifestError(
            422,
            f"standing instructions are {len(text)} characters; the limit is {OPERATOR_MAX_CHARS}",
        )
    text = re.sub(r"\r\n?", "\n", text)  # as reading the file gives it back
    path = operator_path(agent_id)
    with _SAVING:
        current = _in_force(agent_id)
        if written_from not in (None, read_stamp(read_operator_state(agent_id)[0])):
            raise ManifestError(
                409,
                "these standing instructions changed since they were read, so nothing was "
                "saved: read them again (read_agent_instructions) before you change them",
            )
        if not current["stamp"]:
            # Changed outside Genus, or nothing yet: kept, so that this save can be undone.
            before = _now() - timedelta(microseconds=1)
            _record(agent_id, {**current, "at": current["at"] or before.isoformat()}, before)
        try:
            store.write_atomically(path, text)
        except OSError as error:
            raise store._unwritable(error) from error
        moment = _now()
        said = {"actor": actor, "at": moment.isoformat(), "reason": reason}
        _record(agent_id, _version_of(text, said), moment)
    return {
        "id": agent_id,
        "text": text,
        "read_stamp": read_stamp(text),
        "updated_at": updated_at(agent_id),
    }


def check_prompt_limit(agent_id: str, text: str) -> None:
    """Refuse a save that would make the agent's prompt too long to run."""
    from robothor.engine.config import (
        BOOTSTRAP_TOTAL_MAX_CHARS,
        bootstrap_chars_with_operator,
        load_agent_config_or_reason,
    )

    config, _reason = load_agent_config_or_reason(
        agent_id, store.manifest_dir(), "standing instructions", store.workspace()
    )
    if config is None or config.knowledge_snapshot is not None:
        return
    total = bootstrap_chars_with_operator(config, store.workspace(), text)
    if total > BOOTSTRAP_TOTAL_MAX_CHARS:
        raise ManifestError(
            422,
            f"with these standing instructions the agent's prompt would be {total} "
            f"characters, over the engine's limit of {BOOTSTRAP_TOTAL_MAX_CHARS}; "
            "shorten them",
        )


def save(
    agent_id: object, text: str, actor: str, *, reason: str = "", written_from: str | None = None
) -> dict[str, Any]:
    """:func:`write_operator` for an agent that exists and can still run with it."""
    agent_id, _ = store.require_manifest(agent_id)
    if len(text) <= OPERATOR_MAX_CHARS:
        check_prompt_limit(agent_id, text)
    return write_operator(agent_id, text, actor, reason=reason, written_from=written_from)


def pinned(scheduler: Any, agent_id: str) -> bool:
    """Whether the agent runs from a pinned fleet release, which never reads
    the fragment (``build_system_prompt`` serves the release's own prompt)."""
    from robothor.engine.admin_scheduler import resolve_scheduler

    runtime = getattr(resolve_scheduler(scheduler), "sales_runtime", None)
    pins = getattr(runtime, "pins", None)
    try:
        return callable(pins) and pins(agent_id) is True
    except Exception:  # noqa: BLE001 — a status line, never a refusal
        return False


# ─── Routes ──────────────────────────────────────────────────────────


async def _save(agent_id: str, body: OperatorWriteRequest, scheduler: Any) -> dict[str, Any]:
    # Without a stamp it is refused too: the page would overwrite what it never read.
    saved = await asyncio.to_thread(
        save, agent_id, body.text, body.actor, written_from=body.read_stamp
    )
    return {**saved, "pinned": pinned(scheduler, saved["id"])}


async def _current(agent_id: str, scheduler: Any) -> dict[str, Any]:
    agent_id, _ = await asyncio.to_thread(store.require_manifest, agent_id)
    text, readable, reason = await asyncio.to_thread(read_operator_state, agent_id)
    newest = (await asyncio.to_thread(operator_history, agent_id))[:1]
    last_change = next(iter(await asyncio.to_thread(operator_access.named, newest)), None)
    return {
        "id": agent_id,
        "text": text,
        "read_stamp": read_stamp(text),
        "last_change": last_change,
        "updated_at": await asyncio.to_thread(updated_at, agent_id),
        "readable": readable,
        "reason": reason,
        "pinned": pinned(scheduler, agent_id),
    }


async def _history(agent_id: str) -> dict[str, Any]:
    agent_id, _ = await asyncio.to_thread(store.require_manifest, agent_id)
    history = await asyncio.to_thread(operator_history, agent_id)
    return {"id": agent_id, "history": await asyncio.to_thread(operator_access.named, history)}


async def _version(agent_id: str, stamp: str) -> dict[str, Any]:
    agent_id, _ = await asyncio.to_thread(store.require_manifest, agent_id)
    return await asyncio.to_thread(read_operator_version, agent_id, stamp)


def add_routes(router: APIRouter, scheduler: Any = None) -> None:
    """Mount the four routes on the agent builder's ``/api/admin`` router."""
    from fastapi import HTTPException

    async def _answer(operation: Any) -> dict[str, Any]:
        try:
            result: dict[str, Any] = await operation
        except ManifestError as error:
            raise HTTPException(status_code=error.status_code, detail=error.detail) from error
        return result

    @router.get("/{agent_id}/operator-instructions")
    async def get_operator_instructions(agent_id: str) -> dict[str, Any]:
        return await _answer(_current(agent_id, scheduler))

    @router.put("/{agent_id}/operator-instructions")
    async def put_operator_instructions(
        agent_id: str, body: OperatorWriteRequest
    ) -> dict[str, Any]:
        return await _answer(_save(agent_id, body, scheduler))

    @router.get("/{agent_id}/operator-instructions/history")
    async def operator_instructions_history(agent_id: str) -> dict[str, Any]:
        return await _answer(_history(agent_id))

    @router.get("/{agent_id}/operator-instructions/history/{stamp}")
    async def operator_instructions_version(agent_id: str, stamp: str) -> dict[str, Any]:
        return await _answer(_version(agent_id, stamp))
