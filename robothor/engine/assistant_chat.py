"""A turn in a private Assistant chat: ``/chat/assistant/{chat_id}/...``.

Beside ``chat.py`` and not in it, because nothing here is shared: the chat is
named by its id, only the person who owns it reaches it (``robothor.assistant.
store``, 404 for everyone else), and the store is the only copy of its words.

- The person's message is saved before the answer starts, so it is there
  whatever happens to the answer.
- The turn belongs to the chat, not to the request: a reader who leaves ends
  only their own stream, and ``GET .../stream`` replays the running turn from
  its start and follows it. One turn at a time in a chat (409 ``busy``).
- An answer that failed says why (``failed``), and ``POST .../messages/{id}/retry``
  answers its question again in its place.
- It runs inside ``private_chat()``, which is what keeps its words out of the
  trace, the log, shared memory and everybody else's pages.

Changes the Assistant asked to make in the person's own apps come with the answer
(``items`` on ``done``) and are decided at ``POST .../changes/{set_id}``
(:mod:`robothor.engine.personal_apps`).

Every refusal is ``{"detail": {"error", "message", "field"}}``, as the bridge's.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from starlette.responses import StreamingResponse  # noqa: TC002 - FastAPI reads route annotations

from robothor.assistant import actions, files, store
from robothor.assistant.errors import AssistantInvalid, AssistantNotFound
from robothor.assistant.keys import ASSISTANT_AGENT, assistant_session_key
from robothor.assistant.privacy import private_chat
from robothor.db.connection import tenant_scope
from robothor.engine import assistant_steps, chat, chat_store, personal_apps
from robothor.engine.chat_history import MAX_HISTORY
from robothor.engine.chat_sse import outlive_stream, sse_response
from robothor.engine.handed_over import as_data
from robothor.engine.models import RunStatus, TriggerType
from robothor.engine.runtime.chat_control import start, stop
from robothor.engine.untrusted import neutralise_boundary
from robothor.rooms.access import Actor

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat/assistant", dependencies=[Depends(chat._require_chat_auth)])

NOT_FINISHED = "I could not finish this answer. Please try again."
NOT_ANSWERING = (
    "The AI model is not answering right now. Your question is saved. Try again in a few minutes."
)
STOPPED = "Stopped."


@dataclass
class _Turn:
    """One running answer, and everybody following it."""

    events: list[dict[str, Any]] = field(default_factory=list)
    followers: list[asyncio.Queue[dict[str, Any] | None]] = field(default_factory=list)
    said: str = ""
    # What ``chat_control.start``/``stop`` keep on a session.
    active_task: asyncio.Task[Any] | None = None
    active_request_id: str | None = None

    def tell(self, event: str, data: dict[str, Any]) -> None:
        item = {"event": event, "data": data}
        self.events.append(item)
        for queue in self.followers:
            queue.put_nowait(item)

    def end(self) -> None:
        for queue in self.followers:
            queue.put_nowait(None)

    def follow(self, task: asyncio.Task[Any]) -> StreamingResponse:
        """The turn from its start, then as it goes on."""
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        for item in self.events:
            queue.put_nowait(item)
        self.followers.append(queue)
        return sse_response(queue, task, chat.SSE_KEEPALIVE_INTERVAL)


#: Chat id -> its running turn. One engine process serves a tenant.
_turns: dict[str, _Turn] = {}


def _problem(status: int, code: str, message: str) -> JSONResponse:
    detail = {"error": code, "message": message, "field": None}
    return JSONResponse({"detail": detail}, status_code=status)


async def _off_loop(auth: Any, call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """``call`` in a worker thread, under the caller's own tenant."""
    with tenant_scope(auth.tenant_id):
        return await asyncio.to_thread(call, *args, **kwargs)


async def _owned(auth: Any, chat_id: str) -> str:
    """The chat's id, when it is the caller's. ``AssistantNotFound`` when not."""
    found = await _off_loop(auth, store.get_chat, Actor.from_auth(auth), chat_id)
    return str(found["id"])


def _done(
    text: str,
    status: str,
    message_id: int | None = None,
    run_id: str | None = None,
    items: list[dict[str, Any]] | None = None,
    failed: str = "",
) -> dict[str, Any]:
    done = {"text": text, "status": status, "messageId": message_id, "runId": run_id}
    extras = {"items": items, "failed": failed}
    return {**done, **{name: value for name, value in extras.items() if value}}


