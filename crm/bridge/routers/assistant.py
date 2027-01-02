"""The Assistant's API: one person's chats, files, projects, search, prompts and preferences.

Thin over ``robothor.assistant.store``, which takes the person with every call
and answers 404 for anything that is not theirs. An admin, the tenant owner and
a service token get that same answer: nobody has a way in, so there is no gate
here to open. One shape for a refusal, the same as workspaces and views:
``{"detail": {"error", "message", "field"}}``.

Sending a message, following the answer and stopping it are the engine's
(``robothor/engine/assistant_chat.py``). They are passed on with the person's
OWN token, never the bridge's, so the engine decides for itself whose chat it is.

Audited with ids and field names. What was written, searched for or answered is
in no audit row and no log line.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from deps import get_tenant_id
from fastapi import APIRouter, Body, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, StrictBool
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException, MultiPartParser

from robothor.assistant import actions, files, handoff, store
from robothor.assistant.errors import (
    AssistantError,
    AssistantInvalid,
    AssistantNotFound,
    AssistantTooLarge,
    AssistantUnavailable,
)
from robothor.assistant.keys import ASSISTANT_AGENT
from robothor.rooms.access import Actor
from robothor.rooms.keys import canonical_uuid
from robothor.settings import get_settings
from routers._audit import audited
from routers._engine_client import engine_passthrough
from routers.rooms import AgentsUnavailableError, _company_manifests

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Coroutine

logger = logging.getLogger(__name__)

_PREFIX = "/api/assistant"
#: HTTP status of a refusal; any other is 422.
_STATUS: dict[type[AssistantError], int] = {
    AssistantNotFound: 404,
    AssistantTooLarge: 413,
    AssistantUnavailable: 503,
}


class _UnsaidSearch(logging.Filter):
    """The web server logs each request's address, and a search's address holds
    the person's words. Keep the path, drop the rest."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and any(str(a).startswith(f"{_PREFIX}/") for a in args):
            record.args = tuple(
                a.partition("?")[0] if isinstance(a, str) and a.startswith(_PREFIX) else a
                for a in args
            )
        return True


logging.getLogger("uvicorn.access").addFilter(_UnsaidSearch())


def _problem(status: int, code: str, message: str) -> JSONResponse:
    detail = {"error": code, "message": message, "field": None}
    return JSONResponse({"detail": detail}, status_code=status)


