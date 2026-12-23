"""Pause, resume, run and reschedule a workflow over HTTP — the engine half.

The workflows and their schedule live in THIS process, so the dashboard's
buttons reach it through the bridge (``crm/bridge/routers/workflow_control.py``).
Everything under ``/api/admin`` needs the ``engine:control`` scope
(``engine/auth.py``). Only an active owner or admin may go on. The bridge names
the person in ``requested_by``, whose account and role are read here. A person's
own token is that person, with the role the token gives as long as it is valid.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StrictStr

from robothor.engine import workflow_control as control
from robothor.engine import workflow_schedule as schedules
from robothor.engine.auth import request_context
from robothor.engine.manifest_store import ManifestError
from robothor.engine.rooms_api import NotTheBridge, RequesterRequired, _requester

if TYPE_CHECKING:
    from fastapi import FastAPI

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


def register(app: FastAPI, workflow_engine: Any = None, scheduler: Any = None) -> None:
    """Mount the routes on the engine app."""
    router = APIRouter(prefix="/api/admin/workflows", tags=["admin"])

    async def admin(request: Request, body: Asked) -> Actor:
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

    async def answer(workflow_id: str, change: Any) -> dict[str, Any]:
        try:
            await change
            return await control.view(workflow_engine, workflow_id, scheduler)
        except ManifestError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.get("")
    async def list_workflows() -> dict[str, Any]:
        if workflow_engine is None:
            return {"workflows": []}
        return {"workflows": await control.overview(workflow_engine, scheduler)}

    @router.post("/{workflow_id}/pause")
    async def pause(workflow_id: str, body: Asked, request: Request) -> dict[str, Any]:
        actor = await admin(request, body)
        return await answer(workflow_id, control.pause(workflow_engine, workflow_id, actor.user_id))

    @router.post("/{workflow_id}/resume")
    async def resume(workflow_id: str, body: Asked, request: Request) -> dict[str, Any]:
        actor = await admin(request, body)
        return await answer(
            workflow_id, control.resume(workflow_engine, workflow_id, actor.user_id)
        )

    @router.post("/{workflow_id}/run")
    async def run(workflow_id: str, body: Asked, request: Request) -> dict[str, Any]:
        """Run it once, now. The run is recorded as started by the person who asked."""
        actor = await admin(request, body)
        try:
            control.known(workflow_engine, workflow_id)
        except ManifestError as error:
            raise HTTPException(error.status_code, error.detail) from error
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
        actor = await admin(request, body)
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
        """Go back to the schedule in the workflow's file."""
        await admin(request, body)
        change = schedules.use_shipped(scheduler, workflow_id, written_from=body.written_from)
        return await answer(workflow_id, change)

    app.include_router(router)