def _about_files(sent: list[dict[str, Any]], reach: list[dict[str, Any]]) -> list[str]:
    """Which files there are to read. What they say is read with ``get_chat_file``."""
    parts = []
    if sent:
        lines = [
            f"- {f['name']} (file_id {f['id']}, "
            f"{'cannot be read: ' if f['state'] == 'failed' else ''}{f['detail']})"
            for f in sent
        ]
        parts.append("\n".join(["[Files with this message, for get_chat_file]", *lines]))
    if others := len(reach) - len(sent):
        files_here = "1 file" if others == 1 else f"{others} files"
        also = " more" if sent else ""
        parts.append(f"[{files_here}{also} in this chat and its project: see list_chat_files]")
    return parts


def _for_model(
    context: dict[str, str], about_files: list[str], message: str, changes: str = ""
) -> str:
    """The message with the instructions it is answered under. Stored nowhere."""
    parts = []
    if context["personal"]:
        parts.append(f"[My instructions for every chat]\n{context['personal']}")
    if context["project"]:
        parts.append(
            f"[Instructions of the project {context['projectName']}]\n{context['project']}"
        )
    if changes:  # it quotes what the apps answered
        parts.append(
            "[Changes you asked to make earlier in this chat, and how each went]\n"
            '<untrusted_content source="use_my_app">\n'
            f"{neutralise_boundary(changes)}\n</untrusted_content>"
        )
    return "\n\n".join([*parts, *about_files, message])


@router.post("/{chat_id}/messages", response_model=None)
async def send(chat_id: str, request: Request) -> StreamingResponse | JSONResponse:
    """Keep the person's message and stream the answer: ``{"content", "fileIds"?}``."""
    if chat._runner is None:
        return _problem(503, "unavailable", "The assistant is not ready yet. Try again.")
    auth = chat._auth_context(request)
    try:
        chat_id = await _owned(auth, chat_id)
        body = await request.json()
        body = body if isinstance(body, dict) else {}
        message = store.message_text(body.get("content"))
    except AssistantNotFound as exc:
        return _problem(404, exc.code, exc.message)
    except AssistantInvalid as exc:
        return _problem(422, exc.code, exc.message)
    except ValueError:
        return _problem(422, "invalid_request", "The request is not valid.")
    return await _run_turn(auth, chat_id, message, body.get("fileIds", []))


@router.post("/{chat_id}/messages/{message_id}/retry", response_model=None)
async def ask_again(
    chat_id: str, message_id: str, request: Request
) -> StreamingResponse | JSONResponse:
    """Answer the last question again and stream it. The new answer takes the
    place, and the id, of the failed one ``message_id``."""
    if chat._runner is None:
        return _problem(503, "unavailable", "The assistant is not ready yet. Try again.")
    auth = chat._auth_context(request)
    try:
        chat_id = await _owned(auth, chat_id)
    except AssistantNotFound as exc:
        return _problem(404, exc.code, exc.message)
    return await _run_turn(auth, chat_id, failed_id=message_id)


async def _run_turn(
    auth: Any, chat_id: str, message: str = "", file_ids: Any = (), failed_id: str | None = None
) -> StreamingResponse | JSONResponse:
    if chat_id in _turns:
        return _problem(409, "busy", "The assistant is still answering in this chat.")
    turn = _turns[chat_id] = _Turn()  # claimed before the next await
    try:
        task = await _begin(turn, auth, chat_id, message, file_ids, failed_id)
    except AssistantNotFound as exc:  # deleted meanwhile
        return _problem(404, exc.code, exc.message)
    except AssistantInvalid as exc:
        return _problem(422, exc.code, exc.message)
    except Exception as exc:  # noqa: BLE001 - answered generically; the log has the kind
        logger.error("A private chat's message could not be kept: %s", type(exc).__name__)
        return _problem(500, "internal_error", "Your message could not be saved. Try again.")
    finally:
        if turn.active_task is None:
            _turns.pop(chat_id, None)
    return turn.follow(task)