class _AssistantRoute(APIRoute):
    """Every route here answers refusals in the one shape, and is never cached."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def answer(request: Request) -> Response:
            try:
                response = await handler(request)
            except AssistantError as exc:
                response = _problem(_STATUS.get(type(exc), 422), exc.code, exc.message)
            except AgentsUnavailableError:
                message = "The agents could not be listed. Try again in a moment."
                response = _problem(502, "agents_unavailable", message)
            except RequestValidationError:
                response = _problem(422, "invalid_request", "The request is not valid.")
            except StarletteHTTPException as exc:
                if exc.status_code != 401:
                    raise
                response = _problem(401, "unauthenticated", "Sign in required.")
            except Exception as exc:  # noqa: BLE001 - its text may quote the chat
                logger.error("assistant route failed: %s", type(exc).__name__)
                response = _problem(500, "internal_error", "Something went wrong. Try again.")
            response.headers["Cache-Control"] = "no-store"
            return response

        return answer


router = APIRouter(prefix=_PREFIX, tags=["assistant"], route_class=_AssistantRoute)


def _person(request: Request) -> Actor:
    """Who is asking. The store turns away whoever is not a signed-in person."""
    auth = getattr(request.state, "auth", None)
    if auth is None:
        raise HTTPException(status_code=401, detail="sign in required")
    return Actor.from_auth(auth)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChatBody(_Body):
    title: str = ""
    projectId: str | None = None


class ChatChanges(_Body):
    title: str | None = None
    projectId: str | None = None
    archived: StrictBool | None = None


class ProjectBody(_Body):
    name: str
    instructions: str = ""


class ProjectChanges(_Body):
    name: str | None = None
    instructions: str | None = None


class PromptBody(_Body):
    title: str
    body: str


class PromptChanges(_Body):
    title: str | None = None
    body: str | None = None


class HandoffBody(_Body):
    handoffId: str
    agentId: str
    text: str
    fileIds: list[str] = []


class PreferenceChanges(_Body):
    instructions: str | None = None
    confirmChanges: StrictBool | None = None


class MessageBody(_Body):
    content: str
    fileIds: list[str] = []


class DecisionBody(_Body):
    decision: Literal["approve", "cancel"]
    itemIds: list[str] | None = None


# ─── chats ───────────────────────────────────────────────────────────────


@router.get("/chats")
def list_chats(
    request: Request,
    archived: bool = False,
    projectId: str | None = None,
    limit: int = Query(50, ge=1, le=store.MAX_PAGE),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return store.list_chats(
        _person(request), archived=archived, project_id=projectId, limit=limit, offset=offset
    )


@router.post("/chats", status_code=201)
def create_chat(request: Request, body: ChatBody = Body(default=ChatBody())) -> dict[str, Any]:
    chat = store.create_chat(_person(request), title=body.title, project_id=body.projectId)
    audited(request, "assistant.chat.create", action=chat["id"])
    return chat


@router.get("/chats/{chat_id}")
def get_chat(chat_id: str, request: Request) -> dict[str, Any]:
    return store.get_chat(_person(request), chat_id)


@router.patch("/chats/{chat_id}")
def update_chat(chat_id: str, request: Request, body: ChatChanges = Body(...)) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True)
    chat = store.update_chat(_person(request), chat_id, changes)
    audited(request, "assistant.chat.update", action=chat["id"], fields=sorted(changes))
    return chat


@router.delete("/chats/{chat_id}", status_code=204)
async def delete_chat(chat_id: str, request: Request) -> Response:
    """Delete the chat and its words, and stop the answer still being written."""
    person = _person(request)
    chat = await run_in_threadpool(store.get_chat, person, chat_id)
    await _engine(request, "POST", chat["id"], "stop")  # an engine that is down runs nothing
    await run_in_threadpool(store.delete_chat, person, chat["id"])
    await run_in_threadpool(audited, request, "assistant.chat.delete", action=chat["id"])
    return Response(status_code=204)


@router.get("/chats/{chat_id}/messages")
def list_messages(
    chat_id: str,
    request: Request,
    limit: int = Query(50, ge=1, le=store.MAX_PAGE),
    before: int | None = Query(None, ge=1),
) -> dict[str, Any]:
    return store.list_messages(_person(request), chat_id, limit=limit, before=before)


async def _engine(
    request: Request, method: str, chat_id: str, what: str, body: dict[str, Any] | None = None
) -> Response:
    return await engine_passthrough(
        method,
        f"/chat/assistant/{chat_id}/{what}",
        authorization=request.headers.get("authorization", ""),
        tenant=get_tenant_id(request),
        json=body,
    )


async def _own_chat(request: Request, chat_id: str) -> str:
    """Asked here as well as in the engine, so a stranger's request goes no further."""
    return str((await run_in_threadpool(store.get_chat, _person(request), chat_id))["id"])


@router.post("/chats/{chat_id}/messages", response_class=Response)
async def send_message(chat_id: str, request: Request, body: MessageBody = Body(...)) -> Response:
    """Keep the message and stream the answer (server-sent events)."""
    return await _engine(
        request,
        "POST",
        await _own_chat(request, chat_id),
        "messages",
        body.model_dump(exclude_defaults=True),
    )


@router.post("/chats/{chat_id}/messages/{message_id}/retry", response_class=Response)
async def ask_again(chat_id: str, request: Request, message_id: int = Path(ge=1)) -> Response:
    """Answer the last question again, in place of the answer that failed."""
    own = await _own_chat(request, chat_id)
    return await _engine(request, "POST", own, f"messages/{message_id}/retry")


@router.get("/chats/{chat_id}/stream", response_class=Response)
async def follow_answer(chat_id: str, request: Request) -> Response:
    """The running answer from its start, or one ``idle`` event."""
    return await _engine(request, "GET", await _own_chat(request, chat_id), "stream")


@router.post("/chats/{chat_id}/stop", response_class=Response)
async def stop_answer(chat_id: str, request: Request) -> Response:
    return await _engine(request, "POST", await _own_chat(request, chat_id), "stop")


# ─── handing a job to an agent ───────────────────────────────────────────


def _agents_for(person: Actor) -> dict[str, str]:
    """The agents this person may give work to, as a workspace offers them: id -> name."""
    if person.is_service:
        raise AssistantNotFound
    if person.role == "viewer":
        return {}
    agents = _company_manifests(person)
    return {i: name for i, name in agents.items() if i != ASSISTANT_AGENT}


