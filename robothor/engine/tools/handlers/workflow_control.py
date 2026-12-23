"""Pause, resume, reschedule, read, edit and restore a workflow from the chat.

The buttons of the Automations page, for an owner or admin who asks the main
agent for it in the chat. Who may is ``operator_access.refusal``, asked before
anything else. The change, its checks and its audit event are the page's
(``workflow_control``, ``workflow_schedule``, ``workflow_texts``).

A model writes a workflow's whole text back, so a text it would be shown with a
part blanked out is not given to it. An edit or a restore says which read it goes
by.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from robothor.engine import operator_access, workflow_control, workflow_schedule
from robothor.engine.manifest_store import ManifestError
from robothor.engine.text_history import as_read_back
from robothor.engine.workflow_registry import get_workflow_engine

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.workflow import WorkflowEngine

    Change = Callable[[WorkflowEngine, str, str, dict[str, Any]], Awaitable["Done"]]

HANDLERS: dict[str, Any] = {}

#: How many earlier versions a read lists. The page lists them all.
RECENT_VERSIONS = 10

_OUTSIDE = "changed outside Genus"
_SHIPPED = "nobody: it is the text the workflow shipped with"
_NEWER = (
    "An update brought a newer shipped version, and this edit stays in use. To use that one "
    'in its place: restore_workflow with version "shipped".'
)

_UNLOCK = (
    "an owner or admin asks for it in their own chat, or does it under Automations in the dashboard"
)


@dataclass(frozen=True)
class Done:
    """What a tool did."""

    #: The audit event and what it adds to the row; a read has none.
    event: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    #: What it answers beside the workflow's row on the page.
    answer: dict[str, Any] = field(default_factory=dict)


def _tool(name: str) -> Callable[[Change], Change]:
    """Register *change* as a tool for an owner or admin in the chat."""

    def register(change: Change) -> Change:
        async def run(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
            from robothor.engine.refusal import refusal

            denied = await asyncio.to_thread(operator_access.refusal, ctx)
            if denied:
                return refusal(denied, gate="role", name="operator_access", unlock=_UNLOCK)
            actor = await asyncio.to_thread(operator_access.actor, ctx)
            engine, workflow_id = get_workflow_engine(), str(args.get("workflow_id") or "").strip()
            try:
                workflow_control.known(engine, workflow_id)
                done = await change(engine, workflow_id, actor, args)
                if done.event:
                    _audit(ctx, actor, done.event, {"workflow_id": workflow_id, **done.details})
                return {**_told(await workflow_control.view(engine, workflow_id)), **done.answer}
            except ManifestError as error:
                return {"error": _in_words(error.detail)}

        HANDLERS[name] = run
        return change

    return register


@_tool("pause_workflow")
async def _pause(
    engine: WorkflowEngine, workflow_id: str, actor: str, _args: dict[str, Any]
) -> Done:
    await workflow_control.pause(engine, workflow_id, actor)
    return Done("workflow.pause")


@_tool("resume_workflow")
async def _resume(
    engine: WorkflowEngine, workflow_id: str, actor: str, _args: dict[str, Any]
) -> Done:
    if await workflow_control.resume(engine, workflow_id, actor) is None:
        raise ManifestError(409, "This workflow was not paused, so nothing changed.")
    return Done("workflow.resume")


@_tool("reschedule_workflow")
async def _reschedule(
    _engine: WorkflowEngine, workflow_id: str, actor: str, args: dict[str, Any]
) -> Done:
    cron, timezone = args.get("cron"), args.get("timezone")
    if not isinstance(cron, str):
        raise ManifestError(
            422, "`cron` is the new schedule as a cron expression, or empty for the shipped one."
        )
    if not cron.strip():
        await workflow_schedule.use_shipped(None, workflow_id)
        return Done("workflow.use_shipped_schedule")
    saved = await workflow_schedule.reschedule(None, workflow_id, cron, timezone or "", actor)
    return Done("workflow.reschedule", {"cron": saved.cron, "timezone": saved.timezone})


@_tool("read_workflow")
async def _read(
    engine: WorkflowEngine, workflow_id: str, _actor: str, _args: dict[str, Any]
) -> Done:
    from robothor.engine.guardrails import redact_secrets
    from robothor.secrets.redaction import redact_result_text

    found = await workflow_control.document(engine, workflow_id)
    text = found["text"]
    if redact_result_text(text) != text or redact_secrets(text) != text:
        raise ManifestError(
            422,
            "This workflow's text holds something that looks like a password or a key, which "
            "you are never shown, so you cannot rewrite it. An owner or admin can, under "
            "Automations in the dashboard.",
        )
    versions = await workflow_control.history(engine, workflow_id)
    answer = {
        "text": text,
        "characters": len(text),
        "read_stamp": found["read_stamp"],
        "problems": _problems(found),
        "earlier_versions": [
            {
                "version": row["stamp"],
                "saved_by": row["actor"] or (_SHIPPED if row["shipped"] else _OUTSIDE),
                "saved_at": row["at"],
                "characters": row["chars"],
                "reason": row["reason"],
                "shipped": row["shipped"],
            }
            for row in versions[1 : RECENT_VERSIONS + 1]
        ],
    }
    if found["newer_shipped"]:
        answer["note"] = _NEWER
    return Done(answer=answer)


@_tool("edit_workflow")
async def _edit(engine: WorkflowEngine, workflow_id: str, actor: str, args: dict[str, Any]) -> Done:
    text, reason = args.get("text"), args.get("reason")
    if not isinstance(text, str) or not text.strip():
        raise ManifestError(422, "`text` is the whole new text of the workflow.")
    if not isinstance(reason, str) or not reason.strip():
        raise ManifestError(422, "`reason` is one sentence: what was wrong and what this changes.")
    if as_read_back(text) == (await engine.texts.document(workflow_id))["text"]:
        raise ManifestError(409, "This is the text in force now, so nothing changed.")
    await engine.texts.save(
        workflow_id, text, actor, reason=reason.strip(), written_from=_read_stamp(args)
    )
    found = await engine.texts.document(workflow_id)
    return Done("workflow.edit", {"chars": len(text)}, {"problems": _problems(found)})


@_tool("restore_workflow")
async def _restore(
    engine: WorkflowEngine, workflow_id: str, actor: str, args: dict[str, Any]
) -> Done:
    version, texts, now = (
        args.get("version"),
        engine.texts,
        await engine.texts.document(workflow_id),
    )
    newest = version == "shipped"
    text = now["shipped_text"] if newest else (await texts.version(workflow_id, version))["text"]
    if text == now["text"]:
        raise ManifestError(
            409,
            "That version is the text in force now, so nothing would be undone. Take one of "
            "the earlier_versions that read_workflow lists.",
        )
    if newest:
        done = Done("workflow.use_shipped")
        await texts.use_shipped(workflow_id, actor, written_from=_read_stamp(args))
    else:
        done = Done("workflow.restore", {"version": version})
        await texts.restore(workflow_id, version, actor, written_from=_read_stamp(args))
    found = await texts.document(workflow_id)
    return replace(done, answer={"text": found["text"], "problems": _problems(found)})


def _read_stamp(args: dict[str, Any]) -> str:
    """Which read a change goes by; one that names none is refused as too old."""
    return str(args.get("read_stamp") or "")


def _problems(found: dict[str, Any]) -> list[str]:
    """What is wrong with the text in force, in sentences."""
    error = found["error"]
    if error:
        return [f"It does not load, so nothing starts the workflow: {error['msg']}"]
    return list(found["problems"])


def _in_words(detail: Any) -> str:
    """A refusal's reason. That of a text is a list, for the page to mark the lines."""
    if isinstance(detail, list):
        return "; ".join(str(said["msg"]) for said in detail)
    return str(detail)