async def _begin(
    turn: _Turn, auth: Any, chat_id: str, message: str, file_ids: Any, failed_id: str | None
) -> asyncio.Task[Any]:
    """Keep the message, or find the one whose answer failed, and start its answer.
    Nothing is running if this raises."""
    key = assistant_session_key(chat_id)
    identity = await _off_loop(auth, chat._resolve_webchat_identity, auth)
    person = Actor.from_auth(auth)
    context = await _off_loop(auth, store.turn_context, person, chat_id)
    if failed_id is None:
        sent = await _off_loop(auth, files.attach, person, chat_id, file_ids)
        reach = await _off_loop(auth, files.files_in_reach, person, chat_id)
        earlier = await _off_loop(
            auth, chat_store.load_session, key, limit=MAX_HISTORY, tenant_id=auth.tenant_id
        )
        history = earlier.get("history", [])
        kept: dict[str, Any] = {"role": "user", "content": message}
        if sent:
            kept["files"] = [{"id": f["id"], "name": f["name"]} for f in sent]
    else:
        kept, history = await _off_loop(
            auth, store.failed_question, person, chat_id, failed_id, limit=MAX_HISTORY
        )
        message, had = kept["content"], [f["id"] for f in kept.get("files", [])]
        reach = await _off_loop(auth, files.files_in_reach, person, chat_id)
        sent = [f for f in reach if f["id"] in had]
    await _off_loop(auth, actions.drop_unshown, person, chat_id)
    changes = await _off_loop(auth, actions.told, person, chat_id)
    replaces = None if failed_id is None else int(failed_id)
    told: dict[str, Any] = {"chatId": chat_id, "message": kept}
    if replaces is None:
        extras = {"files": kept["files"]} if sent else {}
        kept["id"] = await _keep(auth, key, "user", message, extras)
        if kept["id"] is None:
            raise AssistantNotFound
        kept["timestamp"] = datetime.now(UTC).isoformat()
    else:
        told["replaces"] = replaces
    turn.tell("turn", told)
    asked = {
        "message": _for_model(context, _about_files(sent, reach), message, changes),
        "typed_message": message,
        "conversation_history": [as_data(m) for m in history],
        "identity": identity,
    }

    async def answer() -> None:
        await _answer(turn, auth, chat_id, kept["id"], asked, replaces)

    def over(_task: asyncio.Task[Any]) -> None:
        _turns.pop(chat_id, None)
        if turn.events[-1]["event"] != "done":  # stopped before its first step
            turn.tell("done", _done(STOPPED, "stopped"))
        turn.end()

    with private_chat():  # the turn's task copies it
        task = start(turn, answer, auth, key)
    task.add_done_callback(over)  # however it ends, a task cancelled unstarted included
    outlive_stream(task)
    return task


async def _keep(
    auth: Any,
    key: str,
    role: str,
    text: str,
    extras: dict[str, Any] | None = None,
    replaces: int | None = None,
) -> int | None:
    """Save one message, in place of the failed answer ``replaces`` when given.
    None when the chat was deleted meanwhile."""
    if replaces is not None:
        put = chat_store.replace_failed_answer
        found = await _off_loop(auth, put, key, replaces, text, extras or {}, auth.tenant_id)
        return None if found is None else int(found)
    found = await _off_loop(
        auth,
        chat_store.save_message,
        key,
        role,
        text,
        channel="webchat",
        tenant_id=auth.tenant_id,
        extras=extras or None,
    )
    return None if found is None else int(found)


