"""``read_agent_instructions``, ``update_agent_instructions``, ``restore_agent_instructions``.

An owner or admin tells the main agent in the chat what an agent did wrong, and
the main agent rewrites that agent's standing instructions. The file, its
history, its limits and its audit event are the dashboard's
(:mod:`robothor.engine.operator_instructions`); who may is
:func:`robothor.engine.operator_access.refusal`, asked before anything else.

A model writes the whole text back, so a text it would be shown with a part
blanked out is not given to it. A save or a restore says which read it goes by.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from robothor.engine import operator_access
from robothor.engine import operator_instructions as instructions
from robothor.engine.manifest_store import ManifestError, require_manifest

if TYPE_CHECKING:
    from collections.abc import Callable

    from robothor.engine.operator_files import InstructionView
    from robothor.engine.tools.dispatch import ToolContext

    Work = Callable[[dict[str, Any], ToolContext], dict[str, Any]]

HANDLERS: dict[str, Any] = {}

#: The event the dashboard's saves are audited under
#: (``crm/bridge/routers/agent_operator_instructions.py``).
EVENT = "helm.agent_manifest.operator_instructions"

#: A longer text is saved with a warning: the agent reads it on every run.
LONG_TEXT_CHARS = 4_000

#: How many earlier versions a read lists. The page lists them all.
RECENT_VERSIONS = 10

_PANEL = "the agent's panel in the dashboard, under Standing instructions"
_OUTSIDE = "changed outside Genus"
_NOBODY = "nobody: there was nothing yet"

#: What the page says of the same agent (``standing-instructions.tsx``).
_PINNED = (
    "This agent runs a pinned release, which does not read them: they are kept, and "
    "apply once the agent no longer runs from that release."
)


def _tool(name: str) -> Callable[[Work], Work]:
    """Register *work* as a tool for an owner or admin in the chat. All of it,
    the access rule included, reads the database or files: one worker thread."""

    def register(work: Work) -> Work:
        async def run(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
            return await asyncio.to_thread(_answer, work, args, ctx)

        HANDLERS[name] = run
        return work

    return register


def _answer(work: Work, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.engine.refusal import refusal

    denied = operator_access.refusal(ctx)
    if denied:
        unlock = f"an owner or admin asks for it in their own chat, or changes it in {_PANEL}"
        return refusal(denied, gate="role", name="operator_access", unlock=unlock)
    try:
        return work(args, ctx)
    except ManifestError as error:
        return {"error": str(error.detail)}


@_tool("read_agent_instructions")
def _read(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
    agent_id, _ = require_manifest(args.get("agent_id"))
    view = _whole_view(agent_id)
    text = view.text
    versions = operator_access.named(view.history)
    listed = [
        {
            "version": row["stamp"],
            "saved_by": _NOBODY if row["nothing_yet"] else row["actor"] or _OUTSIDE,
            "saved_at": row["at"],
            "characters": row["chars"],
            "reason": row["reason"],
        }
        for row in versions
        if not row.get("unreadable")
    ]
    last = listed[0] if listed else {"saved_by": None, "saved_at": None}
    answer = {
        "agent_id": agent_id,
        "text": text,
        "characters": len(text),
        "saved_by": last["saved_by"],
        "saved_at": last["saved_at"],
        "read_stamp": view.receipt,
        "earlier_versions": listed[1 : RECENT_VERSIONS + 1],
    }
    if instructions.pinned(None, agent_id):
        answer["note"] = _PINNED
    return answer


@_tool("update_agent_instructions")
def _update(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    text, reason = args.get("text"), args.get("reason")
    if not isinstance(text, str) or (text and not text.strip()):
        raise ManifestError(
            422,
            "`text` is the whole new text, and only spaces are not one. Send an empty text "
            "to remove the standing instructions.",
        )
    if not isinstance(reason, str) or not reason.strip():
        raise ManifestError(
            422, "`reason` is one sentence: what the agent did wrong and what this changes."
        )
    return _save(ctx, args, text, reason=reason.strip())


@_tool("restore_agent_instructions")
def _restore(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    agent_id, _ = require_manifest(args.get("agent_id"))
    version = args.get("version")
    text = _version_text(agent_id, version)
    if text == instructions.read_operator_state(agent_id)[0]:
        raise ManifestError(
            409,
            "That version is the text in force now, so nothing would be undone. Take one of "
            "the earlier_versions that read_agent_instructions lists.",
        )
    saved = _save(ctx, args, text, reason=f"Restored version {version}.", restored_from=version)
    return {**saved, "text": text}


def _whole_view(agent_id: str) -> InstructionView:
    from robothor.engine.guardrails import redact_secrets
    from robothor.secrets.redaction import redact_result_text

    view = instructions.read_view(agent_id)
    if not view.readable:
        raise ManifestError(
            422, f"This agent's standing instructions cannot be read: {view.reason}."
        )
    text = view.text
    if redact_result_text(text) != text or redact_secrets(text) != text:
        raise ManifestError(
            422,
            "These standing instructions hold something that looks like a password or a key, "
            "which you are never shown, so you cannot rewrite them. An owner or admin can, "
            f"in {_PANEL}.",
        )
    return view


def _version_text(agent_id: str, version: object) -> str:
    return str(instructions.read_operator_version(agent_id, version)["text"])


def _save(
    ctx: ToolContext,
    args: dict[str, Any],
    text: str,
    *,
    reason: str,
    restored_from: object = None,
) -> dict[str, Any]:
    agent_id, _ = require_manifest(args.get("agent_id"))
    if instructions.pinned(None, agent_id):
        raise ManifestError(409, f"Nothing was saved. {_PINNED}")
    _whole_view(agent_id)  # A receipt alone cannot authorize writing an unseen text.
    actor = operator_access.actor(ctx)
    read_stamp = str(args.get("read_stamp") or "")
    instructions.save(
        agent_id,
        text,
        actor,
        reason=reason,
        written_from=read_stamp,
        restored_from=str(restored_from) if restored_from is not None else None,
    )
    details = {"agent_id": agent_id, "chars": len(text), "run_id": ctx.run_id}
    if restored_from is not None:
        details["restored_from"] = restored_from
    _audit(ctx, actor, details)
    answer = {
        "agent_id": agent_id,
        "characters": len(text),
        "applies": "from this agent's next run, without a restart"
        if text
        else "this agent has no standing instructions from its next run on",
        "shown_in": f"{_PANEL}; its History has who changed it and every earlier version",
    }
    if len(text) > LONG_TEXT_CHARS:
        answer["warning"] = (
            f"Saved, but {len(text)} characters is long. The agent reads all of it on every "
            f"run, and follows a short text better: offer to bring it under {LONG_TEXT_CHARS}."
        )
    return answer


def _audit(ctx: ToolContext, actor: str, details: dict[str, Any]) -> None:
    """The page's row: who, which agent and how many characters, never the text."""
    from robothor.audit.logger import log_event
    from robothor.engine.event_writer import get_event_writer

    get_event_writer().submit(
        log_event,
        EVENT,
        action=details["agent_id"],
        category="agent",
        actor=actor,
        user_id=ctx.user_id,
        details=details,
        tenant_id=ctx.tenant_id,
    )
