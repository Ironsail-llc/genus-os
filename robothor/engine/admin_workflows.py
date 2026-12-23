"""Pause, resume, run, reschedule and edit a workflow over HTTP — the engine half.

The workflows and their schedule live in THIS process, so the dashboard's
buttons reach it through the bridge (``crm/bridge/routers/workflow_control.py``).
Everything under ``/api/admin`` needs the ``engine:control`` scope
(``engine/auth.py``). Only an active owner or admin may change anything. The bridge
names the person in ``requested_by``, whose account and role are read here. A person's
own token is that person, with the role the token gives as long as it is valid.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StrictStr

from robothor.engine import workflow_control as control
from robothor.engine import workflow_schedule as schedules
from robothor.engine.auth import request_context
from robothor.engine.manifest_store import ManifestError
from robothor.engine.rooms_api import NotTheBridge, RequesterRequired, _requester

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from fastapi import FastAPI

    from robothor.engine.workflow_texts import WorkflowTexts
    from robothor.rooms.access import Actor

_ADMINS = frozenset({"owner", "admin"})
_NOT_ADMIN = "only an owner or admin can do this"


class Asked(BaseModel):
    #: The person a SERVICE caller (the bridge) acts for. Ignored for a human token.
    requested_by: StrictStr | None = None
    #: The company that person is at home in, when they act from another one
    #: (switched in). A claim the engine checks; ignored for a human token.
    acting_from: StrictStr | None = None


class ScheduleSeen(Asked):
    #: The ``stamp`` of the schedule the person had before them.
    written_from: StrictStr


class ScheduleAsked(ScheduleSeen):
    cron: StrictStr
    timezone: StrictStr


class TextSeen(Asked):
    #: The ``read_stamp`` of the text the person had before them.
    read_stamp: StrictStr


class TextAsked(TextSeen):
    text: StrictStr


class VersionAsked(TextSeen):
    version: StrictStr


async def _admin(request: Request, body: Asked) -> Actor:
    try:
        actor = await asyncio.to_thread(
            _requester, request_context(request), body.requested_by, body.acting_from
        )
    except NotTheBridge as error:
        raise HTTPException(403, "only the bridge may act for a person") from error
    except RequesterRequired as error:
        raise HTTPException(400, "a service call names the person asking") from error
    if actor is None or actor.role not in _ADMINS:
        raise HTTPException(403, _NOT_ADMIN)
    return actor


@contextmanager
def _refusals() -> Iterator[None]:
    """A refusal, with its reason, as the answer to the request."""
    try:
        yield
    except ManifestError as error:
        raise HTTPException(error.status_code, error.detail) from error


def register(app: FastAPI, workflow_engine: Any = None, scheduler: Any = None) -> None:
    """Mount the routes on the engine app."""
    router = APIRouter(prefix="/api/admin/workflows", tags=["admin"])

    async def answer(workflow_id: str, change: Any) -> dict[str, Any]:
        with _refusals():
            await change
            return await control.view(workflow_engine, workflow_id, scheduler)

    @router.get("")
    async def list_workflows() -> dict[str, Any]:
        if workflow_engine is None:
            return {"workflows": []}
        return {"workflows": await control.overview(workflow_engine, scheduler)}

    @router.post("/{workflow_id}/pause")
    async def pause(workflow_id: str, body: Asked, request: Request) -> dict[str, Any]:
        actor = await _admin(request, body)
        return await answer(workflow_id, control.pause(workflow_engine, workflow_id, actor.user_id))

    @router.post("/{workflow_id}/resume")
    async def resume(workflow_id: str, body: Asked, request: Request) -> dict[str, Any]:
        actor = await _admin(request, body)
        return await answer(
            workflow_id, control.resume(workflow_engine, workflow_id, actor.user_id)
        )

    @router.post("/{workflow_id}/run")
    async def run(workflow_id: str, body: Asked, request: Request) -> dict[str, Any]:
        """Run it once, now. The run is recorded as started by the person who asked."""
        actor = await _admin(request, body)
        with _refusals():
            control.known(workflow_engine, workflow_id)
        started = await control.start(
            workflow_engine,
            workflow_id,
            wait=control.START_GRACE_SECONDS,
            trigger_type="manual",
            trigger_detail=f"user:{actor.user_id}",
            # A step that names the event finds it empty.
            initial_context={"event": {"payload": {}}},
        )
        if started["status"] == "paused":
            raise HTTPException(409, started["reason"])
        if started["status"] == "already_running":
            raise HTTPException(409, "This workflow is running, and runs once at a time.")
        return started

    @router.put("/{workflow_id}/schedule")
    async def set_schedule(
        workflow_id: str, body: ScheduleAsked, request: Request
    ) -> dict[str, Any]:
        actor = await _admin(request, body)
        change = schedules.reschedule(
            scheduler,
            workflow_id,
            body.cron,
            body.timezone,
            actor.user_id,
            written_from=body.written_from,
        )
        return await answer(workflow_id, change)

    @router.delete("/{workflow_id}/schedule")
    async def use_shipped_schedule(
        workflow_id: str, body: ScheduleSeen, request: Request
    ) -> dict[str, Any]:
        """Go back to the schedule in the workflow's text."""
        await _admin(request, body)
        change = schedules.use_shipped(scheduler, workflow_id, written_from=body.written_from)
        return await answer(workflow_id, change)

    _register_texts(router, workflow_engine, scheduler)
    app.include_router(router)