async def _answer(
    turn: _Turn,
    auth: Any,
    chat_id: str,
    question: int,
    asked: dict[str, Any],
    replaces: int | None,
) -> None:
    key = assistant_session_key(chat_id)
    why, not_finished = "error", NOT_FINISHED

    async def on_content(cumulative: str) -> None:
        # A later model call in the same turn starts its text over.
        new = cumulative.removeprefix(turn.said)
        turn.said = cumulative
        if new:
            turn.tell("delta", {"text": new})

    # Call id -> its step's id, tool and app. Models use a call id again in a later
    # round, so a step has an id of its own.
    under_way: dict[str, tuple[str, str, str]] = {}
    begun = itertools.count(1)
    #: Step id -> the step as it is now, in the order they began.
    steps: dict[str, dict[str, str]] = {}

    async def on_event(event: dict[str, Any]) -> None:
        nonlocal why, not_finished
        if event["event"] == "model_unavailable":  # ``done`` says it, if it ends like that
            why, not_finished = "model_unavailable", NOT_ANSWERING
        else:
            turn.tell(event["event"], event)

    def tell_step(step: dict[str, str]) -> None:
        steps[step["id"]] = step
        turn.tell("step", step)

    async def on_tool(event: dict[str, Any]) -> None:
        await on_event(event)
        call = str(event.get("call_id"))
        if event["event"] == "tool_start":
            tool, app = event["tool"], ""
            if tool == "use_my_app":
                wanted = event["args"].get("app")
                app = await personal_apps.name_of(auth.tenant_id, auth.user_id, wanted)
            under_way[call] = f"step-{next(begun)}", tool, app
            tell_step(assistant_steps.step(*under_way[call]))
        elif event["event"] == "tool_end" and call in under_way:
            tell_step(assistant_steps.step(*under_way.pop(call), event))

    run_id = None
    try:
        run = await chat._runner.execute(  # type: ignore[union-attr]
            agent_id=ASSISTANT_AGENT,
            trigger_type=TriggerType.WEBCHAT,
            trigger_detail=f"webchat:{key}",
            on_content=on_content,
            on_tool=on_tool,
            on_status=on_event,
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_role=auth.role,
            **asked,
        )
        run_id = run.id
        text = (run.output_text or "").strip()
        status = "completed" if text and run.status == RunStatus.COMPLETED else "failed"
        text = text if status == "completed" else not_finished
        if run.status == RunStatus.CANCELLED:
            status, text = "stopped", turn.said or STOPPED
    except asyncio.CancelledError:
        status, text = "stopped", turn.said or STOPPED
    except Exception as exc:  # noqa: BLE001 - its text may quote the chat
        logger.error("An answer in a private chat failed: %s", type(exc).__name__)
        status, text = "failed", not_finished
    failed = why if status == "failed" else ""
    message_id = None
    items: list[dict[str, Any]] = []
    try:
        person = Actor.from_auth(auth)
        items = await _off_loop(auth, files.files_made, person, chat_id, question)
        ended = [step for step in steps.values() if step["state"] != "running"]
        extras = {"items": items, "steps": ended, "failed": failed}
        kept = {name: value for name, value in extras.items() if value}
        message_id = await _keep(auth, key, "assistant", text, kept, replaces)
        if message_id is not None:
            asked_for = await _off_loop(auth, actions.show_under, person, chat_id, message_id)
            items = [*items, *asked_for]
    except Exception as exc:  # noqa: BLE001 - the person still gets the answer
        logger.error("A private chat's answer could not be kept: %s", type(exc).__name__)
    turn.tell("done", _done(text, status, message_id, run_id, items, failed))


@router.get("/{chat_id}/stream", response_model=None)
async def stream(chat_id: str, request: Request) -> StreamingResponse | JSONResponse:
    """Pick up the running answer from its start, or one ``idle`` event."""
    auth = chat._auth_context(request)
    try:
        chat_id = await _owned(auth, chat_id)
    except AssistantNotFound as exc:
        return _problem(404, exc.code, exc.message)
    turn = _turns.get(chat_id)
    if turn is not None and turn.active_task is not None:
        return turn.follow(turn.active_task)
    idle: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    idle.put_nowait({"event": "idle", "data": {}})
    idle.put_nowait(None)
    return sse_response(idle, asyncio.create_task(asyncio.sleep(0)), chat.SSE_KEEPALIVE_INTERVAL)


@router.post("/{chat_id}/stop", response_model=None)
async def stop_answer(chat_id: str, request: Request) -> dict[str, bool] | JSONResponse:
    """Stop the running answer. What was said so far stays in the chat."""
    auth = chat._auth_context(request)
    try:
        chat_id = await _owned(auth, chat_id)
    except AssistantNotFound as exc:
        return _problem(404, exc.code, exc.message)
    turn = _turns.get(chat_id)
    if turn is None or turn.active_task is None:
        return {"stopped": False}
    if turn.active_task.cancelling():  # its words are being saved: leave it to finish
        return {"stopped": True}
    result = await stop(turn, auth, assistant_session_key(chat_id))
    return {"stopped": bool(result["aborted"])}


@router.post("/{chat_id}/changes/{set_id}", response_model=None)
async def decide(chat_id: str, set_id: str, request: Request) -> dict[str, Any] | JSONResponse:
    """Approve or cancel changes the Assistant asked to make:
    ``{"decision": "approve", "itemIds"}`` or ``{"decision": "cancel"}``."""
    auth = chat._auth_context(request)
    try:
        chat_id = await _owned(auth, chat_id)
        chosen = _chosen(await request.json())
        return await personal_apps.decide(Actor.from_auth(auth), chat_id, set_id, chosen)
    except AssistantNotFound as exc:
        return _problem(404, exc.code, exc.message)
    except AssistantInvalid as exc:
        return _problem(422, exc.code, exc.message)
    except personal_apps.SignInFirst as exc:
        return _problem(409, exc.code, exc.message)
    except ValueError:
        return _problem(422, "invalid_request", "The request is not valid.")


def _chosen(body: Any) -> list[str] | None:
    """The ids to approve, or None to cancel. ``ValueError`` for anything else."""
    decision = body.get("decision") if isinstance(body, dict) else None
    if decision == "cancel":
        return None
    ids = body.get("itemIds") if decision == "approve" else None
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError("not a decision")
    return ids
