"""The Assistant using a person's own connected apps, as that person.

Two tools, offered to the Assistant in a private chat and to nobody else
(``registry._get_filtered_names``). Being offered is no permission: every call
asks :mod:`robothor.engine.personal_run` whose account it may use, and uses the
account that answers, never the one the run is attributed to.

Looking something up runs at once. A change is stored and shown, and is made by
:func:`decide` when the person approves it, from the stored row
(:mod:`robothor.assistant.actions`). With their "confirm changes" preference off
it runs at once, and is recorded the same way.

Every agent's tools are collected with this module, and what talks to an app needs
the optional ``mcp`` package. So that is imported where it is used: without it
these two tools say so, and no other tool notices.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import TYPE_CHECKING, Any

from robothor.assistant import actions, shown, store
from robothor.assistant.errors import AssistantNotFound
from robothor.assistant.keys import parse_assistant_key
from robothor.assistant.privacy import private_chat
from robothor.connections.errors import (
    ConnectionsError,
    NotConnected,
    NotSetUp,
    OtherAccount,
    SignInRequired,
    UnknownConnector,
)
from robothor.engine import personal_run
from robothor.engine.private_recall import _webchat_session_key
from robothor.engine.session_registry import lookup
from robothor.rooms.access import Actor

if TYPE_CHECKING:
    from robothor.connections import tools
    from robothor.connections.service import Listed
    from robothor.engine.tools.dispatch import ToolContext

logger = logging.getLogger(__name__)

#: A list longer than this gives names and first lines only.
MANY_TOOLS = 20
#: How long a decision waits for the changes to be made. The dashboard gives a
#: request up after 30 seconds; what takes longer goes on and is read later.
WAIT_SECONDS = 25.0
#: The part of it that may go into asking the app whether the sign-in still works.
CHECK_SECONDS = 8.0

_SHOWN = (
    "Not done yet. The change is shown to the person under your answer, with these exact "
    "arguments, and runs only if they approve it there. Say so in one sentence. Do not call "
    "this again for the same change, and do not say it is done."
)

#: The mark makes the engine tell the model the same, and not to try again.
_LOST = {
    "error": "It is not known whether this was done: the app's answer was lost. Tell the "
    "person to look in the app. Do not try it again.",
    "outcome_unknown": True,
}

#: Set id -> the task making its changes in this process.
_working: dict[str, asyncio.Task[None]] = {}


def _sentence(exc: ConnectionsError, app: str) -> str:
    """What the person can do about it."""
    if isinstance(exc, NotConnected):
        return f"{app} is not connected. Open Your accounts, connect {app}, then ask again."
    if isinstance(exc, SignInRequired):
        return (
            f"The sign-in to {app} has ended. Open Your accounts, sign in to {app} again, "
            "then ask again."
        )
    if isinstance(exc, UnknownConnector):
        return f"{app} is not offered to this person. Only an administrator can change that."
    if isinstance(exc, OtherAccount):
        return (
            f"You have signed in to {app} since, and it is a different account or cannot be "
            "told apart. This was not done. Ask for it again."
        )
    return exc.message


_STATES: dict[str, type[ConnectionsError]] = {
    "not_connected": NotConnected,
    "needs_sign_in": SignInRequired,
    "not_offered": UnknownConnector,
}


def _problem(app: Listed) -> str | None:
    """Why this connection cannot be used now, or None."""
    wrong = _STATES.get(app.state)
    return _sentence(wrong(), app.name) if wrong else None


async def _apps(tenant_id: str, user_id: str) -> list[Listed]:
    """Asked first by everything here, so the one place that finds ``mcp`` missing."""
    try:
        from robothor.connections import service
    except ImportError:
        raise NotSetUp("Connected apps are not installed here. Ask an admin.") from None
    return await asyncio.to_thread(service.listing, tenant_id, user_id)


def _named(apps: list[Listed], wanted: Any) -> Listed | None:
    """By id, or by the name the person knows it by."""
    said = str(wanted).strip().casefold()
    return next((a for a in apps if said in (a.connector, a.name.casefold())), None)


async def name_of(tenant_id: str, user_id: str, wanted: Any) -> str:
    """What the person calls the app the model named, for a line on their screen."""
    try:
        app = _named(await _apps(tenant_id, user_id), wanted)
    except ConnectionsError:
        app = None
    return app.name if app else "your app"


def _described(tool: tools.AppTool, *, whole: bool) -> dict[str, Any]:
    about: dict[str, Any] = {"tool": tool.name, "waits_for_approval": not tool.reads}
    if tool.reads_when and not tool.reads:
        about["runs_at_once_when"] = tool.reads_when
    if not whole:
        return {**about, "description": tool.description.strip().partition("\n")[0][:200]}
    return {
        **about,
        "title": tool.title,
        "description": tool.description,
        "arguments": tool.input_schema,
    }


async def list_my_apps(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    verdict = await asyncio.to_thread(personal_run.check, ctx)
    if verdict.refusal:
        return {"error": verdict.refusal}
    try:
        apps = await _apps(ctx.tenant_id, verdict.account_id)
        from robothor.connections import tools

        if not args.get("app"):
            return {
                "apps": [
                    {
                        "app": a.connector,
                        "name": a.name,
                        "account": a.label,
                        "state": _problem(a) or "connected",
                    }
                    for a in apps
                ]
            }
        app = _named(apps, args["app"])
        if app is None:
            return {"error": _sentence(UnknownConnector(), str(args["app"]))}
        if problem := _problem(app):
            return {"error": problem}
        try:
            found = await tools.list_tools(ctx.tenant_id, verdict.account_id, app.connector)
        except ConnectionsError as exc:
            return {"error": _sentence(exc, app.name)}
    except ConnectionsError as exc:
        return {"error": exc.message}
    if args.get("tool"):
        found = [t for t in found if t.name == args["tool"]]
    whole = len(found) <= MANY_TOOLS
    answer: dict[str, Any] = {
        "app": app.connector,
        "tools": [_described(t, whole=whole) for t in found],
    }
    if not whole:
        answer["note"] = "Name one tool to see its arguments."
    return answer


async def use_my_app(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    verdict = await asyncio.to_thread(personal_run.check, ctx)
    if verdict.refusal:
        return {"error": verdict.refusal}
    tool, given = args.get("tool"), args.get("arguments") or {}
    if not isinstance(tool, str) or not tool or not isinstance(given, dict):
        return {"error": "Give the app, the tool's name, and its arguments as an object."}
    try:
        json.dumps(given, ensure_ascii=False, allow_nan=False).encode()
    except ValueError:
        return {"error": "These arguments hold a character or number that cannot be sent."}
    try:
        app = _named(await _apps(ctx.tenant_id, verdict.account_id), args.get("app"))
    except ConnectionsError as exc:
        return {"error": exc.message}
    if app is None:
        return {"error": _sentence(UnknownConnector(), str(args.get("app")))}
    if problem := _problem(app):
        return {"error": problem}
    try:
        return await _use(ctx, verdict.account_id, app, tool, given)
    except ConnectionsError as exc:
        return {"error": _sentence(exc, app.name)}
    except AssistantNotFound:
        return {"error": "This chat was deleted, so nothing was done."}


async def _use(
    ctx: ToolContext, person: str, app: Listed, tool: str, given: dict[str, Any]
) -> dict[str, Any]:
    from robothor.connections import tools

    session = lookup(ctx.run_id)
    chat_id = session and parse_assistant_key(_webchat_session_key(session.run.trigger_detail))
    if not chat_id:
        raise AssistantNotFound
    asked = actions.Asked(ctx.tenant_id, person, chat_id, ctx.run_id)
    found, answer = await tools.use(ctx.tenant_id, person, app.connector, tool, given)

    async def record(arguments: dict[str, Any], state: str) -> str:
        return await asyncio.to_thread(
            actions.begin, asked, app.connector, app.name, app.account, tool, found.title,
            arguments,
            reads=found.reads, state=state,
        )  # fmt: skip

    if answer is not None:
        await record({}, answer.state)  # that they looked, not what for
        return _told(answer)
    me = Actor(person, ctx.user_role, ctx.tenant_id)
    if (await asyncio.to_thread(store.get_preferences, me))["confirmChanges"]:
        await record(given, "waiting")
        return {"status": "waiting for approval", "note": _SHOWN}
    if await asyncio.to_thread(actions.may_have_been_made, asked, app.connector, tool, given):
        return dict(_LOST)
    action_id = await record(given, "running")
    return _told(
        await _make(
            me, {"id": action_id, "connector": app.connector, "app": app.name,
                 "account": app.label, "connected_at": app.connected_at, "tool": tool,
                 "arguments": given},
        )
    )  # fmt: skip


def _told(answer: tools.Answer) -> dict[str, Any]:
    if answer.state == "done":
        return {"result": answer.text}
    if answer.state == "failed":
        return {"error": f"The app did not do this. It answered: {answer.text}"}
    return dict(_LOST)


async def _record(actor: Actor, action: dict[str, Any], state: str, answer: str) -> bool:
    """Whether it could be written down. If not, the change goes on reading as running
    and then as not known, and neither is ever sent again."""
    try:
        await asyncio.to_thread(actions.finish, actor.tenant_id, action["id"], state, answer)
    except Exception as exc:  # noqa: BLE001 - the change was sent; its text may quote the app
        logger.error("How a change went could not be written down: %s", type(exc).__name__)
        return False
    return True


async def _make(actor: Actor, action: dict[str, Any]) -> tools.Answer:
    """Make one change that is marked as running, and record how it went."""
    from robothor.connections import service, tools

    try:
        answer = await tools.change(
            actor.tenant_id, actor.user_id, action["connector"], action["tool"],
            action["arguments"], service.Account(action["account"], action["connected_at"]),
        )  # fmt: skip
    except ConnectionsError as exc:  # raised only when nothing was done
        answer = tools.Answer("failed", _sentence(exc, action["app"]))
    except asyncio.CancelledError:  # stopped while the app may be doing it
        await _record(actor, action, "unknown", "")
        raise
    if await _record(actor, action, answer.state, answer.text):
        return answer
    return tools.Answer("unknown")  # as the person will read it


async def _make_all(actor: Actor, set_id: str) -> None:
    try:
        while action := await asyncio.to_thread(actions.next_approved, actor, set_id):
            await _make(actor, action)
    except Exception as exc:  # noqa: BLE001 - its text may quote the chat
        # What was under way reads as not known, the rest as not done.
        logger.error("Approved changes were not all made: %s", type(exc).__name__)


class SignInFirst(Exception):  # noqa: N818 - says what to do
    """The set waits; the person has to sign in to the app before it can be made."""

    code = "not_connected"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


async def _can_be_made(actor: Actor, rows: list[dict[str, Any]]) -> None:
    try:
        app = _named(await _apps(actor.tenant_id, actor.user_id), rows[0]["connector"])
    except ConnectionsError as exc:
        raise SignInFirst(exc.message) from None
    problem = _problem(app) if app else _sentence(UnknownConnector(), rows[0]["app"])
    if app and not problem:
        from robothor.connections import tools

        try:
            async with asyncio.timeout(CHECK_SECONDS):
                await tools.check_sign_in(actor.tenant_id, actor.user_id, app.connector)
        except (NotConnected, SignInRequired) as exc:
            problem = _sentence(exc, app.name)
        except (ConnectionsError, TimeoutError):
            pass  # each change will say what is wrong
    if problem:
        raise SignInFirst(problem)


async def decide(
    actor: Actor, chat_id: str, set_id: str, chosen: list[str] | None
) -> dict[str, Any]:
    """Carry out what the person decided, once, and answer the set as it then is.

    The changes are made by a task of their own: a page that is closed, or a
    request that is given up, does not stop them half way.
    """
    until = time.monotonic() + WAIT_SECONDS
    rows = await asyncio.to_thread(actions.a_set, actor, chat_id, set_id)
    if chosen is not None and any(row["state"] == "waiting" for row in rows):
        await _can_be_made(actor, rows)
    if await asyncio.to_thread(actions.decide, actor, chat_id, set_id, chosen):
        with private_chat():  # the task copies it
            task = asyncio.create_task(_make_all(actor, set_id))
        _working[set_id] = task
        task.add_done_callback(lambda _task: _working.pop(set_id, None))
    while True:
        rows = await asyncio.to_thread(actions.a_set, actor, chat_id, set_id)
        now = shown.change_set(rows)
        left = until - time.monotonic()
        if now["status"] != "running" or left <= 0:
            return now
        if running := _working.get(set_id):
            await asyncio.wait({running}, timeout=left)
        else:  # another request has just decided it
            await asyncio.sleep(min(0.2, left))


HANDLERS = {"list_my_apps": list_my_apps, "use_my_app": use_my_app}