def _told(row: dict[str, Any]) -> dict[str, Any]:
    """The page's row, with people's names in place of their account ids."""

    def who(mark: dict[str, Any] | None) -> dict[str, Any] | None:
        if mark and mark.get("reason"):  # nobody did it: the engine holds the workflow
            return {"reason": mark["reason"]}
        return mark and {"by": mark["by_name"] or "an administrator", "at": mark["at"]}

    schedule, text, edited = row["schedule"], row["text"], row["text"]["edited"]
    if edited:
        by = edited["by_name"] or ("an administrator" if edited["by"] else _OUTSIDE)
        edited = {"by": by, "at": edited["at"], "reason": edited["reason"]}
    return {
        **{key: value for key, value in row.items() if key != "text"},
        "paused": who(row["paused"]),
        "resumed": who(row["resumed"]),
        "schedule": schedule and {**schedule, "set": who(schedule["set"])},
        "edited": edited,
        "newer_shipped": text["newer_shipped"],
        "locked": text["locked"],
    }


def _audit(ctx: ToolContext, actor: str, event: str, details: dict[str, Any]) -> None:
    from robothor.audit.logger import log_event
    from robothor.engine.event_writer import get_event_writer

    get_event_writer().submit(
        log_event,
        event,
        action=details["workflow_id"],
        category="agent",
        actor=actor,
        user_id=ctx.user_id,
        details={**details, "run_id": ctx.run_id},
        tenant_id=ctx.tenant_id,
    )