@router.get("/agents")
def list_agents(request: Request) -> dict[str, Any]:
    agents = _agents_for(_person(request))
    return {"agents": [{"id": i, "name": name} for i, name in sorted(agents.items())]}


@router.post("/chats/{chat_id}/handoff", status_code=201, response_model=None)
def hand_off(
    chat_id: str, request: Request, body: HandoffBody = Body(...)
) -> dict[str, Any] | JSONResponse:
    """Give an agent the shown text and the ticked files. Sent once per ``handoffId``."""
    person = _person(request)
    chat = store.get_chat(person, chat_id)["id"]  # a stranger learns nothing of the agents
    name = _agents_for(person).get(body.agentId)
    if name is None:
        return _problem(403, "forbidden", "You may not use that agent.")
    sent = handoff.hand_off(
        person,
        chat,
        agent_id=body.agentId,
        agent_name=name,
        text=body.text,
        file_ids=body.fileIds,
        handoff_id=body.handoffId,
    )
    audited(
        request,
        "assistant.chat.handoff",
        action=sent["taskId"],  # not the chat: the company can open the job
        agent=sent["agentId"],
        files=len(sent["files"]),
    )
    return sent


@router.post("/chats/{chat_id}/changes/{set_id}", response_class=Response)
async def decide_changes(
    chat_id: str, set_id: str, request: Request, body: DecisionBody = Body(...)
) -> Response:
    """Approve or cancel changes the Assistant asked to make in the person's own app."""
    own, wanted = await _own_chat(request, chat_id), canonical_uuid(set_id)
    if wanted is None:
        raise AssistantNotFound
    answer = await _engine(
        request, "POST", own, f"changes/{wanted}", body.model_dump(exclude_unset=True)
    )
    if answer.status_code == 200:
        event = f"assistant.changes.{body.decision}"
        await run_in_threadpool(audited, request, event, action=wanted)
    return answer


@router.get("/activity")
def list_activity(
    request: Request, limit: int = Query(50, ge=1, le=store.MAX_PAGE)
) -> dict[str, Any]:
    """What was done under this person's name in their own apps, the latest first."""
    return {"activity": actions.activity(_person(request), limit=limit)}


@router.get("/search")
def search(
    request: Request, q: str, limit: int = Query(20, ge=1, le=store.MAX_PAGE)
) -> dict[str, Any]:
    return {"results": store.search(_person(request), q, limit=limit)}


# ─── files ───────────────────────────────────────────────────────────────

#: What a form adds around the file it carries.
_FORM_BYTES = 64 * 1024
#: Keeping a file takes about ten times its size in memory for a moment, and the
#: process that reads it up to 640 MB, so only two are kept at a time.
KEPT_AT_ONCE = 2
_KEEPING = asyncio.Semaphore(KEPT_AT_ONCE)
#: A few more are received meanwhile, so that a slow sender holds nobody up. The
#: others wait with nothing of them read, and so nothing of them in memory.
UPLOADS_AT_ONCE = 6
_UPLOADING = asyncio.Semaphore(UPLOADS_AT_ONCE)


async def _upload(request: Request) -> tuple[UploadFile, str | None]:
    """The ``file`` and ``projectId`` of the form being sent."""
    limit = files.MAX_FILE_BYTES + _FORM_BYTES
    size = 0

    async def body() -> AsyncGenerator[bytes, None]:
        nonlocal size
        async for chunk in request.stream():
            size += len(chunk)
            # Past the limit the rest is read and dropped: a browser still
            # sending would otherwise see a broken connection, not the reason.
            if size <= limit:
                yield chunk

    parser = MultiPartParser(request.headers, body(), max_files=1, max_fields=1)
    parser.spool_max_size = limit  # in memory, never a temporary file
    try:
        form = await parser.parse()
    except (MultiPartException, KeyError, ValueError) as exc:
        raise (files.too_large() if size > limit else AssistantInvalid("Send a file.")) from exc
    if size > limit:
        raise files.too_large()
    file, project = form.get("file"), form.get("projectId")
    if not isinstance(file, UploadFile) or isinstance(project, UploadFile):
        raise AssistantInvalid("Send a file.")
    return file, project


