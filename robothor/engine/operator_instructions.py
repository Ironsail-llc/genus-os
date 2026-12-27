"""The operator's standing instructions for an agent, and their history.

An agent's instruction file is often a plugin's (``brain/agents/<id>.md``), and
editing it in place stops it receiving the plugin's updates. So the operator's
own words live beside it, in ``brain/agents/<id>.d/operator.md``: a file no
plugin may write (``robothor/plugins/assets.py``), which ``build_system_prompt``
appends after every file the manifest names, under a fixed heading. An edit
reaches the agent's next run through the prompt cache's mtime check.

Every save is kept in ``brain/agents/<id>.d/.history/`` (``text_history.py``).
The main agent saves here as well, for an owner or admin in the chat
(``tools/handlers/operator_instructions.py``). The tools that write files are
refused these ones (``operator_paths.py``).

The file work is synchronous; the routes hand it to ``asyncio.to_thread``
(rule 10). Refusals are :class:`ManifestError` so they answer the way the rest
of the agent builder's routes do.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from robothor.engine import manifest_store as store
from robothor.engine import operator_access
from robothor.engine.manifest_store import ManifestError
from robothor.engine.published_text import PublishedTextHistory
from robothor.engine.text_history import (
    DEPTH,
    as_read_back,
    file_time,
    read_stamp,
    refuse_if_changed,
)

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import APIRouter

logger = logging.getLogger(__name__)

#: The longest standing instructions a save accepts.
OPERATOR_MAX_CHARS = 20_000

#: How many saved versions are kept per agent.
OPERATOR_HISTORY_DEPTH = DEPTH


class OperatorTextRequest(BaseModel):
    """What the browser sends: the text, the ``read_stamp`` of the one it was
    written from, and the version it restores, if any."""

    text: str
    read_stamp: str = ""
    restored_from: str | None = None


class OperatorWriteRequest(OperatorTextRequest):
    """What the engine is sent: the same, and the operator the bridge names."""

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


def _history_path(agent_id: str, name: str) -> Path:
    """The history directory, or one file in it, checked like the fragment."""
    directory = f"brain/agents/{agent_id}.d/.history"
    return _contained(f"{directory}/{name}" if name else directory)


#: ``nothing_yet`` marks the empty text that stands for before the first save.
HISTORY = PublishedTextHistory(
    "standing instructions",
    _history_path,
    lambda said: {"nothing_yet": said.get("nothing_yet") is True},
)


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


def updated_at(agent_id: object) -> str | None:
    try:
        path = operator_path(agent_id)
        return file_time(path) if path.is_file() else None
    except (ManifestError, OSError):
        return None


def _in_force(agent_id: str, *, locked: bool = True) -> dict[str, Any]:
    """The text in force as a version: the newest kept one, or, where the file
    says something else, one with no stamp yet, the file's time and nobody's name."""
    path = operator_path(agent_id)
    exists = path.is_file()
    # Bytes that are not text become replacement characters, not an error.
    text = path.read_text(encoding="utf-8", errors="replace") if exists else ""
    if locked:
        HISTORY.reconcile(agent_id, text)
    newest = HISTORY.newest(agent_id)
    if newest and newest["text"] == text:
        return newest
    at = file_time(path) if exists else ""
    return HISTORY.version(text, {"at": at, "nothing_yet": not (exists or newest)})


def operator_history(agent_id: object) -> list[dict[str, Any]]:
    """Every kept version, newest first: stamp, who saved it, when, why, its size.

    A text in force that nobody saved here comes first, without a stamp.
    """
    agent_id = store.safe_id(agent_id)
    try:
        with HISTORY.editing(agent_id) as locked:
            now, versions = _in_force(agent_id, locked=locked), list(HISTORY.versions(agent_id))
    except (ManifestError, OSError):
        return []
    if not (now["stamp"] or now["nothing_yet"]):
        versions.insert(0, now)
    return [{"chars": len(version.pop("text")), **version} for version in versions]


def read_operator_version(agent_id: object, stamp: object) -> dict[str, Any]:
    return HISTORY.read(store.safe_id(agent_id), stamp)


# ─── Writing ─────────────────────────────────────────────────────────


def write_operator(
    agent_id: object,
    text: str,
    actor: str,
    *,
    reason: str = "",
    written_from: str | None = None,
    restored_from: str | None = None,
) -> dict[str, Any]:
    """Save the standing instructions, keeping what they replace.

    Clearing writes an empty file rather than deleting it, so the mtime the
    prompt cache reads moves and the next run drops the section. A save that says
    which text it was ``written_from`` (:func:`read_stamp`) is refused when a
    reader sees a different text or cannot read the file.
    """
    agent_id = store.safe_id(agent_id)
    if len(text) > OPERATOR_MAX_CHARS:
        raise ManifestError(
            422,
            f"standing instructions are {len(text)} characters; the limit is {OPERATOR_MAX_CHARS}",
        )
    text = as_read_back(text)
    path = operator_path(agent_id)
    try:
        with HISTORY.editing(agent_id, create=True):
            actual, readable, reason_unreadable = read_operator_state(agent_id)
            if written_from is not None and not readable:
                raise ManifestError(
                    422, f"Cannot save unreadable instructions. {reason_unreadable}"
                )
            current = _in_force(agent_id)
            refuse_if_changed(
                actual,
                written_from,
                "these standing instructions changed since they were read, so nothing was "
                "saved: read them again (read_agent_instructions) before you change them",
            )
            if restored_from is not None and HISTORY.read(agent_id, restored_from)["text"] != text:
                raise ManifestError(422, "These instructions do not match the selected version.")
            HISTORY.publish(
                agent_id,
                current,
                HISTORY.version(text, {"actor": actor, "reason": reason}),
                lambda: store.write_atomically(path, text),
                lambda: read_operator(agent_id),
            )
    except OSError as error:
        raise store._unwritable(error) from error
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
    agent_id: object,
    text: str,
    actor: str,
    *,
    reason: str = "",
    written_from: str | None = None,
    restored_from: str | None = None,
) -> dict[str, Any]:
    """:func:`write_operator` for an agent that exists and can still run with it."""
    agent_id, _ = store.require_manifest(agent_id)
    if len(text) <= OPERATOR_MAX_CHARS:
        check_prompt_limit(agent_id, text)
    return write_operator(
        agent_id, text, actor, reason=reason, written_from=written_from, restored_from=restored_from
    )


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
        save,
        agent_id,
        body.text,
        body.actor,
        written_from=body.read_stamp,
        restored_from=body.restored_from,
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