def _register_texts(router: APIRouter, engine: Any, scheduler: Any) -> None:
    """A workflow's text: read it, edit it, and go back to an earlier version."""

    async def changed(
        workflow_id: str, change: Callable[[WorkflowTexts], Awaitable[None]]
    ) -> dict[str, Any]:
        with _refusals():
            control.known(engine, workflow_id)
            await change(engine.texts)
            return await control.document(engine, workflow_id, scheduler)

    @router.get("/{workflow_id}/text")
    async def read_text(workflow_id: str) -> dict[str, Any]:
        with _refusals():
            return await control.document(engine, workflow_id, scheduler)

    @router.put("/{workflow_id}/text")
    async def save_text(workflow_id: str, body: TextAsked, request: Request) -> dict[str, Any]:
        """The next run uses the text; a run in progress ends on the one it began with."""
        by = (await _admin(request, body)).user_id
        seen = body.read_stamp
        return await changed(
            workflow_id,
            lambda texts: texts.save(
                workflow_id, body.text, by, written_from=seen, scheduler=scheduler
            ),
        )

    @router.delete("/{workflow_id}/text")
    async def use_shipped_text(
        workflow_id: str, body: TextSeen, request: Request
    ) -> dict[str, Any]:
        """Take the edit away."""
        by = (await _admin(request, body)).user_id
        seen = body.read_stamp
        return await changed(
            workflow_id,
            lambda texts: texts.use_shipped(
                workflow_id, by, written_from=seen, scheduler=scheduler
            ),
        )

    @router.post("/{workflow_id}/text/restore")
    async def restore_text(
        workflow_id: str, body: VersionAsked, request: Request
    ) -> dict[str, Any]:
        """Put an earlier version in force again."""
        by = (await _admin(request, body)).user_id
        seen = body.read_stamp
        return await changed(
            workflow_id,
            lambda texts: texts.restore(
                workflow_id, body.version, by, written_from=seen, scheduler=scheduler
            ),
        )

    @router.get("/{workflow_id}/text/history")
    async def text_history(workflow_id: str) -> dict[str, Any]:
        with _refusals():
            rows = await control.history(engine, workflow_id)
        return {"workflow_id": workflow_id, "history": rows}

    @router.get("/{workflow_id}/text/history/{stamp}")
    async def text_version(workflow_id: str, stamp: str) -> dict[str, Any]:
        with _refusals():
            return await control.version(engine, workflow_id, stamp)