@router.post("/files", status_code=201)
async def add_file(request: Request) -> dict[str, Any]:
    """Keep a file: a form with ``file``, and ``projectId`` for one a project keeps."""
    person = _person(request)
    async with _UPLOADING:
        upload, project = await _upload(request)
        async with _KEEPING:
            kept = await run_in_threadpool(
                files.add_file,
                person,
                name=upload.filename or "",
                data=await upload.read(),
                mime=upload.content_type or "",
                project_id=project,
            )
        await run_in_threadpool(audited, request, "assistant.file.add", action=kept["id"])
    return kept


@router.get("/files")
def list_files(
    request: Request, projectId: str | None = None, chatId: str | None = None
) -> dict[str, Any]:
    return {"files": files.list_files(_person(request), chat_id=chatId, project_id=projectId)}


@router.get("/files/{file_id}", response_model=None)
def get_file(file_id: str, request: Request, download: bool = False) -> dict[str, Any] | Response:
    """What the file is and how it starts, or the file itself."""
    if not download:
        return files.get_file(_person(request), file_id)
    name, data = files.download(_person(request), file_id)
    return Response(
        data,
        media_type="application/octet-stream",  # never shown as a page of ours
        headers={
            "Content-Disposition": f"attachment; filename*=utf-8''{quote(name, safe='')}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/files/{file_id}", status_code=204)
def delete_file(file_id: str, request: Request) -> Response:
    files.delete_file(_person(request), file_id)
    audited(request, "assistant.file.delete", action=file_id)
    return Response(status_code=204)


# ─── projects ────────────────────────────────────────────────────────────


@router.get("/projects")
def list_projects(request: Request) -> dict[str, Any]:
    return {"projects": store.list_projects(_person(request))}


@router.post("/projects", status_code=201)
def create_project(request: Request, body: ProjectBody = Body(...)) -> dict[str, Any]:
    project = store.create_project(_person(request), name=body.name, instructions=body.instructions)
    audited(request, "assistant.project.create", action=project["id"])
    return project


@router.get("/projects/{project_id}")
def get_project(project_id: str, request: Request) -> dict[str, Any]:
    return store.get_project(_person(request), project_id)


@router.patch("/projects/{project_id}")
def update_project(
    project_id: str, request: Request, body: ProjectChanges = Body(...)
) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True)
    project = store.update_project(_person(request), project_id, changes)
    audited(request, "assistant.project.update", action=project["id"], fields=sorted(changes))
    return project


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: str, request: Request) -> Response:
    """Delete a project and its files. Its chats stay."""
    store.delete_project(_person(request), project_id)
    audited(request, "assistant.project.delete", action=project_id)
    return Response(status_code=204)


# ─── saved prompts and preferences ───────────────────────────────────────


@router.get("/prompts")
def list_prompts(request: Request) -> dict[str, Any]:
    return {"prompts": store.list_prompts(_person(request))}


@router.post("/prompts", status_code=201)
def create_prompt(request: Request, body: PromptBody = Body(...)) -> dict[str, Any]:
    prompt = store.create_prompt(_person(request), title=body.title, body=body.body)
    audited(request, "assistant.prompt.create", action=prompt["id"])
    return prompt


@router.patch("/prompts/{prompt_id}")
def update_prompt(
    prompt_id: str, request: Request, body: PromptChanges = Body(...)
) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True)
    prompt = store.update_prompt(_person(request), prompt_id, changes)
    audited(request, "assistant.prompt.update", action=prompt["id"], fields=sorted(changes))
    return prompt


@router.delete("/prompts/{prompt_id}", status_code=204)
def delete_prompt(prompt_id: str, request: Request) -> Response:
    store.delete_prompt(_person(request), prompt_id)
    audited(request, "assistant.prompt.delete", action=prompt_id)
    return Response(status_code=204)


def _with_note(preferences: dict[str, Any]) -> dict[str, Any]:
    """The instance's own line for under the message box goes with them."""
    return {**preferences, "note": " ".join(get_settings().channels.assistant_note.split())}


@router.get("/preferences")
def get_preferences(request: Request) -> dict[str, Any]:
    return _with_note(store.get_preferences(_person(request)))


@router.patch("/preferences")
def update_preferences(request: Request, body: PreferenceChanges = Body(...)) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True)
    saved = store.update_preferences(
        _person(request),
        instructions=changes.get("instructions"),
        confirm_changes=changes.get("confirmChanges"),
    )
    audited(request, "assistant.preferences.update", action="preferences", fields=sorted(changes))
    return _with_note(saved)
