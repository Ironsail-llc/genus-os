"""Pause, resume, run and reschedule a workflow from the page.

The workflows and their schedule live in the acting tenant's engine
(``robothor/engine/admin_workflows.py``), which decides again whether the person
may. This is the front door to it, like ``agent_manifests.py`` and through its
helpers: only an owner or admin, the id checked before it is part of an engine
URL, the signed-in person named to the engine (the browser cannot name someone
else), and every change audited with identifiers only.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StrictStr

from robothor.engine.manifest_store import ManifestError
from robothor.engine.workflow_edits import safe_id
from routers import agent_manifests as manifests
from routers._audit import audited
from routers._operator import require_tenant_admin

router = APIRouter(prefix="/api/workflows", tags=["workflows"])

_ENGINE = "/api/admin/workflows"


class ScheduleSeen(BaseModel):
    #: The ``stamp`` of the schedule the person had before them. The engine
    #: refuses the change when another one is in force by now.
    written_from: StrictStr


class ScheduleBody(ScheduleSeen):
    cron: StrictStr
    timezone: StrictStr


async def _change(
    request: Request, event: str, workflow_id: str, method: str, action: str, **details: str
) -> dict[str, Any]:
    """Have the engine make the change for the signed-in person, and audit it.

    A lost answer is audited as an error, because the change may have been made.
    A refusal is not audited: nothing changed.
    """
    try:
        safe_id(workflow_id)
    except ManifestError as error:
        raise HTTPException(error.status_code, error.detail) from error
    auth = request.state.auth
    asked = {**details, "requested_by": auth.user_id}
    if auth.is_acting:
        asked["acting_from"] = auth.home_tenant_id
    path = f"{_ENGINE}/{workflow_id}/{action}"
    try:
        result: dict[str, Any] = await manifests._forward(request, method, path, asked)
    except HTTPException as error:
        if error.status_code == 502:
            await asyncio.to_thread(
                audited, request, event, action=workflow_id, status="error", **details
            )
        raise
    if event == "workflow.run":
        details["run_id"] = result["run_id"]
    await asyncio.to_thread(audited, request, event, action=workflow_id, **details)
    return result


@router.get("/state")
async def what_is_set(request: Request) -> dict[str, Any]:
    """Which workflows are paused, what waits for them, and when each runs next.

    Not part of the list (``workflows.py``), which must show without the engine.
    ``you`` is the account asking, so that the page can say "by you".
    """
    require_tenant_admin(request)
    found: dict[str, Any] = await manifests._forward(request, "GET", _ENGINE)
    return {**found, "you": request.state.auth.user_id}


@router.post("/{workflow_id}/pause")
async def pause(workflow_id: str, request: Request) -> dict[str, Any]:
    require_tenant_admin(request)
    return await _change(request, "workflow.pause", workflow_id, "POST", "pause")


@router.post("/{workflow_id}/resume")
async def resume(workflow_id: str, request: Request) -> dict[str, Any]:
    require_tenant_admin(request)
    return await _change(request, "workflow.resume", workflow_id, "POST", "resume")


@router.post("/{workflow_id}/run")
async def run(workflow_id: str, request: Request) -> dict[str, Any]:
    """Run it once, now. The run is recorded as started by the person who asked."""
    require_tenant_admin(request)
    return await _change(request, "workflow.run", workflow_id, "POST", "run")


@router.put("/{workflow_id}/schedule")
async def reschedule(workflow_id: str, body: ScheduleBody, request: Request) -> dict[str, Any]:
    require_tenant_admin(request)
    return await _change(
        request, "workflow.reschedule", workflow_id, "PUT", "schedule", **body.model_dump()
    )


@router.delete("/{workflow_id}/schedule")
async def use_shipped_schedule(
    workflow_id: str, body: ScheduleSeen, request: Request
) -> dict[str, Any]:
    """Go back to the schedule in the workflow's file."""
    require_tenant_admin(request)
    return await _change(
        request,
        "workflow.use_shipped_schedule",
        workflow_id,
        "DELETE",
        "schedule",
        **body.model_dump(),
    )
